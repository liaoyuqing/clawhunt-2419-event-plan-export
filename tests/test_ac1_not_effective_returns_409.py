"""AC1：未生效草稿导出返回 409（接口测试）。"""
from __future__ import annotations

import pytest

from tests.conftest import export_get, export_path, make_draft


@pytest.mark.parametrize("status", ["draft", "in_review", "rejected"])
def test_non_effective_draft_export_returns_409(session_factory, client, status):
    draft = make_draft(session_factory, review_status=status)
    response = export_get(client, draft.id)
    assert response.status_code == 409, response.text
    assert status in response.text


def test_effective_draft_export_returns_200(session_factory, client):
    """反向对照：生效草稿导出 200。"""
    draft = make_draft(session_factory, review_status="effective")
    response = export_get(client, draft.id)
    assert response.status_code == 200


def test_missing_draft_returns_404(client):
    response = client.get(
        "/api/ops/event-plans/00000000-0000-0000-0000-000000000000/export.docx"
    )
    assert response.status_code == 404


def test_non_effective_export_writes_no_audit(session_factory, client, audit_rows):
    """未生效导出不应留下审计记录。"""
    draft = make_draft(session_factory, review_status="in_review")
    export_get(client, draft.id)
    assert audit_rows() == []


def test_effective_draft_without_effective_at_still_exports(session_factory, client, audit_rows):
    """AC1 口径：409 只由 status 决定；effective 但缺 effective_at（数据缺失）仍导出 200。"""
    import io
    from datetime import timezone as dt_timezone
    from urllib.parse import unquote
    from zoneinfo import ZoneInfo

    from docx import Document

    from event_plan_export.models import EventPlanDraft

    draft = make_draft(session_factory, review_status="effective")
    with session_factory() as session:
        row = session.get(EventPlanDraft, draft.id)
        row.effective_at = None
        session.commit()

    response = export_get(client, draft.id)
    assert response.status_code == 200, response.text
    assert response.content[:2] == b"PK"
    # 审计照记 1 条：数据缺失不改变「生效草稿导出成功」这一事实
    assert len(audit_rows()) == 1

    doc = Document(io.BytesIO(response.content))
    footer_text = " ".join(p.text for p in doc.sections[0].footer.paragraphs)
    assert "生效时间未记录" in footer_text
    assert "{{" not in footer_text

    # 文件名日期段与 ASCII 兜底名改用导出发生时刻（审计 exported_at 的上海时区日期）
    exported_at = audit_rows()[0].exported_at
    if exported_at.tzinfo is None:
        exported_at = exported_at.replace(tzinfo=dt_timezone.utc)
    day = exported_at.astimezone(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d")
    disposition = response.headers["content-disposition"]
    fallback = disposition.split('filename="', 1)[1].split('"', 1)[0]
    decoded = unquote(disposition.split("filename*=UTF-8''", 1)[1].strip().strip('"'))
    assert fallback == f"event-plan-{day}.docx"
    assert decoded == f"活动方案_会员企业产业对接沙龙_{day}.docx"
