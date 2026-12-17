"""审计表记录请求签名并加唯一约束 (draft_id, signature)。

Revision ID: 0005_audit_signature
Revises: 0004_signature_nonce
Create Date: 2026-12-09

理由：审计行与请求签名一一对应（唯一约束建在 signature 上，与模型一致）。
nonce 表（ops_signature_nonce.signature 唯一）
保证同一签名只能用一次，因此同一请求不可能产生两条审计；
万一出现并发写入，唯一约束在数据库层面兜底。

另：密钥未配置（503）等拒绝路径不再写审计，审计只记录真实发生的导出行为。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0005_audit_signature"
down_revision = "0004_signature_nonce"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("event_plan_export_audit") as batch:
        batch.add_column(sa.Column("signature", sa.String(length=64), nullable=True))
        batch.create_index("ix_event_plan_export_audit_signature", ["signature"], unique=False)
        # 唯一约束建在 signature 单列上（与模型 UniqueConstraint("signature") 一致）：
        # 同一请求签名在 nonce 表里只能用一次，重复导出必然产生不同签名。
        batch.create_unique_constraint("uq_event_plan_export_audit_signature", ["signature"])


def downgrade() -> None:
    with op.batch_alter_table("event_plan_export_audit") as batch:
        batch.drop_constraint("uq_event_plan_export_audit_signature", type_="unique")
        batch.drop_index("ix_event_plan_export_audit_signature")
        batch.drop_column("signature")
