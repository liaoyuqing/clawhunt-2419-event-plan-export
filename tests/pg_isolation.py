"""测试库隔离：未设置 TEST_DATABASE_URL 用内存 SQLite；设置后在 PostgreSQL 上跑同一套用例。

- TEST_DATABASE_URL 为空：保持原口径，``make_engine("sqlite+pysqlite:///:memory:")`` 内存库。
- TEST_DATABASE_URL 非空：必须是 PostgreSQL（postgresql+psycopg://...）。一个测试进程在该库里
  CREATE SCHEMA pytest_2419_<随机>（独立命名空间，不动 public 里既有表），把连接 search_path
  指到该 schema；进程内所有用例共用这份表结构，但每个用例开始前 TRUNCATE 全部测试表，
  用例之间互不见数据。进程退出（atexit）时 DROP SCHEMA ... CASCADE，不留任何对象。
- 连接口令只存在于运行时环境变量/内存 URL 中，本模块不打印 URL、不写日志。
"""
from __future__ import annotations

import atexit
import contextlib
import os
import threading
import uuid
from collections.abc import Iterator

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url

from event_plan_export.db import Base, make_engine

#: 每个测试进程 schema 的前缀；清理时只按完整随机名 DROP，不做通配删除。
SCHEMA_PREFIX = "pytest_2419_"

_lock = threading.Lock()
_state: dict = {}


def test_database_url() -> str:
    """返回 TEST_DATABASE_URL（去首尾空白）；空串表示沿用 SQLite。"""
    return (os.environ.get("TEST_DATABASE_URL") or "").strip()


def using_postgres() -> bool:
    return bool(test_database_url())


def scoped_url(base_url: str, schema: str):
    """给 PostgreSQL URL 加上每进程 search_path（options=-csearch_path=<schema>,public）。"""
    url = make_url(base_url)
    query = dict(url.query)
    query["options"] = "-csearch_path=" + schema + ",public"
    return url.set(query=query)


def _admin_engine(base_url: str) -> Engine:
    return create_engine(base_url, isolation_level="AUTOCOMMIT", future=True)


def _cleanup() -> None:
    with _lock:
        engine = _state.pop("engine", None)
        schema = _state.pop("schema", None)
        admin = _state.pop("admin", None)
    if engine is not None:
        engine.dispose()
    if admin is not None and schema:
        try:
            with admin.connect() as conn:
                conn.execute(text('DROP SCHEMA IF EXISTS "' + schema + '" CASCADE'))
        finally:
            admin.dispose()


def _pg_state() -> dict:
    """进程内首次需要 PG 时建 schema + 表结构，并登记进程退出清理。"""
    with _lock:
        if _state:
            return _state
        base_url = test_database_url()
        admin = _admin_engine(base_url)
        schema = SCHEMA_PREFIX + uuid.uuid4().hex[:16]
        try:
            with admin.connect() as conn:
                if conn.dialect.name != "postgresql":
                    raise RuntimeError(
                        "TEST_DATABASE_URL 必须是 PostgreSQL（postgresql+psycopg://...），"
                        "当前 dialect=" + conn.dialect.name
                    )
                conn.execute(text('CREATE SCHEMA "' + schema + '"'))
            engine = make_engine(scoped_url(base_url, schema))
            Base.metadata.create_all(bind=engine)
        except BaseException:
            try:
                with admin.connect() as conn:
                    conn.execute(text('DROP SCHEMA IF EXISTS "' + schema + '" CASCADE'))
            finally:
                admin.dispose()
            raise
        _state.update(engine=engine, schema=schema, admin=admin)
        atexit.register(_cleanup)
        return _state


def _truncate_all(engine: Engine) -> None:
    preparer = engine.dialect.identifier_preparer
    names = ", ".join(preparer.quote(table.name) for table in Base.metadata.sorted_tables)
    with engine.begin() as conn:
        conn.execute(text("TRUNCATE TABLE " + names + " RESTART IDENTITY CASCADE"))


@contextlib.contextmanager
def isolated_engine(create_tables: bool = True) -> Iterator[tuple[Engine, str]]:
    """产出一个隔离的测试引擎：SQLite 内存库 或 进程专属 PG16 schema（用例间 TRUNCATE）。"""
    if not test_database_url():
        engine = make_engine("sqlite+pysqlite:///:memory:")
        try:
            if create_tables:
                Base.metadata.create_all(bind=engine)
            yield engine, "sqlite"
        finally:
            engine.dispose()
        return

    state = _pg_state()
    engine: Engine = state["engine"]
    # 每个用例开始前清空全部业务表（不动 alembic_version/表结构），互不污染。
    _truncate_all(engine)
    yield engine, state["schema"]
