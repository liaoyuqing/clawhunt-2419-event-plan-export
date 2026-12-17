"""event_plan_export_audit.claimed_operator_id：匿名时保留请求头声称的操作人。

Revision ID: 0009_claimed_operator
Revises: 0008_operator_resolution
Create Date: 2026-12-10

reference 档遇到未登记的操作人时，审计的 operator_id 回落 anonymous，
但把**清洗后**的请求头原值写进 claimed_operator_id（≤64，字符集同文件名清洗），
事后追责时不会因为「匿名」而丢掉「谁声称是谁」。头缺失时该列留 NULL。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0009_claimed_operator"
down_revision = "0008_operator_resolution"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("event_plan_export_audit") as batch:
        batch.add_column(sa.Column("claimed_operator_id", sa.String(length=64), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("event_plan_export_audit") as batch:
        batch.drop_column("claimed_operator_id")
