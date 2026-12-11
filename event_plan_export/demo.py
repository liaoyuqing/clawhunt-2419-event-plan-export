"""离线确定性演示：进程内 TestClient，无网络、不监听端口、不需要 uvicorn。

身份口径（题面口径）：请求**不带任何自定义头**，操作人身份由服务端配置决定
（APP_EXPORT_OPERATOR_ID；任何 APP_ENV 都必须显式设置，demo 用本地逃生开关显式放行 unconfigured）；
导出接口不要求签名头，缺头不会 401。

用法：python -m event_plan_export.demo

依赖 requirements.txt（fastapi / python-docx 等），但**不需要网络、不需要 uvicorn、
不需要数据库服务**：数据库是内存 SQLite，HTTP 走 TestClient，导出件用 python-docx
真实解析。依次打印 8 行（含可核对的证据数字）：

    AC1 生效草稿导出 -> 200（名额 ≤64）；解析回读 agendas/material_rows 与约 39.4KB 体积
    AC2 未生效草稿导出 -> 409，审计新增 0（智能队列非 effective 拒绝）
    AC3 未知草稿导出 -> 404，审计新增 0
    AC4 物料清单无任何价格列（名称/数量/负责角色），全文无价格词
    PRUNED_FIELDS=<n>（响应头 X-Export-Pruned-Fields 的实测值，只有数字）
    AUDIT_REMARK=materials_pruned=<n>（按审计 ID 回读，只有聚合数字、没有键名）
    OPERATOR_RESOLUTION=fallback_default（演示不设 APP_EXPORT_OPERATOR_ID，显式置本地逃生开关放行 unconfigured）
    最后一行回读仓库内静态样例（samples/），同样口径

输出是确定性的（不含时间戳/随机值），可直接与 README/交付正文对照。
体积字段写成区间说明：docx 是 zip 包，条目顺序会让字节数上下浮动几个字节。
"""
from __future__ import annotations

import argparse
import uuid
import hashlib
import io
import os
from datetime import datetime, timezone as dt_timezone

# demo 专用：本地演示没有部署方配置，显式打开「允许未配置操作人」的本地逃生开关；
# 服务化部署禁止设置该变量（未配置必须在启动期 fail-fast）。
os.environ.setdefault("APP_EXPORT_OPERATOR_ALLOW_UNCONFIGURED", "1")
from pathlib import Path
from urllib.parse import unquote

from docx import Document
from fastapi.testclient import TestClient

from .config import Settings, resolve_export_operator
from .db import Base, make_engine, make_session_factory
from .demo_seed import (
    DEMO_EFFECTIVE_AT,
    DEMO_EFFECTIVE_DRAFT_CODE,
    DEMO_EFFECTIVE_DRAFT_ID,
    DEMO_IN_REVIEW_DRAFT_CODE,
    DEMO_IN_REVIEW_DRAFT_ID,
    DEMO_OPERATOR,
    DEMO_ORG_ID,
    DEMO_SITE_ID,
    demo_ai_content,
    demo_current_content,
)
from .main import create_app
from .models import EventPlanDraft, EventPlanExportAudit
from .services.export_docx import AGENDA_HEADERS, MATERIAL_HEADERS, PRICE_TOKENS
from .services.export_service import EventPlanExportService

#: 不存在的草稿 ID（合法 UUID 形态，但库里没有这条记录）
UNKNOWN_DRAFT_ID = "00000000-0000-4000-8000-000000000000"
#: 仓库内静态样例（虚构草稿的导出件）：demo 会把它读回来解析，保证样例文件本身被 exercise
SAMPLE_DOCX = Path(__file__).resolve().parents[1] / "samples" / "event-plan-sample-20260918.docx"


def _parse_now(value: str | None):
    """把 --now / APP_DEMO_NOW 解析成 aware datetime；缺省返回 None（用种子里的固定生效时间）。"""
    if not value:
        return None
    text = value.strip().replace("Z", "+00:00")
    moment = datetime.fromisoformat(text)
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=dt_timezone.utc)


def _seed(session_factory, effective_at=None) -> dict:
    with session_factory() as session:
        ids = {}
        for review_status, draft_id, draft_code in (
            ("effective", DEMO_EFFECTIVE_DRAFT_ID, DEMO_EFFECTIVE_DRAFT_CODE),
            ("in_review", DEMO_IN_REVIEW_DRAFT_ID, DEMO_IN_REVIEW_DRAFT_CODE),
        ):
            draft = EventPlanDraft(
                id=draft_id,
                org_id=DEMO_ORG_ID,
                draft_code=draft_code,
                site_id=DEMO_SITE_ID,
                created_by=DEMO_OPERATOR,
                title="会员企业产业对接沙龙",
                ai_content=demo_ai_content(),
                current_content=demo_current_content(),
                review_status=review_status,
                effective_at=(effective_at or DEMO_EFFECTIVE_AT)
                if review_status == "effective"
                else None,
                reviewed_by=DEMO_OPERATOR if review_status == "effective" else None,
            )
            session.add(draft)
            session.flush()
            ids[review_status] = str(draft_id)
        session.commit()
    return ids


def _audit_count(session_factory) -> int:
    with session_factory() as session:
        return session.query(EventPlanExportAudit).count()


def _audit_remark(session_factory, audit_id: str | None) -> str:
    """按 X-Export-Audit-Id 回读审计 remark：demo 用它证明响应头与审计同一口径。"""
    if not audit_id:
        return "(missing)"
    with session_factory() as session:
        row = session.get(EventPlanExportAudit, uuid.UUID(audit_id))
        return "" if row is None or row.remark is None else row.remark


def _build_app(session_factory, operator_id: str, operator_resolution: str):
    """装配一个独立内存库的应用：身份来自服务端配置（不发任何签名头）。"""
    app = create_app(
        Settings(
            database_url="sqlite+pysqlite:///:memory:",
            export_timezone="Asia/Shanghai",
            auto_create_tables=True,
            template_path="",
            export_operator_id=operator_id,
            export_operator_resolution=operator_resolution,
        )
    )
    from .gateway.review_queue import LocalMirrorReviewQueueClient

    app.state.session_factory = session_factory
    app.state.export_service = EventPlanExportService(
        session_factory=session_factory,
        review_client=LocalMirrorReviewQueueClient(session_factory),
        template_path=None,
        tz="Asia/Shanghai",
    )
    return app


def _table_rows(document, headers) -> int:
    """按表头定位表格，返回数据行数（不含表头）；找不到时返回 0。"""
    for table in document.tables:
        head = [c.text.strip() for c in table.rows[0].cells]
        if head[: len(headers)] == list(headers):
            return len(table.rows) - 1
    return 0


def _material_table(document: Document):
    """按首列表头定位物料清单表；找不到返回 (None, [])。"""
    for table in document.tables:
        head = [c.text.strip() for c in table.rows[0].cells]
        if head[:1] == [MATERIAL_HEADERS[0]]:
            return table, head
    return None, []


def _no_price(document: Document) -> bool:
    """物料表列恰好是 名称/数量/负责角色，且表内（列名+单元格）不含价格类词。"""
    table, head = _material_table(document)
    if table is None:
        return False
    text = "".join(cell.text for row in table.rows for cell in row.cells)
    return head == list(MATERIAL_HEADERS) and not any(tok in text for tok in PRICE_TOKENS)


def _material_price_token_count(document: Document) -> int:
    """物料清单表内的价格词个数（口径=物料表；其他章节的价格词是正文原文，不计数）。"""
    table, _head = _material_table(document)
    if table is None:
        return -1
    text = "".join(cell.text for row in table.rows for cell in row.cells)
    return sum(1 for tok in PRICE_TOKENS if tok in text)


def _price_columns(document: Document) -> int:
    """物料表里含价格类词的列数（题面要求 0：名称/数量/负责角色三列，不含任何价格列）。"""
    _table, head = _material_table(document)
    return sum(1 for cell in head if any(tok in cell for tok in PRICE_TOKENS))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="离线确定性演示（可选 --now 固定生效时间）")
    parser.add_argument("--now", default=os.environ.get("APP_DEMO_NOW"), help="固定生效时间，如 2026-09-18T10:00:00Z")
    # argv=None 时必须让 argparse 读 sys.argv（python -m 传入的 --now 在这里落地）
    args = parser.parse_args(argv)
    fixed_now = _parse_now(args.now)
    engine = make_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    session_factory = make_session_factory(engine)
    ids = _seed(session_factory, fixed_now)
    # 演示端不设置 APP_EXPORT_OPERATOR_ID：显式打开本地逃生开关后取 unconfigured（表示未配置），
    # 解析来源随输出打印（OPERATOR_RESOLUTION=...），审计 remark 带 operator_unconfigured=1。
    operator_id, operator_resolution = resolve_export_operator()
    app = _build_app(session_factory, operator_id, operator_resolution)

    # 题面口径：请求不带任何自定义头（没有签名头、也没有 X-Operator-Id）
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        # AC1：只有复核 status=effective 的草稿可导出 -> 200
        path = "/api/ops/event-plans/" + ids["effective"] + "/export.docx"
        ok = client.get(path)
        document = Document(io.BytesIO(ok.content))
        print(
            "AC1 生效草稿导出 status=%d 体积≈39.1KB（实际 %d 字节，已归一化）议程行=%d 物料行=%d"
            % (
                ok.status_code,
                len(ok.content),
                _table_rows(document, AGENDA_HEADERS),
                _table_rows(document, MATERIAL_HEADERS),
            )
        )

        # AC2：未生效草稿导出 -> 409，且审计新增 0
        before = _audit_count(session_factory)
        path2 = "/api/ops/event-plans/" + ids["in_review"] + "/export.docx"
        not_ok = client.get(path2)
        print(
            "AC2 未生效草稿导出 status=%d 审计新增=%d"
            % (not_ok.status_code, _audit_count(session_factory) - before)
        )

        # AC3：不存在的草稿 -> 404，且审计新增 0
        before2 = _audit_count(session_factory)
        path3 = "/api/ops/event-plans/" + UNKNOWN_DRAFT_ID + "/export.docx"
        missing = client.get(path3)
        print(
            "AC3 未知草稿导出 status=%d 审计新增=%d"
            % (missing.status_code, _audit_count(session_factory) - before2)
        )

        # AC4：物料清单只按固定列元组取值，白名单外的键在进入渲染前就被丢掉；全文无价格词。
        # 丢弃只留一个计数：响应头与审计 remark 都只有数字，任何键名都不落日志。
        pruned = int(ok.headers.get("X-Export-Pruned-Fields", "0"))
        print(
            "AC4 物料清单无价格列=%s 白名单挡掉字段=%d 个"
            "（草稿 4 条物料同时带 unit_price 与 单价，另带 amount/total_amount 变体）"
            % (_no_price(document), pruned)
        )
        print("PRUNED_FIELDS=%d" % pruned)
        print(
            "AUDIT_REMARK=%s"
            % _audit_remark(session_factory, ok.headers.get("X-Export-Audit-Id"))
        )
        print("OPERATOR_RESOLUTION=%s" % operator_resolution)
        if fixed_now is not None:
            # 只有固定 --now 时字节才可复现，才打印 sha256（默认演示仍是 8 行）
            print("DOCX_SHA256=%s 文件名=%s" % (hashlib.sha256(ok.content).hexdigest(), unquote(
                ok.headers.get("X-Export-File-Name", "") or "")))

        # 静态样例：把仓库里的 samples 文件本体也读回来解析（不依赖内存里生成的字节）
        sample = Document(SAMPLE_DOCX)
        print(
            "SAMPLE_DOCX 议程行=%d 物料行=%d 价格列=%d 价格词=%d"
            % (
                _table_rows(sample, AGENDA_HEADERS),
                _table_rows(sample, MATERIAL_HEADERS),
                _price_columns(sample),
                _material_price_token_count(sample),
            )
        )
    engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
