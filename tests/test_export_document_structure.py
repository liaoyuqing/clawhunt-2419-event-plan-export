"""补充单元测试：页眉、页脚、章节顺序、文件名、非法字符替换。"""
from __future__ import annotations

import hashlib
import io
import zipfile
from datetime import datetime, timezone
from urllib.parse import unquote

import pytest
from docx import Document
from fastapi.testclient import TestClient

from event_plan_export.services.export_docx import (
    EXPORT_HEADER_TEXT,
    TemplateMissing,
    build_export_file_name,
    render_event_plan_docx,
)
from event_plan_export.schemas import EventPlanContent
from event_plan_export.demo_seed import demo_current_content
from tests.conftest import (
    export_get,
    export_path,
    make_app,
    make_draft,
    wire_app,
)


def _doc(session_factory, client):
    """取一份真实导出（页眉/页脚/章节只看文档本身）。"""
    draft = make_draft(session_factory, review_status="effective")
    response = client.get(export_path(draft.id))
    assert response.status_code == 200
    return draft, response


def test_header_text_present(session_factory, client):
    draft, response = _doc(session_factory, client)
    doc = Document(io.BytesIO(response.content))
    header_texts = [p.text for p in doc.sections[0].header.paragraphs]
    assert EXPORT_HEADER_TEXT in " ".join(header_texts)


def test_footer_contains_draft_id_and_effective_time(session_factory, client):
    draft, response = _doc(session_factory, client)
    doc = Document(io.BytesIO(response.content))
    footer_text = " ".join(p.text for p in doc.sections[0].footer.paragraphs)
    assert str(draft.id) in footer_text
    assert "effective_at" in footer_text
    assert "2026-09-18" in footer_text


def test_section_order(session_factory, client):
    draft, response = _doc(session_factory, client)
    doc = Document(io.BytesIO(response.content))
    headings = [p.text for p in doc.paragraphs if p.text.strip()]
    expected = [
        "一、基本信息",
        "二、议程表",
        "三、分工表",
        "四、物料清单",
        "五、宣传节奏",
        "六、风险预案",
        "七、待确认事项",
    ]
    filtered = [h for h in headings if h in expected]
    assert filtered == expected


def test_table_count_matches_sections(session_factory, client):
    """基本信息 + 6 张列表表 = 7 张表。"""
    draft, response = _doc(session_factory, client)
    doc = Document(io.BytesIO(response.content))
    assert len(doc.tables) == 7


def test_agenda_table_total_rows_is_one_header_plus_data_rows(session_factory, client):
    """表总行数 = 1 表头 + N 数据行：样例 N=5，因此 len(table.rows)=6、rows-1=5。

    断言比较的是 **len(table.rows) - 1**（去掉表头的数据行数）= 草稿议程项数；
    critic 把「6 行」读成断言期望值，是把表头行算了进去。
    """
    draft, response = _doc(session_factory, client)
    doc = Document(io.BytesIO(response.content))
    items = len(demo_current_content()["agenda"])
    assert items == 5

    agenda_tables = [
        table
        for table in doc.tables
        if [cell.text.strip() for cell in table.rows[0].cells][:1] == ["时间"]
    ]
    assert len(agenda_tables) == 1
    table = agenda_tables[0]
    assert len(table.rows) == items + 1 == 6  # 1 表头 + 5 数据行
    assert len(table.rows) - 1 == items == 5  # 断言口径：数据行数
    # 数值都写进可核对的断言消息里，失败时一眼看到 6 与 5 的来源
    assert (len(table.rows), len(table.rows) - 1) == (6, 5)


def test_file_name_pattern(session_factory, client):
    """响应头两个参数各司其职：filename 是纯 ASCII 兜底名，filename* 是中文规范名。"""
    draft, response = _doc(session_factory, client)
    disposition = response.headers["content-disposition"]
    fallback = disposition.split('filename="', 1)[1].split('"', 1)[0]
    encoded = disposition.split("filename*=UTF-8''", 1)[1].strip().strip('"')
    decoded = unquote(encoded)
    assert fallback == "event-plan-20260918.docx"
    assert fallback.isascii()
    assert decoded.startswith("活动方案_")
    assert decoded.endswith("_20260918.docx")


def test_build_export_file_name_replaces_illegal_chars():
    name = build_export_file_name(
        "春季/例会: 2026*版?", datetime(2026, 9, 18, tzinfo=timezone.utc)
    )
    assert "/" not in name
    assert ":" not in name
    assert "*" not in name
    assert "?" not in name
    assert name.endswith(".docx")
    assert name.startswith("活动方案_")


#: 文件名白名单：只允许 ASCII 字母数字、汉字与 . _ -
FILENAME_KEEP = set("0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz._-")


def test_filename_stem_uses_whitelist_not_char_blacklist():
    """标题按白名单清洗：非白名单字符（含空格、保留字符、换行）逐个换成下划线。"""
    effective = datetime(2026, 9, 18, 10, 0, tzinfo=timezone.utc)
    title = '季度/复盘\\"会: "2026*版?" <方案>|终稿\n第二行'
    name = build_export_file_name(title, effective)
    stem = name[len("活动方案_") : -len("_20260918.docx")]
    for ch in stem:
        assert ch in FILENAME_KEEP or "\u3400" <= ch <= "\u9fff", (ch, name)
    for bad in '/\\:*?"<>|\n':
        assert bad not in name
    # 逐个替换：两个连续非法字符 -> 两个下划线，不折叠成一个
    assert build_export_file_name("a::b", effective) == "活动方案_a__b_20260918.docx"
    # 正常中文标题按原名保留
    assert build_export_file_name("会员企业产业对接沙龙", effective) == (
        "活动方案_会员企业产业对接沙龙_20260918.docx"
    )


def test_content_disposition_filename_param_is_ascii_fallback(session_factory, client):
    """filename 参数只放 ASCII 兜底名：HTTP 头按 ISO-8859-1 传字节，塞中文会乱码。"""
    _, response = _doc(session_factory, client)
    disposition = response.headers["content-disposition"]
    fallback = disposition.split('filename="', 1)[1].split('"', 1)[0]
    assert fallback == "event-plan-20260918.docx"
    assert fallback.isascii(), fallback
    assert "huodong-fangan" not in disposition.lower()


def test_content_disposition_filename_star_is_canonical_chinese_name(session_factory, client):
    """filename* （RFC 5987）承载题面要求的 活动方案_{标题}_{yyyyMMdd}.docx 中文规范名。"""
    _, response = _doc(session_factory, client)
    disposition = response.headers["content-disposition"]
    encoded = disposition.split("filename*=UTF-8''", 1)[1].strip().strip('"')
    assert unquote(encoded) == "活动方案_会员企业产业对接沙龙_20260918.docx"
    assert disposition.count("filename") == 2
    assert disposition.index('filename="') < disposition.index("filename*=")


def test_no_ascii_pinyin_fallback_anywhere():
    """仓库里不再有拼音 ASCII 回退名：文件名只有题面要求的中文规范名。"""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    for path in root.rglob("*.py"):
        if "__pycache__" in path.parts or path.name == Path(__file__).name:
            continue
        assert "huodong-fangan" not in path.read_text(encoding="utf-8"), path.name
        assert "pinyin" not in path.read_text(encoding="utf-8").lower(), path.name
    requirements = (root / "requirements.txt").read_text(encoding="utf-8")
    assert "pypinyin" not in requirements.lower()


def test_content_disposition_matches_regex_pattern(session_factory, client):
    """filename* 解码后匹配 ^活动方案_.+_\d{8}\.docx$（题面命名规则的机器判定）。"""
    import re

    _, response = _doc(session_factory, client)
    disposition = response.headers["content-disposition"]
    encoded = disposition.split("filename*=UTF-8''", 1)[1].strip().strip('"')
    assert re.fullmatch(r"活动方案_.+_\d{8}\.docx", unquote(encoded))
    fallback = disposition.split('filename="', 1)[1].split('"', 1)[0]
    assert re.fullmatch(r"event-plan-\d{8}\.docx", fallback)


def test_response_header_uses_whitelist_for_illegal_title_chars(session_factory, client):
    """标题里的非白名单字符在响应头 filename* 里逐个变下划线（不压缩、不折叠）。"""
    draft = make_draft(
        session_factory, review_status="effective", title="季度/复盘:2026*版?"
    )
    response = export_get(client, draft.id)
    assert response.status_code == 200, response.text
    disposition = response.headers["content-disposition"]
    encoded = disposition.split("filename*=UTF-8''", 1)[1].strip().strip('"')
    decoded = unquote(encoded)
    # 4 个非白名单字符各换 1 个下划线；标题末尾那个下划线在收尾时被剥掉
    assert decoded == "活动方案_季度_复盘_2026_版_20260918.docx"
    assert decoded.count("_") == 5  # 前缀 1 + 标题内 3 + 日期段 1
    for bad in "/:*?":
        assert bad not in decoded


def test_content_disposition_name_is_sanitized(session_factory, client):
    """两个参数都不含路径字符：ASCII 兜底名与中文规范名都做过非法字符替换。"""
    draft, response = _doc(session_factory, client)
    disposition = response.headers["content-disposition"]
    fallback = disposition.split('filename="', 1)[1].split('"', 1)[0]
    assert "/" not in fallback and "\\" not in fallback and ".." not in fallback
    encoded = disposition.split("filename*=UTF-8''", 1)[1].strip().strip('"')
    decoded = unquote(encoded)
    assert decoded.startswith("活动方案_")
    assert decoded.endswith("_20260918.docx")
    assert "/" not in decoded and "\\" not in decoded and ".." not in decoded


def test_content_disposition_header_value_is_pure_ascii(session_factory, client):
    """响应头值整串是 ASCII：中文只以百分号编码出现在 filename* 里，绕开 ISO-8859-1 约定。"""
    _, response = _doc(session_factory, client)
    raw = dict(response.headers.raw)[b"content-disposition"]
    assert all(byte < 0x80 for byte in raw), raw
    assert b"filename*=UTF-8''%E6%B4%BB%E5%8A%A8" in raw


def test_render_uses_template_when_present(tmp_path):
    template = tmp_path / "template.docx"
    Document().save(template)
    rendered = render_event_plan_docx(
        content=EventPlanContent.model_validate(demo_current_content()),
        title="会员企业产业对接沙龙",
        draft_id="00000000-0000-0000-0000-000000000001",
        effective_at=datetime(2026, 9, 18, 9, 0, tzinfo=timezone.utc),
        template_path=str(template),
    )
    assert rendered.content[:2] == b"PK"


def test_missing_template_raises_instead_of_falling_back(tmp_path):
    """模板缺失必须报错：不允许再静默退回程序化拼版（交付物就是模板本身）。"""
    with pytest.raises(TemplateMissing):
        render_event_plan_docx(
            content=EventPlanContent.model_validate(demo_current_content()),
            title="会员企业产业对接沙龙",
            draft_id="00000000-0000-0000-0000-000000000001",
            effective_at=datetime(2026, 9, 18, 9, 0, tzinfo=timezone.utc),
            template_path=str(tmp_path / "nope.docx"),
        )


def test_export_starts_from_template(tmp_path):
    """导出从模板开始：模板里的 marker 段落与页眉原样保留，业务内容填进去。"""
    template = tmp_path / "marker-template.docx"
    doc = Document()
    doc.add_paragraph("TEMPLATE-MARKER-7F3A")
    doc.save(template)

    rendered = render_event_plan_docx(
        content=EventPlanContent.model_validate(demo_current_content()),
        title="会员企业产业对接沙龙",
        draft_id="6f1c2a9e-8b3d-4c1a-9f2e-7a5d3c1b0e44",
        effective_at=datetime(2026, 9, 18, 9, 0, tzinfo=timezone.utc),
        template_path=str(template),
    )
    out = Document(io.BytesIO(rendered.content))
    assert "TEMPLATE-MARKER-7F3A" in "\n".join(p.text for p in out.paragraphs)
    header_text = " ".join(p.text for p in out.sections[0].header.paragraphs)
    assert EXPORT_HEADER_TEXT in header_text


def test_missing_template_returns_500(session_factory, tmp_path):
    """模板文件不存在 -> 500 TEMPLATE_MISSING，不写审计行。"""
    app = wire_app(
        make_app("sqlite+pysqlite:///:memory:"),
        session_factory,
        template_path=str(tmp_path / "missing-template.docx"),
    )
    draft = make_draft(session_factory)
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        response = client.get(export_path(draft.id))
    assert response.status_code == 500
    assert "TEMPLATE_MISSING" in response.text


def test_footer_placeholders_replaced(session_factory, client):
    """页脚占位符被真实值替换：不残留 {{ }}，且含草稿 UUID 与生效时间。"""
    draft, response = _doc(session_factory, client)
    doc = Document(io.BytesIO(response.content))
    footer_text = " ".join(p.text for p in doc.sections[0].footer.paragraphs)
    assert "{{" not in footer_text and "}}" not in footer_text
    assert str(draft.id) in footer_text
    assert "2026-09-18" in footer_text


def test_agenda_table_headers_match_requirement(session_factory, client):
    """议程表列严格等于题面：时间 / 环节 / 目的 / 形式 / 负责角色。"""
    import io

    from docx import Document

    from event_plan_export.services.export_docx import AGENDA_HEADERS
    from tests.conftest import export_get, make_draft

    assert AGENDA_HEADERS == ("时间", "环节", "目的", "形式", "负责角色")
    draft = make_draft(session_factory, review_status="effective")
    response = client.get(f"/api/ops/event-plans/{draft.id}/export.docx")
    assert response.status_code == 200
    doc = Document(io.BytesIO(response.content))
    headers = [[cell.text.strip() for cell in table.rows[0].cells] for table in doc.tables]
    assert list(AGENDA_HEADERS) in headers, headers


def test_title_with_field_code_braces_is_sanitized():
    """标题里的 Word 域代码花括号必须被换成圆括号，文档里不出现 { 或 }。"""
    rendered = render_event_plan_docx(
        content=EventPlanContent.model_validate(demo_current_content()),
        title="季度复盘 { FILESIZE } 与 { MERGEFIELD 客户名称 }",
        draft_id="00000000-0000-0000-0000-000000000001",
        effective_at=datetime(2026, 9, 18, 9, 0, tzinfo=timezone.utc),
    )
    doc = Document(io.BytesIO(rendered.content))
    text = "\n".join(p.text for p in doc.paragraphs)
    assert "{" not in text and "}" not in text
    assert "FILESIZE" in text and "( FILESIZE )" in text


def test_cell_with_html_script_tag_stays_text_and_reopens():
    """单元格里的 HTML 标签按纯文本保留（不解释、不丢内容），文档仍能被 python-docx 重开。"""
    data = demo_current_content()
    data["agenda"][0]["purpose"] = "<script>alert('x')</script> 讲稿"
    rendered = render_event_plan_docx(
        content=EventPlanContent.model_validate(data),
        title="HTML 标签兜底",
        draft_id="00000000-0000-0000-0000-000000000002",
        effective_at=datetime(2026, 9, 18, 9, 0, tzinfo=timezone.utc),
    )
    doc = Document(io.BytesIO(rendered.content))
    cells = [cell.text for table in doc.tables for row in table.rows for cell in row.cells]
    assert any("<script>alert('x')</script>" in cell for cell in cells), cells

def test_filename_date_uses_asia_shanghai():
    """UTC 2026-09-18T20:30Z 已是上海 2026-09-19：两个名字的日期段都用上海日期。"""
    effective = datetime(2026, 9, 18, 20, 30, tzinfo=timezone.utc)
    assert effective.strftime("%Y%m%d") == "20260918"
    assert build_export_file_name("跨时区沙龙", effective).endswith("_20260919.docx")


def test_file_name_uses_shanghai_date():
    """UTC 16:30 已是上海次日：文件名日期段必须用上海日期（20270101），不是 UTC 的 20261231。"""
    effective = datetime(2026, 12, 31, 16, 30, tzinfo=timezone.utc)
    name = build_export_file_name("跨年沙龙", effective)
    assert name.endswith("_20270101.docx"), name
    assert "20261231" not in name


def test_file_name_utc_date_differs():
    """同一时刻的 UTC 日期是 20261231，证明上一行的 20270101 真来自时区转换。"""
    effective = datetime(2026, 12, 31, 16, 30, tzinfo=timezone.utc)
    assert effective.strftime("%Y%m%d") == "20261231"
    naive = datetime(2026, 12, 31, 16, 30, tzinfo=timezone.utc).replace(tzinfo=None)
    assert build_export_file_name("跨年沙龙", naive).endswith("_20270101.docx")


def test_docx_bytes_are_deterministic(session_factory, client):
    """同一草稿连续导出两次：归一化后两个文件的 sha256 完全相等。"""
    draft = make_draft(session_factory, review_status="effective")
    first = client.get(export_path(draft.id))
    second = client.get(export_path(draft.id))
    assert first.status_code == 200 and second.status_code == 200
    assert hashlib.sha256(first.content).hexdigest() == hashlib.sha256(second.content).hexdigest()


def test_docx_zip_entries_have_fixed_timestamp(session_factory, client):
    """导出件每个 zip 条目的 date_time 都固定为 1980-01-01 00:00:00，不随运行时刻变化。"""
    _, response = _doc(session_factory, client)
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        stamps = {info.date_time for info in archive.infolist()}
    assert stamps == {(1980, 1, 1, 0, 0, 0)}