"""删除运营白名单与签名 nonce：身份改由服务端配置决定，库里不再存任何密钥。

Revision ID: 0011_drop_operator_identity
Revises: 0010_client_scope
Create Date: 2026-12-10

背景：题面只要求「已生效活动方案导出 Word」，没有要求调用方证明身份。此前引入的
HMAC 验签把签名密钥写进 operators.signing_key，既超出题面范围，也让密钥在库里落了一份。
本迁移把这条链路整体删除：
  - drop table ops_signature_nonce（只服务于签名防重放）
  - drop table operators（存 signing_key 的白名单表）
  - drop column event_plan_export_audit.signature_fingerprint / claimed_operator_id
身份改由服务端环境变量 APP_EXPORT_OPERATOR_ID 决定，审计 operator 列写该值。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0011_drop_operator_identity"
down_revision = "0010_client_scope"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_table("ops_signature_nonce")
    op.drop_table("operators")
    with op.batch_alter_table("event_plan_export_audit") as batch:
        # 先删 0006 建的普通索引，否则 SQLite 批量重建表时会在已删列上重建索引
        batch.drop_index("ix_event_plan_export_audit_signature_fingerprint")
        batch.drop_column("signature_fingerprint")
        batch.drop_column("claimed_operator_id")


def downgrade() -> None:
    with op.batch_alter_table("event_plan_export_audit") as batch:
        batch.add_column(sa.Column("signature_fingerprint", sa.String(length=32), nullable=True))
        batch.add_column(sa.Column("claimed_operator_id", sa.String(length=64), nullable=True))
        batch.create_index(
            "ix_event_plan_export_audit_signature_fingerprint",
            ["signature_fingerprint"],
            unique=False,
        )
    op.create_table(
        "operators",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("operator_id", sa.String(length=64), nullable=False, unique=True),
        sa.Column("display_name", sa.String(length=128), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("signing_key", sa.String(length=128), nullable=True),
        sa.Column("org_id", sa.String(length=64), nullable=False),
        sa.Column("site_id", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(length=64), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    )
    # 与 0004 建表时的列顺序、三个索引一一对应：降级链继续往下走时 0004 会逐个 drop_index，
    # 少了任何一个都会报 sqlite3.OperationalError: no such index。
    op.create_table(
        "ops_signature_nonce",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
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
