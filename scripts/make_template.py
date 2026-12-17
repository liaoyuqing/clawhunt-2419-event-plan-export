"""生成并保存交付物之一：Word 模板 templates/event_plan_template.docx。

用法：python scripts/make_template.py

模板是一次性生成、随仓库提交的**真实 Word 文件**，导出时由
event_plan_export/services/export_docx.py 打开它并填充，而不是运行时拼版式：
  - 页眉：内部执行版，不对外
  - 标题占位段：{{title}}（导出时替换为活动名）
  - 七个 Heading 1 章节标题
  - 议程表 / 物料清单等七张表及表头行（导出时只追加数据行）
  - 页脚占位段：draft_id={{draft_id}} effective_at={{effective_at}}
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Cm, Pt

from event_plan_export.services.export_docx import (
    AGENDA_HEADERS,
    ASSIGNMENT_HEADERS,
    BASIC_COLUMNS,
    EXPORT_HEADER_TEXT,
    MATERIAL_HEADERS,
    PENDING_HEADERS,
    PROMOTION_HEADERS,
    RISK_HEADERS,
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEMPLATE_PATH = os.path.join(ROOT, "templates", "event_plan_template.docx")

#: 章节标题与各自表格的表头；基本信息段是两列键值表，表头由 BASIC_COLUMNS 给出。
SECTIONS = (
    ("一、基本信息", None),
    ("二、议程表", AGENDA_HEADERS),
    ("三、分工表", ASSIGNMENT_HEADERS),
    ("四、物料清单", MATERIAL_HEADERS),
    ("五、宣传节奏", PROMOTION_HEADERS),
    ("六、风险预案", RISK_HEADERS),
    ("七、待确认事项", PENDING_HEADERS),
)


def _set_east_asian_font(style, font_name: str) -> None:
    style.font.name = font_name
    rpr = style.element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = rpr.makeelement(qn("w:rFonts"), {})
        rpr.append(rfonts)
    rfonts.set(qn("w:eastAsia"), font_name)


def _add_table(doc, headers) -> None:
    """表头行；数据行由导出时按最终稿追加。"""
    table = doc.add_table(rows=1, cols=len(headers))
    table.style = "Table Grid"
    for index, header in enumerate(headers):
        table.rows[0].cells[index].text = header


def build_template() -> Document:
    doc = Document()
    section = doc.sections[0]
    section.page_width = Cm(21.0)
    section.page_height = Cm(29.7)
    section.top_margin = Cm(2.54)
    section.bottom_margin = Cm(2.54)
    section.left_margin = Cm(3.18)
    section.right_margin = Cm(3.18)

    _set_east_asian_font(doc.styles["Normal"], "宋体")
    doc.styles["Normal"].font.size = Pt(10.5)

    header = section.header
    header_p = header.paragraphs[0] if header.paragraphs else header.add_paragraph()
    header_p.text = ""
    h_run = header_p.add_run(EXPORT_HEADER_TEXT)
    h_run.bold = True
    header_p.alignment = WD_ALIGN_PARAGRAPH.CENTER

    title_p = doc.add_paragraph()
    title_run = title_p.add_run("{{title}}")
    title_run.bold = True
    title_run.font.size = Pt(18)
    title_p.alignment = WD_ALIGN_PARAGRAPH.CENTER

    note_p = doc.add_paragraph()
    note_run = note_p.add_run("本文为员工内部执行版，仅供内部下载使用，不对外发送。")
    note_run.italic = True
    note_p.alignment = WD_ALIGN_PARAGRAPH.CENTER

    for heading, headers in SECTIONS:
        doc.add_heading(heading, level=1)
        if headers is None:
            table = doc.add_table(rows=0, cols=2)
            table.style = "Table Grid"
            for _key, label in BASIC_COLUMNS:
                cells = table.add_row().cells
                cells[0].text = label
        else:
            _add_table(doc, headers)

    footer = section.footer
    footer_p = footer.paragraphs[0] if footer.paragraphs else footer.add_paragraph()
    footer_p.text = ""
    f_run = footer_p.add_run("draft_id={{draft_id}} effective_at={{effective_at}}")
    f_run.font.size = Pt(9)
    footer_p.alignment = WD_ALIGN_PARAGRAPH.CENTER

    return doc


def main() -> None:
    os.makedirs(os.path.dirname(TEMPLATE_PATH), exist_ok=True)
    build_template().save(TEMPLATE_PATH)
    print("template written: templates/event_plan_template.docx")


if __name__ == "__main__":
    main()
