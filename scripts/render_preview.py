"""把样例 Word 渲染成 PNG，作为「文档长什么样」的机器证据。

用法：python scripts/render_preview.py
产物：evidence/preview/<样例名>-page<N>.png + evidence/render-preview.log

渲染链：python-docx 解析导出的 docx -> Pillow 绘制版式（页眉/标题/章节/表格/页脚）-> PNG。
不依赖 Office / LibreOffice，纯 Python 即可复现。
说明：这是版式示意渲染，不是 Office 的像素级排版；字段与数值均来自样例 docx 本身。
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from docx import Document
from docx.oxml.ns import qn
from PIL import Image, ImageDraw, ImageFont
from docx.table import Table
from docx.text.paragraph import Paragraph

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE_DIR = ROOT / "evidence"
PREVIEW_DIR = EVIDENCE_DIR / "preview"

PAGE_W, PAGE_H = 1240, 1754  # A4 @150dpi
MARGIN = 110
_SYSTEM_ROOT = os.environ.get("SystemRoot") or os.environ.get("WINDIR") or ""
_FONT_DIR = Path(_SYSTEM_ROOT) / "Fonts" if _SYSTEM_ROOT else None
FONT_CANDIDATES = (
    [str(_FONT_DIR / name) for name in ("msyh.ttc", "simhei.ttf", "simsun.ttc")]
    if _FONT_DIR
    else []
)


def load_font(size: int) -> ImageFont.FreeTypeFont:
    for path in FONT_CANDIDATES:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default(size)


def iter_blocks(doc):
    from docx.table import Table as _Table
    from docx.text.paragraph import Paragraph as _Paragraph

    body = doc.element.body
    for child in body.iterchildren():
        if child.tag == qn("w:p"):
            yield _Paragraph(child, doc)
        elif child.tag == qn("w:tbl"):
            yield _Table(child, doc)


def wrap(text: str, font, max_width: int, draw: ImageDraw.ImageDraw) -> list[str]:
    if not text:
        return [""]
    out: list[str] = []
    line = ""
    for ch in text:
        trial = line + ch
        if draw.textlength(trial, font=font) > max_width and line:
            out.append(line)
            line = ch
        else:
            line = trial
    out.append(line)
    return out


def render(docx_path: Path) -> list[Path]:
    doc = Document(str(docx_path))
    section = doc.sections[0]
    header_text = " | ".join(p.text for p in section.header.paragraphs if p.text.strip())
    footer_text = " | ".join(p.text for p in section.footer.paragraphs if p.text.strip())

    pages: list[Image.Image] = []
    img = Image.new("RGB", (PAGE_W, PAGE_H), "white")
    draw = ImageDraw.Draw(img)
    y = MARGIN
    content_w = PAGE_W - 2 * MARGIN

    def new_page() -> None:
        nonlocal img, draw, y
        pages.append(img)
        img = Image.new("RGB", (PAGE_W, PAGE_H), "white")
        draw = ImageDraw.Draw(img)
        y = MARGIN
        draw_header_footer(img, draw, header_text, footer_text)

    def draw_header_footer(target, drawer, header, footer):
        hf = load_font(20)
        drawer.text((MARGIN, 52), header, font=hf, fill=(90, 90, 90))
        drawer.line([(MARGIN, 84), (PAGE_W - MARGIN, 84)], fill=(200, 200, 200), width=1)
        ff = load_font(16)
        drawer.text((MARGIN, PAGE_H - 74), footer, font=ff, fill=(90, 90, 90))
        drawer.line([(MARGIN, PAGE_H - 92), (PAGE_W - MARGIN, PAGE_H - 92)], fill=(200, 200, 200), width=1)

    draw_header_footer(img, draw, header_text, footer_text)

    for block in iter_blocks(doc):
        if isinstance(block, Paragraph):
            text = block.text.strip()
            if not text:
                continue
            size = 22
            bold = False
            if block.runs:
                run = block.runs[0]
                if run.bold:
                    bold = True
                if run.font.size is not None:
                    size = int(run.font.size.pt * 150 / 72)
            font = load_font(size)
            for line in wrap(text, font, content_w, draw):
                if y > PAGE_H - 130:
                    new_page()
                draw.text((MARGIN, y), line, font=font, fill=(20, 20, 20))
                y += int(size * 1.55)
            y += 6
        else:
            table: Table = block
            rows = [[c.text.strip() for c in row.cells] for row in table.rows]
            if not rows:
                continue
            cols = len(rows[0])
            col_w = content_w // cols
            font = load_font(18)
            row_h = 34
            # 表格放不下时整表换页，而不是把表头留在上一页
            need = 34 + row_h * len(rows) + 30
            if y + need > PAGE_H - 130:
                new_page()
            for r_idx, row in enumerate(rows):
                fill = (232, 238, 248) if r_idx == 0 else ((248, 248, 248) if r_idx % 2 else (255, 255, 255))
                draw.rectangle(
                    [(MARGIN, y), (MARGIN + col_w * cols, y + row_h)], fill=fill, outline=(150, 150, 150)
                )
                for c_idx, cell in enumerate(row):
                    x = MARGIN + c_idx * col_w
                    draw.rectangle(
                        [(x, y), (x + col_w, y + row_h)], outline=(150, 150, 150)
                    )
                    snippet = wrap(cell, font, col_w - 12, draw)[0] if cell else ""
                    draw.text((x + 6, y + 7), snippet, font=font, fill=(20, 20, 20))
                y += row_h
            y += 12

    pages.append(img)
    PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for idx, page in enumerate(pages, start=1):
        path = PREVIEW_DIR / f"{_preview_stem(docx_path)}-page{idx}.png"
        page.save(path)
        written.append(path)
    return written


def _preview_stem(docx_path: Path) -> str:
    """预览 PNG 的文件名前缀：样例名现在是中文规范名，转成 ASCII 便于跨平台查看。"""
    # 样例名是中文规范名（活动方案_{活动标题}_{yyyyMMdd}.docx），预览 PNG 统一用 ASCII 名：
    # event-plan-sample-{yyyyMMdd}-page<N>.png（日期段取文件名末尾 8 位数字）。
    tail = docx_path.stem[-8:]
    if tail.isdigit():
        return "event-plan-sample-" + tail
    return "event-plan-sample"


def main() -> int:
    samples = sorted((ROOT / "samples").glob("*.docx"))
    if not samples:
        print("no sample docx found; run scripts/make_sample.py first")
        return 1
    log_lines = [
        "=== 样例 Word 版式预览渲染（python-docx 解析 + Pillow 绘制） ===",
        "rendered_at_utc = " + datetime.now(timezone.utc).isoformat(),
    ]
    for docx_path in samples:
        files = render(docx_path)
        log_lines.append(f"source = {docx_path.relative_to(ROOT).as_posix()}")
        log_lines.append(f"pages = {len(files)}")
        for f in files:
            with Image.open(f) as im:
                log_lines.append(
                    f"png = {f.relative_to(ROOT).as_posix()} size={im.width}x{im.height}"
                )
    log_lines.append("RENDER_OK = True")
    (EVIDENCE_DIR / "render-preview.log").write_text("\n".join(log_lines) + "\n", encoding="utf-8")
    print("\n".join(log_lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
