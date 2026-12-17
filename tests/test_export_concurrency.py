"""并发导出口径：同一草稿并发导出，每次各写 1 条审计，渲染字节逐字节相同。

口径（README「并发」一节）：
  - 导出 = 只读渲染 + 一次 INSERT；整条用例不用行锁，也不做「先查后写」的幂等判重；
  - 审计表**没有唯一约束**，所以同一草稿并发 N 次导出 = N 条审计，绝不互相吞掉；
  - 渲染只依赖草稿内容 + 模板 + 归一化，字节可复现，因此 N 份 docx 的 sha256 相同。

并发测试刻意用**文件库**（tmp_path 下的 SQLite），每个会话各自一条连接：
内存库在 StaticPool 下所有会话共享同一条连接，互相提交/回滚会干扰，
那样的「并发」既不真实也测不出审计计数口径。
"""
from __future__ import annotations

import hashlib
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from event_plan_export.db import Base, make_engine, make_session_factory
from event_plan_export.models import EventPlanExportAudit
from tests.conftest import (
    TEST_EXPORT_TOKEN,
    bearer,
    export_path,
    make_app,
    make_draft,
    wire_app,
)

#: 并发路数：4 路同时导出同一草稿（题目要求的证据口径）。
CONCURRENCY = 4


@pytest.fixture()
def concurrent_env(tmp_path):
    """文件库 + 应用：并发导出走各自的连接，等价于真实部署的并发行为。"""
    engine = make_engine("sqlite:///" + (tmp_path / "concurrency.db").as_posix())
    Base.metadata.create_all(bind=engine)
    session_factory = make_session_factory(engine)
    try:
        yield engine, session_factory
    finally:
        engine.dispose()


def _run_concurrent(client, path, headers, rounds: int) -> list[tuple[int, str]]:
    """rounds 轮、每轮 CONCURRENCY 路对齐后同时发车；返回 (状态码, sha256) 列表。"""
    results: list[tuple[int, str]] = []
    for _ in range(rounds):
        barrier = threading.Barrier(CONCURRENCY)

        def _export(_index):
            # 对齐到同一时刻发车，尽量让请求真的重叠（而不是排队成串行）
            barrier.wait(timeout=30)
            response = client.get(path, headers=headers)
            return response.status_code, hashlib.sha256(response.content).hexdigest()

        with ThreadPoolExecutor(max_workers=CONCURRENCY) as pool:
            results.extend(pool.map(_export, range(CONCURRENCY)))
    return results


def test_concurrent_exports_same_draft_write_one_audit_each(concurrent_env):
    """同一草稿并发 4 次导出 -> 4 次 200、4 条审计、4 份 docx sha256 相同。"""
    _engine, session_factory = concurrent_env
    app = wire_app(make_app("sqlite://"), session_factory)
    draft = make_draft(session_factory, review_status="effective")
    path = export_path(draft.id)

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        results = _run_concurrent(client, path, None, rounds=1)

    assert len(results) == CONCURRENCY
    assert [status for status, _ in results] == [200] * CONCURRENCY
    assert len({digest for _, digest in results}) == 1

    with session_factory() as session:
        rows = session.query(EventPlanExportAudit).all()
        assert len(rows) == CONCURRENCY
        assert {row.draft_id for row in rows} == {draft.id}
        assert len({row.id for row in rows}) == CONCURRENCY
        assert {row.auth_mode for row in rows} == {"disabled"}


def test_concurrent_exports_audit_count_equals_export_count(concurrent_env):
    """审计行数 = 导出次数（并发下也是 1:1，不会被唯一约束或判重吞掉）。"""
    _engine, session_factory = concurrent_env
    app = wire_app(make_app("sqlite://"), session_factory)
    draft = make_draft(session_factory, review_status="effective")
    path = export_path(draft.id)
    rounds = 3

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        results = _run_concurrent(client, path, None, rounds=rounds)

    assert [status for status, _ in results] == [200] * (CONCURRENCY * rounds)
    # 每轮四份字节互相一致；跨轮也一致（同输入同模板同归一化）
    assert len({digest for _, digest in results}) == 1

    with session_factory() as session:
        count = session.query(EventPlanExportAudit).count()
    assert count == CONCURRENCY * rounds


def test_audit_table_has_no_unique_constraint_on_draft_id():
    """结构前提：审计表对 draft_id 没有唯一约束（否则并发/重复导出必被挡）。"""
    table = EventPlanExportAudit.__table__
    for constraint in table.constraints:
        columns = set(constraint.columns.keys())
        if columns == {"draft_id"}:
            raise AssertionError("draft_id 上不应存在唯一约束：%r" % (constraint,))
    assert not table.columns["draft_id"].unique


def test_concurrent_exports_with_token_all_succeed(concurrent_env):
    """启用准入时并发同样成立：4 路带同一令牌，全 200、全 auth_mode=token、4 条审计。"""
    _engine, session_factory = concurrent_env
    app = wire_app(
        make_app("sqlite://", export_auth_token=TEST_EXPORT_TOKEN), session_factory
    )
    draft = make_draft(session_factory, review_status="effective")
    path = export_path(draft.id)

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        results = _run_concurrent(client, path, bearer(TEST_EXPORT_TOKEN), rounds=1)

    assert [status for status, _ in results] == [200] * CONCURRENCY
    assert len({digest for _, digest in results}) == 1
    with session_factory() as session:
        rows = session.query(EventPlanExportAudit).all()
    assert len(rows) == CONCURRENCY
    assert {row.auth_mode for row in rows} == {"token"}


def test_unauthorized_concurrent_requests_write_zero_audit(concurrent_env):
    """准入失败发生在碰库之前：4 路并发错令牌全 401、审计 0 行。"""
    _engine, session_factory = concurrent_env
    app = wire_app(
        make_app("sqlite://", export_auth_token=TEST_EXPORT_TOKEN), session_factory
    )
    draft = make_draft(session_factory, review_status="effective")
    path = export_path(draft.id)

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        results = _run_concurrent(client, path, bearer("wrong-token"), rounds=1)

    assert [status for status, _ in results] == [401] * CONCURRENCY
    with session_factory() as session:
        assert session.query(EventPlanExportAudit).count() == 0
