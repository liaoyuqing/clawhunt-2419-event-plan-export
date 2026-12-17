"""文件名 Unicode 安全取证：10 类危险标题 -> 干净响应头 / 正确回落 / 可解码规范名。

覆盖（r56）：U+2028、U+2029、U+0085、U+202E、U+200B、U+FEFF、Windows 保留名 CON、
路径穿越 ..、尾点与尾空格、纯分隔符（清洗后为空）。末行固定 RESULT: PASS 形态。

用法：python scripts/filename_safety_check.py（调用方重定向到 evidence/filename-unicode-safety.log）
"""
from __future__ import annotations

import os
import re
import sys
import unicodedata
from datetime import datetime, timezone
from urllib.parse import unquote

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from event_plan_export.services.export_docx import (  # noqa: E402
    FILENAME_FALLBACK_STEM,
    build_export_file_name,
    content_disposition,
    sanitize_file_stem,
)

EFFECTIVE = datetime(2026, 9, 18, 10, 0, 0, tzinfo=timezone.utc)
FORBIDDEN = {"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"}

#: (用例, 标题, 期望中段)；期望 None 表示只要求回落为 FILENAME_FALLBACK_STEM。
CASES = [
    ("u2028", "季度复盘\u2028第二行", "季度复盘_第二行"),
    ("u2029", "季度复盘\u2029第二行", "季度复盘_第二行"),
    ("u0085", "季度复盘\u0085第二行", "季度复盘_第二行"),
    ("u202e", "季度复盘\u202e第二行", "季度复盘_第二行"),
    ("u200b", "季度复盘\u200b第二行", "季度复盘_第二行"),
    ("ufeff", "季度复盘\ufeff第二行", "季度复盘_第二行"),
    ("reserved_con", "CON", FILENAME_FALLBACK_STEM),
    ("dotdot", "..\\..\\etc\\passwd", "etc_passwd"),
    ("trailing", "季度复盘. ", "季度复盘"),
    ("pure_separators", "\u2028\u2029/// ...", FILENAME_FALLBACK_STEM),
]


def _clean(header: str) -> bool:
    return all(
        ord(char) >= 0x20
        and ord(char) != 0x7F
        and unicodedata.category(char) not in FORBIDDEN
        for char in header
    )


def main() -> int:
    clean_headers = 0
    fallback_ok = 0
    for name, title, expected_stem in CASES:
        stem = sanitize_file_stem(title)
        canonical = build_export_file_name(title, EFFECTIVE)
        header = content_disposition("event-plan-20260918.docx", canonical)
        match = re.search(r"filename\*=UTF-8''([^;]+)", header)
        decoded = unquote(match.group(1)) if match else ""
        clean = _clean(header)
        ok = stem == expected_stem and decoded == canonical and clean
        if clean:
            clean_headers += 1
        # fallback_ok 只统计「清洗后为空 -> 回落」这一种（dispatch 固定的末行口径）
        if (
            name == "pure_separators"
            and stem == FILENAME_FALLBACK_STEM
            and decoded.startswith("活动方案_" + FILENAME_FALLBACK_STEM + "_")
        ):
            fallback_ok += 1
        print(f"CASE {name} stem={stem} decoded={decoded} clean={int(clean)} ok={int(ok)}")
        if not ok:
            print(f"RESULT: FAIL case={name}")
            return 1
    print(
        f"RESULT: PASS cases={len(CASES)} headers_clean={clean_headers} fallback_ok={fallback_ok}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
