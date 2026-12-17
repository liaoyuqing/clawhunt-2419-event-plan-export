"""入参校验 + 当前用户身份口径（AC4 审计身份的回归测试）。

返修第 1 轮后的口径：
- 审计 operator 是**每次请求的当前用户**：由注入的 CurrentUserProvider 在该请求里解析
  （默认适配器读鉴权中间件写入的 request.state.current_user；测试用显式注入的桩用户），
  operator_resolution 恒为 current_user；没有进程级固定操作人，也没有环境变量身份配置
- 导出请求不要求任何**签名**头：准入令牌（可选、独立开关）之外，不带任何自定义头 -> 200；
  客户端自报的 X-Operator-Id / X-Operator-Signature 一律不参与身份判定
- 请求里唯一的硬约束是头值本身要合法：空值 / 超长 / 控制字符 -> 400 INVALID_IDENTITY_HEADER
  （这是输入校验，不是认证；拿不到当前用户时则是 401 CURRENT_USER_REQUIRED）
- 本文件聚焦入参校验与「固定身份已移除」；逐请求切换用户/缺用户拒绝见
  tests/test_operator_resolution.py

库表里不存在任何密钥列（operators 表与 HMAC 链路已整体删除），因此也没有签名夹具。
"""
from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from event_plan_export.config import Settings
from event_plan_export.demo_seed import DEMO_OPERATOR
from event_plan_export.models import EventPlanExportAudit, EventPlanDraft
from event_plan_export.security import (
    InvalidIdentityHeader,
    client_scope_of,
    validate_identity_headers,
)
from tests.conftest import export_path, make_app, make_draft, wire_app


@pytest.fixture()
def effective_draft_id(session_factory):
    return make_draft(session_factory, review_status="effective").id


# ---------- 200：不需要任何认证头 ----------


def test_export_works_without_any_auth_header(client, effective_draft_id, audit_rows):
    """零自定义头也能导出：这是题面 AC1/AC4 的正常路径，不是降级路径。"""
    response = client.get(export_path(effective_draft_id))
    assert response.status_code == 200, response.text
    assert response.content[:2] == b"PK"
    assert response.headers["X-Export-Operator-Id"] == DEMO_OPERATOR
    rows = audit_rows()
    assert len(rows) == 1
    assert rows[0].operator == DEMO_OPERATOR
    assert rows[0].operator_resolution == "current_user"


def test_no_401_and_no_auth_challenge_anywhere(client, effective_draft_id):
    """响应里没有 401、也没有 WWW-Authenticate：接口不存在「先认证」这一步。"""
    response = client.get(export_path(effective_draft_id))
    assert response.status_code != 401
    assert "www-authenticate" not in {k.lower() for k in response.headers}


@pytest.mark.parametrize(
    "headers",
    [
        {"X-Operator-Id": "somebody_else"},
        {"X-Operator-Id": "somebody_else", "X-Operator-Signature": "0" * 64},
        {"X-Operator-Signature": "deadbeef", "X-Operator-Timestamp": "1", "X-Operator-Nonce": "abc"},
        {"Authorization": "Bearer not-a-real-token"},
        {"X-Export-Operator-Id": "spoofed_by_client"},
    ],
)
def test_identity_headers_are_ignored(client, effective_draft_id, audit_rows, headers):
    """客户端自报身份 / 伪造签名一律被忽略：仍 200，审计里仍是本次请求的当前用户（注入桩）。"""
    response = client.get(export_path(effective_draft_id), headers=headers)
    assert response.status_code == 200, response.text
    rows = audit_rows()
    assert len(rows) == 1
    assert rows[0].operator == DEMO_OPERATOR
    assert rows[0].operator_resolution == "current_user"


def test_ignored_headers_produce_identical_bytes(client, effective_draft_id):
    """带不带 identity 头，导出件字节完全一致（头不参与任何判定，也不进文档）。"""
    plain = client.get(export_path(effective_draft_id))
    spoofed = client.get(
        export_path(effective_draft_id),
        headers={"X-Operator-Id": "somebody_else", "X-Operator-Signature": "f" * 64},
    )
    assert plain.status_code == spoofed.status_code == 200
    assert plain.content == spoofed.content


# ---------- 400：头值本身不合法（输入校验，不是认证）----------


def test_blank_identity_header_returns_400(client, effective_draft_id, audit_rows):
    response = client.get(export_path(effective_draft_id), headers={"X-Operator-Id": ""})
    assert response.status_code == 400, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "INVALID_IDENTITY_HEADER"
    assert detail["header"] == "x-operator-id"
    assert detail["reason"] == "empty value"
    assert audit_rows() == []


def test_overlong_identity_header_returns_400(client, effective_draft_id, audit_rows):
    response = client.get(export_path(effective_draft_id), headers={"X-Operator-Id": "a" * 300})
    assert response.status_code == 400, response.text
    assert response.json()["detail"]["reason"] == "value too long"
    assert audit_rows() == []


def test_control_char_in_identity_header_is_rejected():
    """控制字符在解析层就被拦下（用例直接调校验函数，避免客户端层先报错）。"""
    with pytest.raises(InvalidIdentityHeader) as excinfo:
        validate_identity_headers({"x-operator-id": "ops\x01demo"})
    assert excinfo.value.reason == "control characters"
    assert excinfo.value.header_name == "x-operator-id"


def test_valid_identity_headers_pass_validation():
    """合法头值（即便服务端根本不采信）也不会被拦。"""
    assert validate_identity_headers({"x-operator-id": "ops_from_header"}) == ("x-operator-id",)
    assert validate_identity_headers({"x-other-header": "anything"}) == ()


# ---------- 422：draft_id 入参 ----------


@pytest.mark.parametrize("draft_id", ["abc;rm-rf", "abc' OR 1=1--", "a" * 65, "bad%20id", "..y", "abc%00def"])
def test_invalid_draft_id_returns_422(client, audit_rows, draft_id):
    response = client.get(export_path(draft_id))
    assert response.status_code == 422, response.text
    assert audit_rows() == []


def test_business_code_draft_id_returns_422(client, audit_rows):
    """业务编号不再参与寻址：draft_id 收紧为 uuid.UUID 后 demo-effective-0001 直接 422。"""
    response = client.get(export_path("demo-effective-0001"))
    assert response.status_code == 422, response.text
    assert audit_rows() == []


def test_truncated_uuid_returns_422(client, audit_rows):
    """长度不足 36 位的残 UUID 直接 422（不查库、不审计）。"""
    response = client.get(export_path("6f1c2a9e-8b3d-4c1a-9f2e-7a5d3c1b0e4"))
    assert response.status_code == 422, response.text
    assert audit_rows() == []


@pytest.mark.parametrize("raw_path", ["../../etc/passwd", "..%2F..%2Fetc%2Fpasswd"])
def test_path_traversal_draft_id_is_rejected(client, audit_rows, raw_path):
    response = client.get(f"/api/ops/event-plans/{raw_path}/export.docx")
    assert response.status_code in {404, 422}, response.text
    assert "PK" not in response.text
    assert "议程" not in response.text
    assert audit_rows() == []


# ---------- 404：未知草稿无副作用 ----------


def test_unknown_draft_returns_404_without_audit(client, audit_rows):
    """不存在的 draft_id -> 404（不是 200），且不写审计、不返回文件。"""
    unknown = "00000000-0000-4000-8000-000000000000"
    response = client.get(export_path(unknown))
    assert response.status_code == 404, response.text
    assert "草稿不存在" in response.json()["detail"]
    assert not response.headers.get("Content-Disposition")
    assert len(audit_rows()) == 0


# ---------- 审计只记来源类别 ----------


def test_remote_client_is_recorded_as_remote_and_still_exports(session_factory, audit_rows):
    """远端来源不会因为「不是回环」被拒：只把来源类别写进审计（隐私：不存 IP）。"""
    draft = make_draft(session_factory, review_status="effective")
    app = wire_app(make_app("sqlite+pysqlite:///:memory:"), session_factory)
    with TestClient(app, client=("203.0.113.9", 50000)) as remote:
        response = remote.get(export_path(draft.id))
    assert response.status_code == 200, response.text
    row = audit_rows()[0]
    assert row.client_scope == "remote"
    assert not re.search(r"\d{1,3}(\.\d{1,3}){3}", row.client_scope)


# ---------- client_scope_of：纯函数，任何输入都不抛异常 ----------


def test_client_scope_of_none_is_unset():
    """没有 request（单测/后台任务/非 HTTP 上下文）时归为 unset，而不是抛错或误记回环。"""
    assert client_scope_of(None) == "unset"


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("127.0.0.1", "loopback"),
        ("::1", "loopback"),
        ("203.0.113.9", "remote"),
        (None, "unset"),
    ],
    ids=["loopback-v4", "loopback-v6", "remote-v4", "no-client"],
)
def test_client_scope_of_classifies_hosts(host, expected):
    from types import SimpleNamespace

    request = SimpleNamespace(client=SimpleNamespace(host=host))
    assert client_scope_of(request) == expected


def test_client_scope_of_never_raises_on_non_http_context():
    """request.client 取值本身抛错也不冒泡：来源分类失败只按 unset 兜底。"""
    from types import SimpleNamespace

    class _ExplodingRequest:
        @property
        def client(self):
            raise RuntimeError("no client in this context")

    assert client_scope_of(_ExplodingRequest()) == "unset"
    assert client_scope_of(object()) == "unset"
    assert client_scope_of(SimpleNamespace(client=None)) == "unset"


# ---------- 返修第 1 轮：不再有进程级固定操作人配置 ----------


def test_settings_and_app_have_no_fixed_operator_fields(monkeypatch):
    """Settings/app.state 都没有 export_operator_id / resolution 之类固定身份字段。"""
    monkeypatch.setenv("APP_EXPORT_OPERATOR_ID", "ops_from_env")
    monkeypatch.setenv("APP_EXPORT_OPERATOR_ALLOW_UNCONFIGURED", "1")
    monkeypatch.delenv("APP_ENV", raising=False)
    settings = Settings.from_env()
    assert not hasattr(settings, "export_operator_id")
    assert not hasattr(settings, "export_operator_resolution")
    app = make_app("sqlite+pysqlite:///:memory:")
    assert not hasattr(app.state, "export_operator_id")
    assert not hasattr(app.state, "export_operator_resolution")
    assert app.state.current_user_provider.name == "stub"


def test_operator_env_does_not_override_current_user(monkeypatch, client, effective_draft_id, audit_rows):
    """即使进程里残留 APP_EXPORT_OPERATOR_ID=ops_from_env，审计仍只认本次请求的当前用户。"""
    monkeypatch.setenv("APP_EXPORT_OPERATOR_ID", "ops_from_env")
    monkeypatch.setenv("APP_EXPORT_OPERATOR_ALLOW_UNCONFIGURED", "1")
    response = client.get(export_path(effective_draft_id))
    assert response.status_code == 200, response.text
    assert response.headers["X-Export-Operator-Id"] == DEMO_OPERATOR
    assert audit_rows()[0].operator == DEMO_OPERATOR
    assert audit_rows()[0].operator_resolution == "current_user"


def test_default_app_has_no_fixed_operator_and_uses_request_state(monkeypatch):
    """进程默认应用 create_app()：只装默认 request_state 提供方，不预置任何固定操作人。"""
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.delenv("APP_EXPORT_TOKEN", raising=False)
    monkeypatch.setenv("APP_EXPORT_OPERATOR_ID", "ops_from_env")
    from event_plan_export.current_user import RequestStateCurrentUserProvider
    from event_plan_export.main import create_app

    app = create_app()
    assert isinstance(app.state.current_user_provider, RequestStateCurrentUserProvider)
    assert not hasattr(app.state, "export_operator_id")


def test_healthz_reports_identity_source(session_factory):
    app = wire_app(make_app("sqlite+pysqlite:///:memory:"), session_factory)
    with TestClient(app, client=("127.0.0.1", 50000)) as probe:
        body = probe.get("/healthz").json()
    assert body["status"] == "ok"
    assert body["identity_source"] == "current_user_provider"
    # 只报告提供方名称，不报告任何用户标识；请求期解析结果只进审计/导出响应头
    assert body["current_user_provider"] == "stub"
    assert body["signature_required"] is False
    assert "operator_id" not in body and "operator_resolution" not in body


# ---------- 库里没有任何密钥 ----------


def test_audit_table_has_no_secret_or_signature_columns():
    """审计表与草稿表都不含密钥/签名/指纹列：密钥只可能来自环境变量。"""
    for model in (EventPlanDraft, EventPlanExportAudit):
        columns = set(model.__table__.columns.keys())
        for banned in ("signing_key", "signature", "signature_fingerprint", "secret", "token"):
            assert banned not in columns, (model.__name__, banned)
    assert "operators" not in EventPlanExportAudit.metadata.tables
    assert "ops_signature_nonce" not in EventPlanExportAudit.metadata.tables


def test_repo_has_no_hmac_signing_or_secret_plumbing():
    """仓库里没有「请求签名」这套东西（防止后续被重新引入）。

    hmac 模块本身并不被禁：r43 的准入校验用 hmac.compare_digest 做常量时间比较，
    这里禁的是签名链路——hmac.new(...) 造签名、签名头、nonce 表。
    """
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    banned = ("hmac.new(", "compute_signature", "X-Operator-Signature", "ops_signature_nonce")
    for path in (root / "event_plan_export").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for token in banned:
            assert token not in text, (path.name, token)
    # 常时比较确实只用 compare_digest（准入校验），没有别处拿 hmac 做签名
    security_text = (root / "event_plan_export" / "security.py").read_text(encoding="utf-8")
    assert "hmac.compare_digest" in security_text
