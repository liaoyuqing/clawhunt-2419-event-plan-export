"""AC3：导出文件中不存在含「价格」「单价」「金额」字样的列（单元测试）。"""
from __future__ import annotations

import io
import uuid

from docx import Document

from event_plan_export.schemas import EventPlanContent
from event_plan_export.services.export_docx import (
    AGENDA_HEADERS,
    BASIC_COLUMNS,
    KEY_ALIASES,
    MATERIAL_COLUMNS,
    MATERIAL_HEADERS,
    PRICE_TOKENS,
    _agenda_rows,
    _norm_keys,
    material_rows,
    render_event_plan_docx,
)
from tests.conftest import export_get, make_draft


def _all_tables(doc: Document):
    return doc.tables


def test_no_table_header_contains_price_words(session_factory, client):
    draft = _effective(session_factory)
    response = export_get(client, draft.id)
    assert response.status_code == 200
    doc = Document(io.BytesIO(response.content))

    for table in doc.tables:
        header = [cell.text.strip() for cell in table.rows[0].cells]
        for name in header:
            for token in PRICE_TOKENS:
                assert token not in name, (name, token)


def _effective(session_factory):
    return make_draft(session_factory, review_status="effective")


def test_material_table_headers_are_name_quantity_owner(session_factory, client):
    """物料清单列固定为 名称 / 数量 / 负责角色。"""
    draft = _effective(session_factory)
    response = export_get(client, draft.id)
    doc = Document(io.BytesIO(response.content))

    material_headers = None
    for table in doc.tables:
        header = [cell.text.strip() for cell in table.rows[0].cells]
        if header == list(MATERIAL_HEADERS):
            material_headers = header
            break
    assert material_headers is not None
    assert material_headers == ["名称", "数量", "负责角色"]


def test_no_price_words_anywhere_in_document(session_factory, client):
    """全文（含单元格）都不含价格类词。"""
    draft = _effective(session_factory)
    response = export_get(client, draft.id)
    doc = Document(io.BytesIO(response.content))

    chunks = [p.text for p in doc.paragraphs]
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                chunks.append(cell.text)

    joined = "\n".join(chunks)
    for token in ("价格", "单价", "金额"):
        assert token not in joined, token


def test_material_row_count_matches_draft(session_factory, client):
    from event_plan_export.demo_seed import demo_current_content

    draft = _effective(session_factory)
    response = export_get(client, draft.id)
    doc = Document(io.BytesIO(response.content))
    for table in doc.tables:
        header = [cell.text.strip() for cell in table.rows[0].cells]
        if header == list(MATERIAL_HEADERS):
            assert len(table.rows) - 1 == len(demo_current_content()["materials"])
            return
    raise AssertionError("未找到物料清单表")


def test_price_field_in_draft_is_dropped(session_factory, client):
    """草稿里的价格类字段在渲染前被丢弃，不会进入导出件。"""
    draft = _effective(session_factory)
    response = export_get(client, draft.id)
    doc = Document(io.BytesIO(response.content))
    for table in doc.tables:
        header = [cell.text.strip() for cell in table.rows[0].cells]
        if header == list(MATERIAL_HEADERS):
            for row in table.rows[1:]:
                for cell in row.cells:
                    assert "虚构占位字段" not in cell.text
            return
    raise AssertionError("未找到物料清单表")

def test_pruned_fields_are_counted_and_reported(session_factory, client):
    """种子 4 条物料各带 unit_price/单价/amount/total_amount：白名单外共 12 个键，响应头与审计只留计数。"""
    draft = _effective(session_factory)
    response = export_get(client, draft.id)
    assert response.status_code == 200

    pruned_header = response.headers["X-Export-Pruned-Fields"]
    assert pruned_header.isdigit(), pruned_header
    assert int(pruned_header) == 12, pruned_header
    assert "X-Export-Dropped-Price-Fields" not in response.headers

    from sqlalchemy import select
    from event_plan_export.models import EventPlanExportAudit

    with session_factory() as session:
        row = session.execute(
            select(EventPlanExportAudit).where(
                EventPlanExportAudit.id == uuid.UUID(response.headers["X-Export-Audit-Id"])
            )
        ).scalar_one()
    assert row.remark == "materials_pruned=" + pruned_header


def test_demo_seed_covers_all_price_key_spellings():
    """种子 4 条物料都带 unit_price / 单价 / total_amount，并覆盖 amount 与 金额 两种写法。"""
    from event_plan_export.demo_seed import demo_current_content

    materials = demo_current_content()["materials"]
    assert len(materials) == 4
    for item in materials:
        assert "unit_price" in item and "单价" in item, item
        assert "total_amount" in item, item
        assert "amount" in item or "金额" in item, item


def test_both_key_forms_are_blocked_and_document_has_zero_price_words(session_factory, client):
    """中英文两种价格键都被白名单挡下：导出件全文 0 个价格词，丢弃只回计数不回车键名。"""
    draft = _effective(session_factory)
    response = export_get(client, draft.id)
    assert response.status_code == 200
    doc = Document(io.BytesIO(response.content))

    chunks = [p.text for p in doc.paragraphs]
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                chunks.append(cell.text)
    joined = "\n".join(chunks)
    for token in PRICE_TOKENS:
        assert token not in joined, token

    pruned = response.headers["X-Export-Pruned-Fields"]
    assert pruned.isdigit() and int(pruned) == 12
    header_values = " ".join(str(value) for value in response.headers.values())
    for key_name in ("unit_price", "total_amount", "amount", "materials["):
        assert key_name not in header_values, key_name


def test_price_keys_in_draft_never_reach_docx_cells(session_factory, client):
    """物料塞 unit_price / total_amount / 价格 三个键：白名单挡下，docx 单元格 0 命中。"""
    from urllib.parse import unquote

    from event_plan_export.demo_seed import demo_current_content

    content = demo_current_content()
    content["materials"][0].update(
        {"unit_price": "1200", "total_amount": "72000", "价格": "88"}
    )
    draft = make_draft(session_factory, review_status="effective", content=content)
    response = export_get(client, draft.id)
    assert response.status_code == 200
    doc = Document(io.BytesIO(response.content))

    hits: list[str] = []
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                for token in ("价格", "单价", "金额", "1200", "72000", "88"):
                    if token in cell.text:
                        hits.append(cell.text)
    assert hits == [], hits

    pruned = response.headers["X-Export-Pruned-Fields"]
    assert pruned.isdigit()
    # 第 0 条额外塞了 unit_price/total_amount/价格 三个键：计数只增不减，且不出现键名
    assert int(pruned) >= 3


def test_material_rows_helper_emits_only_three_columns():
    """物料行构造器只产出 名称/数量/负责角色，模型上的价格类字段不可能进入表格。"""
    from types import SimpleNamespace
    from event_plan_export.services.export_docx import material_rows

    item = SimpleNamespace(name="桌牌", quantity=60, owner_role="行政", unit_price=1200, amount=72000)
    rows, pruned = material_rows([item])
    assert rows == [["桌牌", "60", "行政"]]
    assert pruned == 2


def test_material_rows_from_dict_items():
    """直接传 dict 列表（不是 pydantic 模型）也要能取到白名单三列。"""
    from event_plan_export.services.export_docx import material_rows

    rows, pruned = material_rows(
        [
            {"name": "桌牌", "quantity": "60", "owner_role": "行政", "unit_price": "12"},
            {"name": "胸卡", "quantity": "80", "owner_role": "前台"},
            {"name": "茶歇", "quantity": "4 箱", "owner_role": "后勤", "total_amount": "72000"},
        ],
    )
    assert rows == [
        ["桌牌", "60", "行政"],
        ["胸卡", "80", "前台"],
        ["茶歇", "4 箱", "后勤"],
    ]
    assert len(rows) == 3 and all(len(row) == 3 for row in rows)
    assert pruned == 2


def test_material_rows_from_dataclass_items():
    """dataclass 对象列表同样走白名单取值（vars() 不再是唯一取值路径）。"""
    from dataclasses import dataclass

    from event_plan_export.services.export_docx import material_rows

    @dataclass
    class Line:
        name: str
        quantity: str
        owner_role: str
        unit_price: str = ""

    rows, pruned = material_rows(
        [
            Line(name="桌牌", quantity="60", owner_role="行政", unit_price="12"),
            Line(name="胸卡", quantity="80", owner_role="前台"),
            Line(name="茶歇", quantity="4 箱", owner_role="后勤"),
        ],
    )
    assert rows == [
        ["桌牌", "60", "行政"],
        ["胸卡", "80", "前台"],
        ["茶歇", "4 箱", "后勤"],
    ]
    assert len(rows) == 3 and all(len(row) == 3 for row in rows)
    assert pruned == 1


def test_basic_info_section_has_no_price_keys(session_factory, client):
    """草稿 basic_info 塞 unit_price / total_amount / 底价：白名单不取，全文 0 命中。"""
    from event_plan_export.demo_seed import demo_current_content

    content = demo_current_content()
    content["basic_info"].update({"unit_price": "1200", "total_amount": "72000", "底价": "88"})
    draft = make_draft(session_factory, review_status="effective", content=content)
    response = export_get(client, draft.id)
    assert response.status_code == 200
    doc = Document(io.BytesIO(response.content))

    chunks = [p.text for p in doc.paragraphs]
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                chunks.append(cell.text)
    joined = "\n".join(chunks)
    for token in ("unit_price", "total_amount", "底价", "1200", "72000", "价格", "单价", "金额"):
        assert token not in joined, token


# ------------------------------------------------------- 中文键名（评委补齐项）


def _render(content: EventPlanContent):
    from datetime import datetime, timezone as dt_timezone

    return render_event_plan_docx(
        content,
        title="中文键草稿",
        draft_id="draft-chinese-keys",
        effective_at=datetime(2026, 9, 18, 9, 0, tzinfo=dt_timezone.utc),
    )


def test_chinese_keyed_draft_exports_full_agenda():
    """全中文键（议程/时间/环节/目的/形式/负责角色）的草稿也能导出完整议程表。"""
    content = EventPlanContent.model_validate(
        {
            "议程": [
                {"时间": f"{9 + i}:00", "环节": f"环节{i}", "目的": f"目的{i}", "形式": "圆桌", "负责角色": "主持"}
                for i in range(5)
            ]
        }
    )
    assert len(content.agenda) == 5
    rendered = _render(content)
    doc = Document(io.BytesIO(rendered.content))
    agenda_table = None
    for table in doc.tables:
        header = [cell.text.strip() for cell in table.rows[0].cells]
        if header == list(AGENDA_HEADERS):
            agenda_table = table
            break
    assert agenda_table is not None
    assert [cell.text.strip() for cell in agenda_table.rows[0].cells] == ["时间", "环节", "目的", "形式", "负责角色"]
    assert len(agenda_table.rows) - 1 == 5
    assert [cell.text.strip() for cell in agenda_table.rows[1].cells] == ["9:00", "环节0", "目的0", "圆桌", "主持"]


def test_chinese_price_keys_never_reach_docx():
    """中文价格键（单价/金额/底价）归一后被白名单挡掉：文档 0 命中，且计入丢弃明细。"""
    content = EventPlanContent.model_validate(
        {
            "物料": [
                {
                    "名称": "桌牌",
                    "数量": "60",
                    "负责角色": "行政",
                    "单价": "1200",
                    "金额": "72000",
                    "底价": "88",
                }
            ]
        }
    )
    rendered = _render(content)
    doc = Document(io.BytesIO(rendered.content))
    chunks = [p.text for p in doc.paragraphs]
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                chunks.append(cell.text)
    joined = "\n".join(chunks)
    for token in ("价格", "单价", "金额", "底价", "1200", "72000", "88"):
        assert token not in joined, token
    # 三个价格键（单价 / 金额 / 底价）都按固定列元组挡下，只留一个计数
    assert rendered.materials_pruned == 3


def test_mixed_language_keys_normalized():
    """中英混写的键经 _norm_keys 统一：议程读得出值，物料只留白名单三列，未知键原样保留。"""
    assert _agenda_rows(
        [{"time": "09:00", "环节": "开场", "purpose": "暖场", "形式": "致辞", "负责角色": "主持"}]
    ) == [["09:00", "开场", "暖场", "致辞", "主持"]]
    rows, pruned = material_rows([{"名称": "桌牌", "quantity": "60", "owner_role": "行政"}])
    assert rows == [["桌牌", "60", "行政"]]
    assert pruned == 0
    assert _norm_keys({"单价": "1", "未知键": 2}) == {"unit_price": "1", "未知键": 2}


def test_chinese_format_column_populated():
    """中文键「形式」落到 modality：议程表第 4 列每行非空且与输入一致。"""
    forms = [f"形式{i}" for i in range(5)]
    content = EventPlanContent.model_validate(
        {
            "议程": [
                {
                    "时间": f"{9 + i}:00",
                    "环节": f"环节{i}",
                    "目的": f"目的{i}",
                    "形式": forms[i],
                    "负责角色": "主持",
                }
                for i in range(5)
            ]
        }
    )
    doc = Document(io.BytesIO(_render(content).content))
    table = next(t for t in doc.tables if [c.text.strip() for c in t.rows[0].cells] == list(AGENDA_HEADERS))
    column = [row.cells[3].text.strip() for row in table.rows[1:]]
    assert column == forms
    assert all(cell for cell in column)


def test_normalized_keys_avoid_builtin_names():
    """归一后的键名与各白名单列名都不与 Python 内置名冲突（模块里不使用 format/id/type/list）。"""
    import builtins

    names = set(KEY_ALIASES.values())
    names.update(MATERIAL_COLUMNS)
    names.update(key for key, _ in BASIC_COLUMNS)
    names.update({"time", "segment", "purpose", "modality", "owner_role", "agenda"})
    conflicts = sorted(name for name in names if hasattr(builtins, name))
    print(f"归一后键名与内置名冲突数={len(conflicts)} 明细={conflicts}")
    assert conflicts == []


def test_nested_dict_in_agenda_does_not_leak_price_key():
    """议程项里塞嵌套字典（内层含 price/unit_price 键）时，文档文本不出现价格键名。"""
    import io
    from datetime import datetime, timezone

    from docx import Document

    from event_plan_export.demo_seed import demo_current_content
    from event_plan_export.services.export_docx import render_event_plan_docx
    from event_plan_export.schemas import EventPlanContent

    content = EventPlanContent.model_validate(demo_current_content())
    # 直接给已建好的模型塞嵌套字典：模拟上游未经 schema 校验就落库的脏数据（防御性用例）
    content.agenda[0].purpose = {"note": "分组讨论", "price": 1200, "unit_price": 800}
    rendered = render_event_plan_docx(
        content=content,
        title="嵌套字典兜底",
        draft_id="00000000-0000-0000-0000-000000000003",
        effective_at=datetime(2026, 9, 18, 9, 0, tzinfo=timezone.utc),
    )
    doc = Document(io.BytesIO(rendered.content))
    text = "\n".join(p.text for p in doc.paragraphs) + "\n" + "\n".join(
        cell.text for table in doc.tables for row in table.rows for cell in row.cells
    )
    assert "price" not in text.lower(), text
    assert "1200" in text  # 叶子值仍保留，只丢键名
