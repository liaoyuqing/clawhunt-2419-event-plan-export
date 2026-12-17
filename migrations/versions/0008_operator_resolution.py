"""event_plan_export_audit.operator_resolution：reference 档身份解析结果。

Revision ID: 0008_operator_resolution
Revises: 0007_draft_code
Create Date: 2026-12-10

reference 档不验签（也不读签名头），identity 只做审计归属解析，结果固定写
unverified_reference；production 档验签通过后才写 registered。复核时据此区分
「密码学核验过」与「仅受信网关声称」。列可空：历史记录留空即可。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0008_operator_resolution"
down_revision = "0007_draft_code"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("event_plan_export_audit") as batch:
        batch.add_column(sa.Column("operator_resolution", sa.String(length=32), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("event_plan_export_audit") as batch:
        batch.drop_column("operator_resolution")
