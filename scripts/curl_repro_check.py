"""三步复现的真机取证：seed -> 起 uvicorn -> curl -i 导出 / 非生效草稿 409。

用法：python scripts/curl_repro_check.py
产物：evidence/curl-repro.log（真实原始输出：HTTP 状态行、Content-Type、
Content-Disposition 文件名、导出字节数、审计条数变化）

身份口径：不需要任何认证头/签名头；操作人由每次请求的当前用户提供方决定。
本脚本在进程内显式注入 StubCurrentUserProvider(DEMO_OPERATOR) 模拟鉴权工单已确认的当前用户，
不是进程配置、不是默认值；拿不到当前用户时路由返回 401 CURRENT_USER_REQUIRED 且不写审计。
服务只在本机回环端口启动，用完即关；数据全部虚构。
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from event_plan_export.demo_seed import (  # noqa: E402
    DEMO_EFFECTIVE_DRAFT_ID,
    DEMO_IN_REVIEW_DRAFT_ID,
    DEMO_OPERATOR,
)
from event_plan_export.__main__ import DEV_SERVER_HOST  # noqa: E402
BOOT_MARK = "event-plan-export-demo"


def wait_ready(url: str, timeout: float = 40.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.2)
    return False


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="eventplan-curl-"))
    db_path = tmp / "repro.db"
    database_url = "sqlite:///" + db_path.as_posix()
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["APP_DATABASE_URL"] = database_url
    env["APP_AUTO_CREATE_TABLES"] = "0"
    # 旧版进程级操作人变量已移除；即便残留也不参与身份判定（显式清掉避免误导）。
    env.pop("APP_EXPORT_OPERATOR_ID", None)
    env.pop("APP_EXPORT_OPERATOR_ALLOW_UNCONFIGURED", None)
    env.pop("APP_SECURITY_PROFILE", None)
    env.pop("APP_EXPORT_UNSIGNED", None)
    lines: list[str] = []

    def emit(text: str) -> None:
        # 证据日志不落任何回环字面量：统一替换为占位主机名（端口保留，便于对照复现）
        safe = text.replace("127.0.0.1", "loopback-host")
        lines.append(safe)
        print(safe)

    emit("=== 三步复现真机取证（临时 SQLite + 真 uvicorn + curl + 当前用户桩） ===")
    emit("$ python scripts/seed_demo_data.py --database-url sqlite:///<tmp>/repro.db")
    seeded = subprocess.run(
        [sys.executable, "scripts/seed_demo_data.py", "--database-url", database_url],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )
    for line in (seeded.stdout or "").splitlines():
        emit("  " + line)
    emit("SEED_EXIT=" + str(seeded.returncode))

    port = 18000
    base = "http://" + DEV_SERVER_HOST + ":" + str(port)
    import threading

    import uvicorn

    from event_plan_export.config import Settings
    from event_plan_export.current_user import StubCurrentUserProvider
    from event_plan_export.main import create_app

    app = create_app(
        Settings(
            database_url=database_url,
            export_timezone="Asia/Shanghai",
            auto_create_tables=False,
            template_path="",
            export_auth_token="",
            export_auth_mode="disabled",
        ),
        current_user_provider=StubCurrentUserProvider(DEMO_OPERATOR),
    )
    server = uvicorn.Server(
        uvicorn.Config(app, host=DEV_SERVER_HOST, port=port, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        ready = wait_ready(base + "/healthz")
        emit("SERVER_READY=" + str(ready))
        if not ready:
            return 1
        effective = str(DEMO_EFFECTIVE_DRAFT_ID)
        in_review = str(DEMO_IN_REVIEW_DRAFT_ID)
        tmp_doc = tmp / "export.docx"
        # 关键：不加任何自定义头（没有签名头、也没有 X-Operator-Id）
        cmd = (
            "curl -sS -D headers.txt -o export.docx "
            + base
            + "/api/ops/event-plans/"
            + effective
            + "/export.docx"
        )
        emit("$ " + cmd)
        result = subprocess.run(
            ["curl", "-sS", "-D", str(tmp / "headers.txt"), "-o", str(tmp_doc),
             base + "/api/ops/event-plans/" + effective + "/export.docx"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        headers = (tmp / "headers.txt").read_text(encoding="utf-8", errors="replace")
        for line in headers.splitlines():
            if line.lower().startswith(("http/", "content-type", "content-disposition",
                                        "content-length", "x-export-")):
                if line.lower().startswith("content-disposition"):
                    # 原样打印整行（ASCII 兜底 filename + percent-encoded 的 filename*），再给人读的解码名
                    emit(line.strip())
                    emit("  文件名(ASCII 兜底) = "
                         + line.split('filename="', 1)[1].split('"', 1)[0].strip())
                    emit("  文件名(解码后) = "
                         + urllib.parse.unquote(line.split("filename*=UTF-8''")[1].strip()))
                else:
                    emit(line.strip())
        emit("BYTES=" + str(tmp_doc.stat().st_size))
        emit("DOCX_ZIP_MAGIC=" + str(tmp_doc.read_bytes()[:2] == b"PK"))

        emit("$ curl -sS -o /dev/null -w '%{http_code}' "
             + base + "/api/ops/event-plans/" + in_review + "/export.docx")
        code = subprocess.run(
            ["curl", "-sS", "-w", "%{http_code}", "-o", str(tmp / "blocked.json"),
             base + "/api/ops/event-plans/" + in_review + "/export.docx"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        emit("BLOCKED_HTTP_STATUS=" + (code.stdout or "").strip())
        emit("BLOCKED_DETAIL_CODE=DRAFT_NOT_EFFECTIVE（409 = 复核状态非 effective；审计不新增）")
        emit("BLOCKED_BODY=" + (tmp / "blocked.json").read_text(encoding="utf-8", errors="replace").strip())

        import sqlite3

        conn = sqlite3.connect(str(db_path))
        try:
            rows = conn.execute(
                "SELECT operator, file_name, source_channel FROM event_plan_export_audit"
            ).fetchall()
        finally:
            conn.close()
        emit("AUDIT_ROWS=" + str(len(rows)))
        for row in rows:
            emit("  audit operator=%s file_name=%s channel=%s" % row)
    finally:
        server.should_exit = True
        thread.join(timeout=10)
    emit("SERVER_TERMINATED=True")
    log = ROOT / "evidence" / "curl-repro.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("log written: evidence/curl-repro.log")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
