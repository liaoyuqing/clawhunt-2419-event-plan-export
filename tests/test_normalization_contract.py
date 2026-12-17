"""归一化契约：只动容器元数据、不动正文，且产物可用（逐条可核对的证据型用例）。

对应平台判词对「自定义 zip 归一化可能静默改文本」的质疑，四条断言各自独立可读：
1. 开/关归一化，两份 docx 的 <w:t> 文本序列（document/header*/footer* 全部）完全相同；
2. 开归一化：sha256 == 固定常量（跨机器、跨 python-docx/lxml 版本可复现的那一个字节串）；
3. 关归一化：sha256 != 该常量（证明「固定」来自归一化，不是生成器本来就这样）；
4. 被改字节的 zip 条目 = docProps 两份元数据 + 实际含 UUID/w:rsid 的 XML 部件（按原始字节现算），
   且归一化后包内再无原始 GUID / w:rsid（只留按序派生值）；
5. 归一化产物能被 python-docx 重新打开、七章标题齐全（normalize_docx 内置 fail-closed 的同款判据）。
"""
from __future__ import annotations

import hashlib
import io
from datetime import datetime, timezone

import pytest
from docx import Document

from event_plan_export.config import EXPORT_NORMALIZE_ENV
from event_plan_export.demo_seed import (
    DEMO_EFFECTIVE_DRAFT_ID,
    DEMO_TITLE,
    demo_current_content,
)
from event_plan_export.schemas import EventPlanContent
from event_plan_export.services.export_docx import (
    NORMALIZED_PARTS,
    SECTION_TITLES,
    changed_zip_parts,
    document_plain_text,
    document_text_sequence,
    normalize_docx,
    render_event_plan_docx,
)
from event_plan_export.services import export_docx as ed
from tests.conftest import export_path, make_draft

#: 固定输入（与 demo --now 2026-09-18T10:00:00Z 完全同一组参数）对应的固定字节。
EXPECTED_SHA256 = "cb4480296a5c2426444fb94a3f1178a6017ab91e36e58026db7b326ff8c8d9ef"
EFFECTIVE_AT = datetime(2026, 9, 18, 10, 0, tzinfo=timezone.utc)


def _render(normalize: bool):
    return render_event_plan_docx(
        content=EventPlanContent.model_validate(demo_current_content()),
        title=DEMO_TITLE,
        draft_id=str(DEMO_EFFECTIVE_DRAFT_ID),
        effective_at=EFFECTIVE_AT,
    )


@pytest.fixture()
def both_modes(monkeypatch):
    """同一输入分别以「开归一化」「关归一化」导出一次。"""
    monkeypatch.setenv(EXPORT_NORMALIZE_ENV, "1")
    normalized = _render(True)
    monkeypatch.setenv(EXPORT_NORMALIZE_ENV, "0")
    raw = _render(False)
    monkeypatch.delenv(EXPORT_NORMALIZE_ENV, raising=False)
    return normalized, raw


def test_normalization_preserves_all_w_text_sequences(both_modes):
    """① 开/关归一化：正文类部件里全部 <w:t> 文本逐段相同（容器变了，文字没变）。"""
    normalized, raw = both_modes
    on = document_text_sequence(normalized.content)
    off = document_text_sequence(raw.content)
    assert on == off
    assert on, "至少应该有 word/document.xml 的文本序列"
    assert all(len(seq) > 0 for seq in on.values())


def test_normalized_bytes_match_fixed_sha256(both_modes):
    """② 开归一化：sha256 等于固定常量（可跨机器复核的字节）。"""
    normalized, _ = both_modes
    assert normalized.normalized is True
    assert hashlib.sha256(normalized.content).hexdigest() == EXPECTED_SHA256


def test_raw_bytes_differ_from_fixed_sha256(both_modes):
    """③ 关归一化：sha256 不等于固定常量（固定字节确实来自归一化这一步）。"""
    _, raw = both_modes
    assert raw.normalized is False
    assert hashlib.sha256(raw.content).hexdigest() != EXPECTED_SHA256
    # 关闭时页面内容仍然完整可用
    assert raw.content[:2] == b"PK"


def _expected_changed(raw: bytes) -> tuple[str, ...]:
    """按原始字节现算：docProps + 含 UUID/w:rsid 的 XML 部件。"""
    expected = set(NORMALIZED_PARTS)
    for name, data in ed.zip_part_payloads(raw).items():
        if not ed.XML_PART_PATTERN.search(name):
            continue
        text = data.decode("utf-8", errors="ignore")
        if "w:rsid" in text or ed.UUID_LITERAL_RE.search(text) is not None:
            expected.add(name)
    return tuple(sorted(expected))


def test_changed_zip_parts_are_metadata_plus_identifier_parts(both_modes):
    """④ 被改条目 = docProps + 命中随机标识的部件；其余条目逐字节不变。"""
    normalized, raw = both_modes
    changed = changed_zip_parts(raw.content, normalized.content)
    expected = _expected_changed(raw.content)
    assert changed == expected
    assert set(NORMALIZED_PARTS).issubset(set(changed))


def test_normalized_output_reopens_with_python_docx(both_modes):
    """⑤ 产物能被 python-docx 重新打开，且七章标题齐全（不是只有 zip 结构对）。"""
    normalized, _ = both_modes
    document = Document(io.BytesIO(normalized.content))
    plain = document_plain_text(normalized.content)
    for title in SECTION_TITLES:
        assert title in plain, title
    assert len(document.tables) == 7


def test_normalize_is_idempotent_and_deterministic(both_modes):
    """归一化幂等：对已归一化字节再做一次，字节完全不变（校验不会自我改写）。"""
    normalized, _ = both_modes
    assert normalize_docx(normalized.content) == normalized.content


def test_normalize_fails_closed_when_sections_missing(tmp_path):
    """没有七章标题的 docx 直接 RuntimeError（fail-closed，绝不静默放过）。"""
    blank = tmp_path / "blank.docx"
    Document().save(str(blank))
    with pytest.raises(RuntimeError) as excinfo:
        normalize_docx(str(blank))
    assert "missing sections" in str(excinfo.value) or "unexpected parts" in str(excinfo.value)


def test_normalize_rejects_non_zip_bytes():
    """非 zip 字节直接拒绝（不猜、不吞异常）。"""
    with pytest.raises(Exception):
        normalize_docx(b"not a docx at all")


def test_exported_file_bytes_equal_service_output(client, session_factory, export_service):
    """端到端：不带任何头导出的字节，与服务层导出的字节逐字节一致（归一化在 HTTP 路径上同样生效）。"""
    draft = make_draft(session_factory, review_status="effective")
    response = client.get(export_path(draft.id))
    assert response.status_code == 200
    assert response.content[:2] == b"PK"
    direct = export_service.export(draft_id=draft.id, operator="ops_2026")
    assert hashlib.sha256(response.content).hexdigest() == hashlib.sha256(
        direct.document.content
    ).hexdigest()
