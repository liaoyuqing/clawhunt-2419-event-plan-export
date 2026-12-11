"""导出用例：校验复核状态 -> 取最终稿 -> 渲染 Word -> 写审计。

并发口径（见 README「并发」一节）：
  导出 = 只读渲染 + 一次 INSERT。整条用例不用行锁，也不做「先查后写」的幂等判重；
  审计表没有唯一约束，因此同一草稿的并发导出**各自**追加 1 条审计：
  审计行数恒等于导出次数，不会互相覆盖也不会被吞。渲染只依赖草稿内容与模板，
  归一化后字节可复现，所以并发两次得到的两份 docx 逐字节相同（sha256 一致）。"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone as dt_timezone

from sqlalchemy.orm import Session, sessionmaker

from ..gateway.review_queue import (
    REVIEW_STATUS_EFFECTIVE,
    LocalMirrorReviewQueueClient,
    ReviewQueueClient,
)
from ..models import EventPlanDraft, EventPlanExportAudit
from ..schemas import EventPlanContent
from ..config import (
    AUTH_MODES,
    AUTH_MODE_DISABLED,
    OPERATOR_RESOLUTION_FALLBACK,
)
from ..security import CLIENT_SCOPES
from .export_docx import RenderedDocument, render_event_plan_docx

def _aware(moment: datetime) -> datetime:
    """把无时区的时间视为 UTC（SQLite 读回来会丢 tzinfo）。"""
    if moment.tzinfo is None:
        return moment.replace(tzinfo=dt_timezone.utc)
    return moment


class DraftNotFoundError(Exception):
    """草稿不存在或已软删除。"""


class DraftNotEffectiveError(Exception):
    """草稿尚未生效（复核队列 status != effective）。"""

    def __init__(self, status: str) -> None:
        super().__init__(f"draft status={status}")
        self.status = status


@dataclass(frozen=True)
class ExportResult:
    document: RenderedDocument
    audit_id: uuid.UUID
    exported_at: datetime
    draft_id: uuid.UUID
    #: 草稿生效时间（页脚、文件名与 ASCII 兜底名共用的日期来源）；
    #: 数据缺失（effective 但 effective_at 为空）时为 None，日期段回落到 exported_at
    effective_at: datetime | None
    #: 物料行被固定列元组丢掉的键个数（只留聚合计数，键名不落库、不进日志）
    materials_pruned: int = 0
    #: 身份来源（env = 显式配置；fallback_default = 仅本地逃生开关放行 unconfigured）
    operator_resolution: str = "env"
    #: 准入模式（token = 请求带过匹配令牌；disabled = 部署未启用准入的放行模式）
    auth_mode: str = AUTH_MODE_DISABLED


def _resolve_draft(session: Session, draft_id: uuid.UUID) -> EventPlanDraft | None:
    """按主键取草稿；draft_id 已由路由层按 uuid.UUID 校验，这里只做等值查询。"""
    return session.get(EventPlanDraft, draft_id)


class EventPlanExportService:
    """活动方案导出服务。"""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        review_client: ReviewQueueClient | None = None,
        template_path: str | None = None,
        tz: str = "Asia/Shanghai",
    ) -> None:
        self._session_factory = session_factory
        self._review_client = review_client or LocalMirrorReviewQueueClient(session_factory)
        self._template_path = template_path
        self._tz = tz

    def export(
        self,
        draft_id: uuid.UUID,
        operator: str,
        operator_resolution: str = "env",
        client_scope: str = "unset",
        auth_mode: str = AUTH_MODE_DISABLED,
    ) -> ExportResult:
        """执行一次导出；draft_id 是路由层校验过的 UUID 主键。

        auth_mode 由路由层在准入校验通过后传入（token / disabled），用例层只落库不判定：
        令牌值与校验过程都不进这一层，因此用例层日志与审计里永远不可能出现令牌。
        """
        # 显式断言：用例层只接收已分类好的来源类别字符串，不在导出过程中再碰 request
        if client_scope not in CLIENT_SCOPES:
            raise ValueError(
                f"client_scope must be one of {CLIENT_SCOPES}, got {client_scope!r}"
            )
        if auth_mode not in AUTH_MODES:
            raise ValueError(
                f"auth_mode must be one of {AUTH_MODES}, got {auth_mode!r}"
            )
        with self._session_factory() as session:
            draft = _resolve_draft(session, draft_id)
            if draft is None or draft.deleted_at is not None:
                raise DraftNotFoundError(str(draft_id))
            draft_uuid = draft.id

            state = self._review_client.get_review_state(draft_uuid)
            status = state.status if state is not None else draft.review_status
            if status != REVIEW_STATUS_EFFECTIVE:
                raise DraftNotEffectiveError(status)

            # 题面口径：409 只由 status 决定。effective 但缺 effective_at 属于数据缺失，
            # 仍按 200 导出：页脚写「生效时间未记录」，文件名日期段回落到导出发生时刻。
            # 正常链路里 effective 草稿必有 effective_at，兜底只为不把数据缺失误判成未生效。
            effective_at = draft.effective_at
            exported_at = datetime.now(dt_timezone.utc)
            content = EventPlanContent.model_validate(draft.current_content or {})
            rendered = render_event_plan_docx(
                content=content,
                title=draft.title,
                draft_id=str(draft.id),
                effective_at=_aware(effective_at) if effective_at is not None else None,
                template_path=self._template_path,
                tz=self._tz,
                exported_at=exported_at,
            )

            # 审计口径：物料丢弃计数之外，只有「逃生开关放行的未配置身份」会多一个标记。
            # 不允许静默回落：带 operator_unconfigured=1 的审计行一定能被筛选出来复核。
            remark = f"materials_pruned={rendered.materials_pruned}"
            if operator_resolution == OPERATOR_RESOLUTION_FALLBACK:
                remark += " operator_unconfigured=1"

            audit = EventPlanExportAudit(
                draft_id=draft.id,
                action="export_docx",
                operator=operator,
                file_name=rendered.file_name,
                # 审计记录的是「导出发生时刻」；页脚与文件名优先用 draft.effective_at（生效时刻）
                exported_at=exported_at,
                source_channel="internal_download",
                # 物料行被固定列元组丢弃的键个数（只有数字，不写键名/值/原 JSON 片段）
                remark=remark,
                # 身份来源（env / fallback_default），供复核确认归属方式
                operator_resolution=operator_resolution,
                # 只记来源类别（loopback/remote/unset），不落 IP 地址
                client_scope=client_scope,
                # 准入模式（token / disabled）：只记「走没走过令牌校验」，不记令牌本身
                auth_mode=auth_mode,
                org_id=draft.org_id,
                site_id=draft.site_id,
                created_by=operator,
            )
            session.add(audit)
            session.commit()
            audit_id = audit.id

        return ExportResult(
            document=rendered,
            audit_id=audit_id,
            exported_at=audit.exported_at,
            draft_id=draft_uuid,
            effective_at=_aware(effective_at) if effective_at is not None else None,
            materials_pruned=rendered.materials_pruned,
            operator_resolution=operator_resolution,
            auth_mode=auth_mode,
        )
