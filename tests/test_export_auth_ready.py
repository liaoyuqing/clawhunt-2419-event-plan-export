"""启动期准入复核（config.assert_export_auth_ready）：覆盖 dispatch 要求的六种情形。

口径：
  - assert_export_auth_ready(auth_mode, auth_token) 是**启动期**最后一道闸，
    只复核装配结果，覆盖「直接构造 Settings(...) 绕过 from_env()」的路径；
  - 令牌模式（token + 非空令牌）放行；disabled 模式仅在非生产放行；
    其余（生产 disabled / token 却无令牌 / 未装配空模式）一律 SystemExit(2)；
  - 请求处理路径**绝不 SystemExit**：错误令牌由路由层映射成 401 EXPORT_TOKEN_INVALID，
    且准入先于任何读写，审计表零新增。

隔离：所有用例用 monkeypatch setenv/delenv 管理 APP_ENV 与相关变量，用完自动还原，互不污染。
"""
from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from event_plan_export.config import (
    AUTH_MODE_DISABLED,
    AUTH_MODE_TOKEN,
    DEPLOY_ENV_ENV,
    EXPORT_OPERATOR_ALLOW_UNCONFIGURED_ENV,
    EXPORT_OPERATOR_ID_ENV,
    EXPORT_TOKEN_ENV,
    OPERATOR_RESOLUTION_FALLBACK,
    UNCONFIGURED_OPERATOR_ID,
    Settings,
    assert_export_auth_ready,
    assert_export_operator_ready,
)
from event_plan_export.main import create_app
from event_plan_export.models import EventPlanExportAudit
from event_plan_export.security import EXPORT_TOKEN_INVALID_CODE
from tests.conftest import TEST_EXPORT_TOKEN, export_get, export_path, make_draft, wire_app


def _isolate_env(monkeypatch, *, app_env: str | None = None, token: str | None = None) -> None:
    """清掉部署相关变量后按用例注入；APP_ENV / APP_EXPORT_TOKEN 用完由 monkeypatch 还原。"""
    monkeypatch.delenv(DEPLOY_ENV_ENV, raising=False)
    monkeypatch.delenv(EXPORT_TOKEN_ENV, raising=False)
    monkeypatch.delenv("APP_EXPORT_OPERATOR_ID", raising=False)
    # 默认撤掉本地逃生开关：需要验证「未置开关即启动失败」；显式放行的用例自己再 setenv
    monkeypatch.delenv(EXPORT_OPERATOR_ALLOW_UNCONFIGURED_ENV, raising=False)
    if app_env is not None:
        monkeypatch.setenv(DEPLOY_ENV_ENV, app_env)
    if token is not None:
        monkeypatch.setenv(EXPORT_TOKEN_ENV, token)


# ---------- 1) token 模式 + 有令牌：启动放行 ----------


def test_token_mode_with_token_is_ready(monkeypatch):
    """assert_export_auth_ready("token", "some-token") 不抛异常（生产与否都放行）。"""
    _isolate_env(monkeypatch)
    assert assert_export_auth_ready(AUTH_MODE_TOKEN, "some-token") is None
    # 生产下 token 模式带令牌同样放行（生产只禁止 disabled 裸奔）
    monkeypatch.setenv(DEPLOY_ENV_ENV, "production")
    assert assert_export_auth_ready(AUTH_MODE_TOKEN, "some-token") is None


# ---------- 2) disabled + 无 APP_ENV：非生产放行 ----------


def test_disabled_mode_without_app_env_passes(monkeypatch):
    """非生产（无 APP_ENV）未配置令牌：disabled 模式放行，不抛异常。"""
    _isolate_env(monkeypatch)
    assert assert_export_auth_ready(AUTH_MODE_DISABLED, "") is None


# ---------- 3) disabled + 生产：SystemExit(2) ----------


@pytest.mark.parametrize("flag", ["production", "prod", " Production "])
def test_disabled_mode_in_production_exits_2(monkeypatch, capsys, flag):
    """APP_ENV=production 下 disabled：SystemExit(2)，stderr 点名 APP_EXPORT_TOKEN。"""
    _isolate_env(monkeypatch, app_env=flag)
    with pytest.raises(SystemExit) as excinfo:
        assert_export_auth_ready(AUTH_MODE_DISABLED, "")
    assert excinfo.value.code == 2
    stderr = capsys.readouterr().err
    assert EXPORT_TOKEN_ENV in stderr
    assert "生产" in stderr


# ---------- 4) token 模式却无令牌（自相矛盾）+ 生产：SystemExit(2) ----------


def test_token_mode_without_token_in_production_exits_2(monkeypatch):
    """模式是 token 却没有令牌：生产下 SystemExit(2)，绝不把空令牌当放行。"""
    _isolate_env(monkeypatch, app_env="production")
    with pytest.raises(SystemExit) as excinfo:
        assert_export_auth_ready(AUTH_MODE_TOKEN, "")
    assert excinfo.value.code == 2


# ---------- 5) 未装配（空模式）+ 生产：SystemExit(2) ----------


def test_unset_mode_in_production_exits_2(monkeypatch):
    """未装配（auth_mode 为空串）+ 生产：SystemExit(2)。"""
    _isolate_env(monkeypatch, app_env="production")
    with pytest.raises(SystemExit) as excinfo:
        assert_export_auth_ready("", "")
    assert excinfo.value.code == 2


# ---------- 6) 请求路径不得 SystemExit：错误 X-Export-Token -> 401 + 审计零新增 ----------


def test_request_path_never_exits_wrong_token_returns_401_and_no_audit(
    token_client, session_factory, audit_rows, monkeypatch
):
    """HTTP 层带错误 X-Export-Token：401 + EXPORT_TOKEN_INVALID，且审计表零新增行。

    证明「准入失败发生在碰库之前」：请求处理路径没有任何 SystemExit，只映射成 401。
    """
    _isolate_env(monkeypatch, app_env=None, token=None)
    draft = make_draft(session_factory, review_status="effective")
    assert audit_rows() == []

    response = token_client.get(
        export_path(draft.id), headers={"X-Export-Token": "wrong-token"}
    )

    assert response.status_code == 401, response.text
    detail = response.json()["detail"]
    assert detail["code"] == EXPORT_TOKEN_INVALID_CODE
    assert detail["reason"] == "mismatch"
    # 审计表零新增：错误令牌不写任何审计行
    assert audit_rows() == []
    with session_factory() as session:
        assert session.query(EventPlanExportAudit).count() == 0


def test_request_path_correct_token_still_works_after_startup_gate(
    token_client, session_factory, audit_rows, monkeypatch
):
    """对照：正确 X-Export-Token -> 200 且写 1 条审计（启动闸不影响正常请求路径）。"""
    _isolate_env(monkeypatch)
    draft = make_draft(session_factory, review_status="effective")
    response = token_client.get(
        export_path(draft.id), headers={"X-Export-Token": TEST_EXPORT_TOKEN}
    )
    assert response.status_code == 200, response.text
    assert response.content[:2] == b"PK"
    rows = audit_rows()
    assert len(rows) == 1
    assert rows[0].auth_mode == AUTH_MODE_TOKEN


# ---------- 7) safety：未配置在所有 APP_ENV 下都启动期 fail-fast（无静默回落） ----------


@pytest.mark.parametrize("flag", [None, "production", "prod"])
def test_missing_operator_fails_fast_in_every_environment(monkeypatch, flag):
    """未设 APP_EXPORT_OPERATOR_ID 且未置逃生开关：create_app 一律 SystemExit(2)。"""
    _isolate_env(monkeypatch, app_env=flag)
    settings = Settings(
        database_url="sqlite+pysqlite:///:memory:",
        export_timezone="Asia/Shanghai",
        auto_create_tables=False,
        template_path="",
        export_operator_id=UNCONFIGURED_OPERATOR_ID,
        export_operator_resolution=OPERATOR_RESOLUTION_FALLBACK,
    )
    with pytest.raises(SystemExit) as excinfo:
        create_app(settings)
    assert excinfo.value.code == 2


def test_explicit_operator_passes_every_environment(monkeypatch):
    """显式配置的 operator（resolution=env）无需逃生开关即可启动。"""
    _isolate_env(monkeypatch)
    assert (
        assert_export_operator_ready("ops_prod_internal", "env") is None
    )


def test_allow_switch_marks_audit_and_header(monkeypatch, session_factory, audit_rows):
    """置逃生开关：operator=unconfigured、resolution=fallback_default，审计/响应头可区分。"""
    _isolate_env(monkeypatch)
    monkeypatch.setenv(EXPORT_OPERATOR_ALLOW_UNCONFIGURED_ENV, "1")
    settings = Settings(
        database_url="sqlite+pysqlite:///:memory:",
        export_timezone="Asia/Shanghai",
        auto_create_tables=False,
        template_path="",
        export_operator_id=UNCONFIGURED_OPERATOR_ID,
        export_operator_resolution=OPERATOR_RESOLUTION_FALLBACK,
    )
    app = wire_app(create_app(settings), session_factory)
    draft = make_draft(session_factory, review_status="effective")
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        response = export_get(client, draft.id)

    assert response.status_code == 200, response.text
    assert response.headers["X-Export-Operator-Id"] == UNCONFIGURED_OPERATOR_ID
    assert response.headers["X-Export-Operator-Resolution"] == OPERATOR_RESOLUTION_FALLBACK
    rows = audit_rows()
    assert len(rows) == 1
    assert rows[0].operator == UNCONFIGURED_OPERATOR_ID
    assert rows[0].operator_resolution == OPERATOR_RESOLUTION_FALLBACK
    assert re.fullmatch(r"materials_pruned=\d+ operator_unconfigured=1", rows[0].remark)


# ---------- 8) safety：生产缺配置 -> 启动期 fail-fast（进程不进入服务态） ----------


def test_production_missing_operator_fails_fast_at_app_startup(monkeypatch, session_factory):
    """生产 + 缺 APP_EXPORT_OPERATOR_ID：构造 app 时 SystemExit(2)，请求不会打出 500。"""
    _isolate_env(monkeypatch, app_env="production", token=TEST_EXPORT_TOKEN)
    # 直接构造 Settings 绕过 from_env()，验证 app factory 的启动期闸门也拦得住
    settings = Settings(
        database_url="sqlite+pysqlite:///:memory:",
        export_timezone="Asia/Shanghai",
        auto_create_tables=False,
        template_path="",
        export_operator_id=UNCONFIGURED_OPERATOR_ID,
        export_operator_resolution=OPERATOR_RESOLUTION_FALLBACK,
        export_auth_token=TEST_EXPORT_TOKEN,
        export_auth_mode=AUTH_MODE_TOKEN,
    )
    with pytest.raises(SystemExit) as excinfo:
        create_app(settings)
    assert excinfo.value.code == 2


# ---------- 9) safety：请求期配置缺失 -> 503（不是裸 500） ----------


def test_missing_operator_at_request_time_returns_503_with_readable_body(
    monkeypatch, session_factory, audit_rows
):
    """请求期身份缺失：503 + EXPORT_AUTH_NOT_READY 错误体，且不写审计行。"""
    _isolate_env(monkeypatch, app_env=None)
    monkeypatch.setenv(EXPORT_OPERATOR_ALLOW_UNCONFIGURED_ENV, "1")
    settings = Settings(
        database_url="sqlite+pysqlite:///:memory:",
        export_timezone="Asia/Shanghai",
        auto_create_tables=False,
        template_path="",
        export_operator_id="",
        export_operator_resolution=OPERATOR_RESOLUTION_FALLBACK,
    )
    app = wire_app(create_app(settings), session_factory)
    draft = make_draft(session_factory, review_status="effective")
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        response = export_get(client, draft.id)

    assert response.status_code == 503, response.text
    body = response.json()
    assert body["code"] == "EXPORT_AUTH_NOT_READY"
    assert "APP_EXPORT_OPERATOR_ID" in body["message"]
    assert audit_rows() == []
