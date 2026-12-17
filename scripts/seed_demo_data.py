"""造一份可导出的演示数据：建表 + 一个 effective 草稿 + 一个 in_review 草稿。

用法（二选一）：
    python scripts/seed_demo_data.py                       # 写到 APP_DATABASE_URL 或 ./data/demo_export.db
    python scripts/seed_demo_data.py --database-url sqlite:///./data/other.db

幂等：草稿按固定主键先查后插，重复执行不会产生第二份数据。库里不需要任何运营/密钥行：
审计操作人由每次请求的当前用户决定（鉴权工单提供），本脚本只造草稿，不涉及身份配置。
只用标准库 + SQLAlchemy（不依赖网络、不依赖 Alembic、不依赖任何账号）。

末尾打印一行机器可读的结果，供复现步骤与证据比对：
     SEEDED draft_id=6f1c2a9e-8b3d-4c1a-9f2e-7a5d3c1b0e44 status=effective agenda=<n> materials=<n>
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timezone as dt_timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from event_plan_export.db import Base, ensure_sqlite_dir, make_engine, make_session_factory  # noqa: E402
from event_plan_export.demo_seed import (  # noqa: E402
    DEMO_EFFECTIVE_AT,
    DEMO_EFFECTIVE_DRAFT_CODE,
    DEMO_EFFECTIVE_DRAFT_ID,
    DEMO_IN_REVIEW_DRAFT_CODE,
    DEMO_IN_REVIEW_DRAFT_ID,
    DEMO_OPERATOR,
    DEMO_ORG_ID,
    DEMO_SITE_ID,
    DEMO_TITLE,
    demo_ai_content,
    demo_current_content,
)
from event_plan_export.models import EventPlanDraft  # noqa: E402

#: 固定主键：复现步骤要求同一个 draft_id 每次都能导到同一份草稿（与 demo 共用同一组 UUID）
SEED_EFFECTIVE_DRAFT_ID = DEMO_EFFECTIVE_DRAFT_ID
SEED_IN_REVIEW_DRAFT_ID = DEMO_IN_REVIEW_DRAFT_ID
#: 固定 UUID 是复现链路的一部分：seed 每次都用同一常量显式传 id，导出字节因此可复现；
#: models.EventPlanDraft.id 上的 uuid4 默认值只服务于「调用方没有显式传 id」的情况，
#: 不参与本脚本、也不参与样例与证据里的任何一次导出。


def _parse_now(value: str | None):
    """把 --now / APP_DEMO_NOW 解析成 aware datetime；缺省用种子里的固定生效时间。"""
    if not value:
        return None
    text = value.strip().replace("Z", "+00:00")
    moment = datetime.fromisoformat(text)
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=dt_timezone.utc)


def seed(database_url: str, now=None) -> dict:
    """幂等写入演示数据，返回本次可见的种子信息。"""
    ensure_sqlite_dir(database_url)
    engine = make_engine(database_url)
    Base.metadata.create_all(bind=engine)
    session_factory = make_session_factory(engine)
    current = demo_current_content()
    with session_factory() as session:
        plans = (
            (SEED_EFFECTIVE_DRAFT_ID, DEMO_EFFECTIVE_DRAFT_CODE, "effective", now or DEMO_EFFECTIVE_AT, DEMO_OPERATOR),
            (SEED_IN_REVIEW_DRAFT_ID, DEMO_IN_REVIEW_DRAFT_CODE, "in_review", None, None),
        )
        for draft_id, draft_code, status, effective_at, reviewed_by in plans:
            if session.get(EventPlanDraft, draft_id) is not None:
                continue
            session.add(
                EventPlanDraft(
                    id=draft_id,
                    draft_code=draft_code,
                    org_id=DEMO_ORG_ID,
                    site_id=DEMO_SITE_ID,
                    created_by=DEMO_OPERATOR,
                    title=DEMO_TITLE,
                    ai_content=demo_ai_content(),
                    current_content=current,
                    review_status=status,
                    effective_at=effective_at,
                    reviewed_by=reviewed_by,
                )
            )
        session.commit()
    engine.dispose()
    return {
        "draft_id": str(DEMO_EFFECTIVE_DRAFT_ID),
        "status": "effective",
        "agenda": len(current["agenda"]),
        "materials": len(current["materials"]),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="写入可导出的演示数据（幂等）")
    parser.add_argument(
        "--database-url",
        default=os.environ.get("APP_DATABASE_URL") or "sqlite:///./data/demo_export.db",
        help="数据库连接串；默认取 APP_DATABASE_URL，否则用本地 SQLite 文件",
    )
    parser.add_argument(
        "--now",
        default=os.environ.get("APP_DEMO_NOW"),
        help="固定生效时间（影响文件名日期段与页脚），如 2026-09-18T10:00:00Z",
    )
    args = parser.parse_args(argv or [])
    info = seed(args.database_url, _parse_now(args.now))
    print(
        "SEEDED draft_id=%s status=%s agenda=%d materials=%d"
        % (info["draft_id"], info["status"], info["agenda"], info["materials"])
    )
    print("IN_REVIEW draft_id=%s（用于 409 取证）" % DEMO_IN_REVIEW_DRAFT_ID)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
