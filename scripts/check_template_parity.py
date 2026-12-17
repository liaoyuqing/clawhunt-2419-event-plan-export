"""检查模板与空白文档两种渲染的一致性（开发自检，不算交付测试）。"""
from __future__ import annotations

import io
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from docx import Document

from event_plan_export.demo_seed import (
    DEMO_EFFECTIVE_AT,
    DEMO_TITLE,
    demo_current_content,
)
from event_plan_export.schemas import EventPlanContent
from event_plan_export.services.export_docx import (
    AGENDA_HEADERS,
    MATERIAL_HEADERS,
    render_event_plan_docx,
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DRAFT_ID = "11111111-1111-1111-1111-111111111111"


def inspect_rendered(template_path):
    rendered = render_event_plan_docx(
        content=EventPlanContent.model_validate(demo_current_content()),
        title=DEMO_TITLE,
        draft_id=DRAFT_ID,
        effective_at=DEMO_EFFECTIVE_AT,
        template_path=template_path,
    )
    doc = Document(io.BytesIO(rendered.content))
    agenda = [
        t
        for t in doc.tables
        if [c.text.strip() for c in t.rows[0].cells] == list(AGENDA_HEADERS)
    ]
    material = [
        t
        for t in doc.tables
        if [c.text.strip() for c in t.rows[0].cells] == list(MATERIAL_HEADERS)
    ]
    headings = [
        p.text
        for p in doc.paragraphs
        if p.text.strip().startswith(("一、", "二、", "三、", "四、", "五、", "六、", "七、"))
    ]
    return {
        "template": os.path.basename(template_path) if template_path else None,
        "tables": len(doc.tables),
        "agenda_rows": len(agenda[0].rows) - 1 if agenda else None,
        "material_rows": len(material[0].rows) - 1 if material else None,
        "headings": headings,
        "header": " ".join(p.text for p in doc.sections[0].header.paragraphs).strip(),
        "footer": " ".join(p.text for p in doc.sections[0].footer.paragraphs).strip(),
        "file_name": rendered.file_name,
        "bytes": len(rendered.content),
    }


def main() -> None:
    rows = [
        inspect_rendered(None),
        inspect_rendered(os.path.join(ROOT, "templates", "event_plan_template.docx")),
    ]
    print(json.dumps(rows, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
