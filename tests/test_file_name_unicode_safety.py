"""文件名 Unicode 安全：行/段分隔符、格式字符、Windows 保留名、尾点空格与长度边界。

判词要求（r56）：标题里的 U+2028 / U+2029 / U+0085 / U+202E / U+200B / U+FEFF 等不可见字符
不得原样落进 Content-Disposition；清洗按 Unicode 类别白名单（Cc/Cf/Cs/Co/Cn/Zl/Zp 一律替换），
并覆盖 Windows 保留名、首尾点空格、UTF-8 字节截断与空名回落。
"""
from __future__ import annotations

import re
import unicodedata
from urllib.parse import unquote

import pytest

from event_plan_export.services.export_docx import (
    FILENAME_FALLBACK_STEM,
    FILENAME_UTF8_BYTE_LIMIT,
    build_export_file_name,
    content_disposition,
    sanitize_file_stem,
)
from tests.conftest import export_get, make_draft


FORBIDDEN_CATEGORIES = {"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"}


def _assert_header_clean(header: str) -> None:
    """响应头整串不得含控制/格式/行段分隔字符。"""
    for char in header:
        assert ord(char) >= 0x20, repr(header)
        assert ord(char) != 0x7F, repr(header)
        assert unicodedata.category(char) not in FORBIDDEN_CATEGORIES, repr(header)


def _decoded_filename_star(header: str) -> str:
    match = re.search(r"filename\*=UTF-8''([^;]+)", header)
    assert match is not None, header
    return unquote(match.group(1))


@pytest.mark.parametrize(
    "separator",
    [
        "\u2028",  # LINE SEPARATOR
        "\u2029",  # PARAGRAPH SEPARATOR
        "\u0085",  # NEXT LINE (NEL)
        "\u202e",  # RIGHT-TO-LEFT OVERRIDE
        "\u200b",  # ZERO WIDTH SPACE
        "\ufeff",  # ZERO WIDTH NO-BREAK SPACE (BOM)
    ],
)
def test_unicode_separator_never_reaches_header_or_audit(
    separator, client, session_factory, audit_rows
):
    """六类不可见字符都被替换；导出仍 200、响应头干净、审计文件名同源。"""
    draft = make_draft(session_factory, title="季度复盘" + separator + "第二行")
    response = export_get(client, draft.id)
    assert response.status_code == 200, response.text

    header = response.headers["Content-Disposition"]
    _assert_header_clean(header)
    expected = "活动方案_季度复盘_第二行_20260918.docx"
    assert _decoded_filename_star(header) == expected
    assert separator not in unquote(response.headers["X-Export-File-Name"])
    assert separator not in header

    rows = audit_rows()
    assert len(rows) == 1
    assert rows[0].file_name == expected
    assert separator not in rows[0].file_name


@pytest.mark.parametrize("title", ["CON", "con.txt", "AUX", "NUL.tar.gz", "LPT9", "COM1"])
def test_windows_reserved_names_fall_back(title):
    """Windows 保留设备名（含带扩展名/大小写变体）一律回落固定名。"""
    assert sanitize_file_stem(title) == FILENAME_FALLBACK_STEM
    assert build_export_file_name(title, _effective()).startswith(
        "活动方案_" + FILENAME_FALLBACK_STEM + "_"
    )


def test_trailing_dots_and_spaces_are_removed():
    """首尾点/空格/分隔符被剥掉，不允许 Windows 尾点或隐藏文件形态。"""
    assert sanitize_file_stem(".. 财务报表 ..") == "财务报表"
    assert sanitize_file_stem("季度复盘. ") == "季度复盘"
    assert sanitize_file_stem("  ...  ") == FILENAME_FALLBACK_STEM


def test_pure_separators_fall_back_and_export_still_works(
    client, session_factory, audit_rows
):
    """清洗后为空 -> event_plan；导出仍 200 且写一条审计（不因命名回落失败）。"""
    draft = make_draft(session_factory, title="\u2028\u2029/// ...")
    response = export_get(client, draft.id)
    assert response.status_code == 200, response.text
    header = response.headers["Content-Disposition"]
    _assert_header_clean(header)
    expected = "活动方案_" + FILENAME_FALLBACK_STEM + "_20260918.docx"
    assert _decoded_filename_star(header) == expected
    assert audit_rows()[0].file_name == expected


def test_long_title_truncates_by_utf8_bytes_without_broken_char():
    """超长中文标题按 UTF-8 字节截断到 <=150 B，截断后仍是合法 UTF-8。"""
    stem = sanitize_file_stem("会" * 300)
    assert len(stem.encode("utf-8")) <= FILENAME_UTF8_BYTE_LIMIT
    assert stem == "会" * (FILENAME_UTF8_BYTE_LIMIT // 3)
    assert stem.encode("utf-8").decode("utf-8") == stem


def test_content_disposition_header_is_ascii_and_rfc5987_encoded():
    """filename* 用 quote(name, safe="")；整串可 ASCII 编码，无控制字符。"""
    canonical = build_export_file_name("季度复盘\u2028第二行", _effective())
    header = content_disposition("event-plan-20260918.docx", canonical)
    _assert_header_clean(header)
    header.encode("ascii")
    assert _decoded_filename_star(header) == canonical
    assert "filename=\"event-plan-20260918.docx\"" in header


def test_sanitize_keeps_normal_chinese_and_fullwidth_brackets_become_underscore():
    """正常中文保留；全角括注不属于白名单，替换为下划线（既有口径不变）。"""
    assert sanitize_file_stem("会员企业产业对接沙龙") == "会员企业产业对接沙龙"
    assert sanitize_file_stem("会员企业产业对接沙龙（第二期）") == "会员企业产业对接沙龙_第二期"


def _effective():
    from datetime import datetime, timezone

    return datetime(2026, 9, 18, 10, 0, 0, tzinfo=timezone.utc)

