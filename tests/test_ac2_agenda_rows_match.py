"""AC2：用 python-docx 读回样例文件，可解析出议程表且行数与草稿 agenda 项数一致。"""
from __future__ import annotations

import io
from contextlib import redirect_stdout

from docx import Document

from event_plan_export.demo_seed import demo_current_content
from event_plan_export.services.export_docx import AGENDA_HEADERS
from tests.conftest import export_get, export_path, make_draft


def _agenda_table(doc: Document):
    """按表头定位议程表。"""
    for table in doc.tables:
        header = [cell.text.strip() for cell in table.rows[0].cells]
        if header == list(AGENDA_HEADERS):
            return table
    raise AssertionError("未找到议程表")


def test_exported_docx_agenda_rows_equal_draft_agenda_count(session_factory, client):
    draft = make_draft(session_factory, review_status="effective")
    response = export_get(client, draft.id)
    assert response.status_code == 200

    doc = Document(io.BytesIO(response.content))
    table = _agenda_table(doc)

    # 表头行不计入条目数
    data_rows = len(table.rows) - 1
    expected = len(demo_current_content()["agenda"])
    assert expected == 5
    assert data_rows == expected, (data_rows, expected)


def test_sample_docx_agenda_rows_equal_draft_agenda_count():
    """直接读仓库里交付的样例文件：议程表可解析，数据行数 = 草稿 agenda 项数。"""
    import json
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    summary = json.loads((root / "samples" / "sample-export.json").read_text(encoding="utf-8"))
    doc = Document(str(root / summary["sample_path"]))
    table = _agenda_table(doc)

    assert summary["draft_effective"] is True
    assert len(table.rows) - 1 == summary["agenda_items_in_draft"]
    assert len(table.rows) - 1 == 5


def test_exported_docx_agenda_cells_match_draft_content(session_factory, client):
    """逐格核对议程表内容来自最终稿。"""
    draft = make_draft(session_factory, review_status="effective")
    response = export_get(client, draft.id)
    doc = Document(io.BytesIO(response.content))
    table = _agenda_table(doc)

    expected_rows = [
        [
            item["time"],
            item["segment"],
            item["purpose"],
            item["modality"],
            item["owner_role"],
        ]
        for item in demo_current_content()["agenda"]
    ]
    actual_rows = [[cell.text.strip() for cell in row.cells] for row in table.rows[1:]]
    assert actual_rows == expected_rows


def test_export_uses_current_content_not_ai_content(session_factory, client):
    """导出内容必须取最终稿：AI 原稿只有 2 项议程，最终稿 5 项。"""
    from event_plan_export.demo_seed import demo_ai_content

    draft = make_draft(session_factory, review_status="effective")
    response = export_get(client, draft.id)
    doc = Document(io.BytesIO(response.content))
    table = _agenda_table(doc)

    assert len(demo_ai_content()["agenda"]) == 2
    assert len(table.rows) - 1 == len(demo_current_content()["agenda"])
    full_text = "\n".join(p.text for p in doc.paragraphs)
    assert "AI 原稿" not in full_text


def test_agenda_table_headers_exact(session_factory, client):
    draft = make_draft(session_factory, review_status="effective")
    response = export_get(client, draft.id)
    doc = Document(io.BytesIO(response.content))
    table = _agenda_table(doc)
    assert [cell.text.strip() for cell in table.rows[0].cells] == [
        "时间",
        "环节",
        "目的",
        "形式",
        "负责角色",
    ]

def test_demo_parses_static_sample_docx_and_prints_eight_lines(monkeypatch):
    """离线 demo 把仓库里的静态样例 docx 读回来解析，默认打印八行证据；sha256 只在 --now 时追加。"""
    from event_plan_export.demo import main

    # 演示端不读部署环境：清掉可能存在的旧配置，身份口径固定为显式注入的当前用户桩 ops_2026
    monkeypatch.delenv("APP_EXPORT_OPERATOR_ID", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    buffer = io.StringIO()
    with redirect_stdout(buffer):
        # argv 显式给空列表：不让 pytest 自己的参数漏进 demo 的 argparse
        assert main([]) == 0
    lines = [x for x in buffer.getvalue().splitlines() if x.strip()]
    assert len(lines) == 8, lines
    assert lines[0].startswith("AC1 生效草稿导出 status=200 体积≈39.1KB")
    assert "议程行=5" in lines[0] and "物料行=4" in lines[0]
    assert lines[1] == "AC2 未生效草稿导出 status=409 审计新增=0"
    assert lines[2] == "AC3 未知草稿导出 status=404 审计新增=0"
    assert lines[3].startswith("AC4 物料清单无价格列=True 白名单挡掉字段=12 个")
    assert lines[4] == "PRUNED_FIELDS=12"
    assert lines[5] == "AUDIT_REMARK=materials_pruned=12"
    assert lines[6] == "OPERATOR_RESOLUTION=current_user"
    agenda = demo_current_content()["agenda"]
    materials = demo_current_content()["materials"]
    assert not any(x.startswith("DOCX_SHA256=") for x in lines)
    assert lines[7] == "SAMPLE_DOCX 议程行=%d 物料行=%d 价格列=0 价格词=0" % (len(agenda), len(materials))



def test_demo_fixed_now_produces_stable_sha256():
    """固定 --now 后两次运行导出同一份 docx：sha256 一致（字节稳定，便于验收比对）。"""
    import os
    import re
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    # 子进程也不注入任何旧操作人 APP_*：demo 的身份口径是显式注入的当前用户桩，不读进程环境
    env.pop("APP_EXPORT_OPERATOR_ID", None)
    env.pop("APP_ENV", None)

    def _run():
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", "-m", "event_plan_export.demo", "--now", "2026-09-18T10:00:00Z"],
            cwd=str(root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
        )
        assert proc.returncode == 0, proc.stderr
        match = re.search(r"DOCX_SHA256=([0-9a-f]{64})", proc.stdout)
        assert match, proc.stdout
        return match.group(1), proc.stdout

    first, output = _run()
    second, _ = _run()
    assert first == second
    assert "文件名=活动方案_" in output and "20260918" in output
