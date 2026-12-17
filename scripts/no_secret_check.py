"""「零密钥」启动与导出的行为取证：仓库里没有任何密钥，也不需要任何密钥。

用法：python scripts/no_secret_check.py（**不需要**任何环境变量）
产物：evidence/no-secret-check.log

口径（返修第 1 轮后）：
  1) 不设任何环境变量 -> Settings.from_env() 成功；Settings 没有任何操作人字段（旧
     APP_EXPORT_OPERATOR_ID / 逃生开关已移除）；auth_mode=disabled
  2) 库表里没有任何密钥/签名列，也没有 operators / ops_signature_nonce 表；审计也没有 token 列
  3) 不带任何头导出 -> 200 + 审计 1 条（operator=本次请求的当前用户；本脚本显式注入
     StubCurrentUserProvider(DEMO_OPERATOR) 模拟鉴权工单已确认的用户；auth_mode=disabled）
  4) 带伪造 identity 头 -> 仍 200 + 审计再 +1（头被忽略，不是认证失败）
  5) 空值 identity 头 -> 400 INVALID_IDENTITY_HEADER（输入校验，不是 401）
  6) 旧 APP_EXPORT_OPERATOR_ID（即便旧口径下非法）不再影响启动或身份
  7) 准入是可选层：不设令牌时 /healthz 报 auth_mode=disabled，响应头 X-Export-Auth-Mode: disabled，
     输出里出现过的任何令牌字面量计数为 0（本脚本不设置令牌，故必然是 0）
  8) 生产缺 APP_EXPORT_TOKEN -> 启动即 SystemExit(2)（fail-closed）
  9) 拿不到当前用户（显式注入 None 桩）-> 401 CURRENT_USER_REQUIRED、审计零新增、无 operator 头
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import contextlib
import io
import json
import re
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from event_plan_export.__main__ import DEV_SERVER_HOST
from event_plan_export.config import (
    AUTH_MODE_DISABLED,
    DEPLOY_ENV_ENV,
    EXPORT_TOKEN_ENV,
    Settings,
)
from event_plan_export.current_user import CURRENT_USER_REQUIRED_CODE
from event_plan_export.db import Base, make_engine, make_session_factory
from event_plan_export.demo_seed import DEMO_ORG_ID, DEMO_OPERATOR, DEMO_SITE_ID, demo_current_content
from event_plan_export.models import EventPlanDraft, EventPlanExportAudit
from tests.conftest import make_app

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE_DIR = ROOT / "evidence"
TEST_CLIENT_PEER = (DEV_SERVER_HOST, 50000)

#: 旧版本的操作人环境变量名：只用于证明它们已不生效，不是配置项。
LEGACY_OPERATOR_ENV = "APP_EXPORT_OPERATOR_ID"
LEGACY_ALLOW_ENV = "APP_EXPORT_OPERATOR_ALLOW_UNCONFIGURED"

#: 逐字检查用：任何以 Bearer 开头、长度 >= 16 的可打印串都不许出现在本脚本输出里。
#: 本脚本从不设置令牌，所以合法结果是 0；一旦有人往日志里塞了真令牌，这个计数会立刻非 0。
_BEARER_LITERAL_RE = re.compile(r"Bearer\s+(?=[!-~]{16,})([!-~]+)")


def _token_literal_count(lines: list[str]) -> int:
    """统计输出里出现的疑似真实令牌字面量（Bearer 后的长串）。"""
    return sum(len(_BEARER_LITERAL_RE.findall(line)) for line in lines)


def main() -> int:
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []

    def emit(text: str = "") -> None:
        lines.append(text)
        print(text)

    # 本脚本不依赖任何密钥类环境变量：主动清掉历史的与现在的相关变量
    for name in (
        "APP_OPERATOR_SECRETS",
        "APP_OPERATOR_KEYS",
        "APP_OPERATOR_HMAC_SECRET",
        "APP_SECURITY_PROFILE",
        "APP_EXPORT_UNSIGNED",
        "APP_BIND_HOST",
        DEPLOY_ENV_ENV,
        EXPORT_TOKEN_ENV,
        LEGACY_OPERATOR_ENV,
        LEGACY_ALLOW_ENV,
    ):
        os.environ.pop(name, None)

    tmp_dir = tempfile.mkdtemp(prefix="eventplan-nosecret-")
    db_path = Path(tmp_dir) / "no_secret.db"
    engine = make_engine("sqlite:///" + str(db_path))
    Base.metadata.create_all(bind=engine)
    session_factory = make_session_factory(engine)
    try:
        with session_factory() as session:
            draft = EventPlanDraft(
                org_id=DEMO_ORG_ID,
                site_id=DEMO_SITE_ID,
                created_by=DEMO_OPERATOR,
                title="会员企业产业对接沙龙",
                ai_content={},
                current_content=demo_current_content(),
                review_status="effective",
                effective_at=datetime.now(timezone.utc),
            )
            session.add(draft)
            session.commit()
            draft_id = draft.id

        emit("=== 零密钥启动与导出（不需要任何环境变量） ===")
        emit("started_at_utc = " + datetime.now(timezone.utc).isoformat())
        emit("env_secret_vars_present = " + str(bool(os.environ.get("APP_OPERATOR_SECRETS"))))
        emit("")

        emit("--- 1) 不设任何环境变量：配置直接可用；Settings 没有操作人字段 ---")
        settings = Settings.from_env()
        emit("Settings.from_env() = OK (no SystemExit)")
        emit("settings_has_operator_id_field = " + str(hasattr(settings, "export_operator_id")))
        emit("settings_has_operator_resolution_field = " + str(hasattr(settings, "export_operator_resolution")))
        emit("auth_mode = " + settings.export_auth_mode)
        emit("auth_mode_is_disabled = " + str(settings.export_auth_mode == AUTH_MODE_DISABLED))
        emit("auth_token_configured = " + str(bool(settings.export_auth_token)))
        emit("")

        emit("--- 2) 库表里没有任何密钥/签名列 ---")
        tables = sorted(Base.metadata.tables)
        emit("db_tables = " + ",".join(tables))
        emit("operators_table_present = " + str("operators" in tables))
        emit("nonce_table_present = " + str("ops_signature_nonce" in tables))
        audit_columns = sorted(EventPlanExportAudit.__table__.columns.keys())
        emit("audit_columns = " + ",".join(audit_columns))
        emit(
            "secret_columns_present = "
            + str(any("sign" in c or "secret" in c for c in audit_columns))
        )
        emit("has_auth_mode_column = " + str("auth_mode" in audit_columns))
        emit("audit_has_token_column = " + str(any("token" in c.lower() for c in audit_columns)))
        emit("")

        # 本脚本显式注入当前用户桩 ops_2026（模拟鉴权工单已确认的用户）；不是进程配置
        app = make_app("sqlite:///" + str(db_path))
        app.state.session_factory = session_factory
        with TestClient(app, client=TEST_CLIENT_PEER) as client:
            health = client.get("/healthz")
            emit("--- 3) 不带任何头导出（当前用户由鉴权工单接口桩提供） ---")
            emit("GET /healthz -> " + str(health.status_code) + " " + json.dumps(health.json(), ensure_ascii=False))
            plain = client.get("/api/ops/event-plans/" + str(draft_id) + "/export.docx")
            emit("GET export.docx（零自定义头）-> " + str(plain.status_code) + " bytes=" + str(len(plain.content)))
            emit("export_status_is_200 = " + str(plain.status_code == 200))
            emit("has_content_disposition = " + str(bool(plain.headers.get("Content-Disposition"))))
            emit("X-Export-Auth-Mode = " + str(plain.headers.get("X-Export-Auth-Mode")))
            emit("X-Export-Operator-Id = " + str(plain.headers.get("X-Export-Operator-Id")))
            emit(
                "X-Export-Operator-Resolution = "
                + str(plain.headers.get("X-Export-Operator-Resolution"))
            )
            emit("healthz_auth_mode = " + str(health.json().get("auth_mode")))
            emit("")

            emit("--- 4) 带伪造 identity 头：仍 200（头被忽略） ---")
            spoofed = client.get(
                "/api/ops/event-plans/" + str(draft_id) + "/export.docx",
                headers={"X-Operator-Id": "somebody_else", "X-Operator-Signature": "f" * 64},
            )
            emit("GET export.docx（伪造头）-> " + str(spoofed.status_code))
            emit("spoof_ignored = " + str(spoofed.status_code == 200))
            emit("spoof_bytes_equal_plain = " + str(spoofed.content == plain.content))
            emit("")

            emit("--- 5) 空值 identity 头 -> 400（输入校验，不是 401） ---")
            blank = client.get(
                "/api/ops/event-plans/" + str(draft_id) + "/export.docx",
                headers={"X-Operator-Id": ""},
            )
            blank_code = ""
            if blank.headers.get("content-type", "").startswith("application/json"):
                blank_code = str((blank.json().get("detail") or {}).get("code") or "")
            emit("blank_header_status = " + str(blank.status_code))
            emit("blank_header_code = " + blank_code)
            emit("")

        with session_factory() as session:
            audit_count = session.query(EventPlanExportAudit).count()
            operators = sorted({row.operator for row in session.query(EventPlanExportAudit).all()})
        emit("audit_rows = " + str(audit_count) + "  (两次成功导出各 1 条；400 那次不写)")
        emit("audit_operators = " + ",".join(operators))
        emit("")

        emit("--- 6) 旧 APP_EXPORT_OPERATOR_ID（即便非法）已不影响启动 ---")
        os.environ[LEGACY_OPERATOR_ENV] = "ops demo/../x"
        legacy_failure = ""
        legacy_settings = None
        try:
            legacy_settings = Settings.from_env()
        except SystemExit as exc:  # pragma: no cover - 期望不再触发
            legacy_failure = str(exc)
        emit(("Settings.from_env() with legacy env -> SystemExit: " + legacy_failure).rstrip())
        emit("legacy_operator_env_ignored = " + str(legacy_settings is not None and not hasattr(legacy_settings, "export_operator_id")))
        os.environ.pop(LEGACY_OPERATOR_ENV, None)
        emit("")

        emit("--- 7) 准入是可选层：未设令牌时放行且明示 disabled ---")
        emit("auth_mode_reported_by_healthz = " + str(health.json().get("auth_mode")))
        emit(
            "auth_mode_header_on_export = "
            + str(plain.headers.get("X-Export-Auth-Mode"))
        )
        emit("token_literal_occurrences_in_output = " + str(_token_literal_count(lines)))
        emit("")

        emit("--- 8) 生产缺 APP_EXPORT_TOKEN -> 启动即 SystemExit(2)（fail-closed） ---")
        os.environ[DEPLOY_ENV_ENV] = "production"
        token_failure = ""
        stderr_text = ""
        buffer = io.StringIO()
        try:
            with contextlib.redirect_stderr(buffer):
                Settings.from_env()
        except SystemExit as exc:
            token_failure = str(exc)
        stderr_text = buffer.getvalue().strip()
        emit(
            "Settings.from_env() -> SystemExit("
            + token_failure
            + "): "
            + stderr_text
        )
        emit("missing_token_blocks_production_startup = " + str(bool(token_failure)))
        os.environ.pop(DEPLOY_ENV_ENV, None)
        emit("")

        emit("--- 9) 拿不到当前用户 -> 401 CURRENT_USER_REQUIRED、审计零新增、无固定值 ---")
        app_none = make_app("sqlite:///" + str(db_path), current_user_id=None)
        app_none.state.session_factory = session_factory
        with TestClient(app_none, client=TEST_CLIENT_PEER) as client_none:
            missing = client_none.get("/api/ops/event-plans/" + str(draft_id) + "/export.docx")
        missing_code = str((missing.json().get("detail") or {}).get("code") or "")
        emit("missing_current_user_status = " + str(missing.status_code))
        emit("missing_current_user_code = " + missing_code)
        emit("missing_current_user_operator_header_present = " + str(bool(missing.headers.get("X-Export-Operator-Id"))))
        with session_factory() as session:
            audit_after_missing = session.query(EventPlanExportAudit).count()
        emit("audit_rows_after_missing_current_user = " + str(audit_after_missing))
        emit("")

        ok = (
            not hasattr(settings, "export_operator_id")
            and not hasattr(settings, "export_operator_resolution")
            and settings.export_auth_mode == AUTH_MODE_DISABLED
            and not settings.export_auth_token
            and "operators" not in tables
            and "ops_signature_nonce" not in tables
            and not any("token" in c.lower() for c in audit_columns)
            and plain.status_code == 200
            and spoofed.status_code == 200
            and spoofed.content == plain.content
            and blank.status_code == 400
            and blank_code == "INVALID_IDENTITY_HEADER"
            and audit_count == 2
            and operators == [DEMO_OPERATOR]
            and health.json().get("auth_mode") == AUTH_MODE_DISABLED
            and health.json().get("identity_source") == "current_user_provider"
            and health.json().get("current_user_provider") == "stub"
            and plain.headers.get("X-Export-Auth-Mode") == AUTH_MODE_DISABLED
            and plain.headers.get("X-Export-Operator-Resolution") == "current_user"
            and plain.headers.get("X-Export-Operator-Id") == DEMO_OPERATOR
            and _token_literal_count(lines) == 0
            and bool(legacy_settings is not None and not legacy_failure)
            and bool(token_failure)
            and EXPORT_TOKEN_ENV in stderr_text
            and missing.status_code == 401
            and missing_code == CURRENT_USER_REQUIRED_CODE
            and audit_after_missing == audit_count
        )
        emit("NO_SECRET_OK = " + str(ok))
    finally:
        os.environ.pop(LEGACY_OPERATOR_ENV, None)
        os.environ.pop(LEGACY_ALLOW_ENV, None)
        os.environ.pop(DEPLOY_ENV_ENV, None)
        os.environ.pop(EXPORT_TOKEN_ENV, None)
        engine.dispose()
        shutil.rmtree(tmp_dir, ignore_errors=True)

    (EVIDENCE_DIR / "no-secret-check.log").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("log written: evidence/no-secret-check.log")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
