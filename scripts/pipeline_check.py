"""复现链路字节确定性自检：全新临时库 -> 调种子函数建库 -> 导出 -> 比对 sha256。

验证的正是题面复现步骤那条链（不是另起一条捷径）：

    pip install -r requirements.txt
    python scripts/seed_demo_data.py
    python -m pytest -q

链路上的两个「看起来随机」的点这里都钉死了：
    1. draft_id 不是 uuid4 现生成，而是 demo_seed.DEMO_EFFECTIVE_DRAFT_ID 常量
       （models 里 EventPlanDraft.id 的 uuid4 默认值只在调用方不传 id 时生效）；
    2. 生效时间取固定 2026-09-18T10:00:00Z，与样例/确定性自检同一个 now。

做法：两个彼此独立的全新 SQLite 库各跑一次 seed + 导出（直接调 seed_demo_data.seed()，
不 shell 调脚本、不联网），两次的 draft_id 与 sha256 必须都等于期望值。

末行机器可读结论：
    RESULT: PASS pipeline_deterministic=1
    RESULT: FAIL pipeline_deterministic=0   （此时退出码 1）

用法：python scripts/pipeline_check.py
产物：evidence/pipeline-determinism.log（由调用方重定向或直接复制 stdout）
"""
from __future__ import annotations

import hashlib
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import seed_demo_data  # noqa: E402  （scripts/ 下的同目录模块）

from event_plan_export.db import make_engine, make_session_factory  # noqa: E402
from event_plan_export.demo_seed import DEMO_EFFECTIVE_DRAFT_ID  # noqa: E402
from event_plan_export.models import EventPlanDraft  # noqa: E402
from event_plan_export.services.export_service import EventPlanExportService  # noqa: E402

#: 与样例、determinism_check 共用同一个固定生效时间（否则页脚时间不同、字节不同）
FIXED_NOW = "2026-09-18T10:00:00Z"
#: 期望的导出件字节数与 sha256（= samples/event-plan-sample-20260918.docx）
EXPECTED_BYTES = 39100
EXPECTED_SHA = "cb4480296a5c2426444fb94a3f1178a6017ab91e36e58026db7b326ff8c8d9ef"


def _run_once(directory: Path, index: int) -> dict:
    """在一个全新的 SQLite 库里种子一次并导出一次，返回可核对的四个值。"""
    database_url = "sqlite:///" + (directory / ("pipeline-%d.db" % index)).as_posix()
    seed_demo_data.seed(database_url, seed_demo_data._parse_now(FIXED_NOW))
    engine = make_engine(database_url)
    try:
        session_factory = make_session_factory(engine)
        with session_factory() as session:
            draft = session.get(EventPlanDraft, DEMO_EFFECTIVE_DRAFT_ID)
            draft_id = "" if draft is None else str(draft.id)
        service = EventPlanExportService(
            session_factory=session_factory, template_path=None, tz="Asia/Shanghai"
        )
        result = service.export(DEMO_EFFECTIVE_DRAFT_ID, operator="pipeline_check")
        payload = result.document.content
        return {
            "draft_id": draft_id,
            "bytes": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(),
            "file_name": result.document.file_name,
            "normalized": result.document.normalized,
        }
    finally:
        engine.dispose()


def main(argv: list[str] | None = None) -> int:  # noqa: ARG001 - 保持脚本统一入口
    with tempfile.TemporaryDirectory(prefix="eventplan-pipeline-") as tmp:
        runs = [_run_once(Path(tmp), index) for index in (1, 2)]

    for index, run in enumerate(runs, start=1):
        print(
            "RUN%d draft_id=%s bytes=%d sha256=%s file_name=%s normalized=%s"
            % (
                index,
                run["draft_id"],
                run["bytes"],
                run["sha256"],
                run["file_name"],
                run["normalized"],
            )
        )

    first = runs[0]
    same_id = len({run["draft_id"] for run in runs}) == 1
    same_sha = len({run["sha256"] for run in runs}) == 1
    match = (
        same_id
        and same_sha
        and first["draft_id"] == str(DEMO_EFFECTIVE_DRAFT_ID)
        and first["bytes"] == EXPECTED_BYTES
        and first["sha256"] == EXPECTED_SHA
    )
    print(
        "PIPELINE draft_id=%s bytes=%d sha256=%s expected=%s match=%s"
        % (first["draft_id"], first["bytes"], first["sha256"], EXPECTED_SHA, match)
    )
    print("RESULT: %s pipeline_deterministic=%d" % ("PASS" if match else "FAIL", int(match)))
    return 0 if match else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
