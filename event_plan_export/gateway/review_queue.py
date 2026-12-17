"""S5-GW（模型网关与 AI 复核队列）接口桩。

生产对接点（本单先用接口桩跑通，README 有说明）：
- 复核队列权威状态由 S5-GW 提供：GET {S5_GW_BASE}/api/v1/review-queue/event-plans/{draft_id}
  返回 {draft_id, status, effective_at, reviewed_by, remark}。
- 本实现 LocalMirrorReviewQueueClient 直接读取本地 event_plan_draft.review_status 镜像列，
  语义与上面的接口一致；换成真实客户端只要实现 ReviewQueueClient 协议即可，
  业务代码无需改动（依赖注入，见 app.main.create_app）。
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from sqlalchemy.orm import Session, sessionmaker

from ..models import EventPlanDraft

REVIEW_STATUS_DRAFT = "draft"
REVIEW_STATUS_IN_REVIEW = "in_review"
REVIEW_STATUS_EFFECTIVE = "effective"
REVIEW_STATUS_REJECTED = "rejected"

REVIEW_STATUSES = (
    REVIEW_STATUS_DRAFT,
    REVIEW_STATUS_IN_REVIEW,
    REVIEW_STATUS_EFFECTIVE,
    REVIEW_STATUS_REJECTED,
)


@dataclass(frozen=True)
class ReviewState:
    """复核队列里一条草稿的状态快照。"""

    draft_id: uuid.UUID
    status: str
    effective_at: datetime | None
    reviewed_by: str | None


class ReviewQueueClient(Protocol):
    """复核队列读取接口（生产实现由 S5-GW 提供）。"""

    def get_review_state(self, draft_id: uuid.UUID) -> ReviewState | None: ...


class LocalMirrorReviewQueueClient:
    """复核队列接口桩：从本地镜像列读取状态。"""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    def get_review_state(self, draft_id: uuid.UUID) -> ReviewState | None:
        with self._session_factory() as session:
            draft = session.get(EventPlanDraft, draft_id)
            if draft is None or draft.deleted_at is not None:
                return None
            return ReviewState(
                draft_id=draft.id,
                status=draft.review_status,
                effective_at=draft.effective_at,
                reviewed_by=draft.reviewed_by,
            )
