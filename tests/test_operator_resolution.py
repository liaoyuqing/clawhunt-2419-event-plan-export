"""返修第 1 轮 · 身份归因：审计 operator 必须是**每次请求的当前用户**。

锁定口径：
  - 当前用户由注入的 CurrentUserProvider 在请求期解析（模拟鉴权工单接口）；
    两次请求可以由不同用户导出，审计 operator / 响应头 X-Export-Operator-Id 各自对应当前用户；
  - 默认适配器 RequestStateCurrentUserProvider 读鉴权中间件写入的 request.state.current_user
    （README「当前用户对接点」），对接后同一进程内不同用户各自入账；
  - 拿不到当前用户（None / 非法 user_id / 提供方抛错）-> 401 CURRENT_USER_REQUIRED，
    **不写审计**，绝不回落到任何固定值、环境变量或请求头；
  - 进程级固定身份配置（APP_EXPORT_OPERATOR_ID / ALLOW_UNCONFIGURED / unconfigured /
    fallback_default）已全部移除：Settings 没有操作人字段，环境变量不参与身份判定。
审计列 operator_resolution 复用既有迁移（0008 起就有，nullable=True），
现在只写 current_user；不需要新迁移。
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from event_plan_export.__main__ import DEV_SERVER_HOST
from event_plan_export.config import (
    AUTH_MODE_TOKEN,
    DEPLOY_ENV_ENV,
    EXPORT_TOKEN_ENV,
    Settings,
    is_production,
)
from event_plan_export.current_user import (
    CURRENT_USER_REQUIRED_CODE,
    OPERATOR_RESOLUTION_CURRENT_USER,
    CurrentUser,
    DemoHeaderCurrentUserProvider,
    RequestStateCurrentUserProvider,
    StubCurrentUserProvider,
    coerce_current_user,
    is_valid_user_id,
)
from event_plan_export.main import create_app
from tests.conftest import (
    TEST_EXPORT_TOKEN,
    export_get,
    export_path,
    make_app,
    make_draft,
    wire_app,
)

TEST_CLIENT_PEER = (DEV_SERVER_HOST, 50000)


class HeaderStubProvider:
    """测试专用：模拟鉴权工单按会话查出当前用户（每个请求调用一次）。"""

    name = "header_stub"

    def __init__(self) -> None:
        self.calls = 0

    def resolve(self, request):
        self.calls += 1
        return coerce_current_user(request.headers.get("X-Test-User"))


class RaisingProvider:
    name = "raising"

    def resolve(self, request):
        raise RuntimeError("auth work order unavailable")


def _client_for(session_factory, provider):
    app = wire_app(make_app("sqlite+pysqlite:///:memory:", current_user_provider=provider), session_factory)
    return app, TestClient(app, client=TEST_CLIENT_PEER)


def test_two_requests_resolve_different_current_users(session_factory, audit_rows):
    """同一应用进程、同一草稿：双花导出记 alice，小李导出记 bob，各写各的审计。"""
    provider = HeaderStubProvider()
    _app, client = _client_for(session_factory, provider)
    draft = make_draft(session_factory, review_status="effective")

    with client:
        first = client.get(export_path(draft.id), headers={"X-Test-User": "alice_2026"})
        second = client.get(export_path(draft.id), headers={"X-Test-User": "bob_2026"})

    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert first.headers["X-Export-Operator-Id"] == "alice_2026"
    assert second.headers["X-Export-Operator-Id"] == "bob_2026"
    rows = audit_rows()
    assert [row.operator for row in rows] == ["alice_2026", "bob_2026"]
    assert {row.operator_resolution for row in rows} == {OPERATOR_RESOLUTION_CURRENT_USER}
    assert {row.created_by for row in rows} == {"alice_2026", "bob_2026"}
    # 每次请求都重新解析一次，不在启动时固化
    assert provider.calls == 2


def test_stub_provider_is_asked_once_per_request(session_factory):
    """StubCurrentUserProvider（显式注入的本地桩）也是每个请求调一次 resolve。"""
    provider = StubCurrentUserProvider("ops_2026")
    _app, client = _client_for(session_factory, provider)
    draft = make_draft(session_factory, review_status="effective")
    with client:
        statuses = [export_get(client, draft.id).status_code for _ in range(3)]
    assert statuses == [200, 200, 200]
    assert provider.calls == 3


def test_missing_current_user_returns_401_and_writes_no_audit(session_factory, audit_rows):
    """拿不到当前用户：401 CURRENT_USER_REQUIRED、拒绝导出、审计 0 行、不回固定值。"""
    _app, client = _client_for(session_factory, StubCurrentUserProvider(None))
    draft = make_draft(session_factory, review_status="effective")
    with client:
        response = export_get(client, draft.id)
    assert response.status_code == 401, response.text
    detail = response.json()["detail"]
    assert detail["code"] == CURRENT_USER_REQUIRED_CODE
    assert "CURRENT_USER" not in response.headers.get("X-Export-Operator-Id", "")
    assert "X-Export-Operator-Id" not in response.headers
    assert audit_rows() == []


def test_provider_exception_returns_401_and_writes_no_audit(session_factory, audit_rows):
    _app, client = _client_for(session_factory, RaisingProvider())
    draft = make_draft(session_factory, review_status="effective")
    with client:
        response = export_get(client, draft.id)
    assert response.status_code == 401, response.text
    assert response.json()["detail"]["code"] == CURRENT_USER_REQUIRED_CODE
    assert audit_rows() == []


@pytest.mark.parametrize("bad", ["", " ", "ops 2026", "a" * 65, "ops\nrm", "../root", "-ops", "unconfigured", "fallback_default"])
def test_invalid_current_user_id_is_rejected_before_any_write(session_factory, audit_rows, bad):
    """非法 user_id（空/空白/超长/控制字符/路径形态/首字符非字母数字）同样 401、不写审计。"""
    assert is_valid_user_id(bad) is False
    _app, client = _client_for(session_factory, StubCurrentUserProvider(bad))
    draft = make_draft(session_factory, review_status="effective")
    with client:
        response = export_get(client, draft.id)
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == CURRENT_USER_REQUIRED_CODE
    assert audit_rows() == []


def test_request_identity_headers_never_become_current_user(session_factory, audit_rows):
    """客户端自报的 X-Operator-Id 不是当前用户：无当前用户时带它仍 401；有当前用户时它被忽略。"""
    draft = make_draft(session_factory, review_status="effective")
    _app, client = _client_for(session_factory, StubCurrentUserProvider(None))
    with client:
        forged = client.get(export_path(draft.id), headers={"X-Operator-Id": "ops_2026"})
    assert forged.status_code == 401
    assert audit_rows() == []

    _app2, client2 = _client_for(session_factory, StubCurrentUserProvider("alice_2026"))
    with client2:
        ok = client2.get(export_path(draft.id), headers={"X-Operator-Id": "mallory"})
    assert ok.status_code == 200, ok.text
    assert ok.headers["X-Export-Operator-Id"] == "alice_2026"
    assert [row.operator for row in audit_rows()] == ["alice_2026"]


def test_request_state_provider_reads_server_auth_context_per_request(session_factory, audit_rows):
    """对接点实测：鉴权中间件把验票后的当前用户写进 request.state.current_user，
    默认 RequestStateCurrentUserProvider 每个请求读它；无会话/假会话 -> 401 不写审计。"""
    app = wire_app(
        make_app(
            "sqlite+pysqlite:///:memory:",
            current_user_provider=RequestStateCurrentUserProvider(),
        ),
        session_factory,
    )
    # 模拟鉴权工单：验票通过后写入服务端上下文（映射为 user_id -> 当前用户）
    sessions = {
        "sess-alice": {"user_id": "alice_2026"},
        "sess-bob": CurrentUser("bob_2026", "Bob"),
    }

    @app.middleware("http")
    async def _fake_auth_middleware(request, call_next):
        request.state.current_user = sessions.get(request.headers.get("X-Test-Session"))
        return await call_next(request)

    draft = make_draft(session_factory, review_status="effective")
    with TestClient(app, client=TEST_CLIENT_PEER) as client:
        a = client.get(export_path(draft.id), headers={"X-Test-Session": "sess-alice"})
        b = client.get(export_path(draft.id), headers={"X-Test-Session": "sess-bob"})
        none = export_get(client, draft.id)
        fake = client.get(export_path(draft.id), headers={"X-Test-Session": "forged"})
    assert (a.status_code, b.status_code) == (200, 200)
    assert a.headers["X-Export-Operator-Id"] == "alice_2026"
    assert b.headers["X-Export-Operator-Id"] == "bob_2026"
    assert none.status_code == 401 and fake.status_code == 401
    assert [row.operator for row in audit_rows()] == ["alice_2026", "bob_2026"]


def test_default_app_provider_is_request_state_and_fails_closed(session_factory, audit_rows):
    """create_app() 不传 provider：默认 RequestStateCurrentUserProvider（不预置任何操作人）。"""
    settings = Settings(
        database_url="sqlite+pysqlite:///:memory:",
        export_timezone="Asia/Shanghai",
        auto_create_tables=False,
        template_path="",
    )
    app = wire_app(create_app(settings), session_factory)
    assert isinstance(app.state.current_user_provider, RequestStateCurrentUserProvider)
    assert not hasattr(app.state, "export_operator_id")
    draft = make_draft(session_factory, review_status="effective")
    with TestClient(app, client=TEST_CLIENT_PEER) as client:
        response = export_get(client, draft.id)
        health = client.get("/healthz").json()
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == CURRENT_USER_REQUIRED_CODE
    assert audit_rows() == []
    assert health["identity_source"] == "current_user_provider"
    assert health["current_user_provider"] == "request_state"
    assert "operator_id" not in health


def test_missing_provider_assembly_returns_503_and_no_audit(session_factory, audit_rows):
    """连提供方都没装配（app.state.current_user_provider = None）-> 503，不写审计。"""
    app = wire_app(make_app("sqlite+pysqlite:///:memory:"), session_factory)
    app.state.current_user_provider = None
    draft = make_draft(session_factory, review_status="effective")
    with TestClient(app, client=TEST_CLIENT_PEER) as client:
        response = export_get(client, draft.id)
    assert response.status_code == 503
    body = response.json()
    assert body["code"] == "EXPORT_AUTH_NOT_READY"
    assert "current_user_provider" in body["message"]
    assert audit_rows() == []


def test_service_layer_rejects_non_current_user_inputs(export_service, session_factory, audit_rows):
    """用例层兜底：空/非法 operator、非 current_user 的 resolution 都在读写前 ValueError。"""
    draft = make_draft(session_factory, review_status="effective")
    with pytest.raises(ValueError):
        export_service.export(draft.id, operator="")
    with pytest.raises(ValueError):
        export_service.export(draft.id, operator="ops 2026")
    with pytest.raises(ValueError):
        export_service.export(draft.id, operator="unconfigured")
    with pytest.raises(ValueError):
        export_service.export(draft.id, operator="alice_2026", operator_resolution="env")
    assert audit_rows() == []


def test_process_env_operator_variables_no_longer_affect_identity(monkeypatch, session_factory, audit_rows):
    """APP_EXPORT_OPERATOR_ID / ALLOW_UNCONFIGURED 即使设了也不参与：审计只认当前用户。"""
    monkeypatch.setenv("APP_EXPORT_OPERATOR_ID", "env_ops_fixed")
    monkeypatch.setenv("APP_EXPORT_OPERATOR_ALLOW_UNCONFIGURED", "1")
    monkeypatch.delenv(DEPLOY_ENV_ENV, raising=False)
    monkeypatch.delenv(EXPORT_TOKEN_ENV, raising=False)
    settings = Settings.from_env()
    assert not hasattr(settings, "export_operator_id")
    assert not hasattr(settings, "export_operator_resolution")
    provider = StubCurrentUserProvider("alice_2026")
    app = wire_app(create_app(settings, current_user_provider=provider), session_factory)
    draft = make_draft(session_factory, review_status="effective")
    with TestClient(app, client=TEST_CLIENT_PEER) as client:
        response = export_get(client, draft.id)
    assert response.status_code == 200, response.text
    row = audit_rows()[0]
    assert row.operator == "alice_2026"
    assert row.operator_resolution == OPERATOR_RESOLUTION_CURRENT_USER
    assert row.remark == "materials_pruned=12"
    assert "operator_unconfigured" not in (row.remark or "")


def test_production_with_current_user_still_requires_admission_token(monkeypatch):
    """生产 + 当前用户桩：启动仍要求 APP_EXPORT_TOKEN；令牌只影响准入，不改变身份来源。"""
    monkeypatch.setenv(DEPLOY_ENV_ENV, "production")
    monkeypatch.setenv(EXPORT_TOKEN_ENV, TEST_EXPORT_TOKEN)
    settings = Settings.from_env()
    assert settings.export_auth_mode == AUTH_MODE_TOKEN
    monkeypatch.delenv(EXPORT_TOKEN_ENV, raising=False)
    with pytest.raises(SystemExit) as excinfo:
        Settings.from_env()
    assert excinfo.value.code == 2


@pytest.mark.parametrize("flag", ["production", "prod", " Production "])
def test_production_flag_matches_case_and_whitespace_insensitively(monkeypatch, flag):
    monkeypatch.setenv(DEPLOY_ENV_ENV, flag)
    assert is_production() is True


def test_test_env_is_not_production_by_default(monkeypatch):
    monkeypatch.delenv(DEPLOY_ENV_ENV, raising=False)
    assert is_production() is False


def test_demo_header_stub_is_not_wired_by_default(monkeypatch, session_factory):
    """本机联调桩 DemoHeaderCurrentUserProvider 不是默认提供方：make_app 不装它。"""
    app = wire_app(make_app("sqlite+pysqlite:///:memory:"), session_factory)
    assert not isinstance(app.state.current_user_provider, DemoHeaderCurrentUserProvider)
    assert isinstance(app.state.current_user_provider, StubCurrentUserProvider)
