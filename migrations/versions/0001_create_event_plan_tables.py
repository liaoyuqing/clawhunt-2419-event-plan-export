"""创建活动方案草稿表与导出审计表

Revision ID: 0001_event_plan_tables
Revises:
Create Date: 2026-12-09
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0001_event_plan_tables"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "event_plan_draft",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.String(length=64), nullable=False),
        sa.Column("site_id", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(length=64), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("ai_content", sa.JSON(), nullable=False),
        sa.Column("current_content", sa.JSON(), nullable=False),
        sa.Column("review_status", sa.String(length=32), nullable=False),
        sa.Column("effective_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reviewed_by", sa.String(length=64), nullable=True),
        sa.Column("review_remark", sa.String(length=256), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_event_plan_draft_org_id", "event_plan_draft", ["org_id"])
    op.create_index("ix_event_plan_draft_site_id", "event_plan_draft", ["site_id"])
    op.create_index(
        "ix_event_plan_draft_review_status", "event_plan_draft", ["review_status"]
    )

    op.create_table(
        "event_plan_export_audit",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.String(length=64), nullable=False),
        sa.Column("site_id", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(length=64), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("draft_id", sa.Uuid(), nullable=False),
        sa.Column("action", sa.String(length=32), nullable=False),
        sa.Column("operator", sa.String(length=64), nullable=False),
        sa.Column("file_name", sa.String(length=256), nullable=False),
        sa.Column("exported_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source_channel", sa.String(length=32), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_event_plan_export_audit_draft_id",
        "event_plan_export_audit",
        ["draft_id"],
    )
    op.create_index(
        "ix_event_plan_export_audit_org_id", "event_plan_export_audit", ["org_id"]
    )
    op.create_index(
        "ix_event_plan_export_audit_site_id", "event_plan_export_audit", ["site_id"]
    )


def downgrade() -> None:
    op.drop_table("event_plan_export_audit")
    op.drop_table("event_plan_draft")
