"""归一化只改容器/标识不改内容：正文文本逐段不变、可关闭、且只改元数据与命中随机标识的部件。

对应平台判词「导出前静默改写 zip 与 XML 元数据」。这里把归一化的边界钉成可测量的事实：
    - 归一化前后 word/document.xml、word/header1.xml、word/footer1.xml 的全部 <w:t> 文本逐段相同；
    - 被改字节的条目恰好是 docProps 两份元数据 + 实际含 UUID/w:rsid 的 XML 部件（按原始字节现算）；
    - 归一化是可选开关（APP_EXPORT_NORMALIZE=0 时直接返回生成器原始字节）；
    - 一旦归一化会动到正文文本，normalize_docx 直接抛 RuntimeError（fail-closed）。
"""
from __future__ import annotations

import hashlib
import zipfile
from datetime import datetime, timezone
from io import BytesIO

import pytest

from event_plan_export.demo_seed import demo_current_content
from event_plan_export.schemas import EventPlanContent
from event_plan_export.services import export_docx as ed

TITLE = "会员企业产业对接沙龙"
DRAFT_ID = "6f1c2a9e-8b3d-4c1a-9f2e-7a5d3c1b0e44"
FIXED_NOW = datetime(2026, 9, 18, 10, 0, 0, tzinfo=timezone.utc)
EXPECTED_SHA = "cb4480296a5c2426444fb94a3f1178a6017ab91e36e58026db7b326ff8c8d9ef"
EXPECTED_BYTES = 39100
#: 正文文本部件（模板里各只有一份）
TEXT_PARTS = ("word/document.xml", "word/footer1.xml", "word/header1.xml")


def _expected_changed(raw: bytes) -> tuple[str, ...]:
    """按原始字节现算「归一化应当命中」的条目集：docProps + 含 UUID/w:rsid 的 XML 部件。"""
    expected = set(ed.NORMALIZED_PARTS)
    for name, data in ed.zip_part_payloads(raw).items():
        if not ed.XML_PART_PATTERN.search(name):
            continue
        text = data.decode("utf-8", errors="ignore")
        if "w:rsid" in text or ed.UUID_LITERAL_RE.search(text) is not None:
            expected.add(name)
    return tuple(sorted(expected))


def _render():
    """按固定参数导出一次；归一化开关由调用方用 monkeypatch 控制。"""
    return ed.render_event_plan_docx(
        content=EventPlanContent.model_validate(demo_current_content()),
        title=TITLE,
        draft_id=DRAFT_ID,
        effective_at=FIXED_NOW,
    )


def _zip_dates(payload: bytes) -> set[tuple[int, int, int, int, int, int]]:
    with zipfile.ZipFile(BytesIO(payload)) as archive:
        return {info.date_time for info in archive.infolist()}


def test_normalization_preserves_all_document_text(monkeypatch):
    """归一化前后三类正文部件里的 <w:t> 文本逐段相同（含页眉页脚）。"""
    monkeypatch.setenv("APP_EXPORT_NORMALIZE", "0")
    raw = _render().content
    monkeypatch.setenv("APP_EXPORT_NORMALIZE", "1")
    normalized = _render().content

    before = ed.document_text_sequence(raw)
    after = ed.document_text_sequence(normalized)
    assert sorted(before) == sorted(TEXT_PARTS)
    assert before == after
    # 正文本身非空：确认取到的确实是文本而不是空序列
    assert before["word/document.xml"]
    assert any("内部执行版" in text for text in before["word/header1.xml"])


def test_normalization_changes_only_metadata_parts(monkeypatch):
    """被改字节的条目 = docProps + 命中随机标识的 XML 部件；其余条目逐字节不变。"""
    monkeypatch.setenv("APP_EXPORT_NORMALIZE", "0")
    raw = _render().content
    normalized = ed.normalize_docx(raw)

    expected = _expected_changed(raw)
    assert set(ed.NORMALIZED_PARTS).issubset(set(expected))
    assert ed.changed_zip_parts(raw, normalized) == expected
    before = ed.zip_part_payloads(raw)
    after = ed.zip_part_payloads(normalized)
    assert set(before) == set(after)
    for name in before:
        if name not in expected:
            assert before[name] == after[name], name


def test_normalized_package_has_no_uuid_or_rsid_left(monkeypatch):
    """归一化产物里不再有 GUID 字面量（除按序派生值）与 w:rsid；文档仍可打开。"""
    monkeypatch.setenv("APP_EXPORT_NORMALIZE", "0")
    raw = _render().content
    normalized = ed.normalize_docx(raw)

    for name, data in ed.zip_part_payloads(normalized).items():
        if not ed.XML_PART_PATTERN.search(name):
            continue
        text = data.decode("utf-8", errors="ignore")
        assert "w:rsid" not in text, name
        for ordinal, match in enumerate(ed.UUID_LITERAL_RE.finditer(text)):
            assert match.group(0).upper() == ed._uuid_for(name, ordinal), name
    # 标识被改写，但正文与结构不受影响
    assert ed.document_text_sequence(normalized) == ed.document_text_sequence(raw)


def test_two_consecutive_exports_are_byte_identical(monkeypatch):
    """同一草稿连续两次导出（同进程）：sha256 完全相同（字节级，不只是文本相同）。"""
    monkeypatch.delenv("APP_EXPORT_NORMALIZE", raising=False)
    first = _render().content
    second = _render().content
    assert first == second
    assert hashlib.sha256(first).hexdigest() == hashlib.sha256(second).hexdigest()


def test_normalization_fixes_zip_timestamps(monkeypatch):
    """归一化后每个 zip 条目的时间戳都是固定值，条目按名排序。"""
    monkeypatch.setenv("APP_EXPORT_NORMALIZE", "0")
    raw = _render().content
    normalized = ed.normalize_docx(raw)

    assert _zip_dates(normalized) == {ed.DOCX_FIXED_ZIP_DATE}
    with zipfile.ZipFile(BytesIO(normalized)) as archive:
        names = archive.namelist()
    assert names == sorted(names)


def test_normalize_refuses_to_change_document_text(monkeypatch):
    """fail-closed：一旦归一化会改到正文文本，normalize_docx 抛 RuntimeError 而不是静默改写。"""
    monkeypatch.setenv("APP_EXPORT_NORMALIZE", "0")
    raw = _render().content
    original = ed._normalized_part

    def _sabotaged(name: str, data: bytes) -> bytes:
        if name == "word/document.xml":
            return data.replace(b"<w:t>", b"<w:t>x", 1)
        return original(name, data)

    monkeypatch.setattr(ed, "_normalized_part", _sabotaged)
    with pytest.raises(RuntimeError) as excinfo:
        ed.normalize_docx(raw)
    assert "document text" in str(excinfo.value)
    assert "word/document.xml" in str(excinfo.value)


def test_switch_off_returns_raw_generator_bytes(monkeypatch):
    """APP_EXPORT_NORMALIZE=0：返回生成器原始字节（sha 不等于固定常量，normalized=False）。"""
    monkeypatch.setenv("APP_EXPORT_NORMALIZE", "0")
    rendered = _render()
    assert rendered.normalized is False
    assert rendered.content[:2] == b"PK"
    digest = hashlib.sha256(rendered.content).hexdigest()
    assert digest != EXPECTED_SHA
    # 原始字节的正文文本与归一化后的完全一致
    assert ed.document_text_sequence(rendered.content) == ed.document_text_sequence(
        ed.normalize_docx(rendered.content)
    )


def test_switch_on_by_default_matches_pinned_sha(monkeypatch):
    """默认（不设开关）= 归一化开启，字节等于样例的固定 sha256。"""
    monkeypatch.delenv("APP_EXPORT_NORMALIZE", raising=False)
    rendered = _render()
    assert rendered.normalized is True
    assert len(rendered.content) == EXPECTED_BYTES
    assert hashlib.sha256(rendered.content).hexdigest() == EXPECTED_SHA
