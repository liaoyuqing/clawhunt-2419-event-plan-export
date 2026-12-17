"""AC3 价格口径的两层分工：物料清单**结构上**没有价格列，文本层只在物料表内做兜底。

题面要求的是「物料清单不出现含 价格/单价/金额 字样的列」，不是「全文抹掉这些词」：
  - 结构层（硬保证）：物料行只按 MATERIAL_COLUMNS 白名单取值，任何价格键（含中文/空格/全角变体、
    unit_price/total_amount）在进入渲染前就被丢掉，因此**不可能**生成价格列；
  - 文本层（纵深防御）：物料表单元格里仍出现的连续价格词替换为占位串；
  - 其他章节（议程「目的/形式」、风险「应对措施」、标题…）按原文渲染，**不改写**：
    这些价格词是草稿正文，涂改会改变原意。
  - 结构层口径覆盖**全部表格的列名**：任何列表表（>=3 列）的表头含价格词都 fail-closed
    （先验列名、再验物料表表内单元格）。
"""
from __future__ import annotations

import io
from datetime import datetime, timezone

import pytest
from docx import Document
from fastapi.testclient import TestClient

from event_plan_export.demo_seed import DEMO_TITLE, demo_current_content
from event_plan_export.schemas import EventPlanContent
from event_plan_export.services.export_docx import (
    AGENDA_HEADERS,
    MATERIAL_COLUMNS,
    MATERIAL_HEADERS,
    PRICE_REDACTION,
    PRICE_TOKENS,
    RISK_HEADERS,
    assert_no_price_words,
    document_plain_text,
    material_rows,
    materials_price_hits,
    render_event_plan_docx,
    table_header_price_hits,
)
from tests.conftest import export_path, make_app, make_draft, wire_app

#: 固定生效时间与导出时刻：字节与断言都不依赖运行时刻
EFFECTIVE_AT = datetime(2026, 9, 18, 9, 0, tzinfo=timezone.utc)
EXPORTED_AT = datetime(2026, 9, 18, 10, 0, tzinfo=timezone.utc)

#: 议程「目的」「形式」与风险「风险」里的价格词：这些是正文，必须原样保留
AGENDA_PURPOSE_TEXT = "价格谈判环节：先谈单价再谈总价"
AGENDA_MODALITY_TEXT = "按金额分档报价"
RISK_TEXT = "金额超支风险，需提前锁价"


def _render(content: EventPlanContent) -> bytes:
    rendered = render_event_plan_docx(
        content=content,
        title=DEMO_TITLE,
        draft_id="00000000-0000-4000-8000-000000000001",
        effective_at=EFFECTIVE_AT,
        template_path=None,
        tz="Asia/Shanghai",
        exported_at=EXPORTED_AT,
    )
    return rendered.content


def _dirty_agenda_data() -> dict:
    data = demo_current_content()
    data["agenda"][0]["purpose"] = AGENDA_PURPOSE_TEXT
    data["agenda"][0]["modality"] = AGENDA_MODALITY_TEXT
    data["risks"][0]["risk"] = RISK_TEXT
    return data


def _dirty_agenda_content() -> EventPlanContent:
    return EventPlanContent.model_validate(_dirty_agenda_data())


def _material_table(document: Document):
    for table in document.tables:
        head = [cell.text.strip() for cell in table.rows[0].cells]
        if head == list(MATERIAL_HEADERS):
            return table
    raise AssertionError("未找到物料清单表")


def test_agenda_and_risk_price_words_are_preserved_verbatim():
    """反向用例①：议程目的/形式与风险描述里的价格词原样保留（不被改写、不被替换成占位串）。"""
    payload = _render(_dirty_agenda_content())
    plain = document_plain_text(payload)

    for kept in (AGENDA_PURPOSE_TEXT, AGENDA_MODALITY_TEXT, RISK_TEXT):
        assert kept in plain, kept
    # 该保留的地方出现价格词，但物料表仍然干净；导出没有因此失败
    assert materials_price_hits(payload) == {"header": 0, "cells": 0}
    assert_no_price_words(payload)  # 不抛异常 = 后置检查确实只看物料表


def test_material_price_words_are_masked_in_materials_table_only():
    """物料名称里有价格词：物料表内被替换为占位串，其他章节完全不受影响。"""
    data = _dirty_agenda_data()
    data["materials"][0]["name"] = "单价 120 元/人的茶歇"
    payload = _render(EventPlanContent.model_validate(data))

    document = Document(io.BytesIO(payload))
    table = _material_table(document)
    cells = [cell.text for row in table.rows for cell in row.cells]
    assert any(PRICE_REDACTION in text for text in cells)
    assert not any(token in text for text in cells for token in PRICE_TOKENS)

    plain = document_plain_text(payload)
    assert AGENDA_PURPOSE_TEXT in plain  # 同一份文档里议程仍保留原文
    assert materials_price_hits(payload) == {"header": 0, "cells": 0}


def test_materials_header_is_fixed_and_no_table_has_price_column():
    """结构层：物料表列逐字等于 名称/数量/负责角色，任何表的表头都不含价格词。"""
    payload = _render(_dirty_agenda_content())
    document = Document(io.BytesIO(payload))

    headers = [[cell.text.strip() for cell in table.rows[0].cells] for table in document.tables]
    assert list(MATERIAL_HEADERS) in headers
    assert list(AGENDA_HEADERS) in headers
    assert list(RISK_HEADERS) in headers
    for table_headers in headers:
        for name in table_headers:
            assert not any(token in name for token in PRICE_TOKENS), name


def test_split_and_fullwidth_price_keys_are_pruned_structurally():
    """结构层反例：拆分/全角/中英混写的价格键都进不了物料行（列数恒为 3，只回计数）。"""
    item = {
        "name": "签到物料包",
        "quantity": "1 套",
        "owner_role": "行政",
        "unit_price": "1200",
        "总 价": "72000",
        "价 格": "88",
        "单　价": "66",  # 全角空格
        "ＰＲＩＣＥ": "9",  # 全角字母
    }
    rows, pruned = material_rows([item])
    row = rows[0]
    assert len(row) == len(MATERIAL_COLUMNS) == 3
    assert row == ["签到物料包", "1 套", "行政"]
    assert pruned == 5, pruned  # unit_price / 总 价 / 价 格 / 单　价 / ＰＲＩＣＥ

    # 落到文档上同样只有三列，且没有任何键名或价格数值漏进表里
    data = demo_current_content()
    data["materials"][0].update(item)
    payload = _render(EventPlanContent.model_validate(data))
    table = _material_table(Document(io.BytesIO(payload)))
    table_text = "".join(cell.text for r in table.rows for cell in r.cells)
    assert len(table.columns) == 3
    for leaked in ("unit_price", "总 价", "价 格", "单　价", "ＰＲＩＣＥ", "1200", "72000"):
        assert leaked not in table_text, leaked


def test_split_form_text_in_materials_cell_is_just_text_not_a_column():
    """拆词文本（「价 格」）只作为物料名称的普通文本存在；它不会变成列，也不被当成价格词。"""
    data = demo_current_content()
    data["materials"][0]["name"] = "价 格 标签打印纸"
    payload = _render(EventPlanContent.model_validate(data))
    document = Document(io.BytesIO(payload))
    table = _material_table(document)

    assert [cell.text for cell in table.rows[0].cells] == list(MATERIAL_HEADERS)
    assert len(table.columns) == 3
    # 文本层只挡连续价格词；拆开的两个字符是普通正文，按原文保留
    assert "价 格 标签打印纸" in table.rows[1].cells[0].text
    assert_no_price_words(payload)  # 结构上仍是三列，后置检查通过


def test_tampered_materials_cell_fails_post_check():
    """后置检查不是摆设：绕过渲染直接往物料表写「单价」，必须 RuntimeError。"""
    payload = _render(EventPlanContent.model_validate(demo_current_content()))
    document = Document(io.BytesIO(payload))
    table = _material_table(document)
    table.rows[1].cells[0].text = "单价 1200 元"
    tampered = io.BytesIO()
    document.save(tampered)

    with pytest.raises(RuntimeError, match="materials table still contains price words"):
        assert_no_price_words(tampered.getvalue())


def test_control_group_without_price_words_is_untouched():
    """对照组：不含价格词的文本原样保留，且全程不出现占位串。"""
    data = demo_current_content()
    data["materials"][0]["name"] = "横幅与指引牌"
    data["agenda"][0]["purpose"] = "签到与自由交流"
    data["risks"][0]["countermeasure"] = "提前一天彩排并留备份设备"
    payload = _render(EventPlanContent.model_validate(data))
    plain = document_plain_text(payload)

    for kept in ("横幅与指引牌", "签到与自由交流", "提前一天彩排并留备份设备"):
        assert kept in plain, kept
    assert PRICE_REDACTION not in plain
    assert materials_price_hits(payload) == {"header": 0, "cells": 0}


def test_table_header_price_hits_is_zero_for_clean_export():
    """列白名单校验的正向：正常导出里所有列表表的表头都不含价格词。"""
    payload = _render(EventPlanContent.model_validate(demo_current_content()))
    assert table_header_price_hits(payload) == {}


def test_any_table_header_with_price_word_fails_export_and_writes_no_audit(
    monkeypatch, session_factory, audit_rows
):
    """列白名单校验扩展到全部表格：任一表头含价格词 -> RuntimeError 且审计零新增。"""
    from event_plan_export.services import export_docx as ed

    # 让「二、议程表」的表头出现价格词（模拟模板/配置被改成带价格列的形态）
    monkeypatch.setattr(
        ed, "AGENDA_HEADERS", ("时间", "环节", "金额", "形式", "负责角色")
    )
    app = wire_app(make_app("sqlite+pysqlite:///:memory:"), session_factory)
    draft = make_draft(session_factory, review_status="effective")
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        with pytest.raises(RuntimeError, match="table header contains price words"):
            client.get(export_path(draft.id))

    # 渲染阶段就 fail-closed：审计行一条都不写
    assert audit_rows() == []
