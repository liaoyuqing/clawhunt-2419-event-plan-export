"""导出文件名：白名单式清洗（只允许汉字/字母/数字与 . _ -），不是逐字符黑名单。

文件名会进 Content-Disposition 与响应头 X-Export-File-Name，必须：
  - 不含路径分隔符与 Windows 保留字符（无路径穿越、无非法名）；
  - 不含换行/控制字符/emoji（不能打断 HTTP 头）；
  - 长度有界（超长标题不能撑爆文件名）；
  - 正常中文标题按原名保留。
"""
from __future__ import annotations

from datetime import datetime, timezone
from urllib.parse import unquote

from event_plan_export.services.export_docx import (
    FILENAME_STEM_LIMIT,
    build_export_file_name,
    content_disposition,
    export_ascii_file_name,
    sanitize_file_stem,
)

EFFECTIVE = datetime(2026, 9, 18, 10, 0, tzinfo=timezone.utc)
#: 白名单：ASCII 字母数字、汉字（含扩展 A 区）、以及 . _ -
KEEP = set("0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz._-")


def _stem(name: str) -> str:
    prefix, suffix = "活动方案_", "_20260918.docx"
    assert name.startswith(prefix) and name.endswith(suffix), name
    return name[len(prefix) : -len(suffix)]


def test_illegal_chars_and_traversal_never_survive():
    """`..\\..\\etc\\passwd` 与全部 Windows 保留字符 → 只剩安全字符，且无 `..` 前缀。"""
    stem = _stem(build_export_file_name("..\\..\\etc\\passwd", EFFECTIVE))
    assert stem == "etc_passwd", stem  # 首尾的点/下划线被剥掉
    assert ".." not in stem

    for bad in '\\/:*?"<>|':
        name = build_export_file_name("方案" + bad + "A", EFFECTIVE)
        assert bad not in name, (bad, name)
        assert _stem(name) == "方案_A", name


def test_control_chars_and_newlines_cannot_break_headers():
    """换行/制表/C0 控制字符与 emoji 一律换成下划线，文件名保持单行。"""
    stem = _stem(build_export_file_name("季度复盘\n第二行\t🚀", EFFECTIVE))
    assert stem == "季度复盘_第二行", stem
    assert "\n" not in stem and "\t" not in stem
    assert all(ch in KEEP or "\u3400" <= ch <= "\u9fff" for ch in stem), stem


def test_long_title_is_bounded():
    """超长标题截到 FILENAME_STEM_LIMIT 个字符，文件名总长可控。"""
    title = "超长标题" * 200
    stem = _stem(build_export_file_name(title, EFFECTIVE))
    assert len(stem) <= FILENAME_STEM_LIMIT
    assert len(build_export_file_name(title, EFFECTIVE)) <= FILENAME_STEM_LIMIT + 30


def test_normal_chinese_title_is_kept_as_is():
    """白名单不误伤正常中文标题。"""
    assert build_export_file_name("会员企业产业对接沙龙", EFFECTIVE) == (
        "活动方案_会员企业产业对接沙龙_20260918.docx"
    )
    assert sanitize_file_stem("会员企业产业对接沙龙（第二期）") == "会员企业产业对接沙龙_第二期"


def test_content_disposition_canonical_name_is_percent_encoded_and_safe():
    """filename* 的百分号编码解回来后仍是安全名；filename 参数是纯 ASCII 兜底。"""
    ascii_name = export_ascii_file_name(EFFECTIVE)
    assert ascii_name == "event-plan-20260918.docx"
    canonical = build_export_file_name('a/b:c*?"', EFFECTIVE)
    disposition = content_disposition(ascii_name, canonical)
    assert disposition.startswith('attachment; filename="event-plan-20260918.docx"')
    encoded = disposition.split("filename*=UTF-8''", 1)[1]
    assert encoded.isascii()
    decoded = unquote(encoded)
    assert decoded == canonical
    assert "/" not in decoded and ":" not in decoded
    assert "\n" not in decoded and "\r" not in decoded
