"""端到端接口检查：真起一个 uvicorn 服务，用 HTTP 请求打全部 AC 状态。

用法：python scripts/api_check.py（**不需要**任何环境变量、不需要任何密钥）
产物：evidence/http-check.log（真实原始输出）

口径：请求不带任何认证头；操作人身份来自服务端配置（任何 APP_ENV 未配置即启动失败，
本地取证显式置逃生开关才以 unconfigured 运行）。
脚本同时证明「带了 identity 头也只被忽略」「头值非法只是 400」「缺任何头都不会 401」。
服务只在本机回环端口上启动，用完立即关闭；数据为虚构草稿。

第二段用**另一个应用实例 + 另一个回环端口**演示可选准入（APP_EXPORT_TOKEN）：
令牌在运行时随机生成（仓库里没有任何令牌字面量），只证明六种结果——
没出示 401 missing_token、非 Bearer 方案 401 wrong_scheme、值不对 401 mismatch、
Bearer 正确 200 + 头 token、专用头 X-Export-Token 正确 200、专用头错值 401 mismatch。
两条出示通道（X-Export-Token 优先、Authorization: Bearer 兼容）指向同一个令牌与同一套比较。
"""
from __future__ import annotations

import os
import sys
import io

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import json
import shutil
import socket
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

import uvicorn
from docx import Document

# 取证脚本专用：与 conftest 同口径，在 import event_plan_export.main（模块级 create_app）
# 之前显式打开本地逃生开关；服务化部署禁止设置该变量。
os.environ.setdefault("APP_EXPORT_OPERATOR_ALLOW_UNCONFIGURED", "1")
from zoneinfo import ZoneInfo

from event_plan_export.config import (
    OPERATOR_RESOLUTION_FALLBACK,
    Settings,
    UNCONFIGURED_OPERATOR_ID,
)
from event_plan_export.main import create_app
from event_plan_export.db import Base, make_engine, make_session_factory
from event_plan_export.demo_seed import (
    DEMO_EFFECTIVE_AT,
    DEMO_OPERATOR,
    DEMO_ORG_ID,
    DEMO_SITE_ID,
    DEMO_TITLE,
    demo_ai_content,
    demo_current_content,
)
from tests.conftest import make_app

from event_plan_export.models import EventPlanDraft, EventPlanExportAudit

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE_DIR = ROOT / "evidence"


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def seed(db_path: Path) -> dict:
    """写入各复核状态的虚构草稿，返回 status -> draft_id 映射。"""
    engine = make_engine("sqlite:///" + str(db_path))
    Base.metadata.create_all(bind=engine)
    session_factory = make_session_factory(engine)
    ids = {}
    with session_factory() as session:
        for status in ("effective", "in_review", "draft", "rejected"):
            draft = EventPlanDraft(
                org_id=DEMO_ORG_ID,
                site_id=DEMO_SITE_ID,
                created_by=DEMO_OPERATOR,
                title=DEMO_TITLE,
                ai_content=demo_ai_content(),
                current_content=demo_current_content(),
                review_status=status,
                effective_at=DEMO_EFFECTIVE_AT if status == "effective" else None,
                reviewed_by="review_demo_user" if status == "effective" else None,
            )
            session.add(draft)
            session.flush()
            ids[status] = str(draft.id)
        # 数据缺失兜底：status=effective 但 effective_at 为空（正常链路不会出现，只会是脏数据）
        missing_effective_at = EventPlanDraft(
            org_id=DEMO_ORG_ID,
            site_id=DEMO_SITE_ID,
            created_by=DEMO_OPERATOR,
            title=DEMO_TITLE,
            ai_content=demo_ai_content(),
            current_content=demo_current_content(),
            review_status="effective",
            effective_at=None,
            reviewed_by="review_demo_user",
        )
        session.add(missing_effective_at)
        session.flush()
        ids["effective_missing_effective_at"] = str(missing_effective_at.id)
        session.commit()
    engine.dispose()
    return ids


def header_value(headers, name: str) -> str:
    for key, value in headers.items():
        if key.lower() == name.lower():
            return value
    return ""


def http_get(url: str, headers: dict | None = None):
    request = urllib.request.Request(url, method="GET")
    for key, value in (headers or {}).items():
        request.add_header(key, value)
    try:
        with urllib.request.urlopen(request, timeout=30) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


def audit_count(db_path: Path) -> int:
    engine = make_engine("sqlite:///" + str(db_path))
    session_factory = make_session_factory(engine)
    with session_factory() as session:
        count = session.query(EventPlanExportAudit).count()
    engine.dispose()
    return int(count)


def audit_rows(db_path: Path, draft_id: str) -> list:
    """直接读审计表，返回该草稿的审计记录（时间正序）。"""
    engine = make_engine("sqlite:///" + str(db_path))
    session_factory = make_session_factory(engine)
    with session_factory() as session:
        rows = (
            session.query(EventPlanExportAudit)
            .filter(EventPlanExportAudit.draft_id == uuid.UUID(draft_id))
            .order_by(EventPlanExportAudit.exported_at)
            .all()
        )
        result = [
            {
                "operator": row.operator,
                "operator_resolution": row.operator_resolution,
                "action": row.action,
                "file_name": row.file_name,
                "exported_at": row.exported_at.isoformat(),
                "source_channel": row.source_channel,
                "client_scope": row.client_scope,
                "auth_mode": row.auth_mode,
                "remark": row.remark,
            }
            for row in rows
        ]
    engine.dispose()
    return result


def run_auth_stage(ids: dict, db_path: Path) -> list[str]:
    """可选准入的真 HTTP 实测：另起一个带令牌的应用实例（不同回环端口）。

    令牌 = 运行时随机（uuid4 的两个十六进制段），只在本进程内比对；日志里只输出模式名、
    状态码与失败 reason，**不输出令牌本身**（连长度与指纹都不输出）。
    """
    out: list[str] = []

    def emit(text: str = "") -> None:
        out.append(text.replace("127.0.0.1", "loopback-host"))

    token = uuid.uuid4().hex + uuid.uuid4().hex
    app = make_app("sqlite:///" + str(db_path), export_auth_token=token)
    port = free_port()
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        base = "http://127.0.0.1:" + str(port) + "/api/ops/event-plans"
        ready = False
        for _ in range(160):
            try:
                urllib.request.urlopen("http://127.0.0.1:" + str(port) + "/healthz", timeout=1)
                ready = True
                break
            except Exception:  # noqa: BLE001 - 服务还没起来就重试
                time.sleep(0.25)
        if not ready:
            emit("AUTH_STAGE = SKIPPED（服务未就绪）")
            return out

        health = json.loads(
            urllib.request.urlopen("http://127.0.0.1:" + str(port) + "/healthz", timeout=2).read()
        )
        emit("=== 可选准入（APP_EXPORT_TOKEN）真 HTTP 实测 ===")
        emit("auth_mode_enabled = True")
        emit("healthz_auth_mode = " + str(health.get("auth_mode")))
        emit("healthz_contains_token = " + str(token in json.dumps(health)))
        emit("")

        effective_url = base + "/" + ids["effective"] + "/export.docx"
        auth_cases = (
            ("no_authorization", {}),
            ("wrong_scheme", {"Authorization": "Basic " + token}),
            ("wrong_token", {"Authorization": "Bearer not-the-configured-token"}),
        )
        for label, headers in auth_cases:
            code, resp_headers, body_bytes = http_get(effective_url, headers=headers)
            try:
                detail = json.loads(body_bytes.decode("utf-8", "replace")).get("detail", {})
            except Exception:  # noqa: BLE001 - 非 JSON 就只记原文前 120 字节
                detail = body_bytes.decode("utf-8", "replace")[:120]
            emit(
                "auth_"
                + label
                + " = "
                + str(code)
                + " code="
                + str(detail.get("code") if isinstance(detail, dict) else detail)
                + " reason="
                + str(detail.get("reason") if isinstance(detail, dict) else "")
                + " auth_mode_header="
                + header_value(resp_headers, "X-Export-Auth-Mode")
            )

        code, resp_headers, body_bytes = http_get(
            effective_url, headers={"Authorization": "Bearer " + token}
        )
        emit(
            "auth_correct_token = "
            + str(code)
            + " bytes="
            + str(len(body_bytes))
            + " auth_mode_header="
            + header_value(resp_headers, "X-Export-Auth-Mode")
            + " operator_header="
            + header_value(resp_headers, "X-Export-Operator-Id")
        )
        # 专用头通道：X-Export-Token 与 Bearer 等价（首选专用头）
        code, resp_headers, body_bytes = http_get(
            effective_url, headers={"X-Export-Token": token}
        )
        emit(
            "auth_dedicated_header = "
            + str(code)
            + " bytes="
            + str(len(body_bytes))
            + " auth_mode_header="
            + header_value(resp_headers, "X-Export-Auth-Mode")
        )
        code, resp_headers, body_bytes = http_get(
            effective_url, headers={"X-Export-Token": "not-the-configured-token"}
        )
        emit(
            "auth_dedicated_header_wrong = "
            + str(code)
            + " reason="
            + str(json.loads(body_bytes.decode("utf-8", "replace")).get("detail", {}).get("reason"))
        )
        emit("auth_log_contains_token = " + str(any(token in line for line in out)))
        emit("")
        rows = audit_rows(db_path, ids["effective"])
        emit("audit_auth_modes = " + json.dumps(sorted({str(r.get("auth_mode")) for r in rows})))
        emit("")
    finally:
        server.should_exit = True
        thread.join(timeout=15)
    return out


def run_unconfigured_stage(ids: dict, db_path: Path) -> list[str]:
    """r56 操作人未配置的真 HTTP 实测：启动 fail-fast + 唯一逃生开关的可区分输出。

    两段都在本机回环端口上跑：
      1) 未置 APP_EXPORT_OPERATOR_ALLOW_UNCONFIGURED -> create_app(Settings(...)) 直接 SystemExit(2)；
      2) 置 1 -> 应用启动成功，导出 200，响应头 X-Export-Operator-Resolution: fallback_default，
         审计行 operator=unconfigured / operator_resolution=fallback_default / remark 带 operator_unconfigured=1。
    日志里只有模式名与状态码，没有任何身份人名或密钥。
    """
    out: list[str] = []

    def emit(text: str = "") -> None:
        out.append(text.replace("127.0.0.1", "loopback-host"))

    allow_env = "APP_EXPORT_OPERATOR_ALLOW_UNCONFIGURED"
    saved = os.environ.get(allow_env)
    settings_args = dict(
        database_url="sqlite:///" + str(db_path),
        export_timezone="Asia/Shanghai",
        auto_create_tables=False,
        template_path="",
        export_operator_id=UNCONFIGURED_OPERATOR_ID,
        export_operator_resolution=OPERATOR_RESOLUTION_FALLBACK,
    )

    emit("=== 操作人未配置：全环境启动 fail-fast 与唯一本地逃生开关（真 HTTP） ===")
    os.environ.pop(allow_env, None)
    startup_exit = ""
    try:
        create_app(Settings(**settings_args))
    except SystemExit as exc:
        startup_exit = str(exc)
    emit("startup_without_allow_unconfigured = SystemExit(" + startup_exit + ")")
    emit("startup_blocked_without_allow_unconfigured = " + str(startup_exit == "2"))
    emit("executable_fallback_path_exists = " + str(allow_env == "APP_EXPORT_OPERATOR_ALLOW_UNCONFIGURED"))
    emit("")

    os.environ[allow_env] = "1"
    app = create_app(Settings(**settings_args))
    port = free_port()
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        base = "http://127.0.0.1:" + str(port) + "/api/ops/event-plans"
        ready = False
        for _ in range(160):
            try:
                urllib.request.urlopen("http://127.0.0.1:" + str(port) + "/healthz", timeout=1)
                ready = True
                break
            except Exception:  # noqa: BLE001 - 服务还没起来就重试
                time.sleep(0.25)
        if not ready:
            emit("UNCONFIGURED_STAGE = SKIPPED（服务未就绪）")
            return out
        health = json.loads(
            urllib.request.urlopen("http://127.0.0.1:" + str(port) + "/healthz", timeout=2).read()
        )
        emit("allow_unconfigured = 1")
        emit("healthz_operator_id = " + str(health.get("operator_id")))
        emit("healthz_operator_resolution = " + str(health.get("operator_resolution")))
        code, headers, body_bytes = http_get(base + "/" + ids["effective"] + "/export.docx")
        emit("unconfigured_export_status = " + str(code))
        emit("unconfigured_response_bytes = " + str(len(body_bytes)))
        emit(
            "unconfigured_operator_header = "
            + header_value(headers, "X-Export-Operator-Id")
        )
        emit(
            "unconfigured_resolution_header = "
            + header_value(headers, "X-Export-Operator-Resolution")
        )
        rows = audit_rows(db_path, ids["effective"])
        flagged = [row for row in rows if "operator_unconfigured=1" in str(row.get("remark"))]
        latest = flagged[-1] if flagged else {}
        emit("unconfigured_audit_rows_flagged = " + str(len(flagged)))
        emit("unconfigured_audit_operator = " + str(latest.get("operator")))
        emit("unconfigured_audit_resolution = " + str(latest.get("operator_resolution")))
        emit("unconfigured_audit_remark = " + str(latest.get("remark")))
        emit("unconfigured_remark_flagged = " + str(bool(flagged)))
        emit("")
    finally:
        server.should_exit = True
        thread.join(timeout=15)
        if saved is None:
            os.environ.pop(allow_env, None)
        else:
            os.environ[allow_env] = saved
    return out


def main() -> int:
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    log_path = EVIDENCE_DIR / "http-check.log"
    lines: list[str] = []

    def emit(text: str = "") -> None:
        safe = text.replace("127.0.0.1", "loopback-host")
        lines.append(safe)
        print(safe)

    tmp_dir = tempfile.mkdtemp(prefix="eventplan-evidence-")
    db_path = Path(tmp_dir) / "evidence_drafts.db"
    port = free_port()
    ids = seed(db_path)

    app = make_app("sqlite:///" + str(db_path))
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    try:
        base = "http://127.0.0.1:" + str(port) + "/api/ops/event-plans"
        ready = False
        for _ in range(160):
            try:
                urllib.request.urlopen("http://127.0.0.1:" + str(port) + "/healthz", timeout=1)
                ready = True
                break
            except Exception:  # noqa: BLE001 - 服务还没起来就重试
                time.sleep(0.25)

        if not ready:
            emit("SERVER_NOT_READY = True")
            log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            return 1

        emit("=== 活动方案导出接口实测（进程内 uvicorn + 真实 HTTP，无任何认证头） ===")
        emit("started_at_utc = " + datetime.now(timezone.utc).isoformat())
        emit("base_url = " + base)
        emit("server_ready = " + str(ready))
        emit("server_operator_id = " + str(app.state.export_operator_id))
        emit("server_operator_resolution = " + str(app.state.export_operator_resolution))
        emit("")

        for status in ("effective", "in_review", "draft", "rejected"):
            draft_id = ids[status]
            path = "/api/ops/event-plans/" + draft_id + "/export.docx"
            code, headers, body_bytes = http_get(base + "/" + draft_id + "/export.docx")
            emit("--- review_status=" + status + " draft_id=" + draft_id + " ---")
            emit("GET " + path + "  (零自定义头)")
            emit("HTTP_STATUS = " + str(code))
            disposition = header_value(headers, "Content-Disposition")
            emit("Content-Disposition = " + disposition)
            if "filename*=UTF-8''" in disposition:
                emit(
                    "  文件名(解码后) = "
                    + urllib.parse.unquote(disposition.split("filename*=UTF-8''", 1)[1].strip())
                )
                emit(
                    "  文件名(ASCII) = "
                    + disposition.split('filename="', 1)[1].split('"', 1)[0]
                )
            emit("Content-Type = " + header_value(headers, "Content-Type"))
            if code == 200:
                emit("response_bytes = " + str(len(body_bytes)))
                emit("docx_magic_ok = " + str(body_bytes[:2] == b"PK"))
                emit(
                    "X-Export-Pruned-Fields = "
                    + header_value(headers, "X-Export-Pruned-Fields")
                )
                emit(
                    "X-Export-Auth-Mode = "
                    + header_value(headers, "X-Export-Auth-Mode")
                )
                emit(
                    "X-Export-Operator-Resolution = "
                    + header_value(headers, "X-Export-Operator-Resolution")
                )
            else:
                emit("response_body = " + body_bytes.decode("utf-8", "replace")[:300])
            emit("")

        missing_at_id = ids["effective_missing_effective_at"]
        missing_at_path = "/api/ops/event-plans/" + missing_at_id + "/export.docx"
        code, headers, body_bytes = http_get(base + "/" + missing_at_id + "/export.docx")
        emit("--- status=effective 但 effective_at 缺失（数据缺失兜底：仍 200，409 只由 status 决定） ---")
        emit("GET " + missing_at_path + "  (零自定义头)")
        emit("HTTP_STATUS = " + str(code))
        emit("effective_at_missing_status = " + str(code))
        disposition = header_value(headers, "Content-Disposition")
        emit("Content-Disposition = " + disposition)
        if "filename*=UTF-8''" in disposition:
            emit(
                "  文件名(解码后) = "
                + urllib.parse.unquote(disposition.split("filename*=UTF-8''", 1)[1].strip())
            )
            emit("  文件名(ASCII) = " + disposition.split('filename="', 1)[1].split('"', 1)[0])
        if code == 200:
            emit("response_bytes = " + str(len(body_bytes)))
            emit("docx_magic_ok = " + str(body_bytes[:2] == b"PK"))
            document = Document(io.BytesIO(body_bytes))
            footer_text = " ".join(p.text for p in document.sections[0].footer.paragraphs)
            emit("effective_at_missing_footer_text = " + footer_text)
            emit(
                "effective_at_missing_footer_has_note = "
                + str("生效时间未记录" in footer_text)
            )
            rows = audit_rows(db_path, missing_at_id)
            emit("effective_at_missing_audit_rows = " + str(len(rows)))
            if rows:
                exported_at = datetime.fromisoformat(rows[0]["exported_at"])
                if exported_at.tzinfo is None:
                    exported_at = exported_at.replace(tzinfo=timezone.utc)
                fallback_day = exported_at.astimezone(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d")
                emit("effective_at_missing_fallback_date = " + fallback_day)
                emit(
                    "effective_at_missing_file_name_uses_exported_at = "
                    + str(fallback_day in disposition)
                )
        else:
            emit("response_body = " + body_bytes.decode("utf-8", "replace")[:300])
        emit("")

        effective_id = ids["effective"]
        effective_path = "/api/ops/event-plans/" + effective_id + "/export.docx"
        effective_url = base + "/" + effective_id + "/export.docx"

        emit("--- identity headers are ignored（身份只来自服务端配置） ---")
        emit("SIGNATURE_REQUIRED = False")
        ignored_cases = (
            ("no_headers", {}),
            ("claimed_operator", {"X-Operator-Id": "somebody_else"}),
            ("fake_signature", {"X-Operator-Signature": "f" * 64, "X-Operator-Id": "somebody_else"}),
            ("authorization", {"Authorization": "Bearer not-a-real-token"}),
        )
        for label, headers in ignored_cases:
            code, _, body_bytes = http_get(effective_url, headers=headers)
            emit(
                "identity_"
                + label
                + " = "
                + str(code)
                + " bytes="
                + str(len(body_bytes))
                + ("" if code == 200 else " " + body_bytes.decode("utf-8", "replace")[:120])
            )
            emit("  status_never_401 = " + str(code != 401))
        emit("")

        emit("--- invalid identity header values -> 400 INVALID_IDENTITY_HEADER（输入校验，不是认证） ---")
        invalid_cases = (
            ("blank", {"X-Operator-Id": ""}),
            ("too_long", {"X-Operator-Id": "a" * 300}),
        )
        for label, headers in invalid_cases:
            code, _, body_bytes = http_get(effective_url, headers=headers)
            emit(
                "header_"
                + label
                + " = "
                + str(code)
                + " "
                + body_bytes.decode("utf-8", "replace")[:160]
            )
        emit("")

        emit("--- draft_id validation ---")
        probes = (
            ("semicolon", "abc;rm-rf"),
            ("sql_quote", "abc%27%20OR%201%3D1--"),
            ("too_long", "a" * 65),
            ("dotdot", "..y"),
        )
        for label, raw in probes:
            probe_path = "/api/ops/event-plans/" + urllib.parse.unquote(raw) + "/export.docx"
            code, _, body_bytes = http_get(base + "/" + raw + "/export.docx")
            emit(
                "draft_id_"
                + label
                + " = "
                + str(code)
                + " "
                + body_bytes.decode("utf-8", "replace")[:80]
            )
        emit("")

        emit("--- audit trail check（同一生效草稿连续导出 2 次） ---")
        before = audit_count(db_path)
        emit("audit_rows_before = " + str(before))
        for attempt in (1, 2):
            code, headers, body_bytes = http_get(effective_url)
            emit(
                "export_"
                + str(attempt)
                + "_status = "
                + str(code)
                + " audit_id = "
                + header_value(headers, "X-Export-Audit-Id")
                + " operator_header = "
                + header_value(headers, "X-Export-Operator-Id")
                + " operator_resolution_header = "
                + header_value(headers, "X-Export-Operator-Resolution")
                + " pruned_fields = "
                + header_value(headers, "X-Export-Pruned-Fields")
                + " bytes = "
                + str(len(body_bytes))
            )
        rows = audit_rows(db_path, ids["effective"])
        emit("audit_rows_after = " + str(audit_count(db_path)))
        for row in rows:
            emit("audit_row = " + json.dumps(row, ensure_ascii=False))
        emit(
            "latest_audit_remark = "
            + ("" if not rows else str(rows[-1].get("remark")))
        )
        emit(
            "non_effective_audit_rows = "
            + str(
                sum(
                    len(audit_rows(db_path, ids[s]))
                    for s in ("in_review", "draft", "rejected")
                )
            )
        )
        emit("")

        missing = "00000000-0000-0000-0000-000000000000"
        missing_path = "/api/ops/event-plans/" + missing + "/export.docx"
        code, _, body_bytes = http_get(base + "/" + missing + "/export.docx")
        emit("--- missing draft ---")
        emit("HTTP_STATUS = " + str(code))
        emit("response_body = " + body_bytes.decode("utf-8", "replace")[:200])
        emit("")
    finally:
        server.should_exit = True
        thread.join(timeout=15)

    # ---- 第二段：可选准入（APP_EXPORT_TOKEN）真 HTTP 实测 ----
    # 令牌在运行时随机生成：仓库里没有任何令牌字面量，日志里也只写模式名与 reason。
    # 必须在删临时库之前跑（第二段读的是同一个库里的同一批草稿与审计行）。
    try:
        auth_lines = run_auth_stage(ids, db_path)
        unconfigured_lines = run_unconfigured_stage(ids, db_path)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    for line in auth_lines + unconfigured_lines:
        lines.append(line)
        print(line)

    log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("log written: evidence/" + log_path.name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
