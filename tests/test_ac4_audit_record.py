"""AC4：每次导出在审计表中新增 1 条记录（单元测试）。"""
from __future__ import annotations

import pytest

from event_plan_export.demo_seed import DEMO_OPERATOR
from event_plan_export.models import EventPlanDraft, EventPlanExportAudit
from tests.conftest import export_get, export_path, make_draft


def test_each_export_adds_one_audit_record(session_factory, export_service, audit_rows):
    draft = make_draft(session_factory, review_status="effective")

    assert audit_rows() == []
    export_service.export(draft_id=draft.id, operator="ops_2026")
    rows = audit_rows()
    assert len(rows) == 1

    export_service.export(draft_id=draft.id, operator="ops_2026")
    rows = audit_rows()
    assert len(rows) == 2

    export_service.export(draft_id=draft.id, operator="ops_2026")
    rows = audit_rows()
    assert len(rows) == 3


def test_audit_record_fields(session_factory, export_service, audit_rows):
    draft = make_draft(session_factory, review_status="effective")
    result = export_service.export(draft_id=draft.id, operator="ops_2026_42")

    row = audit_rows()[0]
    assert row.id == result.audit_id
    assert row.draft_id == draft.id
    assert row.operator == "ops_2026_42"
    assert row.action == "export_docx"
    assert row.exported_at is not None
    assert row.file_name.startswith("活动方案_")
    assert row.file_name.endswith(".docx")
    assert row.source_channel == "internal_download"
    # 身份来源记 current_user：默认参数即调用方传入的当前用户（不是请求自报，也不是回落值）
    assert row.operator_resolution == "current_user"


def test_audit_records_only_for_effective_draft(session_factory, export_service, audit_rows):
    from event_plan_export.services.export_service import DraftNotEffectiveError

    draft = make_draft(session_factory, review_status="in_review")
    try:
        export_service.export(draft_id=draft.id, operator="ops_2026")
    except DraftNotEffectiveError:
        pass
    else:  # pragma: no cover - 期望异常
        raise AssertionError("未生效草稿不应导出成功")
    assert audit_rows() == []


def test_audit_row_is_persisted_in_table(session_factory, export_service):
    """审计确实落在 event_plan_export_audit 表里。"""
    draft = make_draft(session_factory, review_status="effective")
    export_service.export(draft_id=draft.id, operator="ops_2026")
    with session_factory() as session:
        count = session.query(EventPlanExportAudit).count()
    assert count == 1


def test_http_export_also_writes_audit(session_factory, client, audit_rows):
    """HTTP 导出（不带任何认证头）也写审计，operator 取本次请求的当前用户（测试注入桩）。"""
    draft = make_draft(session_factory, review_status="effective")
    response = export_get(client, draft.id)
    assert response.status_code == 200
    rows = audit_rows()
    assert len(rows) == 1
    assert rows[0].operator == DEMO_OPERATOR
    assert rows[0].operator_resolution == "current_user"
    assert rows[0].draft_id == draft.id


def test_same_operator_repeat_export_keeps_two_audit_rows(session_factory, client, audit_rows):
    """同一运营对同一草稿连续导出两次：HTTP 两次 200、审计 2 条、id 不同。

    同一当前用户连续两次请求，两次导出的 operator 相同；审计表不设唯一约束，
    因此两次都必须各记一条（这是 AC4「每次导出 +1」的边界，不能被唯一约束挡住）。
    """
    draft = make_draft(session_factory, review_status="effective")
    path = export_path(draft.id)

    first = client.get(path)
    second = client.get(path)

    assert first.status_code == 200
    assert second.status_code == 200

    rows = audit_rows()
    assert len(rows) == 2
    assert rows[0].id != rows[1].id
    assert rows[0].draft_id == rows[1].draft_id == draft.id
    assert rows[0].operator == rows[1].operator == DEMO_OPERATOR


def test_audit_records_client_scope_not_ip(session_factory, client, audit_rows):
    """审计只记来源类别（loopback/remote/unset），列里不出现任何 IP 字面。"""
    import re

    draft = make_draft(session_factory, review_status="effective")
    response = export_get(client, draft.id)
    assert response.status_code == 200
    row = audit_rows()[0]
    assert row.client_scope in ("loopback", "remote", "unset")
    assert not re.search(r"\d{1,3}(\.\d{1,3}){3}", row.client_scope or "")
    assert row.client_scope == "loopback"


def test_direct_service_call_with_unset_scope_writes_unset_audit(
    session_factory, export_service, audit_rows
):
    """不走 HTTP 直接调 service（程序化调用）：client_scope='unset'，不抛异常，审计照记。"""
    draft = make_draft(session_factory, review_status="effective")

    result = export_service.export(
        draft_id=draft.id, operator="ops_2026", client_scope="unset"
    )

    assert result.audit_id is not None
    rows = audit_rows()
    assert len(rows) == 1
    assert rows[0].client_scope == "unset"
    assert rows[0].draft_id == draft.id


def test_invalid_client_scope_is_rejected_before_any_write(
    session_factory, export_service, audit_rows
):
    """用例层只收已分类好的字符串：非法取值在落库前就被拒绝，审计 0 行。"""
    draft = make_draft(session_factory, review_status="effective")

    with pytest.raises(ValueError):
        export_service.export(
            draft_id=draft.id, operator="ops_2026", client_scope="not-a-scope"
        )

    assert audit_rows() == []


def test_audit_write_failure_leaves_zero_rows_and_draft_untouched(
    session_factory, export_service, audit_rows
):
    """审计原子性：写入阶段抛错 -> 审计表 0 行，草稿与配额（行数）都不变。"""
    from sqlalchemy import event
    from sqlalchemy.orm import Session as OrmSession

    draft = make_draft(session_factory, review_status="effective")

    def _fail_on_audit_flush(session, flush_context, instances):
        if any(isinstance(obj, EventPlanExportAudit) for obj in session.new):
            raise RuntimeError("simulated audit write failure")

    event.listen(OrmSession, "before_flush", _fail_on_audit_flush)
    try:
        with pytest.raises(RuntimeError):
            export_service.export(draft_id=draft.id, operator="ops_2026")
    finally:
        event.remove(OrmSession, "before_flush", _fail_on_audit_flush)

    assert audit_rows() == []
    with session_factory() as session:
        row = session.get(EventPlanDraft, draft.id)
        assert row is not None
        assert row.review_status == "effective"
        assert row.effective_at is not None
        # 草稿行数与审计行数都不变（导出失败不产生任何持久化副作用）
        assert session.query(EventPlanDraft).count() == 1
        assert session.query(EventPlanExportAudit).count() == 0
