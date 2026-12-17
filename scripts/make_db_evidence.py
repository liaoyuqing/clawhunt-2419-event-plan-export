"""数据库迁移自检：upgrade head -> 对比模型与库结构 -> downgrade base。

用法：python scripts/make_db_evidence.py
产物：evidence/db-migration.log（真实原始输出）

说明：本脚本用临时 SQLite 库验证 Alembic 迁移脚本与 SQLAlchemy 模型保持一致
（alembic check 无差异即说明模型改动会被迁移覆盖）；生产切 PG16 时同一套迁移直接跑。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE_DIR = ROOT / "evidence"


def run_alembic(env: dict, *args: str) -> tuple[int, str]:
    proc = subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )
    output = (proc.stdout or "") + (proc.stderr or "")
    return proc.returncode, output


def emit_ddl(db_path: Path, emit) -> None:
    """打印真实建表语句的列类型：证明 SQLAlchemy Uuid 在 SQLite 上落成 CHAR(32)。"""
    import sqlite3

    connection = sqlite3.connect(str(db_path))
    try:
        rows = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' ORDER BY name"
        ).fetchall()
    finally:
        connection.close()
    emit("$ sqlite_master DDL（真实建表语句，Uuid 在 SQLite 上落成 CHAR(32)）")
    for (statement,) in rows:
        emit(" ".join(str(statement).split()))
    emit("")

def main() -> int:
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    tmp_dir = tempfile.mkdtemp(prefix="eventplan-alembic-")
    db_path = Path(tmp_dir) / "migration_check.db"
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    env["APP_DATABASE_URL"] = "sqlite:///" + db_path.as_posix()

    lines: list[str] = []

    def emit(text: str = "") -> None:
        lines.append(text)
        print(text)

    emit("=== Alembic 迁移自检（临时 SQLite 库，真实执行） ===")
    emit("started_at_utc = " + datetime.now(timezone.utc).isoformat())
    emit("APP_DATABASE_URL = sqlite:///<临时目录>/migration_check.db")
    emit("")

    exit_codes: list[int] = []
    try:
        for args in (
            ("upgrade", "head"),
            ("current",),
            ("check",),
            ("downgrade", "base"),
            ("current",),
        ):
            code, output = run_alembic(env, *args)
            exit_codes.append(code)
            emit("$ alembic " + " ".join(args))
            emit(output.strip())
            emit("EXIT=" + str(code))
            emit("")
            if args == ("upgrade", "head"):
                emit_ddl(db_path, emit)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    emit("ALL_EXIT_CODES = " + ",".join(str(c) for c in exit_codes))
    ok = all(c == 0 for c in exit_codes)
    emit("MIGRATION_OK = " + str(ok))

    (EVIDENCE_DIR / "db-migration.log").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("log written: evidence/db-migration.log")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
