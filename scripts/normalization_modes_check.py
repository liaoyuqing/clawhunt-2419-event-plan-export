"""归一化模式取证：同一草稿在 APP_EXPORT_NORMALIZE=1/0 下各导出，比对内容与字节。

证明两件事（对应平台判词「导出前归一是破坏性副作用」的整改）：
  1. 归一化只动容器与随机标识（ZIP 条目时间戳、docProps/core.xml、docProps/app.xml，
     以及含 w:rsid / 花括号 GUID 的 XML 部件），不动正文：归一化前后的
     word/document.xml、word/header*.xml、word/footer*.xml 里全部 <w:t> 文本逐段相同；
     被改字节的条目必须恰好是「两个 docProps + 含随机标识的 XML 部件」。
  2. 开关可关闭：APP_EXPORT_NORMALIZE=0 时直接返回 python-docx 生成器原始字节，
     sha256 不再等于固定常量、且每次生成都不同（含生成时刻）。

末行机器可读结论：
    RESULT: PASS normalization_modes_ok=1
    RESULT: FAIL normalization_modes_ok=0   （此时退出码 1）

用法：python scripts/normalization_modes_check.py
产物：evidence/normalization-modes.log
"""
from __future__ import annotations

import hashlib
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import seed_demo_data  # noqa: E402

from event_plan_export.config import EXPORT_NORMALIZE_ENV  # noqa: E402
from event_plan_export.db import make_engine, make_session_factory  # noqa: E402
from event_plan_export.demo_seed import DEMO_EFFECTIVE_DRAFT_ID  # noqa: E402
from event_plan_export.services.export_docx import (  # noqa: E402
    NORMALIZED_PARTS,
    UUID_LITERAL_RE,
    changed_zip_parts,
    document_text_sequence,
    zip_part_payloads,
)
from event_plan_export.services.export_service import EventPlanExportService  # noqa: E402

FIXED_NOW = "2026-09-18T10:00:00Z"
EXPECTED_BYTES = 39100
EXPECTED_SHA = "cb4480296a5c2426444fb94a3f1178a6017ab91e36e58026db7b326ff8c8d9ef"


def _export(service: EventPlanExportService, mode: str):
    """按指定模式导出一次，返回 (RenderedDocument, sha256)。"""
    os.environ[EXPORT_NORMALIZE_ENV] = mode
    try:
        document = service.export(
            DEMO_EFFECTIVE_DRAFT_ID, operator="normalization_check"
        ).document
    finally:
        os.environ.pop(EXPORT_NORMALIZE_ENV, None)
    return document, hashlib.sha256(document.content).hexdigest()


def main(argv: list[str] | None = None) -> int:  # noqa: ARG001
    with tempfile.TemporaryDirectory(prefix="eventplan-normalize-") as tmp:
        database_url = "sqlite:///" + (Path(tmp) / "normalize.db").as_posix()
        seed_demo_data.seed(database_url, seed_demo_data._parse_now(FIXED_NOW))
        engine = make_engine(database_url)
        try:
            service = EventPlanExportService(
                session_factory=make_session_factory(engine),
                template_path=None,
                tz="Asia/Shanghai",
            )
            on_document, on_sha = _export(service, "1")
            # ZIP 的 DOS 时间戳只有 2 秒粒度，间隔必须 >2s 才能稳定观察到两次原始字节不同
            time.sleep(2.2)
            off_document, off_sha_1 = _export(service, "0")
            time.sleep(2.2)
            _, off_sha_2 = _export(service, "0")
        finally:
            engine.dispose()

    on_text = document_text_sequence(on_document.content)
    off_text = document_text_sequence(off_document.content)
    text_identical = on_text == off_text
    changed = set(changed_zip_parts(off_document.content, on_document.content))
    expected_changed = set(NORMALIZED_PARTS)
    for name, data in zip_part_payloads(off_document.content).items():
        if not name.endswith(".xml"):
            continue
        text = data.decode("utf-8", "replace")
        if "w:rsid" in text or UUID_LITERAL_RE.search(text):
            expected_changed.add(name)

    print("FIXED_NOW %s" % FIXED_NOW)
    print(
        "MODE_ON  %s=1 normalized=%s bytes=%d sha256=%s"
        % (EXPORT_NORMALIZE_ENV, on_document.normalized, len(on_document.content), on_sha)
    )
    print(
        "MODE_OFF %s=0 normalized=%s bytes=%d sha256=%s"
        % (EXPORT_NORMALIZE_ENV, off_document.normalized, len(off_document.content), off_sha_1)
    )
    print("MODE_OFF_SECOND_RUN sha256=%s" % off_sha_2)
    print("RAW_SHA_DIFFERS_BETWEEN_RUNS=%s" % (off_sha_1 != off_sha_2))
    print("TEXT_PARTS %s" % ",".join(sorted(on_text)))
    print("TEXT_IDENTICAL=%s" % text_identical)
    print("CHANGED_PARTS %s" % ",".join(sorted(changed)))
    print("EXPECTED_CHANGED_PARTS %s" % ",".join(sorted(expected_changed)))

    ok = (
        on_document.normalized is True
        and off_document.normalized is False
        and len(on_document.content) == EXPECTED_BYTES
        and on_sha == EXPECTED_SHA
        and off_sha_1 != EXPECTED_SHA
        and off_sha_1 != off_sha_2
        and text_identical
        and changed == expected_changed
    )
    print("RESULT: %s normalization_modes_ok=%d" % ("PASS" if ok else "FAIL", int(ok)))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
