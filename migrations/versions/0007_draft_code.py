"""event_plan_draft.draft_code：人可读业务编号（复现命令直接引用）。

Revision ID: 0007_draft_code
Revises: 0006_operator_secret
Create Date: 2026-12-09

统一技术约定要求业务表 id 为 UUID，所以主键不动；另加一列 draft_code 作为「业务编号」：
运维/验收同学可以直接把它复制进导出 URL（GET /api/ops/event-plans/{draft_id}/export.docx
的 {draft_id} 既接受 UUID，也接受本列的值）。seed 脚本写入 demo-effective-0001，
409 取证用 demo-in-review-0001。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0007_draft_code"
down_revision = "0006_operator_secret"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("event_plan_draft") as batch:
        batch.add_column(sa.Column("draft_code", sa.String(length=64), nullable=True))
    op.create_index(
        "ix_event_plan_draft_draft_code",
        "event_plan_draft",
        ["draft_code"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index("ix_event_plan_draft_draft_code", table_name="event_plan_draft")
    with op.batch_alter_table("event_plan_draft") as batch:
        batch.drop_column("draft_code")
