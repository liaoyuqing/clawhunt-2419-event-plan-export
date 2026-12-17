"""用虚构草稿导出 1 份样例 Word（交付物之一），并打印机器可读摘要。

用法：python scripts/make_sample.py
产物：
  samples/event-plan-sample-20260918.docx（纯 ASCII 文件名，见下）
  samples/sample-export.json

数据全部来自 event_plan_export/demo_seed.py 的虚构草稿，不含任何真实企业或个人信息。
临时 SQLite 库建在系统临时目录，用完即删，仓库里不留库文件。
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import json
import hashlib
import shutil
import tempfile

from docx import Document

from event_plan_export.db import Base, make_engine, make_session_factory
from event_plan_export.demo_seed import (
    DEMO_EFFECTIVE_AT,
    DEMO_EFFECTIVE_DRAFT_ID,
    DEMO_ORG_ID,
    DEMO_OPERATOR,
    DEMO_SAMPLE_TITLE,
    DEMO_SITE_ID,
    DEMO_TITLE,
    demo_ai_content,
    demo_current_content,
)
from event_plan_export.gateway.review_queue import LocalMirrorReviewQueueClient
from event_plan_export.models import EventPlanDraft
from event_plan_export.services.export_docx import (
    AGENDA_HEADERS,
    EXPORT_HEADER_TEXT,
    MATERIAL_HEADERS,
    PRICE_TOKENS,
)
from event_plan_export.services.export_service import EventPlanExportService

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SAMPLES_DIR = os.path.join(ROOT, "samples")
#: 样例文件用**纯 ASCII** 文件名：
#: 题面要求的 活动方案_{活动标题}_{yyyyMMdd}.docx 是**导出响应头**里的名字（build_export_file_name 现场生成），
#: 与仓库里这份静态样例的文件名是两件事。中文文件名在 Windows 的 git archive / tar 解包下会变成
#: GBK 乱码名（samples/娲诲姩鏂规… ），评审复跑会 FileNotFoundError，所以仓库路径一律 ASCII。
SAMPLE_FILE_NAME = "event-plan-sample-20260918.docx"
#: 样例的生效时间固定成与 scripts/determinism_check.py 的 DEFAULT_NOW 同一时刻（2026-09-18T10:00:00Z），
#: 这样样例字节 = 现场渲染字节，determinism_check 的 SAMPLE ... match=True 才有意义。
SAMPLE_EFFECTIVE_AT = datetime(2026, 9, 18, 10, 0, 0, tzinfo=timezone.utc)
TEMPLATE_REL = "templates/event_plan_template.docx"


def build_sample() -> dict:
    os.makedirs(SAMPLES_DIR, exist_ok=True)
    tmp_dir = tempfile.mkdtemp(prefix="eventplan-sample-")
    db_path = os.path.join(tmp_dir, "sample_drafts.db")
    try:
        engine = make_engine(f"sqlite:///{db_path}")
        Base.metadata.create_all(bind=engine)
        session_factory = make_session_factory(engine)

        with session_factory() as session:
            draft = EventPlanDraft(
                # 固定主键：样例文件里的 draft_id 每次相同，docx 字节可复现
                id=DEMO_EFFECTIVE_DRAFT_ID,
                org_id=DEMO_ORG_ID,
                site_id=DEMO_SITE_ID,
                created_by=DEMO_OPERATOR,
                title=DEMO_SAMPLE_TITLE,
                ai_content=demo_ai_content(),
                current_content=demo_current_content(),
                review_status="effective",
                effective_at=SAMPLE_EFFECTIVE_AT,
                reviewed_by="review_demo_user",
            )
            session.add(draft)
            session.commit()
            session.refresh(draft)
            draft_id = draft.id

        service = EventPlanExportService(
            session_factory=session_factory,
            review_client=LocalMirrorReviewQueueClient(session_factory),
            template_path=os.path.join(ROOT, TEMPLATE_REL),
            tz="Asia/Shanghai",
        )
        result = service.export(draft_id=draft_id, operator=DEMO_OPERATOR)

        sample_path = os.path.join(SAMPLES_DIR, SAMPLE_FILE_NAME)
        with open(sample_path, "wb") as fh:
            fh.write(result.document.content)

        doc = Document(sample_path)
        agenda_rows = None
        agenda_total_rows = None
        material_rows = None
        material_table_price_tokens: list[str] = []
        for table in doc.tables:
            header = [cell.text.strip() for cell in table.rows[0].cells]
            if header == list(AGENDA_HEADERS):
                agenda_total_rows = len(table.rows)
                agenda_rows = len(table.rows) - 1
            if header == list(MATERIAL_HEADERS):
                material_rows = len(table.rows) - 1
                # 价格词只在物料清单表口径内统计：其他章节的价格词是正文原文，不算泄漏
                material_text = "\n".join(
                    cell.text for row in table.rows for cell in row.cells
                )
                material_table_price_tokens = [
                    token for token in PRICE_TOKENS if token in material_text
                ]

        summary = {
            "draft_id": str(draft_id),
            "title": DEMO_SAMPLE_TITLE,
            "file_name": SAMPLE_FILE_NAME,
            "export_file_name": result.document.file_name,
            "sample_path": os.path.relpath(sample_path, ROOT).replace(os.sep, "/"),
            "file_size_bytes": os.path.getsize(sample_path),
            "audit_id": str(result.audit_id),
            "exported_at": result.exported_at.isoformat(),
            "header_text": EXPORT_HEADER_TEXT,
            "agenda_table_total_rows": agenda_total_rows,
            "agenda_rows_in_docx": agenda_rows,
            "agenda_items_in_draft": len(demo_current_content()["agenda"]),
            "material_rows_in_docx": material_rows,
            "material_items_in_draft": len(demo_current_content()["materials"]),
            "table_count": len(doc.tables),
            # 口径：只统计物料清单表（题面要求的是「物料清单没有价格列」，不是全文抹词）
            "price_scope": "materials_table",
            "price_tokens_found": material_table_price_tokens,
            "ai_agenda_items": len(demo_ai_content()["agenda"]),
            "draft_effective": True,
            "template_path": TEMPLATE_REL,
            "template_sha256": hashlib.sha256(
                open(os.path.join(ROOT, TEMPLATE_REL), "rb").read()
            ).hexdigest(),
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    json_path = os.path.join(SAMPLES_DIR, "sample-export.json")
    with open(json_path, "w", encoding="utf-8") as fh:
        json.dump(summary, fh, ensure_ascii=False, indent=2)
    return summary


if __name__ == "__main__":
    print(json.dumps(build_sample(), ensure_ascii=False, indent=2))
