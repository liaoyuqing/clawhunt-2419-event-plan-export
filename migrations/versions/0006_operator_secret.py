"""operators 每运营独立密钥 + 审计只存签名指纹 + draft_id 收口到可空。

Revision ID: 0006_operator_secret
Revises: 0005_audit_signature
Create Date: 2026-12-09

1) operators.signing_key：每个运营自己的签名密钥（部署方通过 APP_OPERATOR_SECRETS 注入，
   运行期写入该列）；为空表示未注入，该运营验签必然失败 -> 401。
2) event_plan_export_audit.signature -> signature_fingerprint：
   原始签名不再落库，只存 sha256(signature)[:32]。指纹只建普通索引，不建唯一约束
   （审计只负责记录，同一次导出重复发生也要各记一条；重放防护在 ops_signature_nonce）。
3) event_plan_export_audit.draft_id：0003 曾把它放宽为可空，但 SQLite 批量重建表时
   又把旧约束带回来，与 ORM（nullable=True）不一致；本版显式写一次 nullable=True，
   让迁移结果与模型逐列相同。可空的理由：reference 档不带签名头，操作人归属来自受信网关，
   运维侧补录的审计行允许只记操作人与时间。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0006_operator_secret"
down_revision = "0005_audit_signature"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("operators") as batch:
        batch.add_column(sa.Column("signing_key", sa.String(length=128), nullable=True))
    with op.batch_alter_table("event_plan_export_audit") as batch:
        batch.drop_constraint("uq_event_plan_export_audit_signature", type_="unique")
        batch.drop_index("ix_event_plan_export_audit_signature")
        batch.drop_column("signature")
        batch.add_column(sa.Column("signature_fingerprint", sa.String(length=32), nullable=True))
        batch.create_index(
            "ix_event_plan_export_audit_signature_fingerprint",
            ["signature_fingerprint"],
            unique=False,
        )
        # draft_id 与 ORM 一致取可空（见文件头 3），不依赖更早 revision 的批量重建结果
        batch.alter_column("draft_id", existing_type=sa.Uuid(), nullable=True)
        # 审计表不设唯一约束：同一运营对同一草稿重复导出必须每次都留一条；
        # 重放防护由 ops_signature_nonce 表（production 档）负责，审计表只负责记录。


def downgrade() -> None:
    with op.batch_alter_table("event_plan_export_audit") as batch:
        batch.alter_column("draft_id", existing_type=sa.Uuid(), nullable=False)
        batch.drop_index("ix_event_plan_export_audit_signature_fingerprint")
        batch.drop_column("signature_fingerprint")
        batch.add_column(sa.Column("signature", sa.String(length=64), nullable=True))
        batch.create_index("ix_event_plan_export_audit_signature", ["signature"], unique=False)
        batch.create_unique_constraint("uq_event_plan_export_audit_signature", ["signature"])
    with op.batch_alter_table("operators") as batch:
        batch.drop_column("signing_key")
