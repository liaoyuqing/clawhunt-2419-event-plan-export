"""启动期准入复核（config.assert_export_auth_ready）：覆盖 dispatch 要求的六种情形。

口径（返修第 1 轮后）：
  - assert_export_auth_ready(auth_mode, auth_token) 是**启动期**最后一道闸，
    只复核导出准入装配结果；操作人身份不再是启动期配置——它由**每次请求的当前用户**决定
    （见 tests/test_operator_resolution.py）。因此这里不再有 APP_EXPORT_OPERATOR_ID、
    逃生开关 unconfigured / fallback_default 之类启动闸门；
  - 令牌模式（token + 非空令牌）放行；disabled 模式仅在非生产放行；
    其余（生产 disabled / token 却无令牌 / 未装配空模式）一律 SystemExit(2)；
  - 请求处理路径**绝不 SystemExit**：错误令牌由路由层映射成 401 EXPORT_TOKEN_INVALID，
    且准入先于任何读写，审计表零新增。

隔离：所有用例用 monkeypatch setenv/delenv 管理 APP_ENV / APP_EXPORT_TOKEN，用完自动还原。
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from event_plan_export.config import (
    AUTH_MODE_DISABLED,
    AUTH_MODE_TOKEN,
    DEPLOY_ENV_ENV,
    EXPORT_TOKEN_ENV,
    Settings,
    assert_export_auth_ready,
)
from event_plan_export.current_user import RequestStateCurrentUserProvider
from event_plan_export.main import app as module_app, create_app
from event_plan_export.models import EventPlanExportAudit
from event_plan_export.security import EXPORT_TOKEN_INVALID_CODE
from tests.conftest import TEST_EXPORT_TOKEN, export_get, export_path, make_draft, wire_app


def _isolate_env(monkeypatch, *, app_env: str | None = None, token: str | None = None) -> None:
    """清掉部署相关变量后按用例注入；APP_ENV / APP_EXPORT_TOKEN 用完由 monkeypatch 还原。"""
    monkeypatch.delenv(DEPLOY_ENV_ENV, raising=False)
    monkeypatch.delenv(EXPORT_TOKEN_ENV, raising=False)
    # 旧版固定操作人变量即便残留也不得影响身份/启动（返回 200 时审计仍是当前用户）
    monkeypatch.delenv("APP_EXPORT_OPERATOR_ID", raising=False)
    monkeypatch.delenv("APP_EXPORT_OPERATOR_ALLOW_UNCONFIGURED", raising=False)
    if app_env is not None:
        monkeypatch.setenv(DEPLOY_ENV_ENV, app_env)
    if token is not None:
        monkeypatch.setenv(EXPORT_TOKEN_ENV, token)


# ---------- 1) token 模式 + 有令牌：启动放行 ----------


def test_token_mode_with_token_is_ready(monkeypatch):
    """assert_export_auth_ready("token", "some-token") 不抛异常（生产与否都放行）。"""
    _isolate_env(monkeypatch)
    assert assert_export_auth_ready(AUTH_MODE_TOKEN, "some-token") is None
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


# ---------- 6) 请求路径不得 SystemExit：错误令牌 -> 401 + 审计零新增 ----------


def test_request_path_never_exits_wrong_token_returns_401_and_no_audit(
    token_client, session_factory, audit_rows, monkeypatch
):
    """HTTP 层带错误 X-Export-Token：401 + EXPORT_TOKEN_INVALID，且审计表零新增行。

    证明「准入失败发生在碰库和身份解析之前」：请求处理路径没有任何 SystemExit，只映射成 401。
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


# ---------- 7) 返修：操作人不再属于启动期配置 ----------


@pytest.mark.parametrize("flag", [None, "production", "prod"])
def test_startup_does_not_require_or_read_operator_env(monkeypatch, flag):
    """任意 APP_ENV 下都没有「缺 APP_EXPORT_OPERATOR_ID 就启动失败」的闸门。

    非生产下显式构造 Settings 不依赖操作人字段；生产下只由准入令牌把关（这里给了令牌）。
    """
    _isolate_env(monkeypatch, app_env=flag, token=TEST_EXPORT_TOKEN)
    monkeypatch.setenv("APP_EXPORT_OPERATOR_ID", "not a valid operator id!!")
    settings = Settings(
        database_url="sqlite+pysqlite:///:memory:",
        export_timezone="Asia/Shanghai",
        auto_create_tables=False,
        template_path="",
        export_auth_token=TEST_EXPORT_TOKEN,
        export_auth_mode=AUTH_MODE_TOKEN,
    )
    app = create_app(settings)
    assert isinstance(app.state.current_user_provider, RequestStateCurrentUserProvider)
    assert not hasattr(app.state, "export_operator_id")


def test_missing_identity_is_a_request_time_401_not_startup_failure(session_factory, audit_rows):
    """没装配当前用户（默认 request_state 且无人写入）时应用可启动，请求期 401、不落审计。"""
    settings = Settings(
        database_url="sqlite+pysqlite:///:memory:",
        export_timezone="Asia/Shanghai",
        auto_create_tables=False,
        template_path="",
    )
    app = wire_app(create_app(settings), session_factory)
    draft = make_draft(session_factory, review_status="effective")
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        response = export_get(client, draft.id)
        health = client.get("/healthz")
    assert response.status_code == 401, response.text
    assert response.json()["detail"]["code"] == "CURRENT_USER_REQUIRED"
    assert audit_rows() == []
    assert health.status_code == 200
    assert "operator_id" not in health.json()


def test_module_level_app_uses_request_state_provider_without_fixed_operator():
    """模块级 app = create_app() 不再读取任何进程操作人：只装默认 request_state 提供方。"""
    assert isinstance(module_app.state.current_user_provider, RequestStateCurrentUserProvider)
    assert not hasattr(module_app.state, "export_operator_id")
    assert not hasattr(module_app.state, "export_operator_resolution")
