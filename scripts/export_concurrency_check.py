"""并发导出口径证据：同一草稿并发 4 次导出 -> 4 条审计、4 份 docx sha256 完全相同。

口径（README「并发」一节 / dispatch B）：
  - 导出 = 只读渲染 + 一次 INSERT；不加行锁、不做判重；
  - 审计表 draft_id 无唯一约束，同一草稿并发 N 次导出 = N 条审计；
  - 归一化开启时渲染字节可复现，因此 N 份 docx 的 sha256 相同。

刻意用文件库（tmp 下 SQLite）：每个会话各自一条连接，等价真实部署的并发行为。
末行固定打印 RESULT: PASS ... 形式的状态行，退出码 0；不满足则 RESULT: FAIL 退出 1。

用法：python scripts/export_concurrency_check.py
产物：evidence/export-concurrency.log（调用方重定向 stdout）
"""
from __future__ import annotations

import hashlib
import os
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient  # noqa: E402

from event_plan_export.config import Settings  # noqa: E402
from event_plan_export.current_user import StubCurrentUserProvider  # noqa: E402
from event_plan_export.db import Base, make_engine, make_session_factory  # noqa: E402
from event_plan_export.demo_seed import (  # noqa: E402
    DEMO_EFFECTIVE_AT,
    DEMO_EFFECTIVE_DRAFT_CODE,
    DEMO_EFFECTIVE_DRAFT_ID,
    DEMO_OPERATOR,
    DEMO_ORG_ID,
    DEMO_SITE_ID,
    demo_ai_content,
    demo_current_content,
)
from event_plan_export.gateway.review_queue import LocalMirrorReviewQueueClient  # noqa: E402
from event_plan_export.main import create_app  # noqa: E402
from event_plan_export.models import EventPlanDraft, EventPlanExportAudit  # noqa: E402
from event_plan_export.services.export_service import EventPlanExportService  # noqa: E402

#: 并发路数：4 路同时导出同一草稿（dispatch B 固定口径）。
CONCURRENCY = 4


def _seed_draft(session_factory):
    with session_factory() as session:
        # 固定 draft_id：页脚会写进 docx，随机 UUID 会让「跨次运行」的 sha256 也变，
        # 那样就分不清「并发内部一致」与「输入不同」。口径要求的是同一草稿并发 4 次。
        draft = EventPlanDraft(
            id=DEMO_EFFECTIVE_DRAFT_ID,
            draft_code=DEMO_EFFECTIVE_DRAFT_CODE,
            org_id=DEMO_ORG_ID,
            site_id=DEMO_SITE_ID,
            created_by=DEMO_OPERATOR,
            title="会员企业产业对接沙龙",
            ai_content=demo_ai_content(),
            current_content=demo_current_content(),
            review_status="effective",
            effective_at=DEMO_EFFECTIVE_AT,
            reviewed_by="review_demo_user",
        )
        session.add(draft)
        session.commit()
        session.refresh(draft)
        draft_id = draft.id
        session.expunge(draft)
    return draft_id


def _build(db_url: str, session_factory):
    app = create_app(
        Settings(
            database_url=db_url,
            export_timezone="Asia/Shanghai",
            auto_create_tables=False,
            template_path="",
            export_auth_token="",
            export_auth_mode="disabled",
        ),
        # 本取证脚本显式注入当前用户桩（模拟鉴权工单确认的用户）；每次请求都会重新 resolve
        current_user_provider=StubCurrentUserProvider(DEMO_OPERATOR),
    )
    app.state.session_factory = session_factory
    app.state.export_service = EventPlanExportService(
        session_factory=session_factory,
        review_client=LocalMirrorReviewQueueClient(session_factory),
        template_path=None,
        tz="Asia/Shanghai",
    )
    return app


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="eventplan-concurrency-") as tmp:
        db_path = (Path(tmp) / "concurrency.db").as_posix()
        db_url = "sqlite:///" + db_path
        engine = make_engine(db_url)
        Base.metadata.create_all(bind=engine)
        session_factory = make_session_factory(engine)
        try:
            draft_id = _seed_draft(session_factory)
            app = _build(db_url, session_factory)
            path = "/api/ops/event-plans/" + str(draft_id) + "/export.docx"
            results: list[tuple[int, str]] = []
            barrier = threading.Barrier(CONCURRENCY)

            def _export(_index: int):
                barrier.wait(timeout=30)
                response = client.get(path)
                return response.status_code, hashlib.sha256(response.content).hexdigest()

            # 不指定 client：来源类别落 remote，导出件内容与它无关（不写回环地址字面量）
            with TestClient(app) as client:
                with ThreadPoolExecutor(max_workers=CONCURRENCY) as pool:
                    results.extend(pool.map(_export, range(CONCURRENCY)))

            statuses = [status for status, _ in results]
            shas = [digest for _, digest in results]
            with session_factory() as session:
                rows = session.query(EventPlanExportAudit).all()
                audit_count = len(rows)
                draft_ids = {str(row.draft_id) for row in rows}

            print("CONCURRENCY=%d" % CONCURRENCY)
            print("HTTP_STATUS=" + ",".join(str(s) for s in statuses))
            print("AUDIT_ROWS=%d" % audit_count)
            print("AUDIT_DRAFT_IDS_UNIQUE=%d" % len(draft_ids))
            print("DOCX_SHA256=" + ",".join(shas))
            print("UNIQUE_SHA256=%d" % len(set(shas)))

            ok = (
                statuses == [200] * CONCURRENCY
                and audit_count == CONCURRENCY
                and len(set(shas)) == 1
                and len(draft_ids) == 1
            )
            if ok:
                print(
                    "RESULT: PASS concurrency=4 http_200=4 audit_rows=4 unique_sha256=1"
                )
                return 0
            print(
                "RESULT: FAIL http_200=%d audit_rows=%d unique_sha256=%d"
                % (statuses.count(200), audit_count, len(set(shas)))
            )
            return 1
        finally:
            engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
