"""准入（可选最小访问控制）：APP_EXPORT_TOKEN -> Authorization: Bearer 校验。

口径（与 config.resolve_export_auth / security.verify_export_token 一一对应）：
  - 配置了令牌 -> 请求必须带 Authorization: Bearer <token>；缺失/方案不对/不匹配 -> 401
    EXPORT_TOKEN_INVALID，且**不写审计行**（准入先于任何读写）；
  - 非生产未配置 -> 放行，响应头 X-Export-Auth-Mode: disabled；
  - 生产（APP_ENV=production）未配置 -> 启动即 SystemExit(2)，stderr 点名缺失项；
  - 令牌只表示「有准入」，不表示「是谁」：审计 operator 取每次请求的当前用户（测试里是
    显式注入的 StubCurrentUserProvider），令牌本身不入库、不落日志、不进响应头，
    只留 auth_mode（token / disabled）。
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from event_plan_export.config import (
    AUTH_MODE_DISABLED,
    AUTH_MODE_TOKEN,
    DEPLOY_ENV_ENV,
    EXPORT_TOKEN_ENV,
    MAX_EXPORT_TOKEN_LENGTH,
    read_export_token,
    resolve_export_auth,
)
from event_plan_export.demo_seed import DEMO_OPERATOR
from event_plan_export.models import EventPlanExportAudit
from event_plan_export.security import (
    EXPORT_TOKEN_INVALID_CODE,
    ExportTokenInvalid,
    admission_token_of,
    bearer_token_of,
    verify_export_token,
)
from tests.conftest import (
    EXPORT_TOKEN_HEADER_NAME,
    TEST_EXPORT_TOKEN,
    bearer,
    export_get,
    export_path,
    make_app,
    make_draft,
    token_header,
    wire_app,
)


def _clean_env(monkeypatch):
    """清掉部署变量，按用例逐个注入；令牌只留在进程环境里，不写任何文件。"""
    monkeypatch.delenv(EXPORT_TOKEN_ENV, raising=False)
    monkeypatch.delenv(DEPLOY_ENV_ENV, raising=False)
    monkeypatch.delenv("APP_EXPORT_OPERATOR_ID", raising=False)
    monkeypatch.delenv("APP_EXPORT_OPERATOR_ALLOW_UNCONFIGURED", raising=False)
    monkeypatch.setenv("APP_DATABASE_URL", "sqlite+pysqlite:///:memory:")


# ---------- 生产门禁：缺令牌启动即失败 ----------


@pytest.mark.parametrize("flag", ["production", "prod", " Production "])
def test_production_without_token_exits_with_code_2(monkeypatch, capsys, flag):
    """生产缺令牌：SystemExit(2)，stderr 必须点名 APP_EXPORT_TOKEN（不静默放行裸接口）。"""
    _clean_env(monkeypatch)
    monkeypatch.setenv(DEPLOY_ENV_ENV, flag)

    with pytest.raises(SystemExit) as excinfo:
        resolve_export_auth()

    assert excinfo.value.code == 2
    stderr = capsys.readouterr().err
    assert EXPORT_TOKEN_ENV in stderr
    assert "生产" in stderr


def test_production_missing_token_blocks_settings_and_app_startup(monkeypatch):
    """启动入口同样被拦住：坏配置不能带着「谁拿到 draft_id 谁就能导出」跑起来。"""
    _clean_env(monkeypatch)
    monkeypatch.setenv(DEPLOY_ENV_ENV, "production")
    monkeypatch.setenv("APP_EXPORT_OPERATOR_ID", "ops_2026")

    from event_plan_export.config import Settings

    with pytest.raises(SystemExit) as excinfo:
        Settings.from_env()
    assert excinfo.value.code == 2


def test_production_with_token_starts_and_uses_token_mode(monkeypatch):
    """生产显式配好令牌：启动通过，auth_mode=token。"""
    _clean_env(monkeypatch)
    monkeypatch.setenv(DEPLOY_ENV_ENV, "production")
    monkeypatch.setenv("APP_EXPORT_OPERATOR_ID", "ops_2026")
    monkeypatch.setenv(EXPORT_TOKEN_ENV, TEST_EXPORT_TOKEN)

    from event_plan_export.config import Settings

    settings = Settings.from_env()
    assert settings.export_auth_mode == AUTH_MODE_TOKEN
    assert settings.export_auth_token == TEST_EXPORT_TOKEN


def test_non_production_without_token_is_disabled(monkeypatch):
    """非生产未配置：放行，auth_mode=disabled（不是「配错了」，是明确的可选关闭）。"""
    _clean_env(monkeypatch)
    token, mode = resolve_export_auth()
    assert token == ""
    assert mode == AUTH_MODE_DISABLED
    assert read_export_token() == ""


@pytest.mark.parametrize(
    "bad",
    ["has space", "line\nbreak", "tab\there", "x" * (MAX_EXPORT_TOKEN_LENGTH + 1)],
)
def test_invalid_token_value_rejects_startup(monkeypatch, bad):
    """非法令牌（空白/控制字符/超长）一律拒绝启动：不存在「配错了就当没配」。"""
    _clean_env(monkeypatch)
    monkeypatch.setenv(EXPORT_TOKEN_ENV, bad)
    with pytest.raises(SystemExit) as excinfo:
        read_export_token()
    assert excinfo.value.code == 2


# ---------- 令牌正确：200 + auth_mode=token ----------


def test_valid_token_returns_200_and_marks_token_mode(token_client, session_factory, audit_rows):
    draft = make_draft(session_factory, review_status="effective")
    response = token_client.get(export_path(draft.id), headers=bearer(TEST_EXPORT_TOKEN))

    assert response.status_code == 200, response.text
    assert response.content[:2] == b"PK"
    assert response.headers["X-Export-Auth-Mode"] == AUTH_MODE_TOKEN
    rows = audit_rows()
    assert len(rows) == 1
    assert rows[0].auth_mode == AUTH_MODE_TOKEN
    # 准入不改变身份：operator 仍只来自本次请求的当前用户（测试注入的桩用户）
    assert rows[0].operator == DEMO_OPERATOR
    assert rows[0].operator_resolution == "current_user"


def test_token_does_not_change_identity(token_client, session_factory, audit_rows):
    """令牌只表示「有准入」：同一个令牌换不来别的 operator，审计里 operator 与 auth_mode 分列。"""
    draft = make_draft(session_factory, review_status="effective")
    response = token_client.get(
        export_path(draft.id),
        headers={**bearer(TEST_EXPORT_TOKEN), "X-Operator-Id": "somebody_else"},
    )
    assert response.status_code == 200, response.text
    row = audit_rows()[0]
    assert row.operator == DEMO_OPERATOR
    assert row.auth_mode == AUTH_MODE_TOKEN


# ---------- 令牌错误 / 缺失：401 且不写审计 ----------


def test_wrong_token_returns_401_and_writes_no_audit(token_client, session_factory, audit_rows):
    draft = make_draft(session_factory, review_status="effective")
    response = token_client.get(export_path(draft.id), headers=bearer("wrong-token"))

    assert response.status_code == 401, response.text
    detail = response.json()["detail"]
    assert detail["code"] == EXPORT_TOKEN_INVALID_CODE
    assert detail["reason"] == "mismatch"
    assert audit_rows() == []


def test_missing_authorization_returns_401_and_writes_no_audit(
    token_client, session_factory, audit_rows
):
    draft = make_draft(session_factory, review_status="effective")
    response = token_client.get(export_path(draft.id))

    assert response.status_code == 401, response.text
    assert response.json()["detail"]["code"] == EXPORT_TOKEN_INVALID_CODE
    assert response.json()["detail"]["reason"] == "missing_token"
    assert audit_rows() == []


def test_non_bearer_scheme_returns_401(token_client, session_factory, audit_rows):
    """Authorization 有值但不是 Bearer 方案：401 wrong_scheme（不把任意头当令牌用）。"""
    draft = make_draft(session_factory, review_status="effective")
    response = token_client.get(
        export_path(draft.id), headers={"Authorization": "Basic dXNlcjpwYXNz"}
    )
    assert response.status_code == 401, response.text
    assert response.json()["detail"]["reason"] == "wrong_scheme"
    assert audit_rows() == []


def test_empty_bearer_value_returns_401(token_client, session_factory, audit_rows):
    draft = make_draft(session_factory, review_status="effective")
    response = token_client.get(export_path(draft.id), headers={"Authorization": "Bearer "})
    assert response.status_code == 401, response.text
    assert audit_rows() == []


def test_wrong_token_does_not_touch_draft_or_audit(token_client, session_factory, audit_rows):
    """准入失败发生在碰库之前：草稿不变、审计 0 行（不是「先写后拒」）。"""
    draft = make_draft(session_factory, review_status="effective")
    for attempt in range(3):
        response = token_client.get(export_path(draft.id), headers=bearer("nope-" + str(attempt)))
        assert response.status_code == 401
    assert audit_rows() == []
    with session_factory() as session:
        row = session.get(type(draft), draft.id)
        assert row is not None and row.review_status == "effective"


# ---------- 令牌不泄漏 ----------


def test_token_value_never_appears_in_response(token_client, session_factory):
    """响应头与响应体都不出现令牌值（只回 auth_mode 这个模式名）。"""
    draft = make_draft(session_factory, review_status="effective")
    ok = token_client.get(export_path(draft.id), headers=bearer(TEST_EXPORT_TOKEN))
    assert ok.status_code == 200
    joined_headers = "\n".join(f"{k}: {v}" for k, v in ok.headers.items())
    assert TEST_EXPORT_TOKEN not in joined_headers
    assert ok.headers["X-Export-Auth-Mode"] == AUTH_MODE_TOKEN
    # docx 是 zip，令牌不该被写进文档正文
    assert TEST_EXPORT_TOKEN.encode() not in ok.content

    bad = token_client.get(export_path(draft.id), headers=bearer("wrong-token"))
    assert "wrong-token" not in bad.text
    assert TEST_EXPORT_TOKEN not in bad.text


def test_token_value_never_persisted_into_audit(token_client, session_factory, audit_rows):
    """审计表里只有模式名：把整行所有列拼起来也扫不到令牌值。"""
    draft = make_draft(session_factory, review_status="effective")
    token_client.get(export_path(draft.id), headers=bearer(TEST_EXPORT_TOKEN))
    with session_factory() as session:
        row = session.query(EventPlanExportAudit).one()
        dumped = " | ".join(
            str(getattr(row, column.name)) for column in EventPlanExportAudit.__table__.columns
        )
    assert TEST_EXPORT_TOKEN not in dumped
    assert "auth_mode=token" in dumped or "token" in dumped


def test_healthz_reports_auth_mode_without_token(session_factory):
    app = wire_app(
        make_app("sqlite+pysqlite:///:memory:", export_auth_token=TEST_EXPORT_TOKEN),
        session_factory,
    )
    with TestClient(app, client=("127.0.0.1", 50000)) as probe:
        body = probe.get("/healthz").json()
        raw = probe.get("/healthz").text
    assert body["auth_mode"] == AUTH_MODE_TOKEN
    assert TEST_EXPORT_TOKEN not in raw


# ---------- 未启用准入：放行 + disabled ----------


def test_disabled_mode_still_exports_and_marks_header(client, session_factory, audit_rows):
    """非生产未配置令牌：题面要求的正常导出不变，但响应头明示 auth_mode=disabled。"""
    draft = make_draft(session_factory, review_status="effective")
    response = export_get(client, draft.id)
    assert response.status_code == 200, response.text
    assert response.headers["X-Export-Auth-Mode"] == AUTH_MODE_DISABLED
    assert audit_rows()[0].auth_mode == AUTH_MODE_DISABLED


def test_disabled_mode_ignores_arbitrary_authorization(client, session_factory, audit_rows):
    """关闭准入时 Authorization 只是被忽略的字符串（不与题面正常路径冲突）。"""
    draft = make_draft(session_factory, review_status="effective")
    response = client.get(export_path(draft.id), headers={"Authorization": "Bearer whatever"})
    assert response.status_code == 200, response.text
    assert audit_rows()[0].auth_mode == AUTH_MODE_DISABLED


# ---------- 纯函数层 ----------


def test_bearer_token_of_extracts_value():
    assert bearer_token_of({"Authorization": "Bearer abc"}) == "abc"
    assert bearer_token_of({"authorization": "bearer abc"}) == "abc"
    assert bearer_token_of({"Authorization": "Bearer   abc  "}) == "abc"
    assert bearer_token_of({"Authorization": "Basic abc"}) == ""
    assert bearer_token_of({}) == ""


def test_verify_export_token_modes():
    assert verify_export_token({}, "") == AUTH_MODE_DISABLED
    assert verify_export_token({"Authorization": "Bearer good"}, "good") == AUTH_MODE_TOKEN
    with pytest.raises(ExportTokenInvalid) as missing:
        verify_export_token({}, "good")
    assert missing.value.reason == "missing_token"
    with pytest.raises(ExportTokenInvalid) as mismatch:
        verify_export_token({"Authorization": "Bearer bad"}, "good")
    assert mismatch.value.reason == "mismatch"


def test_verify_uses_constant_time_comparison(monkeypatch):
    """必须走 hmac.compare_digest：不走按字符提前返回的 == 比较。"""
    import event_plan_export.security as security_module

    calls = []
    real = security_module.hmac.compare_digest

    def _spy(left, right):
        calls.append((left, right))
        return real(left, right)

    monkeypatch.setattr(security_module.hmac, "compare_digest", _spy)
    assert verify_export_token({"Authorization": "Bearer good"}, "good") == AUTH_MODE_TOKEN
    assert len(calls) == 1

# ---------- 专用头 X-Export-Token（首选通道，与 Bearer 等价） ----------


def test_dedicated_header_returns_200_and_marks_token_mode(
    token_client, session_factory, audit_rows
):
    """X-Export-Token 是首选通道：带对即 200，审计同样只记 auth_mode=token。"""
    draft = make_draft(session_factory, review_status="effective")
    response = token_client.get(
        export_path(draft.id), headers=token_header(TEST_EXPORT_TOKEN)
    )

    assert response.status_code == 200, response.text
    assert response.content[:2] == b"PK"
    assert response.headers["X-Export-Auth-Mode"] == AUTH_MODE_TOKEN
    rows = audit_rows()
    assert len(rows) == 1
    assert rows[0].auth_mode == AUTH_MODE_TOKEN
    assert rows[0].operator == DEMO_OPERATOR


def test_dedicated_header_wrong_token_returns_401_and_writes_no_audit(
    token_client, session_factory, audit_rows
):
    """专用头带错值：同样 401 mismatch，且不写审计行。"""
    draft = make_draft(session_factory, review_status="effective")
    response = token_client.get(
        export_path(draft.id), headers=token_header("wrong-token")
    )
    assert response.status_code == 401, response.text
    assert response.json()["detail"]["code"] == EXPORT_TOKEN_INVALID_CODE
    assert response.json()["detail"]["reason"] == "mismatch"
    assert audit_rows() == []


def test_dedicated_header_takes_precedence_over_bearer(
    token_client, session_factory, audit_rows
):
    """两通道同时出现以 X-Export-Token 为准：专用头对、Bearer 错仍 200；反之 401。"""
    draft = make_draft(session_factory, review_status="effective")
    accepted = token_client.get(
        export_path(draft.id),
        headers={**token_header(TEST_EXPORT_TOKEN), **bearer("wrong-token")},
    )
    assert accepted.status_code == 200, accepted.text
    assert audit_rows()[0].auth_mode == AUTH_MODE_TOKEN

    rejected = token_client.get(
        export_path(draft.id),
        headers={**token_header("wrong-token"), **bearer(TEST_EXPORT_TOKEN)},
    )
    assert rejected.status_code == 401, rejected.text
    assert rejected.json()["detail"]["reason"] == "mismatch"
    assert len(audit_rows()) == 1  # 只有前面那次 200 留下的一条


def test_dedicated_header_alone_is_not_missing_token(
    token_client, session_factory, audit_rows
):
    """只带专用头、完全不出现 Authorization：不是 missing_token，正常 200。"""
    draft = make_draft(session_factory, review_status="effective")
    response = token_client.get(
        export_path(draft.id), headers={EXPORT_TOKEN_HEADER_NAME: TEST_EXPORT_TOKEN}
    )
    assert response.status_code == 200, response.text
    assert audit_rows()[0].auth_mode == AUTH_MODE_TOKEN


def test_admission_token_of_prefers_dedicated_header():
    """纯函数层：专用头优先，专用头为空才回落 Bearer，两者都没有则空串。"""
    assert admission_token_of({"X-Export-Token": "abc"}) == "abc"
    assert admission_token_of({"x-export-token": " abc "}) == "abc"
    assert admission_token_of({"X-Export-Token": "", "Authorization": "Bearer abc"}) == "abc"
    assert admission_token_of({"Authorization": "Bearer abc"}) == "abc"
    assert admission_token_of({}) == ""


def test_wrong_scheme_only_describes_authorization():
    """wrong_scheme 只描述 Authorization 方案不对；专用头取不到值时是 missing_token。"""
    with pytest.raises(ExportTokenInvalid) as scheme:
        verify_export_token({"Authorization": "Basic abc"}, "good")
    assert scheme.value.reason == "wrong_scheme"
    with pytest.raises(ExportTokenInvalid) as missing:
        verify_export_token({"X-Export-Token": ""}, "good")
    assert missing.value.reason == "missing_token"
