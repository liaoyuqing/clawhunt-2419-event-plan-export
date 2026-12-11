"""pytest 夹具：内存 SQLite + 虚构草稿数据。

每个测试用独立内存库，互不干扰；不使用任何真实数据、不需要任何密钥。

身份口径（题面口径）：导出接口的操作人身份**由服务端配置决定**（app.state.export_operator_id，
来源是环境变量 APP_EXPORT_OPERATOR_ID；未配置时默认启动即失败，测试进程显式打开本地逃生开关）。
请求不携带任何签名头，带上 identity 头也不参与判定；因此这里没有任何签名夹具。
"""
from __future__ import annotations

import os
import uuid

# 测试进程专用：在 import event_plan_export.main（模块级 create_app）之前显式放行 unconfigured。
# 需要验证「未置开关即启动失败」的用例会用 monkeypatch.delenv 撤掉它。
os.environ.setdefault("APP_EXPORT_OPERATOR_ALLOW_UNCONFIGURED", "1")
from datetime import datetime, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from event_plan_export.config import Settings
from event_plan_export.db import Base, make_engine, make_session_factory
from event_plan_export.demo_seed import (
    DEMO_EFFECTIVE_AT,
    DEMO_OPERATOR,
    DEMO_ORG_ID,
    DEMO_SITE_ID,
    demo_ai_content,
    demo_current_content,
)
from event_plan_export.gateway.review_queue import LocalMirrorReviewQueueClient
from event_plan_export.main import create_app
from event_plan_export.models import EventPlanDraft, EventPlanExportAudit
from event_plan_export.services.export_service import EventPlanExportService


def export_path(draft_id) -> str:
    return f"/api/ops/event-plans/{draft_id}/export.docx"


def export_get(client, draft_id, **kwargs):
    """无任何自定义头的导出请求（题面口径：身份来自服务端配置）。"""
    return client.get(export_path(draft_id), **kwargs)


def server_headers(operator_id: str = DEMO_OPERATOR) -> dict:
    """兼容旧用例的占位：请求头不参与身份判定，返回空头。

    保留函数是为了让用例显式表达「即使客户端想声明身份，也只是被忽略的字符串」。
    """
    return {}


#: 准入相关用例的固定令牌（虚构值，只在本进程内存里比对，不入库、不落日志）。
TEST_EXPORT_TOKEN = "test-only-token-4f9c1e7b"

#: 用例分组：正文与证据里的「总数 = 各组之和」都由这里现算，避免手写到加错。
CASE_GROUPS = {
    "AC1": "tests/test_ac1_not_effective_returns_409.py",
    "AC2": "tests/test_ac2_agenda_rows_match.py",
    "AC3": "tests/test_ac3_no_price_columns.py",
    "AC4": "tests/test_ac4_audit_record.py",
    "裁剪": "tests/test_materials_pruning_no_key_names.py",
    "结构": "tests/test_export_document_structure.py",
    "安全": "tests/test_security_identity_and_input.py",
    "反射": "tests/test_reflection_schema_parity.py",
    "链路": "tests/test_seed_pipeline_determinism.py",
    "归一": "tests/test_docx_normalization_preserves_text.py",
    "契约": "tests/test_normalization_contract.py",
    "守卫": "tests/test_repo_paths_ascii.py",
    "价格词": "tests/test_no_price_words_in_export.py",
    "归因": "tests/test_operator_resolution.py",
    "准入": "tests/test_export_auth_token.py",
    "准入复核": "tests/test_export_auth_ready.py",
    "并发": "tests/test_export_concurrency.py",
    "文件名": "tests/test_export_file_name_whitelist.py",
    "确定性": "tests/test_byte_determinism.py",
    "文件名安全": "tests/test_file_name_unicode_safety.py",
    "发布自检": "tests/test_preflight_deploy.py",
}


def make_app(
    database_url: str, template_path: str = "", export_auth_token: str = ""
) -> FastAPI:
    """构造应用（取证脚本用；身份只来自服务端配置，进程环境里没有任何密钥）。

    export_auth_token 为空 => 准入未启用（auth_mode=disabled，仅在非生产允许）；
    给定令牌 => auth_mode=token，导出必须带 Authorization: Bearer <token>。
    """
    settings = Settings(
        database_url=database_url,
        export_timezone="Asia/Shanghai",
        auto_create_tables=False,
        template_path=template_path,
        export_operator_id=DEMO_OPERATOR,
        export_auth_token=export_auth_token,
        export_auth_mode="token" if export_auth_token else "disabled",
    )
    return create_app(settings)


def wire_app(app: FastAPI, session_factory, template_path: str | None = None) -> FastAPI:
    """把应用的各依赖指向给定的会话工厂（内存库与测试库共用一份）"""
    app.state.session_factory = session_factory
    app.state.export_service = EventPlanExportService(
        session_factory=session_factory,
        review_client=LocalMirrorReviewQueueClient(session_factory),
        template_path=template_path,
        tz="Asia/Shanghai",
    )
    return app


@pytest.fixture()
def engine():
    eng = make_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(bind=eng)
    yield eng
    eng.dispose()


@pytest.fixture()
def session_factory(engine):
    return make_session_factory(engine)


@pytest.fixture()
def client(session_factory):
    """测试客户端：数据库指向内存 SQLite，身份来自服务端配置（不发任何认证头）。

    准入未启用（auth_mode=disabled）：这是非生产默认口径，题面要求的正常导出路径。
    """
    app = wire_app(make_app("sqlite+pysqlite:///:memory:"), session_factory)
    with TestClient(app, client=("127.0.0.1", 50000)) as test_client:
        yield test_client


@pytest.fixture()
def token_client(session_factory):
    """启用了准入的测试客户端：导出必须带 Authorization: Bearer <TEST_EXPORT_TOKEN>。"""
    app = wire_app(
        make_app("sqlite+pysqlite:///:memory:", export_auth_token=TEST_EXPORT_TOKEN),
        session_factory,
    )
    with TestClient(app, client=("127.0.0.1", 50000)) as test_client:
        yield test_client


#: 专用准入头的头名（与 security.EXPORT_TOKEN_HEADER 同源，避免用例里各写一份字面量）。
EXPORT_TOKEN_HEADER_NAME = "X-Export-Token"


def token_header(token: str) -> dict:
    """X-Export-Token 头（首选通道；令牌只在本进程内存里比对，不写进任何文件）。"""
    return {EXPORT_TOKEN_HEADER_NAME: token}


def bearer(token: str) -> dict:
    """Authorization: Bearer 头（兼容通道，优先度低于 X-Export-Token）。"""
    return {"Authorization": "Bearer " + token}


def make_draft(
    session_factory,
    review_status: str = "effective",
    title: str = "会员企业产业对接沙龙",
    content: dict | None = None,
) -> EventPlanDraft:
    """落一条虚构草稿"""
    with session_factory() as session:
        draft = EventPlanDraft(
            org_id=DEMO_ORG_ID,
            site_id=DEMO_SITE_ID,
            created_by=DEMO_OPERATOR,
            title=title,
            ai_content=demo_ai_content(),
            current_content=content if content is not None else demo_current_content(),
            review_status=review_status,
            effective_at=DEMO_EFFECTIVE_AT if review_status == "effective" else None,
            reviewed_by="review_demo_user" if review_status == "effective" else None,
        )
        session.add(draft)
        session.commit()
        session.refresh(draft)
        session.expunge(draft)
        return draft


@pytest.fixture()
def effective_draft(session_factory):
    return make_draft(session_factory, review_status="effective")


@pytest.fixture()
def draft_in_review(session_factory):
    return make_draft(session_factory, review_status="in_review")


@pytest.fixture()
def draft_draft_status(session_factory):
    return make_draft(session_factory, review_status="draft")


@pytest.fixture()
def rejected_draft(session_factory):
    return make_draft(session_factory, review_status="rejected")


@pytest.fixture()
def audit_rows(session_factory):
    """读取全部审计记录"""

    def _read():
        with session_factory() as session:
            return session.query(EventPlanExportAudit).all()

    return _read


@pytest.fixture()
def export_service(session_factory):
    return EventPlanExportService(
        session_factory=session_factory,
        review_client=LocalMirrorReviewQueueClient(session_factory),
        template_path=None,
        tz="Asia/Shanghai",
    )


@pytest.fixture()
def export_endpoint(draft_id) -> str:
    return f"/api/ops/event-plans/{draft_id}/export.docx"


@pytest.fixture()
def draft_id() -> uuid.UUID:
    return uuid.uuid4()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)
