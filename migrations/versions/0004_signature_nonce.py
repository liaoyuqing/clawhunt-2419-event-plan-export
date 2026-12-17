"""签名 nonce 表：重放判定改为「先写后判」，以唯一约束为准。

Revision ID: 0004_signature_nonce
Revises: 0003_audit_remark
Create Date: 2026-12-09

理由：进程内 LRU 只能做一级加速，且多实例之间不共享。真正的防重放判定
改为向本表插入 nonce（signature 唯一），插入冲突即重放。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import Uuid

revision = "0004_signature_nonce"
down_revision = "0003_audit_remark"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ops_signature_nonce",
        sa.Column("id", Uuid(as_uuid=True), primary_key=True),
        sa.Column("org_id", sa.String(length=64), nullable=False),
        sa.Column("site_id", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(length=64), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("signature", sa.String(length=64), nullable=False),
        sa.Column("operator", sa.String(length=64), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_ops_signature_nonce_org_id", "ops_signature_nonce", ["org_id"])
    op.create_index("ix_ops_signature_nonce_site_id", "ops_signature_nonce", ["site_id"])
    op.create_index(
        "ix_ops_signature_nonce_signature", "ops_signature_nonce", ["signature"], unique=True
    )


def downgrade() -> None:
    op.drop_index("ix_ops_signature_nonce_signature", table_name="ops_signature_nonce")
    op.drop_index("ix_ops_signature_nonce_site_id", table_name="ops_signature_nonce")
    op.drop_index("ix_ops_signature_nonce_org_id", table_name="ops_signature_nonce")
    op.drop_table("ops_signature_nonce")
