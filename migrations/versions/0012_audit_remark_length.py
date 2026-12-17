"""审计 remark 放宽到 512 字符（预留），导出只写聚合计数 materials_pruned=<n>。

Revision ID: 0012_audit_remark_length
Revises: 0011_drop_operator_identity
Create Date: 2026-12-10

背景：审计 remark 只承载聚合数字（如 materials_pruned=12，几十个字符），128 足够；
放宽到 512 是给后续运维备注留余量，且避免任何「值被截断成半个」的歧义。
预检 #47 后 remark 不写键名、不写键值、不写原 JSON 片段，键名泄漏问题从结构上消除。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0012_audit_remark_length"
down_revision = "0011_drop_operator_identity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("event_plan_export_audit") as batch:
        batch.alter_column(
            "remark",
            existing_type=sa.String(length=128),
            type_=sa.String(length=512),
            existing_nullable=True,
        )


def downgrade() -> None:
    with op.batch_alter_table("event_plan_export_audit") as batch:
        batch.alter_column(
            "remark",
            existing_type=sa.String(length=512),
            type_=sa.String(length=128),
            existing_nullable=True,
        )
