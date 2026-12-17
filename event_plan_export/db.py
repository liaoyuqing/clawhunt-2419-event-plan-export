"""数据库会话与声明式基类。"""
from __future__ import annotations

import os

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import StaticPool


class Base(DeclarativeBase):
    """所有业务表共用的声明式基类。"""


def make_engine(database_url: str) -> Engine:
    """创建引擎。SQLite 用于本地跑通，生产切 PostgreSQL 16 只换 URL。

    内存 SQLite（:memory:）必须配 StaticPool，否则每条连接都是新库，
    建表与读写会落到不同的库上。

    SQLite 的并发口径：文件库给 busy timeout（默认 5s 太短，并发导出会直接
    「database is locked」），并用 NullPool 让每个会话拿自己的连接——导出是
    「只读渲染 + 一次 INSERT」，真正的互斥交给数据库（SQLite 的写锁 / PG 的行级
    MVCC），代码里不加行锁也不做判重。
    """
    # database_url 可以是 str，也可以是带口令的 SQLAlchemy URL 对象（测试隔离脚手架传入）。
    # 对不同时，URL 对象绝不能先 str()（会掩盖口令、导致连接失败），直接交给 create_engine。
    if isinstance(database_url, str):
        drivername = database_url.split(":", 1)[0]
        is_memory = ":memory:" in database_url
    else:
        drivername = database_url.drivername
        is_memory = database_url.database == ":memory:"
    kwargs: dict = {"future": True}
    if drivername.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}
        if is_memory:
            kwargs["poolclass"] = StaticPool
    return create_engine(database_url, **kwargs)


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(
        bind=engine, autoflush=False, expire_on_commit=False, future=True
    )


def ensure_sqlite_dir(database_url: str) -> None:
    """SQLite 文件所在目录不存在时创建（只影响本地演示库）。"""
    if not database_url.startswith("sqlite"):
        return
    raw = database_url.split("///", 1)[-1]
    if not raw or raw.startswith(":memory:"):
        return
    folder = os.path.dirname(os.path.abspath(raw))
    if folder:
        os.makedirs(folder, exist_ok=True)
