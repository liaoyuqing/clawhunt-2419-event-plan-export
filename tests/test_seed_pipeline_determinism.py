"""复现链路确定性：固定 draft_id 与固定导出字节，uuid4 默认值不是复现链路的一环。

对应平台判词「seed_demo_data 生成随机 UUID，导致 pip install -> seed -> pytest 这条链
不可复现」：种子用 demo_seed.DEMO_EFFECTIVE_DRAFT_ID 显式传主键，导出字节因此固定；
models.EventPlanDraft.id 的 uuid4 默认值只在调用方不传 id 时才生效。
"""
from __future__ import annotations

import hashlib
import importlib.util
import uuid
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select

from event_plan_export.db import Base, make_engine, make_session_factory
from event_plan_export.demo_seed import (
    DEMO_EFFECTIVE_AT,
    DEMO_IN_REVIEW_DRAFT_ID,
    DEMO_OPERATOR,
    DEMO_ORG_ID,
    DEMO_SITE_ID,
    DEMO_TITLE,
    demo_ai_content,
    demo_current_content,
)
from event_plan_export.models import EventPlanDraft
from event_plan_export.services.export_service import EventPlanExportService

ROOT = Path(__file__).resolve().parents[1]

#: 复现链路里写死的两个常量（与 samples/event-plan-sample-20260918.docx 同源）
FIXED_DRAFT_ID = "6f1c2a9e-8b3d-4c1a-9f2e-7a5d3c1b0e44"
EXPECTED_SHA = "cb4480296a5c2426444fb94a3f1178a6017ab91e36e58026db7b326ff8c8d9ef"
EXPECTED_BYTES = 39100
FIXED_NOW = datetime(2026, 9, 18, 10, 0, 0, tzinfo=timezone.utc)


def _load_seed_script():
    """按文件路径加载 scripts/seed_demo_data.py（scripts 不是包），只用于调用它的 seed()。"""
    spec = importlib.util.spec_from_file_location(
        "seed_demo_data_under_test", ROOT / "scripts" / "seed_demo_data.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _seeded(tmp_path: Path, name: str = "pipeline.db"):
    """在全新的 SQLite 文件库里跑一次真实种子，返回 (engine, session_factory)。"""
    url = "sqlite:///" + (tmp_path / name).as_posix()
    _load_seed_script().seed(url, FIXED_NOW)
    engine = make_engine(url)
    return engine, make_session_factory(engine)


def test_seeded_draft_id_is_the_fixed_constant(tmp_path):
    """种子写入的 effective 草稿主键等于写死常量（不是运行时 uuid4）。"""
    engine, session_factory = _seeded(tmp_path)
    try:
        with session_factory() as session:
            ids = {str(row) for row in session.scalars(select(EventPlanDraft.id))}
    finally:
        engine.dispose()
    assert FIXED_DRAFT_ID in ids
    assert ids == {FIXED_DRAFT_ID, str(DEMO_IN_REVIEW_DRAFT_ID)}


def test_seeded_export_bytes_match_pinned_sha256(tmp_path):
    """seed -> 导出这条链的字节 sha256 等于固定常量（页脚含这个固定 UUID）。"""
    engine, session_factory = _seeded(tmp_path, "pipeline-sha.db")
    try:
        service = EventPlanExportService(
            session_factory=session_factory, template_path=None, tz="Asia/Shanghai"
        )
        result = service.export(uuid.UUID(FIXED_DRAFT_ID), operator=DEMO_OPERATOR)
    finally:
        engine.dispose()
    assert len(result.document.content) == EXPECTED_BYTES
    assert hashlib.sha256(result.document.content).hexdigest() == EXPECTED_SHA
    assert result.document.file_name == "活动方案_%s_20260918.docx" % DEMO_TITLE


def test_two_fresh_databases_export_identical_bytes(tmp_path):
    """两个彼此独立的新库里各 seed 一次，导出字节仍逐字节相同。"""
    digests = []
    for name in ("fresh-a.db", "fresh-b.db"):
        engine, session_factory = _seeded(tmp_path, name)
        try:
            service = EventPlanExportService(
                session_factory=session_factory, template_path=None, tz="Asia/Shanghai"
            )
            result = service.export(uuid.UUID(FIXED_DRAFT_ID), operator=DEMO_OPERATOR)
            digests.append(hashlib.sha256(result.document.content).hexdigest())
        finally:
            engine.dispose()
    assert digests == [EXPECTED_SHA, EXPECTED_SHA]


def test_uuid4_default_only_applies_when_id_is_omitted(tmp_path):
    """显式传 id 时库内主键与传入一致；不传 id 时才轮到 uuid4 默认值生成新主键。"""
    default = EventPlanDraft.__table__.c.id.default
    assert default is not None
    # SQLAlchemy 会把 uuid.uuid4 包成 CallableColumnDefault，这里按「可调用的 uuid4」判定
    assert default.is_callable
    assert getattr(default.arg, "__name__", "") == "uuid4"

    url = "sqlite:///" + (tmp_path / "uuid-default.db").as_posix()
    engine = make_engine(url)
    Base.metadata.create_all(bind=engine)
    session_factory = make_session_factory(engine)
    explicit = uuid.UUID("11111111-2222-3333-4444-555555555555")

    def _draft(draft_id=None, code="uuid-default-0001"):
        return EventPlanDraft(
            id=draft_id,
            draft_code=code,
            org_id=DEMO_ORG_ID,
            site_id=DEMO_SITE_ID,
            created_by=DEMO_OPERATOR,
            title=DEMO_TITLE,
            ai_content=demo_ai_content(),
            current_content=demo_current_content(),
            review_status="effective",
            effective_at=DEMO_EFFECTIVE_AT,
            reviewed_by=DEMO_OPERATOR,
        )

    try:
        with session_factory() as session:
            session.add(_draft(explicit, "uuid-default-explicit"))
            session.add(_draft(None, "uuid-default-generated"))
            session.commit()
        with session_factory() as session:
            ids = {row.id for row in session.scalars(select(EventPlanDraft))}
    finally:
        engine.dispose()
    assert explicit in ids
    generated = ids - {explicit}
    assert len(generated) == 1
    assert next(iter(generated)) != explicit
