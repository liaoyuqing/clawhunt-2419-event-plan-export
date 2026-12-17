"""仓库路径守卫：所有仓库文件路径必须是纯 ASCII。

为什么需要：题面要求的 `活动方案_{活动标题}_{yyyyMMdd}.docx` 是**导出响应头**里的文件名，
由 `build_export_file_name()` 在现场生成；**仓库里的静态文件路径与它是两件事**。
Git 里存的是 UTF-8 文件名，但 Windows 上的 `git archive` / `tar` 解包（评审复跑常见环境）
会按 GBK 解释这些字节，把中日韩文件名解成 `娲诲姩鏂规…` 这样的乱码名：文件在，名字对不上，
`Document(path)` 直接 `FileNotFoundError`，用例全红。所以仓库路径一律 ASCII。

两种取路径的方式：
  1) 有 `.git` 且 git 可用 -> `git ls-tree -r HEAD`（精确的提交内容）；
  2) 否则（codeload 解包目录没有 .git）-> 遍历工作树，跳过 .git / __pycache__ / .pytest_cache 等。
解包目录正是评审复跑的环境，所以第 2 条必须能独立工作。
"""
from __future__ import annotations

import subprocess
from pathlib import Path

#: 遍历工作树时跳过的目录名（都不是交付内容）
SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache", ".venv", "venv"}
#: 遍历工作树时跳过的文件名（运行产物）
SKIP_SUFFIXES = (".pyc", ".pyo", ".db", ".sqlite", ".sqlite3")


def _tracked_paths() -> list[str]:
    """仓库里的文件路径；有 git 就用提交内容，没有就遍历工作树。"""
    root = Path(__file__).resolve().parents[1]
    if (root / ".git").exists():
        result = subprocess.run(
            ["git", "ls-tree", "-r", "HEAD", "--name-only", "-z"],
            cwd=str(root),
            capture_output=True,
            check=False,
        )
        if result.returncode == 0:
            return sorted(
                name.decode("utf-8") for name in result.stdout.split(b"\x00") if name
            )
    # 解包目录（无 .git）：遍历工作树
    paths: list[str] = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        if path.name.endswith(SKIP_SUFFIXES):
            continue
        paths.append(rel.as_posix())
    return sorted(paths)


def test_all_repo_paths_are_ascii():
    """仓库里每个文件路径都是纯 ASCII（含 samples/、evidence/、docs/）。"""
    paths = _tracked_paths()
    offending = [path for path in paths if not path.isascii()]
    assert offending == [], "非 ASCII 仓库路径（Windows 解包会变乱码名）：%r" % (offending,)
    assert len(paths) > 50, "路径数异常：%d，检查路径采集是否真的跑了" % len(paths)


def test_working_tree_sample_path_is_ascii():
    """工作树里的样例 docx 名是 ASCII，且与 sample-export.json 记的 sample_path 一致。"""
    import json

    root = Path(__file__).resolve().parents[1]
    summary = json.loads((root / "samples" / "sample-export.json").read_text(encoding="utf-8"))
    sample_rel = summary["sample_path"]
    assert sample_rel.isascii(), "样例路径不是 ASCII：%r" % (sample_rel,)
    assert (root / sample_rel).is_file(), "样例文件不存在：%s" % sample_rel
    # 导出响应头里的规范中文名仍按题面规则生成（与磁盘上的 ASCII 样例名是两件事）
    assert summary["export_file_name"].startswith("活动方案_")
    assert summary["export_file_name"].endswith("_20260918.docx")
