"""创建操作人白名单表 operators

Revision ID: 0002_operator_table
Revises: 0001_event_plan_tables
Create Date: 2026-12-09

缺陷处置：导出接口不再直接信任 X-Operator-Id 请求头，操作人必须在 operators 白名单内
且 active=true；本迁移同时 seed 3 个虚构演示操作人。
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

import sqlalchemy as sa
from alembic import op

revision = "0002_operator_table"
down_revision = "0001_event_plan_tables"
branch_labels = None
depends_on = None

DEMO_OPERATORS = [
    ("ops_2026", "演示运营专员", "operator"),
    ("ops_2026_42", "演示运营主管", "supervisor"),
    ("ops_2026_auditor", "演示审计只读", "auditor"),
]

DEMO_ORG_ID = "org_demo_001"
DEMO_SITE_ID = "site_demo_001"


def upgrade() -> None:
    operators = op.create_table(
        "operators",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.String(length=64), nullable=False),
        sa.Column("site_id", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(length=64), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("operator_id", sa.String(length=64), nullable=False),
        sa.Column("display_name", sa.String(length=128), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    # operator_id：模型声明 index=True + unique=True，迁移里重建为唯一的具名索引，
    # 与模型元数据保持一致（alembic check 才能给出 No new upgrade operations detected）。
    op.create_index(
        "ix_operators_operator_id", "operators", ["operator_id"], unique=True
    )
    op.create_index("ix_operators_org_id", "operators", ["org_id"])
    op.create_index("ix_operators_site_id", "operators", ["site_id"])

    now = datetime.now(timezone.utc)
    op.bulk_insert(
        operators,
        [
            {
                "id": _uuid(operator_id),
                "org_id": DEMO_ORG_ID,
                "site_id": DEMO_SITE_ID,
                "created_at": now,
                "created_by": "system_seed",
                "updated_at": now,
                "deleted_at": None,
                "operator_id": operator_id,
                "display_name": display_name,
                "role": role,
                "active": True,
            }
            for operator_id, display_name, role in DEMO_OPERATORS
        ],
    )


def downgrade() -> None:
    op.drop_table("operators")


def _uuid(seed: str) -> uuid.UUID:
    """按 operator_id 生成稳定 UUID，重复执行迁移结果一致。

    必须是 uuid.UUID 而不是字符串：sa.Uuid 在 SQLite 上按 BLOB 绑定，
    传字符串会走到 .hex 而报 'str' object has no attribute 'hex'。
    """
    return uuid.uuid5(uuid.NAMESPACE_URL, "operators/" + seed)
