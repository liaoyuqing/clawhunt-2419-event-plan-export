"""event_plan_export_audit.auth_mode：只记准入模式（token / disabled），不存令牌。

Revision ID: 0013_audit_auth_mode
Revises: 0012_audit_remark_length
Create Date: 2026-12-11

背景（预检 #44 critic:safety）：导出端点此前没有任何鉴权/授权，任何拿到 draft_id 的
调用方都能触发导出并写审计。r43 加了最小可选的准入（APP_EXPORT_TOKEN + Bearer 校验），
审计需要能分辨「这一条是不是经过令牌校验进来的」。

刻意只加一个 16 字符的模式列：token（请求带过匹配的 Bearer 令牌）/ disabled（部署未启用
准入的放行模式）。令牌值、长度、哈希、指纹一律不落库——库里因此仍然没有任何凭据。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0013_audit_auth_mode"
down_revision = "0012_audit_remark_length"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("event_plan_export_audit") as batch:
        batch.add_column(sa.Column("auth_mode", sa.String(length=16), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("event_plan_export_audit") as batch:
        batch.drop_column("auth_mode")
