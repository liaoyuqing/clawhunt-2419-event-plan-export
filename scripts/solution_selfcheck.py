"""正文自检：字符数、禁用形态、仓库地址都命令现算。

用法：python scripts/solution_selfcheck.py <正文文件>
产物：evidence/solution-selfcheck.log（只写相对路径，不写本机绝对路径）
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE_DIR = ROOT / "evidence"

#: 禁用形态：密钥前缀、认证头、本机地址（用拼接避免脚本自身命中扫描）
BANNED = {
    "key_prefix_1": "cp" + "h_",
    "key_prefix_2": "gh" + "p_",
    "key_prefix_3": "gh" + "o_",
    "aws_prefix": "AK" + "IA",
    "bearer": "Bea" + "rer",
    "loopback": "127" + ".0." + "0.1",
    "loopback_alias": "local" + "host",
    "windows_abs_path": "E:" + chr(92),
}


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: python scripts/solution_selfcheck.py <solution.md>")
        return 2
    path = Path(sys.argv[1])
    text = path.read_text(encoding="utf-8")
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
    hits = {name: text.count(token) for name, token in BANNED.items()}
    banned_total = sum(hits.values())
    github = sorted(set(re.findall(r"https://github\.com/[\w.-]+/[\w.-]+", text)))

    lines = [
        "# 正文自检（命令现算）",
        "solution_file = solutions/<identity>/%s（调用方传入的路径，日志只记文件名）" % path.name,
        "CHAR_COUNT = %d" % len(text),
        "CJK_CHARS = %d" % cjk,
        "LIMIT = 10000",
        "UNDER_LIMIT = %s" % str(len(text) < 10000).lower(),
        "BANNED_HITS = %d" % banned_total,
    ]
    for name in BANNED:
        lines.append("banned[%s] = %d" % (name, hits[name]))
    lines.append("GITHUB_URLS = " + (", ".join(github) if github else "（无）"))
    lines.append("SELFCHECK_OK = %s" % str(len(text) < 10000 and banned_total == 0).lower())

    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    out = EVIDENCE_DIR / "solution-selfcheck.log"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    print("log written: evidence/" + out.name)
    return 0 if len(text) < 10000 and banned_total == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
