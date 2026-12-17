"""Alembic 环境。

数据库 URL 一律从环境变量 APP_DATABASE_URL 读取；生产接 PostgreSQL 16 时
把该变量指向 postgresql+psycopg://... 即可，迁移脚本本身不写死任何连接信息。
"""
from __future__ import annotations

import os
import sys
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from sqlalchemy import engine_from_config, pool

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from event_plan_export.db import Base, ensure_sqlite_dir  # noqa: E402
from event_plan_export import models  # noqa: E402,F401


def _default_database_url() -> str:
    """配置里的默认库地址（与 Settings 的默认值同源，但不触发安全档判定）。"""
    from event_plan_export.config import _env

    return _env("APP_DATABASE_URL", "sqlite:///./data/event_plans.db")


config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# 数据库 URL：优先读环境变量；没给时用配置里的默认值。
# 注意：**不**走 Settings.from_env()——它会顺带做安全档 fail-closed 判定，
# 导致「只想跑迁移」也会因为没给档位而 SystemExit。迁移与安全档无关。
database_url = os.environ.get("APP_DATABASE_URL") or _default_database_url()
ensure_sqlite_dir(database_url)
# ConfigParser 会把 % 当插值语法；PostgreSQL 口令/查询参数经 URL 编码后含 %，
# set_main_option 前必须转义为 %%，否则迁移在解析 URL 时直接 ValueError（口令本身不落盘）。
config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=True,
            # PostgreSQL 的 alembic_version 必须和迁移对象落在同一个 schema。
            # 仅靠 search_path 时，若排在后面的 public 里已有别的 alembic_version，
            # Alembic 会读到那份版本号并跳过本项目的迁移；因此显式指定当前 schema
            # （SQLAlchemy 的 default_schema_name 由数据库的 current_schema() 得出）。
            version_table_schema=(
                connection.dialect.default_schema_name
                if connection.dialect.name == "postgresql"
                else None
            ),
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
