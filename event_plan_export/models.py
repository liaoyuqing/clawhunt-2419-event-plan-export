"""业务表：活动方案草稿 + 导出审计。

统一技术约定：业务表统一含 id(UUID)、org_id、site_id、created_at、created_by、
updated_at、deleted_at（软删除）；金额一律以「分」存整数；本单不涉及金额字段。

身份口径：审计 operator 是每次导出请求的当前用户（鉴权工单提供，见 current_user.py），
库里**不存任何密钥**，也没有运营白名单表——请求头不参与身份判定，
因此不存在「用库里的密钥验签」这条路径。
准入口径：可选的 APP_EXPORT_TOKEN 只存在进程环境里（可选准入），审计只留 auth_mode
（token / disabled）这个模式名，不落令牌值、不落长度与指纹。
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import JSON, DateTime, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class BusinessRecordMixin:
    """公共列：UUID 主键 + 归属 + 审计时间 + 软删除。"""

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    org_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    created_by: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )


class EventPlanDraft(BusinessRecordMixin, Base):
    """活动方案草稿。

    ai_content      —— AI 原稿（模型网关产出，仅留存，不作为导出源）
    current_content —— 人工复核后的最终稿（导出的唯一内容来源）
    review_status   —— 复核队列状态，取值 draft / in_review / effective / rejected
    """

    __tablename__ = "event_plan_draft"

    title: Mapped[str] = mapped_column(String(200), nullable=False)
    #: 业务编号（人可读，可直接复制进复现命令）；主键仍是 UUID，满足统一技术约定
    draft_code: Mapped[str | None] = mapped_column(
        String(64), nullable=True, unique=True, index=True
    )
    ai_content: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    current_content: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    review_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="draft", index=True
    )
    effective_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    reviewed_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    review_remark: Mapped[str | None] = mapped_column(String(256), nullable=True)


class EventPlanExportAudit(BusinessRecordMixin, Base):
    """导出审计：每次成功导出一条记录（只追加，不更新、不删除）。

    审计表不设唯一约束：同一运营对同一草稿重复导出必须每次都留一条。
    operator 列写本次请求的当前用户 user_id；不存任何调用凭据（本单没有调用凭据）。
    """

    __tablename__ = "event_plan_export_audit"

    draft_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True, index=True
    )
    action: Mapped[str] = mapped_column(String(32), nullable=False, default="export_docx")
    operator: Mapped[str] = mapped_column(String(64), nullable=False)
    file_name: Mapped[str] = mapped_column(String(256), nullable=False)
    exported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    source_channel: Mapped[str] = mapped_column(
        String(32), nullable=False, default="internal_download"
    )
    #: 备注：被白名单挡下的价格类字段名（逗号拼接，空则 NULL），供验收核对 AC3
    #: 上限 512：中英文键各 4 条物料时约 187 字符，必须完整保留、不能截断成半个键名
    remark: Mapped[str | None] = mapped_column(String(512), nullable=True)
    #: 身份来源：current_user（每次请求向鉴权工单接口解析的当前用户）；历史行可能为 env
    operator_resolution: Mapped[str | None] = mapped_column(String(32), nullable=True)
    #: 调用来源类别：loopback / remote / unset；只记类别，不记地址（不存 IP）
    client_scope: Mapped[str | None] = mapped_column(String(16), nullable=True)
    #: 准入模式：token（请求出示过匹配令牌：X-Export-Token 或 Bearer）/ disabled（部署未启用准入，放行）
    #: 只记模式名，不存令牌、不存令牌长度/指纹，因此审计表里不可能有凭据
    auth_mode: Mapped[str | None] = mapped_column(String(16), nullable=True)
