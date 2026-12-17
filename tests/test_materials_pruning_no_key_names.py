"""预检 #47 critic:safety：物料裁剪只留聚合计数，键名与价格数值都不外泄。

对应 DISPATCH-2419i 的五项断言：
1. docx 物料表列名集合 == 固定列（名称/数量/负责角色）；
2. 响应头 X-Export-Pruned-Fields 的值只能是数字；
3. 审计 remark 形状 ^materials_pruned=\\d+$；
4. 全库审计 remark 不含 price/单价/金额/unit_price/amount 任何键名；
5. 导出响应体不含种子里塞入的价格数值。
"""
from __future__ import annotations

import io
import json
import re
import uuid
import zipfile

from docx import Document

from event_plan_export.demo_seed import demo_current_content
from event_plan_export.models import EventPlanExportAudit
from event_plan_export.services.export_docx import MATERIAL_COLUMNS, MATERIAL_HEADERS
from tests.conftest import export_get, make_draft

#: 塞进价格字段的哨兵值：不出现在导出件里，才证明价格数值没有透传
PRICE_SENTINEL = "987654321"

#: 键名形态只要出现在审计 remark / 响应头 / 正文里就算泄漏
KEY_NAME_TOKENS = ("price", "单价", "金额", "unit_price", "amount", "total_amount", "materials[")


def _priced_content() -> dict:
    """demo 内容深拷贝后给每条物料塞满价格键：unit_price/单价/amount/total_amount/金额。"""
    content = json.loads(json.dumps(demo_current_content(), ensure_ascii=False))
    for item in content["materials"]:
        item["unit_price"] = PRICE_SENTINEL
        item["单价"] = PRICE_SENTINEL
        item["amount"] = PRICE_SENTINEL
        item["total_amount"] = PRICE_SENTINEL
        item["金额"] = PRICE_SENTINEL
    return content


def _audit_row_for(session_factory, response):
    audit_id = uuid.UUID(response.headers["X-Export-Audit-Id"])
    with session_factory() as session:
        return session.get(EventPlanExportAudit, audit_id)


def test_material_table_header_is_the_fixed_columns(session_factory, client):
    """① 灌满价格键后，docx 物料表列名仍是固定列，且没有多余列。"""
    draft = make_draft(session_factory, content=_priced_content())
    response = export_get(client, draft.id)
    assert response.status_code == 200
    doc = Document(io.BytesIO(response.content))

    headers = [[cell.text.strip() for cell in table.rows[0].cells] for table in doc.tables]
    material_tables = [
        table
        for table in doc.tables
        if [cell.text.strip() for cell in table.rows[0].cells] == list(MATERIAL_HEADERS)
    ]
    assert len(material_tables) == 1, headers
    assert len(MATERIAL_COLUMNS) == 3
    for row in material_tables[0].rows:
        assert len(row.cells) == len(MATERIAL_COLUMNS)
    for header in headers:
        for name in header:
            assert name not in KEY_NAME_TOKENS, name
    for token in ("单价", "金额", "价格"):
        assert not any(token in str(header) for header in headers), token


def test_pruned_header_value_is_pure_digits(session_factory, client):
    """② 响应头只回数字，旧头（带键名明细）彻底消失，任何响应头都不含键名。"""
    draft = make_draft(session_factory, content=_priced_content())
    response = export_get(client, draft.id)
    assert response.status_code == 200

    value = response.headers["X-Export-Pruned-Fields"]
    assert re.fullmatch(r"\d+", value), value
    assert int(value) == 12, value
    assert "X-Export-Dropped-Price-Fields" not in response.headers
    for header_name, header_value in response.headers.items():
        for token in KEY_NAME_TOKENS:
            assert token not in header_value, (header_name, header_value)


def test_audit_remark_shape_is_count_only(session_factory, client):
    """③ 审计 remark 只能是 materials_pruned=<n>，且与响应头同源同值。"""
    draft = make_draft(session_factory, content=_priced_content())
    response = export_get(client, draft.id)
    assert response.status_code == 200

    row = _audit_row_for(session_factory, response)
    assert row is not None
    remark = row.remark or ""
    assert re.fullmatch(r"materials_pruned=\d+", remark), remark
    assert remark == "materials_pruned=" + response.headers["X-Export-Pruned-Fields"]


def test_no_audit_remark_leaks_key_names(session_factory, client):
    """④ 成功/409/404 三种路径都会落审计：全库 remark 没有任何键名。"""
    effective = make_draft(session_factory, content=_priced_content())
    assert export_get(client, effective.id).status_code == 200
    blocked = make_draft(
        session_factory, review_status="in_review", content=_priced_content()
    )
    assert export_get(client, blocked.id).status_code == 409
    assert export_get(client, uuid.uuid4()).status_code == 404

    with session_factory() as session:
        rows = session.query(EventPlanExportAudit).all()
    assert rows
    for row in rows:
        remark = row.remark or ""
        for token in KEY_NAME_TOKENS:
            assert token not in remark, (token, remark)


def test_export_body_contains_no_price_values(session_factory, client):
    """⑤ 价格数值（哨兵）与价格键名都不在导出件里：zip 内所有 XML 与解析后的正文都查。"""
    draft = make_draft(session_factory, content=_priced_content())
    response = export_get(client, draft.id)
    assert response.status_code == 200

    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        for name in archive.namelist():
            if not name.endswith(".xml"):
                continue
            text = archive.read(name).decode("utf-8", "replace")
            assert PRICE_SENTINEL not in text, name
            for token in ("unit_price", "total_amount", "price", "单价", "金额"):
                assert token not in text, (name, token)

    doc = Document(io.BytesIO(response.content))
    body_text = "\n".join(
        [paragraph.text for paragraph in doc.paragraphs]
        + [cell.text for table in doc.tables for row in table.rows for cell in row.cells]
    )
    assert PRICE_SENTINEL not in body_text
    for token in ("price", "单价", "金额"):
        assert token not in body_text, token
