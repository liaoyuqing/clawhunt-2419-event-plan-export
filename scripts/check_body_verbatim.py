"""交付正文里的代码段必须与仓库行逐字一致：读 verbatim-source.json，逐段比对。

正文里每个 python 块的围栏写成 ```python 相对路径:起-止，块内是该文件连续行区间的原文，
一个字符都不改。本脚本同时检查三件事：
  1) 块内文本与仓库该行区间逐字节相同（EXACT）；
  2) 围栏上的 "相对路径:起-止" 与切片记录一致（同一段代码只能来自同一处）；
  3) 每段切片落盘后 py_compile 通过（语法错误在这里就会暴露）。
"""
import json
import os
import pathlib
import py_compile
import re
import sys
import tempfile

root = pathlib.Path(__file__).resolve().parents[1]
#: 用法：python scripts/check_body_verbatim.py <正文路径>（或设环境变量 BODY_PATH）。
#: 正文不随仓库分发，因此没有缺省值：拿不到路径就直接报错退出，仓库里也不出现任何身份目录名。
raw_body = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("BODY_PATH", "")
if not raw_body.strip():
    print("BODY_PATH_MISSING: 传入正文路径作为第 1 个参数，或设置环境变量 BODY_PATH")
    sys.exit(2)
body_path = pathlib.Path(raw_body.strip())
if not body_path.is_absolute():
    body_path = root / body_path
if not body_path.is_file():
    print("BODY_FILE_NOT_FOUND: %s" % body_path.name)
    sys.exit(2)
body = body_path.read_text(encoding="utf-8")
print("BODY_FILE=%s" % body_path.name)
data = json.loads((root / "evidence" / "derived" / "verbatim-source.json").read_text(encoding="utf-8"))

#: 与 scripts/collect_evidence.py 的 SLICE_SYNTAX_FIXUPS 保持一致：只补语法骨架，不改业务行
SYNTAX_FIXUPS = {"export_service.export_status_gate": "\n)"}


def _reindent(text):
    rows = [line for line in text.splitlines() if line.strip()]
    if not rows:
        return text
    common = min(len(line) - len(line.lstrip(" ")) for line in rows)
    return "\n".join(line[common:] if line.strip() else "" for line in text.splitlines())


#: 正文里出现的代码块（围栏 -> 块内文本），围栏格式 ```python <相对路径>:<起>-<止>
blocks = {}
for match in re.finditer(r"```python ([^\s`]+):(\d+)-(\d+)\n(.*?)```", body, re.S):
    key = (match.group(1), int(match.group(2)), int(match.group(3)))
    blocks[key] = match.group(4).rstrip("\n")

bad = 0
compiled = []
for name, item in data.items():
    key = (item["file"], item["first_line"], item["last_line"])
    text = item["text"]
    in_body = key in blocks
    exact = in_body and blocks[key] == text
    status = "EXACT=%s" % exact if in_body else "IN_BODY=False"
    print("%s\tfile=%s\tlines=%d-%d\tchars=%d\t%s" % (name, item["file"], item["first_line"], item["last_line"], len(text), status))
    bad += 0 if (in_body and exact) else 1
    with tempfile.TemporaryDirectory() as tmp:
        target = pathlib.Path(tmp) / (name.replace(".", "_") + ".py")
        # 片段常从类/函数体中间开始（缩进非 0 行首）：整块平移到第 1 层，只动前导空白、不动内容
        target.write_text(_reindent(text) + SYNTAX_FIXUPS.get(name, "") + "\n", encoding="utf-8")
        try:
            py_compile.compile(str(target), doraise=True)
            compiled.append((name, 0))
        except py_compile.PyCompileError as exc:
            compiled.append((name, 1))
            print("  COMPILE_FAILED:", str(exc).splitlines()[-1][:200])

in_body_names = {k[0] for k in blocks}
extra = [k for k in blocks if k not in {(i["file"], i["first_line"], i["last_line"]) for i in data.values()}]
total = sum(len(data[n]["text"]) for n in data)
print("IN_BODY_SLICE_CHARS=%d" % total)
print("SLICES=%d EXACT=%d NOT_IN_BODY=%d" % (len(data), len(data) - bad, bad))
print("SLICE_PY_COMPILE_OK=%d SLICE_PY_COMPILE_FAILED=%d" % (
    sum(1 for _, c in compiled if c == 0), sum(1 for _, c in compiled if c)))
print("UNMATCHED_FENCES=%d" % len(extra))
print("BODY_CHARS=%d" % len(body))
code_chars = sum(len(block) for block in body.split("```")[1::2])
print("CODE_BLOCK_CHARS=%d  CODE_RATIO=%.1f%%" % (code_chars, 100.0 * code_chars / len(body)))
sys.exit(0 if bad == 0 and not extra and all(c == 0 for _, c in compiled) else 1)
