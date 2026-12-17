"""event_plan_export_audit.client_scope：只记调用来源类别（loopback/remote/unset），不存 IP。

Revision ID: 0010_client_scope
Revises: 0009_claimed_operator
Create Date: 2026-12-10

审计需要区分「本机回环调用」与「远端调用」，但不应该把 IP 地址写进库（隐私 + 迁移成本）。
因此只存类别字符串：loopback / remote / unset（拿不到 request.client 时）。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0010_client_scope"
down_revision = "0009_claimed_operator"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("event_plan_export_audit") as batch:
        batch.add_column(sa.Column("client_scope", sa.String(length=16), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("event_plan_export_audit") as batch:
        batch.drop_column("client_scope")
