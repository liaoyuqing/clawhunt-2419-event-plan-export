"""AC3 取证：价格口径的两层分工（物料清单结构层 + 物料表文本层）。

用法：python scripts/no_price_words_check.py（不需要任何环境变量）
产物：evidence/no-price-words.log（逐条断言 + 计数）

口径（与题面一致，不过度遮蔽）：
  1) 物料清单表：列名逐字等于 名称/数量/负责角色；物料单元格里连续价格词替换为占位串；
     表内价格词计数必须为 0（导出后置检查 assert_no_price_words 只验这张表）；
  2) 议程「目的/形式」、风险描述、标题等正文：价格词**原样保留**（题面没要求涂改原文）；
  3) 拆分/全角/中英混写的价格键（unit_price、总 价、价 格、单　价、ＰＲＩＣＥ）：靠物料列白名单
     在结构上挡掉，只回丢弃计数，键名与数值都不进文档；
  4) 对照组：不含价格词的文本原样保留，全程不出现占位串。
"""
from __future__ import annotations

import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from datetime import datetime, timezone
from pathlib import Path

from docx import Document

from event_plan_export.demo_seed import DEMO_TITLE, demo_current_content
from event_plan_export.schemas import EventPlanContent
from event_plan_export.services.export_docx import (
    MATERIAL_HEADERS,
    PRICE_REDACTION,
    PRICE_TOKENS,
    document_plain_text,
    material_rows,
    materials_price_hits,
    render_event_plan_docx,
)

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE_DIR = ROOT / "evidence"

EFFECTIVE_AT = datetime(2026, 9, 18, 9, 0, tzinfo=timezone.utc)
EXPORTED_AT = datetime(2026, 9, 18, 10, 0, tzinfo=timezone.utc)

AGENDA_PURPOSE = "价格谈判环节：先谈单价再谈总价"
AGENDA_MODALITY = "按金额分档报价"
RISK_RISK = "金额超支风险，需提前锁价"


def _render(data: dict) -> bytes:
    rendered = render_event_plan_docx(
        content=EventPlanContent.model_validate(data),
        title=DEMO_TITLE,
        draft_id="00000000-0000-4000-8000-000000000001",
        effective_at=EFFECTIVE_AT,
        template_path=None,
        tz="Asia/Shanghai",
        exported_at=EXPORTED_AT,
    )
    return rendered.content


def _material_table(document: Document):
    for table in document.tables:
        if [c.text.strip() for c in table.rows[0].cells] == list(MATERIAL_HEADERS):
            return table
    return None


def main() -> int:
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []

    def emit(text: str = "") -> None:
        lines.append(text)
        print(text)

    emit("=== AC3 价格口径：物料清单结构层 + 物料表文本层（正文不涂改） ===")
    emit("started_at_utc = " + datetime.now(timezone.utc).isoformat())
    emit("price_tokens = " + ",".join(PRICE_TOKENS))
    emit("placeholder = " + PRICE_REDACTION)
    emit("")

    # --- 1) 正文注入：议程/风险里的价格词必须原样保留 ---
    dirty = demo_current_content()
    dirty["agenda"][0]["purpose"] = AGENDA_PURPOSE
    dirty["agenda"][0]["modality"] = AGENDA_MODALITY
    dirty["risks"][0]["risk"] = RISK_RISK
    dirty["materials"][0]["name"] = "单价 120 元/人的茶歇"
    payload = _render(dirty)
    plain = document_plain_text(payload)
    kept_ok = all(text in plain for text in (AGENDA_PURPOSE, AGENDA_MODALITY, RISK_RISK))
    emit("--- 1) 议程/风险正文：价格词原样保留 ---")
    emit("agenda_purpose_preserved = " + str(AGENDA_PURPOSE in plain))
    emit("agenda_modality_preserved = " + str(AGENDA_MODALITY in plain))
    emit("risk_text_preserved = " + str(RISK_RISK in plain))
    emit("free_text_preserved_all = " + str(kept_ok))
    emit("")

    # --- 2) 物料表：列名固定 + 表内价格词 0 + 单元格占位串 ---
    document = Document(io.BytesIO(payload))
    table = _material_table(document)
    header = [c.text.strip() for c in table.rows[0].cells] if table is not None else []
    cells = [c.text for row in table.rows for c in row.cells] if table is not None else []
    hits = materials_price_hits(payload)
    emit("--- 2) 物料清单表：结构固定 + 文本层遮蔽 ---")
    emit("materials_header = " + "/".join(header))
    emit("materials_header_equals_fixed = " + str(header == list(MATERIAL_HEADERS)))
    emit("materials_price_hits = " + ",".join(f"{k}={v}" for k, v in sorted(hits.items())))
    emit("materials_placeholder_present = " + str(any(PRICE_REDACTION in text for text in cells)))
    emit("materials_cell_tokens_absent = " + str(not any(t in text for text in cells for t in PRICE_TOKENS)))
    emit("")

    # --- 3) 拆分/全角/中英混写价格键：结构层挡掉 ---
    item = {
        "name": "签到物料包",
        "quantity": "1 套",
        "owner_role": "行政",
        "unit_price": "1200",
        "总 价": "72000",
        "价 格": "88",
        "单　价": "66",
        "ＰＲＩＣＥ": "9",
    }
    rows, pruned = material_rows([item])
    split_data = demo_current_content()
    split_data["materials"][0].update(item)
    split_doc = Document(io.BytesIO(_render(split_data)))
    split_table = _material_table(split_doc)
    split_text = "".join(c.text for r in split_table.rows for c in r.cells)
    leaked = [
        name
        for name in ("unit_price", "总 价", "价 格", "单　价", "ＰＲＩＣＥ", "1200", "72000")
        if name in split_text
    ]
    emit("--- 3) 拆分/全角/中英混写价格键：列白名单结构挡掉 ---")
    emit("split_key_row_values = " + "/".join(rows[0]))
    emit("split_key_row_columns = " + str(len(rows[0])))
    emit("split_key_pruned_fields = " + str(pruned))
    emit("split_key_document_columns = " + str(len(split_table.columns)))
    emit("split_key_document_leaks = " + str(len(leaked)))
    emit("")

    # --- 4) 对照组 ---
    control = demo_current_content()
    control["materials"][0]["name"] = "横幅与指引牌"
    control["agenda"][0]["purpose"] = "签到与自由交流"
    control["risks"][0]["countermeasure"] = "提前一天彩排并留备份设备"
    control_plain = document_plain_text(_render(control))
    kept = ["横幅与指引牌", "签到与自由交流", "提前一天彩排并留备份设备"]
    emit("--- 4) 对照组：不含价格词的文本原样保留 ---")
    for text in kept:
        emit("kept[" + text + "] = " + str(text in control_plain))
    emit("control_placeholder_absent = " + str(PRICE_REDACTION not in control_plain))
    emit("")

    ok = (
        kept_ok
        and header == list(MATERIAL_HEADERS)
        and hits == {"header": 0, "cells": 0}
        and any(PRICE_REDACTION in text for text in cells)
        and not any(t in text for text in cells for t in PRICE_TOKENS)
        and len(rows[0]) == 3
        and pruned == 5
        and len(split_table.columns) == 3
        and not leaked
        and all(text in control_plain for text in kept)
        and PRICE_REDACTION not in control_plain
    )
    emit("NO_PRICE_WORDS_OK = " + str(ok))
    emit("RESULT: " + ("PASS" if ok else "FAIL") + " scope=materials_table free_text_preserved=" + str(int(kept_ok)) + " materials_hits=0")

    (EVIDENCE_DIR / "no-price-words.log").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("log written: evidence/no-price-words.log")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
