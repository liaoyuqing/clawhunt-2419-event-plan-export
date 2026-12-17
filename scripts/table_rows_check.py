"""议程表行数取证：表总行数 = 1 表头 + N 数据行（样例 N=5，因此总行数 6）。

用法：python scripts/table_rows_check.py（不需要任何环境变量）
产物：evidence/table-rows.log

为什么单独取证：正文说「断言 len(table.rows)-1 == 草稿 5 项」，读起来像「期望 6 行却断言 5」；
本脚本把同一次渲染里的两个数字（总行数 6、数据行数 5）打印在可核对的日志里。
"""
from __future__ import annotations

import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from datetime import datetime, timezone
from pathlib import Path

from docx import Document

from event_plan_export.demo_seed import DEMO_TITLE, demo_current_content
from event_plan_export.schemas import EventPlanContent
from event_plan_export.services.export_docx import (
    AGENDA_HEADERS,
    render_event_plan_docx,
)

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE_DIR = ROOT / "evidence"


def main() -> int:
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    content = demo_current_content()
    payload = render_event_plan_docx(
        content=EventPlanContent.model_validate(content),
        title=DEMO_TITLE,
        draft_id="00000000-0000-4000-8000-000000000001",
        effective_at=datetime(2026, 9, 18, 9, 0, tzinfo=timezone.utc),
        template_path=None,
        tz="Asia/Shanghai",
        exported_at=datetime(2026, 9, 18, 10, 0, tzinfo=timezone.utc),
    ).content

    document = Document(io.BytesIO(payload))
    table = next(
        t for t in document.tables
        if [c.text.strip() for c in t.rows[0].cells] == list(AGENDA_HEADERS)
    )
    total_rows = len(table.rows)
    data_rows = total_rows - 1
    draft_items = len(content["agenda"])
    lines = [
        "AGENDA_HEADERS = " + "/".join(AGENDA_HEADERS),
        "AGENDA_TABLE_TOTAL_ROWS = " + str(total_rows),
        "AGENDA_TABLE_HEADER_ROWS = 1",
        "AGENDA_TABLE_DATA_ROWS = " + str(data_rows),
        "AGENDA_DRAFT_ITEMS = " + str(draft_items),
        "AGENDA_ROWS_MATCH = " + str(data_rows == draft_items),
    ]
    ok = data_rows == draft_items == 5 and total_rows == 6
    lines.append(
        "RESULT: " + ("PASS" if ok else "FAIL")
        + " total_rows=" + str(total_rows)
        + " header_rows=1 data_rows=" + str(data_rows)
        + " draft_items=" + str(draft_items)
    )
    (EVIDENCE_DIR / "table-rows.log").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    print("log written: evidence/table-rows.log")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
