"""归因口径：操作人来自服务端配置，缺配置时不允许静默落到演示默认值。

规则（config.resolve_export_operator + assert_export_operator_ready）：
  - APP_EXPORT_OPERATOR_ID 有值            -> 用它，operator_resolution = env；
  - 空值（任意 APP_ENV，含生产/非生产）    -> create_app 启动期 SystemExit(2)，stderr 打印缺失项；
  - 只有显式 APP_EXPORT_OPERATOR_ALLOW_UNCONFIGURED=1（本地 demo/测试）
    -> operator=unconfigured、resolution=fallback_default，审计 remark 带 operator_unconfigured=1。
审计列 operator_resolution 复用既有迁移（0008 起就有，nullable=True），不需要新迁移。
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from event_plan_export.config import (
    AUTH_MODE_TOKEN,
    DEFAULT_EXPORT_OPERATOR_ID,
    DEPLOY_ENV_ENV,
    EXPORT_OPERATOR_ID_ENV,
    EXPORT_TOKEN_ENV,
    OPERATOR_RESOLUTION_ENV,
    OPERATOR_RESOLUTION_FALLBACK,
    Settings,
    is_production,
    resolve_export_operator,
)
from tests.conftest import TEST_EXPORT_TOKEN
from event_plan_export.main import create_app
from tests.conftest import export_get, make_draft, wire_app


def _clean_env(monkeypatch):
    """清掉可能影响本组断言的部署变量，再按用例逐个注入。"""
    monkeypatch.delenv(EXPORT_OPERATOR_ID_ENV, raising=False)
    monkeypatch.delenv(DEPLOY_ENV_ENV, raising=False)
    monkeypatch.delenv(EXPORT_TOKEN_ENV, raising=False)
    monkeypatch.delenv("APP_EXPORT_OPERATOR_ALLOW_UNCONFIGURED", raising=False)
    monkeypatch.setenv("APP_DATABASE_URL", "sqlite+pysqlite:///:memory:")


def test_production_without_operator_id_fails_fast_at_app_startup(monkeypatch, capsys):
    """生产缺变量：create_app SystemExit(2)，stderr 点名 APP_EXPORT_OPERATOR_ID。"""
    _clean_env(monkeypatch)
    monkeypatch.setenv(DEPLOY_ENV_ENV, "production")
    # 生产还要求准入令牌；本用例只验证操作人启动闸门，令牌一并注入以免先被准入拦住
    monkeypatch.setenv(EXPORT_TOKEN_ENV, TEST_EXPORT_TOKEN)
    settings = Settings.from_env()

    with pytest.raises(SystemExit) as excinfo:
        create_app(settings)

    assert excinfo.value.code == 2
    stderr = capsys.readouterr().err
    assert EXPORT_OPERATOR_ID_ENV in stderr
    assert "启动失败" in stderr


def test_non_production_missing_also_blocks_settings_from_env_app(monkeypatch):
    """非生产同样被启动闸门拦住：不存在「非生产就静默回落」的分支。"""
    _clean_env(monkeypatch)
    settings = Settings.from_env()
    assert settings.export_operator_id == DEFAULT_EXPORT_OPERATOR_ID
    with pytest.raises(SystemExit) as excinfo:
        create_app(settings)
    assert excinfo.value.code == 2


def test_non_production_falls_back_and_audit_records_fallback_default(
    monkeypatch, session_factory, audit_rows
):
    """置本地逃生开关：operator=unconfigured，审计 operator_resolution=fallback_default。"""
    _clean_env(monkeypatch)
    monkeypatch.setenv("APP_EXPORT_OPERATOR_ALLOW_UNCONFIGURED", "1")
    settings = Settings.from_env()
    assert settings.export_operator_id == DEFAULT_EXPORT_OPERATOR_ID
    assert settings.export_operator_id == "unconfigured"
    assert settings.export_operator_resolution == OPERATOR_RESOLUTION_FALLBACK

    app = wire_app(create_app(settings), session_factory)
    draft = make_draft(session_factory, review_status="effective")
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        response = export_get(client, draft.id)
    assert response.status_code == 200, response.text
    assert response.headers["X-Export-Operator-Id"] == DEFAULT_EXPORT_OPERATOR_ID

    rows = audit_rows()
    assert len(rows) == 1
    assert rows[0].operator == DEFAULT_EXPORT_OPERATOR_ID
    assert rows[0].operator_resolution == OPERATOR_RESOLUTION_FALLBACK
    assert rows[0].remark.endswith(" operator_unconfigured=1")
    assert response.headers["X-Export-Operator-Resolution"] == OPERATOR_RESOLUTION_FALLBACK


def test_explicit_operator_id_resolves_as_env(monkeypatch, session_factory, audit_rows):
    """显式配置：profile 记 env，审计同一口径；生产显式配置同样可用。

    生产还要求配好准入令牌（APP_EXPORT_TOKEN，缺失即 SystemExit(2)），因此这里一并注入；
    令牌只影响准入模式（auth_mode=token），不改变操作人归因。
    """
    _clean_env(monkeypatch)
    monkeypatch.setenv(DEPLOY_ENV_ENV, "production")
    monkeypatch.setenv(EXPORT_OPERATOR_ID_ENV, "ops_2026")
    monkeypatch.setenv(EXPORT_TOKEN_ENV, TEST_EXPORT_TOKEN)

    settings = Settings.from_env()
    assert settings.export_operator_id == "ops_2026"
    assert settings.export_operator_resolution == OPERATOR_RESOLUTION_ENV
    assert settings.export_auth_mode == AUTH_MODE_TOKEN

    app = wire_app(create_app(settings), session_factory)
    draft = make_draft(session_factory, review_status="effective")
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        response = client.get(
            f"/api/ops/event-plans/{draft.id}/export.docx",
            headers={"Authorization": "Bearer " + TEST_EXPORT_TOKEN},
        )
    assert response.status_code == 200
    row = audit_rows()[0]
    assert row.operator == "ops_2026"
    assert row.operator_resolution == OPERATOR_RESOLUTION_ENV


@pytest.mark.parametrize("bad", ["ops demo", "a" * 65, "ops\nrm"])
def test_invalid_operator_id_rejects_startup(monkeypatch, bad):
    """非法值（空白 / 超长 / 带换行）一律拒绝启动：不存在「坏了就用默认值」的分支。"""
    _clean_env(monkeypatch)
    monkeypatch.setenv(EXPORT_OPERATOR_ID_ENV, bad)
    with pytest.raises(SystemExit):
        Settings.from_env()


@pytest.mark.parametrize("flag", ["production", "prod", " Production "])
def test_production_flag_matches_case_and_whitespace_insensitively(monkeypatch, flag):
    monkeypatch.setenv(DEPLOY_ENV_ENV, flag)
    assert is_production() is True


def test_test_env_is_not_production_by_default(monkeypatch):
    monkeypatch.delenv(DEPLOY_ENV_ENV, raising=False)
    assert is_production() is False
