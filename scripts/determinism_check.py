"""字节级确定性自检：同一输入导出三次，比较 sha256，全等才算 PASS。

三次分别是：
    RUN1 / RUN2  同一进程内连续导出两次（同一草稿、同一生效时间）
    RUN3         重新从磁盘加载模板副本后再导出一次

判定：三次 sha256 全等 -> 末行打印
      RESULT: PASS runs=3 identical=3 sample_match=1 bytes_identical=3 sha256=<短哈希>，
      退出码 0；
否则定位首个差异字节偏移并退出 1。

用法：python scripts/determinism_check.py [--now 2026-09-18T10:00:00Z]
产物：evidence/determinism.log（由调用方重定向或直接复制 stdout）
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import docx  # noqa: E402
from lxml import etree  # noqa: E402

from event_plan_export.demo_seed import demo_current_content  # noqa: E402
from event_plan_export.schemas import EventPlanContent  # noqa: E402
from event_plan_export.services.export_docx import (  # noqa: E402
    TEMPLATE_PATH,
    load_template,
    render_event_plan_docx,
)

#: 固定草稿 ID 与标题：两次导出除时间戳外不得有任何差异
DRAFT_ID = "6f1c2a9e-8b3d-4c1a-9f2e-7a5d3c1b0e44"
TITLE = "会员企业产业对接沙龙"
DEFAULT_NOW = "2026-09-18T10:00:00Z"
#: 仓库内随交付的样例文件（纯 ASCII 文件名），必须与现场渲染字节逐字节相同
SAMPLE_REL = "samples/event-plan-sample-20260918.docx"


def _parse_now(text: str) -> datetime:
    """把 --now 解析成 aware datetime（naive 按 UTC 解释）。"""
    value = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _render(effective_at: datetime, template_path: Path | None = None):
    """导出一次，返回字节内容。"""
    return render_event_plan_docx(
        content=EventPlanContent.model_validate(demo_current_content()),
        title=TITLE,
        draft_id=DRAFT_ID,
        effective_at=effective_at,
        template_path=str(template_path) if template_path else None,
    ).content


def _sha(payload: bytes) -> str:
    """字节 sha256（hex）。"""
    return hashlib.sha256(payload).hexdigest()


def _first_diff(left: bytes, right: bytes) -> str:
    """首个差异字节偏移；长度不同也要说清。"""
    limit = min(len(left), len(right))
    for index in range(limit):
        if left[index] != right[index]:
            return "byte offset %d: %02x != %02x" % (index, left[index], right[index])
    return "length differs: %d != %d" % (len(left), len(right))


def _verdict(runs: list[bytes], effective_at: datetime, sample: bytes | None) -> int:
    """打印三次 sha256、版本行与样例比对结果；全等且样例一致 -> PASS 0，否则 1。"""
    shas = [_sha(payload) for payload in runs]
    print("VERSIONS python-docx=%s lxml=%s" % (docx.__version__, etree.__version__))
    print("EFFECTIVE_AT %sZ" % effective_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"))
    print("BYTES %s" % ",".join(str(len(payload)) for payload in runs))
    for index, sha in enumerate(shas, start=1):
        print("RUN%d=%s" % (index, sha))

    same_runs = len(set(shas)) == 1
    # 样例文件比对：仓库里那份 docx 必须与现场渲染的字节完全相同，
    # 否则正文里的「样例字节 = 代码输出」就是不可核对的说法。
    sample_ok = False
    if sample is None:
        print("SAMPLE %s missing" % SAMPLE_REL)
    else:
        sample_ok = sample == runs[0]
        print("SAMPLE %s bytes=%d sha256=%s match=%s" % (SAMPLE_REL, len(sample), _sha(sample), sample_ok))

    if same_runs and sample_ok:
        print(
            "RESULT: PASS runs=3 identical=3 sample_match=1 bytes_identical=3 sha256=%s"
            % shas[0][:12]
        )
        return 0

    if not same_runs:
        for index in range(1, len(shas)):
            if shas[index] != shas[0]:
                print("MISMATCH run1 vs run%d: %s" % (index + 1, _first_diff(runs[0], runs[index])))
    if sample is not None and not sample_ok:
        print("MISMATCH sample vs run1: %s" % _first_diff(runs[0], sample))
    print("RESULT: FAIL identical=%d sample_match=%d" % (len(set(shas)), int(sample_ok)))
    return 1

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="同输入三次导出字节全等自检")
    parser.add_argument("--now", default=os.environ.get("APP_DEMO_NOW") or DEFAULT_NOW)
    args = parser.parse_args(argv or [])
    effective_at = _parse_now(args.now)

    # 确认模板存在：缺模板时导出会抛 TemplateMissing，这里给出更直白的提示
    if not Path(TEMPLATE_PATH).is_file():
        print("RESULT: FAIL template missing: %s" % Path(TEMPLATE_PATH).name)
        return 1

    runs: list[bytes] = []
    runs.append(_render(effective_at))
    runs.append(_render(effective_at))

    # RUN3：把模板复制到临时目录，重新从磁盘加载副本后再导出
    with tempfile.TemporaryDirectory(prefix="eventplan-det-") as tmp:
        template_copy = Path(tmp) / "template-copy.docx"
        shutil.copyfile(TEMPLATE_PATH, template_copy)
        load_template(str(template_copy))  # 显式重新加载一次，确保 RUN3 走的是新读入的模板
        runs.append(_render(effective_at, template_path=template_copy))

    sample_path = Path(__file__).resolve().parents[1] / SAMPLE_REL
    sample = sample_path.read_bytes() if sample_path.is_file() else None
    return _verdict(runs, effective_at, sample)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
