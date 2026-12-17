"""审计表补充 remark（拒绝原因）；draft_id 改成可空的结果在 0006 落地。

Revision ID: 0003_audit_remark
Revises: 0002_operator_table
Create Date: 2026-12-09

历史：本版曾把 draft_id 放宽为可空（理由：密钥未配置时的 503 拒绝也要落审计）。
现在拒绝路径一律不写审计，而审计行必须指向真实草稿；draft_id 的形态改由 0006
统一到与 ORM 一致的可空定义（单条可空记录的来源是 reference 档无签名头，见 0006）。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0003_audit_remark"
down_revision = "0002_operator_table"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("event_plan_export_audit") as batch:
        batch.alter_column("draft_id", existing_type=sa.Uuid(), nullable=True)
        batch.add_column(sa.Column("remark", sa.String(length=128), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("event_plan_export_audit") as batch:
        batch.drop_column("remark")
        batch.alter_column("draft_id", existing_type=sa.Uuid(), nullable=False)
