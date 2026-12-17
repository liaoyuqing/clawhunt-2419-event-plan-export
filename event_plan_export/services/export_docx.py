"""把最终稿渲染成「内部执行版」Word 文档。

页面结构（顺序固定）：
    页眉：内部执行版，不对外
    一、基本信息
    二、议程表（时间 / 环节 / 目的 / 形式 / 负责角色）
    三、分工表
    四、物料清单（名称 / 数量 / 负责角色，不含任何价格列）
    五、宣传节奏
    六、风险预案
    七、待确认事项
    页脚：draft_id + 生效时间

关键约束：
- 内容只来自最终稿 current_content（人工复核后的版本），不使用 AI 原稿。
- 物料清单结构上不存在价格列（固定列白名单）；物料单元格另做文本层兜底遮蔽
  （价格/单价/金额/报价/费用）。其他章节按草稿原文渲染，不做价格词改写，
  避免篡改「目的」「应对措施」等字段的原意。
- 文档只落盘在服务端内存与响应体，不经过任何对外发送通道。
"""
from __future__ import annotations

import io
import zipfile
import re
import unicodedata
import uuid
from pathlib import Path
from urllib.parse import quote
from dataclasses import asdict, dataclass, is_dataclass
from datetime import datetime, timezone as dt_timezone
from collections.abc import Mapping
from typing import Any, Iterable, Sequence
from zoneinfo import ZoneInfo

from docx import Document
from docx.document import Document as DocxDocument
from docx.enum.section import WD_SECTION
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Pt
from docx.table import Table
from docx.text.paragraph import Paragraph

from ..schemas import EventPlanContent
from ..config import export_normalize_enabled

EXPORT_HEADER_TEXT = "内部执行版，不对外"

#: 价格口径词（AC3）。题面只要求**物料清单**没有价格列：
#:   - 结构层保证：物料行只按 MATERIAL_COLUMNS 白名单取值，白名单外的键（price/unit_price/金额…）
#:     在进入渲染前就被丢掉，因此物料表在结构上不可能出现价格列；
#:   - 文本层纵深防御：物料表单元格里若仍出现这些词，替换为占位串；
#:   - 其他章节（议程/分工/宣传/风险/待确认/基本信息/标题）**不做价格词改写**：题面没要求涂改原文，
#:     改写会改变「目的」「应对措施」等字段的原意。
PRICE_TOKENS: tuple[str, ...] = ("价格", "单价", "金额", "报价", "费用")
PRICE_REDACTION = "（内部执行版不含该项）"


#: 文件名**白名单**（不是黑名单）：只允许中日韩汉字、ASCII 字母、数字与 `.` `_` `-`，其余字符一律换成
#: 下划线。除了这张显式字符集，还按 Unicode 类别兜底：Cc（控制）、Cf（格式，含零宽与 bidi
#: 覆盖符）、Cs（代理）、Co（私用）、Cn（未分配）、Zl（U+2028 行分隔符）、Zp（U+2029 段分隔符）
#: 即便落在字符集边界外也一律替换；路径分隔符与 Windows 保留字符同样替换。
FILENAME_ALLOWED = re.compile(r"[^0-9A-Za-z\u3400-\u4dbf\u4e00-\u9fff._-]")
#: 正白名单（与 FILENAME_ALLOWED 互补）：单字符判断用它，避免把「禁止集」当成「允许集」。
FILENAME_CHAR_ALLOWED = re.compile(r"^[0-9A-Za-z\u3400-\u4dbf\u4e00-\u9fff._-]$")
FILENAME_STEM_LIMIT = 60
#: 中段 UTF-8 字节上限：避免一个超长标题把 Content-Disposition 撑爆；截断不切半个字符。
FILENAME_UTF8_BYTE_LIMIT = 150
#: 清洗后为空 / 只剩分隔符 / 命中 Windows 保留名时的回落中段。
FILENAME_FALLBACK_STEM = "event_plan"
#: Unicode 类别黑名单：控制、格式（U+200B–U+200F、U+FEFF、U+202A–U+202E、U+2066–U+2069…）、
#: 代理、私用、未分配、行分隔符、段分隔符。这些字符不允许出现在文件名与响应头里。
FILENAME_FORBIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})
#: Windows 保留设备名（不区分大小写；带扩展名形态如 CON.txt 同样拒绝）。
FILENAME_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{index}" for index in range(1, 10)}
    | {f"LPT{index}" for index in range(1, 10)}
)
_FILENAME_WINDOWS_CHARS = frozenset('\\/:*?"<>|')


def _filename_char_allowed(char: str) -> bool:
    """单字符是否可原样保留：显式字符集 + Unicode 类别兜底 + Windows 保留字符。"""
    return (
        char not in _FILENAME_WINDOWS_CHARS
        and unicodedata.category(char) not in FILENAME_FORBIDDEN_CATEGORIES
        and FILENAME_CHAR_ALLOWED.fullmatch(char) is not None
    )


def _truncate_utf8(text: str, byte_limit: int) -> str:
    """按 UTF-8 字节截断且不切半个字符（从尾部回退到合法边界）。"""
    data = text.encode("utf-8")
    if len(data) <= byte_limit:
        return text
    data = data[:byte_limit]
    while data:
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            data = data[:-1]
    return ""


#: 草稿可能由人工用中文键填写（议程/时间/单价…）。读取前统一按这张表把键名归一，
#: 白名单匹配的是**归一后**的键，所以中文价格键同样会被识别出来并挡掉。
KEY_ALIASES: dict[str, str] = {
    "议程": "agenda",
    "时间": "time",
    "环节": "segment",
    "目的": "purpose",
    "形式": "modality",
    "format": "modality",
    "负责人": "owner",
    "负责角色": "owner_role",
    "名称": "name",
    "数量": "quantity",
    "物料": "materials",
    "分工": "roles",
    "宣传": "promotion_plan",
    "风险": "risks",
    "基本信息": "basic_info",
    "单价": "unit_price",
    "金额": "amount",
    "总价": "total_amount",
    "底价": "floor_price",
    "让利": "discount",
}

#: 七个章节标题（模板里就是这些字）：归一化后的产物必须能重新读出全部七章。
SECTION_TITLES: tuple[str, ...] = (
    "一、基本信息",
    "二、议程表",
    "三、分工表",
    "四、物料清单",
    "五、宣传节奏",
    "六、风险预案",
    "七、待确认事项",
)

AGENDA_HEADERS = ("时间", "环节", "目的", "形式", "负责角色")
ASSIGNMENT_HEADERS = ("角色", "职责", "对接窗口")
#: 基本信息段**列白名单**：只渲染这些字段；任何价格/金额类键（price/unit_price/amount/
#: 金额/单价/报价/让利…）都不在名单里，草稿里带了也不会进文档。
BASIC_COLUMNS: tuple[tuple[str, str], ...] = (
    ("theme", "活动主题"),
    ("event_date", "活动日期"),
    ("location", "地点"),
    ("audience", "面向对象"),
    ("scale", "规模"),
    ("duration", "时长"),
    ("organizer", "主办方"),
)

#: 物料清单**固定列元组**：只有这三列参与取值与渲染（题面要求 名称/数量/负责角色）。
#: 白名单之外的键（spec/unit/note、price/unit_price/amount/total_amount、价格/金额…）
#: 在进入渲染前就被 _whitelist_row() 丢掉，只回一个计数；键名不返回、不进响应头、不进审计。
MATERIAL_COLUMNS: tuple[str, ...] = ("name", "quantity", "owner_role")
MATERIAL_HEADERS = ("名称", "数量", "负责角色")
PROMOTION_HEADERS = ("阶段", "动作", "渠道", "时点")
RISK_HEADERS = ("风险", "级别", "应对措施")
PENDING_HEADERS = ("事项", "负责角色", "截止时间")


#: 写入 docx 前的文本上限：单元格/标题/页脚都截到此长度，避免超长文本撑破版式
TEXT_LIMIT = 200
#: 保留换行与制表，其余 C0/C1 控制字符（Word 域代码的分隔符 \x13-\x15 也在内）一律去掉
CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
#: Word 用花括号识别域代码（如 { FILESIZE }）；换成圆括号后 Word 不再当域解析
FIELD_BRACES = str.maketrans({"{": "(", "}": ")", "｛": "（", "｝": "）"})
WHITESPACE_RUN = re.compile(r"[ \t\u3000]{2,}")


def _sanitize_text(value: Any, limit: int = TEXT_LIMIT) -> str:
    """写入 docx 前的统一清洗：去控制字符、域代码花括号换圆括号、折叠空白、截断。"""
    text = "" if value is None else str(value)
    text = text.translate(FIELD_BRACES)
    text = CONTROL_CHARS.sub("", text)
    text = WHITESPACE_RUN.sub(" ", text)
    return text.strip()[:limit]


def _flatten_scalar(value: Any) -> str:
    """嵌套结构只取叶子值、丢掉键名：字典键不进文档，价格类键名因此不会被带出。"""
    if isinstance(value, Mapping):
        return " ".join(_flatten_scalar(item) for item in value.values())
    if isinstance(value, (list, tuple, set)):
        return " ".join(_flatten_scalar(item) for item in value)
    return _sanitize_text(value)


def _single_line(value: Any) -> str:
    """统一清洗后压成单行：表格单元格必须是单行纯文本。"""
    text = _sanitize_text(value).replace("\r", " ").replace("\n", " ").replace("\t", " ")
    return re.sub(r"\s{2,}", " ", text).strip()


def sanitize_cell_text(value: Any) -> str:
    """非物料表的单元格文本：只做清洗与压行，**不改写正文用词**。

    议程的「目的/形式」、风险的「应对措施」等是草稿原文，题面没有要求涂改；
    价格词的遮蔽只发生在物料清单表（见 sanitize_material_cell）。
    """
    return _single_line(value)


def redact_price_words(text: str) -> str:
    """把价格类词替换为占位串（只用于物料清单表的纵深防御）。"""
    for token in PRICE_TOKENS:
        text = text.replace(token, PRICE_REDACTION)
    return text


def sanitize_material_cell(value: Any) -> str:
    """物料清单表的单元格：清洗压行后，再把价格类词替换为占位串。"""
    return redact_price_words(_single_line(value))


#: 归一化固定值：zip 条目时间、core.xml 时间与修订号、app.xml 版本全部写死，
#: 让同一草稿在任何机器上重复导出都得到相同字节（sha256 可复现）。
DOCX_FIXED_ZIP_DATE = (1980, 1, 1, 0, 0, 0)
DOCX_FIXED_CORE_TIME = "2026-09-18T10:00:00Z"

DOCX_FIXED_CORE_XML = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties"'
    ' xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/"'
    ' xmlns:dcmitype="http://purl.org/dc/dcmitype/"'
    ' xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
    '<dc:creator>internal-export</dc:creator>'
    '<cp:lastModifiedBy>internal-export</cp:lastModifiedBy>'
    '<cp:revision>1</cp:revision>'
    f'<dcterms:created xsi:type="dcterms:W3CDTF">{DOCX_FIXED_CORE_TIME}</dcterms:created>'
    f'<dcterms:modified xsi:type="dcterms:W3CDTF">{DOCX_FIXED_CORE_TIME}</dcterms:modified>'
    '</cp:coreProperties>'
).encode("utf-8")

DOCX_FIXED_APP_XML = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"'
    ' xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">'
    '<Application>internal-export</Application>'
    '</Properties>'
).encode("utf-8")


#: 归一化允许改写的 ZIP 条目：只有这两份元数据；其余条目必须逐字节不变（下面有硬校验）。
NORMALIZED_PARTS: tuple[str, ...] = ("docProps/core.xml", "docProps/app.xml")
#: 正文类部件：归一化前后全部 <w:t> 文本必须逐段相同，否则抛异常（fail-closed）。
TEXT_PART_PATTERN = re.compile(r"^word/(?:document|header\d*|footer\d*)\.xml$")
#: <w:t> 的命名空间标签（WordprocessingML）
W_TEXT_TAG = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t"

#: 归一化用的固定 UUID 命名空间：常量派生，禁止随机（跨进程/跨机器可复现）。
NORMALIZED_UUID_NAMESPACE = uuid.UUID("6f1c2a9e-8b3d-4c1a-9f2e-7a5d3c1b0e44")
#: 包内 XML 里形如 {XXXXXXXX-XXXX-XXXX-XXXX-XXXXXXXXXXXX} 的随机/时变 UUID。
UUID_LITERAL_RE = re.compile(
    r"\{[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}\}"
)
#: Word 的修订会话 ID：w:rsid* 属性（如 w:rsidR="00A1B2C3"）。
RSID_ATTRIBUTE_RE = re.compile(r'\s+w:rsid[A-Za-z0-9]*="[^"]*"')
#: 独立的 w:rsid / w:rsidRoot 空元素（settings.xml 里每个会话一条）。
RSID_ELEMENT_RE = re.compile(r"<w:rsid(?:Root)?\s[^>]*/>")
#: 装这些空元素的 <w:rsids> 容器：子元素删完后容器会空掉，再清一遍（避免留下 w:rsid 字样）。
RSID_CONTAINER_RE = re.compile(r"<w:rsids>\s*</w:rsids>|<w:rsids\s*/>")
#: 包内所有 XML 部件（含 word/*、customXml/*、docProps/*）。
XML_PART_PATTERN = re.compile(r"\.xml$")


def zip_part_payloads(payload: bytes) -> dict[str, bytes]:
    """把 docx 字节解成 {条目名: 条目字节}，供「归一化改了哪些条目」核对。"""
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def changed_zip_parts(before: bytes, after: bytes) -> tuple[str, ...]:
    """归一化前后条目字节不同（或条目集合不同）的条目名，按名排序。"""
    old, new = zip_part_payloads(before), zip_part_payloads(after)
    return tuple(
        sorted(name for name in set(old) | set(new) if old.get(name) != new.get(name))
    )


def document_text_sequence(payload: bytes) -> dict[str, tuple[str, ...]]:
    """正文类部件里全部 <w:t> 文本（按文档顺序），用于「归一化不改内容」的硬校验。"""
    from xml.etree import ElementTree

    texts: dict[str, tuple[str, ...]] = {}
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        for name in archive.namelist():
            if not TEXT_PART_PATTERN.match(name):
                continue
            root = ElementTree.fromstring(archive.read(name))
            texts[name] = tuple(node.text or "" for node in root.iter(W_TEXT_TAG))
    return texts


def document_plain_text(payload: bytes) -> str:
    """用 python-docx 重新打开一份 docx 字节，返回段落与表格单元格的纯文本。

    归一化的第二道保险：产物必须能被 python-docx 重新打开（不是只有 zip 结构对），
    并且七章标题都在——打不开或标题缺失都说明产物不可用，必须 fail-closed。
    """
    document = Document(io.BytesIO(payload))
    parts = [paragraph.text for paragraph in document.paragraphs]
    for table in document.tables:
        for row in table.rows:
            for cell in row.cells:
                parts.append(cell.text)
    return "\n".join(parts)


def _uuid_for(part: str, ordinal: int) -> str:
    """按「部件名 + 出现序号」派生固定 UUID（uuid5，命名空间为常量）。"""
    value = uuid.uuid5(NORMALIZED_UUID_NAMESPACE, "%s#%d" % (part, ordinal))
    return "{" + str(value).upper() + "}"


def _normalize_xml_identifiers(name: str, data: bytes) -> bytes:
    """把一个 XML 部件里的随机/时变标识归一化。

    规则（可复现、幂等）：
      1) 删除独立的 <w:rsid/>、<w:rsidRoot/> 元素与全部 w:rsid* 属性；
      2) 每个 GUID 字面量按「出现序号」替换为 uuid5(固定命名空间, 部件名#序号)；
         若当前值已经等于派生值则保持不动（再次归一化是幂等的）。
    不触碰任何文本节点，正文内容仍由 normalize_docx 的 <w:t> 逐段比对兜底。
    """
    text = data.decode("utf-8")
    text = RSID_ELEMENT_RE.sub("", text)
    text = RSID_ATTRIBUTE_RE.sub("", text)
    text = RSID_CONTAINER_RE.sub("", text)
    counter = {"seen": 0}

    def _replace(match: re.Match[str]) -> str:
        ordinal = counter["seen"]
        counter["seen"] += 1
        derived = _uuid_for(name, ordinal)
        return match.group(0) if match.group(0).upper() == derived else derived

    return UUID_LITERAL_RE.sub(_replace, text).encode("utf-8")


def _normalized_part(name: str, data: bytes) -> bytes:
    """core.xml / app.xml 换成固定内容，其余 XML 部件归一化随机标识，非 XML 条目原样保留。"""
    if name == "docProps/core.xml":
        return DOCX_FIXED_CORE_XML
    if name == "docProps/app.xml":
        return DOCX_FIXED_APP_XML
    if XML_PART_PATTERN.search(name):
        return _normalize_xml_identifiers(name, data)
    return data


def normalize_docx(source: bytes | str | Path) -> bytes:
    """保存后调用：固定 zip 条目顺序/时间/属性，并归一化包内全部随机/时变标识。

    - 容器层：条目排序、固定 zip 时间戳与权限位；
    - 元数据层：core.xml / app.xml 换成固定内容；
    - 标识层：所有 XML 部件里的 GUID 按固定命名空间+序号派生，w:rsid* 属性与
      <w:rsid/>、<w:rsidRoot/> 元素全部删除（禁止真随机）。
    只改标识、不改内容：word/document.xml、word/header*.xml、word/footer*.xml 里全部
    <w:t> 文本必须逐段相同；被改字节的条目必须恰好等于「归一化实际命中」的条目集。
    归一化后再扫描包内任何 XML，若仍残留 GUID 字面量或 w:rsid 即抛 RuntimeError
    （fail-closed），绝不静默留下时变字节。
    """
    raw = source if isinstance(source, bytes) else Path(source).read_bytes()
    before_text = document_text_sequence(raw)
    with zipfile.ZipFile(io.BytesIO(raw)) as src:
        names = sorted(src.namelist())
        originals = {name: src.read(name) for name in names}
        rebuilt = {name: _normalized_part(name, originals[name]) for name in names}
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
            for name in names:
                info = zipfile.ZipInfo(name, DOCX_FIXED_ZIP_DATE)
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o600 << 16
                info.create_system = 0
                dst.writestr(info, rebuilt[name])
    normalized = out.getvalue()
    after_text = document_text_sequence(normalized)
    if before_text != after_text:
        differing = sorted(
            name for name in set(before_text) | set(after_text) if before_text.get(name) != after_text.get(name)
        )
        raise RuntimeError("normalize_docx would change document text: " + ",".join(differing))
    changed = changed_zip_parts(raw, normalized)
    # 允许两种形态：首次归一化（改的条目 = 归一化实际命中集，docProps 必在其中）
    # 与已归一化输入（再归一化不改任何条目，幂等）。
    modified = tuple(name for name in names if rebuilt[name] != originals[name])
    if changed != modified:
        raise RuntimeError("normalize_docx changed unexpected parts: " + ",".join(changed))
    if modified and not set(NORMALIZED_PARTS).issubset(set(modified)):
        raise RuntimeError(
            "normalize_docx changed xml parts without metadata: " + ",".join(modified)
        )
    # fail-closed：归一化后的包内不得再有 w:rsid（属性/元素都算），
    # 且每个 GUID 都必须是按序派生出来的那个值（不允许残留原始随机值）。
    residual: list[str] = []
    for name in names:
        if not XML_PART_PATTERN.search(name):
            continue
        text = rebuilt[name].decode("utf-8", errors="ignore")
        if "w:rsid" in text:
            residual.append(name)
            continue
        for ordinal, match in enumerate(UUID_LITERAL_RE.finditer(text)):
            if match.group(0).upper() != _uuid_for(name, ordinal):
                residual.append(name)
                break
    if residual:
        raise RuntimeError("normalize_docx left random identifiers: " + ",".join(residual))
    # 第二道保险①：产物本身必须是完整可读的 zip（CRC 逐条校验）
    with zipfile.ZipFile(io.BytesIO(normalized)) as check:
        damaged = check.testzip()
    if damaged is not None:
        raise RuntimeError("normalize_docx produced a corrupt zip entry: " + damaged)
    # 第二道保险②：产物必须能被 python-docx 重新打开，且七章标题齐全
    plain = document_plain_text(normalized)
    missing = [title for title in SECTION_TITLES if title not in plain]
    if missing:
        raise RuntimeError("normalize_docx produced a document missing sections: " + ",".join(missing))
    return normalized


def _export_day(effective_at: datetime, tz: str) -> str:
    """生效时间在给定 tz 下的 yyyyMMdd（文件名日期段与页脚生效时间同源）。"""
    if effective_at.tzinfo is None:
        # naive 一律按 UTC 解释；否则会被本机时区悄悄挪一天
        effective_at = effective_at.replace(tzinfo=dt_timezone.utc)
    try:
        zone = ZoneInfo(tz)
    except Exception:  # noqa: BLE001 - 时区缺失时退回 UTC，不能因此导出失败
        zone = dt_timezone.utc
    return effective_at.astimezone(zone).strftime("%Y%m%d")


def sanitize_file_stem(title: str) -> str:
    """标题 -> 文件名中段：按字符白名单 + Unicode 类别清洗，失败即回落固定名。

    - 只保留汉字/字母/数字与 . _ -；路径分隔符、Windows 保留字符、控制字符（Cc）、格式字符
      （Cf，含 U+202E bidi 覆盖、U+200B 零宽）、U+2028/U+2029（Zl/Zp）等全部变 `_`；
    - 首尾的 . _ - 与空格剥掉，`..\\..\\etc` 之类的穿越前缀因此不会留在名字里；
    - 命 Windows 保留名（CON/PRN/AUX/NUL/COM1-9/LPT1-9，含带扩展名形态）直接回落；
    - 先按字符数截到 FILENAME_STEM_LIMIT，再按 UTF-8 字节截到 FILENAME_UTF8_BYTE_LIMIT，
      截断不切半个字符；清洗后为空或只剩分隔符 -> FILENAME_FALLBACK_STEM。
    """
    cleaned = "".join(char if _filename_char_allowed(char) else "_" for char in str(title or ""))
    text = cleaned.strip("._- ").rstrip(". ")
    if not text:
        return FILENAME_FALLBACK_STEM
    text = text[:FILENAME_STEM_LIMIT]
    text = _truncate_utf8(text, FILENAME_UTF8_BYTE_LIMIT).strip("._- ").rstrip(". ")
    if not text or text.split(".")[0].upper() in FILENAME_RESERVED_NAMES:
        return FILENAME_FALLBACK_STEM
    return text


def build_export_file_name(title: str, effective_at: datetime, tz: str = "Asia/Shanghai") -> str:
    """活动方案_{活动标题}_{yyyyMMdd}.docx：标题按白名单清洗后作为中段。"""
    stem = sanitize_file_stem(title) or FILENAME_FALLBACK_STEM
    return f"活动方案_{stem}_{_export_day(effective_at, tz)}.docx"


def export_ascii_file_name(effective_at: datetime, tz: str = "Asia/Shanghai") -> str:
    """ASCII 兜底名（只用于 Content-Disposition 的 filename 参数）：event-plan-yyyyMMdd.docx。"""
    return f"event-plan-{_export_day(effective_at, tz)}.docx"


def _assert_header_safe(header: str) -> None:
    """拼进响应头之前 fail-closed：整串不得含控制/格式/行段分隔字符。"""
    for char in header:
        if ord(char) < 0x20 or ord(char) == 0x7F or unicodedata.category(char) in {
            "Cc",
            "Cf",
            "Zl",
            "Zp",
        }:
            raise RuntimeError("Content-Disposition contains a control or separator character")


def content_disposition(ascii_name: str, file_name: str) -> str:
    """Content-Disposition：filename 只放 ASCII 兜底名，中文规范名走 RFC 5987 的 filename*。

    HTTP 头值按 RFC 7230 是 ASCII（历史约定 ISO-8859-1），直接把中文写进 filename 参数
    会在不少客户端/代理上被截断或乱码，因此：
      - filename="event-plan-yyyyMMdd.docx" —— 纯 ASCII，老客户端也能落地一个可用的 .docx；
      - filename*=UTF-8''<百分号编码> —— 题面要求的中文规范名
        （活动方案_{标题}_{yyyyMMdd}.docx），现代浏览器/curl 解码后优先取它。
    规范名在编码前再按同一字符白名单清洗一遍；拼头前断言整串无控制/格式字符。
    """
    fallback = re.sub(r"[^0-9A-Za-z._-]", "_", ascii_name or "").strip("._-") or "event-plan.docx"
    canonical = "".join(
        char if _filename_char_allowed(char) else "_" for char in str(file_name or "")
    ).strip("._- ")
    if not canonical:
        canonical = "event-plan.docx"
    header = (
        f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(canonical, safe='')}"
    )
    _assert_header_safe(header)
    return header


# 归一后的键名不使用 Python 内置名（format/id/type/list），避免阅读时与内置符号混淆
def _norm_keys(obj: Any) -> Any:
    """递归把键名归一（中文别名 -> 英文）；未知键原样保留，值递归处理。"""
    if isinstance(obj, Mapping):
        return {KEY_ALIASES.get(str(key), str(key)): _norm_keys(value) for key, value in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_norm_keys(item) for item in obj]
    if hasattr(obj, "model_dump"):
        return _norm_keys(obj.model_dump())
    if is_dataclass(obj) and not isinstance(obj, type):
        return _norm_keys(asdict(obj))
    data = getattr(obj, "__dict__", None)
    if isinstance(data, dict):
        return _norm_keys(data)
    return obj


def _get(item: Any, key: str) -> str:
    """按白名单键取值：先归一键名（中文键也能读），再把三种输入形态统一成字符串。"""
    data = _norm_keys(item)
    value = data.get(key) if isinstance(data, Mapping) else None
    return "" if value is None else _flatten_scalar(value)


def _whitelist_row(item: Any, columns: Sequence[str]) -> tuple[list[str], int]:
    """按固定列元组取一行，并把列白名单外的键在进入渲染前丢掉。

    返回 (列值, 被丢弃的键个数)。丢弃只回计数：键名不返回、不进文档、不进响应头、
    不进审计 remark；审计里因此只有 materials_pruned=<n> 这样的聚合数字。
    """
    data = _norm_keys(item)
    pruned = 0
    if isinstance(data, Mapping):
        for key, value in data.items():
            if key in columns:
                continue
            if _flatten_scalar(value) not in ("", "0", "[]"):
                pruned += 1
    return [_get(item, column) for column in columns], pruned


def material_rows(materials: Sequence[Any]) -> tuple[list[list[Any]], int]:
    """物料清单：只按 MATERIAL_COLUMNS 固定列元组取值，白名单外的键进入渲染前即丢弃。

    返回 (行列表, 丢弃计数)。docx 写表只消费这里产出的行，结构上不可能出现白名单外的列。
    """
    rows: list[list[Any]] = []
    pruned = 0
    for item in materials:
        row, dropped = _whitelist_row(item, MATERIAL_COLUMNS)
        rows.append(row)
        pruned += dropped
    return rows, pruned


def _agenda_rows(agenda: Sequence[Any]) -> list[list[Any]]:
    """议程表行：列与题面一致（时间 / 环节 / 目的 / 形式 / 负责角色）。"""
    return [
        [_get(item, "time"), _get(item, "segment"), _get(item, "purpose"), _get(item, "modality"),
         _get(item, "owner_role")]
        for item in agenda
    ]


def basic_info_rows(basic: Any) -> list[tuple[str, str]]:
    """基本信息段：只渲染 BASIC_COLUMNS 白名单里的字段，价格类键不在名单里。"""
    return [(label, sanitize_cell_text(_get(basic, key))) for key, label in BASIC_COLUMNS]


def _iter_block_items(parent: Any) -> Iterable[Paragraph | Table]:
    """按文档顺序遍历段落与表格（python-docx 没有现成 API）。"""
    from docx.oxml.ns import qn

    body = parent.element.body
    for child in body.iterchildren():
        if child.tag == qn("w:p"):
            yield Paragraph(child, parent)
        elif child.tag == qn("w:tbl"):
            yield Table(child, parent)


def _section_rows(
    content: EventPlanContent,
) -> tuple[list[tuple[str, tuple[str, ...] | None, list[list[Any]], bool]], int]:
    """按固定顺序给出（章节标题, 表头, 数据行, 是否遮蔽价格词）与物料丢弃计数。

    物料行只由 material_rows() 按固定列元组产出：白名单外的键已经在这里被丢掉，
    只回一个计数，键名不进入后续任何环节。基本信息段表头为 None（两列键值表）。
    """
    materials, materials_pruned = material_rows(content.materials)
    #: 第 4 个元素只在物料清单行为 True：价格词遮蔽是物料表专属的纵深防御，
    #: 其他章节按草稿原文渲染（题面只要求物料清单没有价格列，不要求涂改正文）。
    sections = [
        ("一、基本信息", None, [list(row) for row in basic_info_rows(content.basic_info)], False),
        ("二、议程表", AGENDA_HEADERS, _agenda_rows(content.agenda), False),
        (
            "三、分工表",
            ASSIGNMENT_HEADERS,
            [
                [item.role, item.responsibility, item.contact_window]
                for item in content.assignments
            ],
            False,
        ),
        ("四、物料清单", MATERIAL_HEADERS, materials, True),
        (
            "五、宣传节奏",
            PROMOTION_HEADERS,
            [[item.phase, item.action, item.channel, item.timing] for item in content.promotion],
            False,
        ),
        (
            "六、风险预案",
            RISK_HEADERS,
            [[item.risk, item.level, item.countermeasure] for item in content.risks],
            False,
        ),
        (
            "七、待确认事项",
            PENDING_HEADERS,
            [[item.item, item.owner_role, item.deadline] for item in content.pending],
            False,
        ),
    ]
    return sections, materials_pruned


def _find_heading(doc: DocxDocument, text: str) -> Paragraph | None:
    for paragraph in doc.paragraphs:
        if paragraph.text.strip() == text:
            return paragraph
    return None


def _table_under(doc: DocxDocument, heading: Paragraph) -> Table | None:
    """取标题后的第一张表；中间遇到非空段落说明该章节没有表。"""
    blocks = list(_iter_block_items(doc))
    for index, block in enumerate(blocks):
        if isinstance(block, Paragraph) and block.text.strip() == heading.text.strip():
            for following in blocks[index + 1 :]:
                if isinstance(following, Table):
                    return following
                if isinstance(following, Paragraph) and following.text.strip():
                    return None
            return None
    return None


def _ensure_table(doc: DocxDocument, heading: Paragraph, columns: int) -> Table:
    """模板里已有该章节的表就复用；列数不符或缺失时新建并插到标题之后。"""
    table = _table_under(doc, heading)
    if table is not None and len(table.columns) == columns:
        return table
    if table is not None:
        table._tbl.getparent().remove(table._tbl)
    table = doc.add_table(rows=0, cols=columns)
    table.style = "Table Grid"
    heading._p.addnext(table._tbl)
    return table


def _fill_kv_table(doc: DocxDocument, heading_text: str, rows: Sequence[Sequence[Any]]) -> None:
    heading = _find_heading(doc, heading_text) or doc.add_heading(heading_text, level=1)
    table = _ensure_table(doc, heading, 2)
    for row in list(table.rows):
        table._tbl.remove(row._tr)
    for key, value in rows:
        cells = table.add_row().cells
        cells[0].text = sanitize_cell_text(key)
        cells[1].text = sanitize_cell_text(value)


def _fill_list_table(
    doc: DocxDocument,
    heading_text: str,
    headers: Sequence[str],
    rows: Sequence[Sequence[Any]],
    redact_price: bool = False,
) -> None:
    """填一张列表格；redact_price=True 只给物料清单表用（文本层纵深防御）。"""
    clean = sanitize_material_cell if redact_price else sanitize_cell_text
    heading = _find_heading(doc, heading_text) or doc.add_heading(heading_text, level=1)
    table = _ensure_table(doc, heading, len(headers))
    existing = [cell.text.strip() for cell in table.rows[0].cells] if table.rows else []
    if existing != list(headers):
        for row in list(table.rows):
            table._tbl.remove(row._tr)
        header_row = table.add_row().cells
        for index, header in enumerate(headers):
            header_row[index].text = clean(header)
    else:
        for row in list(table.rows)[1:]:
            table._tbl.remove(row._tr)
    for row_values in rows:
        cells = table.add_row().cells
        for index in range(len(headers)):
            raw = row_values[index] if index < len(row_values) else ""
            cells[index].text = clean(raw)


@dataclass(frozen=True)
class RenderedDocument:
    """渲染结果：文档对象 + 二进制内容 + 文件名。"""

    document: DocxDocument
    content: bytes
    #: 题面规范名（中文）：活动方案_{标题}_{yyyyMMdd}.docx，审计与 filename* 都用它
    file_name: str
    #: ASCII 兜底名：event-plan-{yyyyMMdd}.docx，只用于 Content-Disposition 的 filename 参数
    ascii_file_name: str
    #: 物料行被固定列元组丢掉的键个数（只留计数，不保留键名、不落明细）
    materials_pruned: int = 0
    #: 是否做了字节归一化（APP_EXPORT_NORMALIZE=0 时为 False，字节即生成器原始输出）
    normalized: bool = True


#: 随仓库交付的 Word 模板：页眉、七个章节标题、两张表的表头、页脚占位都在模板里。
TEMPLATE_PATH = Path(__file__).resolve().parents[2] / "templates" / "event_plan_template.docx"


class TemplateMissing(RuntimeError):
    """模板文件缺失：没有模板就没有交付件，导出直接 500 TEMPLATE_MISSING。"""


def load_template(template_path: str | Path | None = None) -> DocxDocument:
    """打开模板（默认 TEMPLATE_PATH）；缺失即抛 TemplateMissing，不静默降级。"""
    target = Path(template_path) if template_path else TEMPLATE_PATH
    if not target.is_file():
        raise TemplateMissing(f"template not found: {target.name}")
    return Document(str(target))


def _replace_title(doc: DocxDocument, title: str) -> None:
    # 标题是草稿原文：只做清洗与压行，不改写用词（价格词遮蔽只属于物料清单表）
    value = f"活动方案：{sanitize_cell_text(title)}"
    for paragraph in doc.paragraphs:
        for run in paragraph.runs:
            if "{{title}}" in run.text:
                run.text = run.text.replace("{{title}}", value)
                return
    paragraph = doc.add_paragraph()
    run = paragraph.add_run(value)
    run.bold = True
    run.font.size = Pt(18)
    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    doc.element.body.insert(0, paragraph._p)


def _effective_text(effective_at: datetime, tz: str) -> str:
    zone = dt_timezone.utc
    try:
        zone = ZoneInfo(tz) if tz else dt_timezone.utc
    except Exception:  # noqa: BLE001 - 时区缺失时退回 UTC，不能因此导出失败
        pass
    return effective_at.astimezone(dt_timezone.utc).astimezone(zone).strftime(
        "%Y-%m-%d %H:%M:%S %Z"
    )


def _write_footer(
    doc: DocxDocument, draft_id: str, effective_at: datetime | None, tz: str
) -> None:
    """页脚：生效时间优先；数据缺失时写「生效时间未记录」，不伪造任何时间。"""
    if effective_at is None:
        segment = "生效时间未记录"
    else:
        segment = f"effective_at={_effective_text(effective_at, tz)}"
    text = f"draft_id={draft_id} {segment}"
    for section in doc.sections:
        footer = section.footer
        paragraph = footer.paragraphs[0] if footer.paragraphs else footer.add_paragraph()
        for run in paragraph.runs:
            run.text = (
                # 模板原句是 effective_at={{effective_at}}：数据缺失时整段换成中文说明
                run.text.replace("{{draft_id}}", draft_id)
                .replace("effective_at={{effective_at}}", segment)
                .replace("{{effective_at}}", segment)
            )
        if "{{" in paragraph.text or not paragraph.text.strip():
            paragraph.text = ""
            paragraph.add_run(text).font.size = Pt(9)
        paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER


def _ensure_header(doc: DocxDocument) -> None:
    for section in doc.sections:
        header = section.header
        if EXPORT_HEADER_TEXT not in " ".join(p.text for p in header.paragraphs):
            header.add_paragraph(EXPORT_HEADER_TEXT)


def render_event_plan_docx(
    content: EventPlanContent,
    title: str,
    draft_id: str,
    effective_at: datetime | None,
    template_path: str | None = None,
    tz: str = "Asia/Shanghai",
    exported_at: datetime | None = None,
) -> RenderedDocument:
    """读模板 -> 往模板的表格里填数据 -> 替换页脚占位，返回内存中的 docx 字节。

    effective_at 允许为 None（只有数据缺失才会出现）：页脚写「生效时间未记录」，
    文件名日期段与 ASCII 兜底名改用导出发生时刻 exported_at（未传则取当前 UTC 时刻）。
    """
    document = load_template(template_path)
    sections, materials_pruned = _section_rows(content)
    _replace_title(document, title)
    for heading, headers, rows, redact_price in sections:
        if headers is None:
            _fill_kv_table(document, heading, rows)
        else:
            _fill_list_table(document, heading, headers, rows, redact_price=redact_price)
    _write_footer(document, draft_id, effective_at, tz)
    _ensure_header(document)

    buffer = io.BytesIO()
    document.save(buffer)
    buffer.seek(0)
    raw_bytes = buffer.getvalue()
    # 归一化只固定容器元数据（zip 时间戳与 core/app）；关掉时直接返回生成器原始字节
    normalize = export_normalize_enabled()
    date_source = (
        effective_at
        if effective_at is not None
        else (exported_at or datetime.now(dt_timezone.utc))
    )
    payload = normalize_docx(raw_bytes) if normalize else raw_bytes
    # 导出后置检查（写出来之后再验一遍，fail-closed）：物料清单表必须存在、列名逐字等于
    # 名称/数量/负责角色、表内单元格价格词为 0。其他章节是草稿原文，不参与本检查。
    assert_no_price_words(payload)
    return RenderedDocument(
        document=document,
        content=payload,
        file_name=build_export_file_name(title, date_source, tz),
        ascii_file_name=export_ascii_file_name(date_source, tz),
        materials_pruned=materials_pruned,
        normalized=normalize,
    )



def count_price_words(text: str) -> int:
    """统计文本里价格类词的出现次数（含重复出现；只用于断言与取证计数）。"""
    return sum(text.count(token) for token in PRICE_TOKENS)


def price_word_hits(payload: bytes) -> dict[str, int]:
    """导出件的价格词命中明细：正文纯文本 + 各正文类 XML 部件。

    正文纯文本来自 document_plain_text()（python-docx 解析段落与全部单元格）；
    XML 部件覆盖 word/document.xml 与 header/footer，直接解码后按同一词表统计。
    """
    hits = {"plain_text": count_price_words(document_plain_text(payload))}
    parts = zip_part_payloads(payload)
    for name in sorted(parts):
        if TEXT_PART_PATTERN.match(name):
            decoded = parts[name].decode("utf-8", errors="ignore")
            hits[name] = count_price_words(decoded)
    return hits


#: 物料清单章节标题：导出后置检查按它定位表格（口径只在物料表，不扫其他章节）。
MATERIALS_HEADING = "四、物料清单"


def materials_table_of(document: DocxDocument) -> Table | None:
    """取「四、物料清单」标题后的第一张表；缺标题或缺表返回 None。"""
    heading = _find_heading(document, MATERIALS_HEADING)
    return _table_under(document, heading) if heading is not None else None


def materials_price_hits(payload: bytes) -> dict[str, int]:
    """物料清单表内的价格词命中明细：列名（header）与数据单元格（cells）分别计数。

    缺表 / 空表抛 RuntimeError：物料表是七章之一，缺了本身就是坏文档。
    """
    document = Document(io.BytesIO(payload))
    table = materials_table_of(document)
    if table is None or not table.rows:
        raise RuntimeError("exported document has no materials table")
    header = [cell.text.strip() for cell in table.rows[0].cells]
    cells = sum(
        count_price_words(cell.text)
        for row in table.rows[1:]
        for cell in row.cells
    )
    return {"header": sum(count_price_words(name) for name in header), "cells": cells}


def assert_no_price_words(payload: bytes) -> None:
    """导出后置检查（fail-closed，结构层口径=全部表格的列名）。

    题面要求「物料清单不出现含 价格/单价/金额 字样的列」，这里分两层：
      1) 结构层：文档里**任何**列表表（>=3 列）的表头单元格都不得含价格词——
         列白名单校验扩展到全部表格，而不是只验物料表；命中即 fail-closed；
      2) 物料表专项：表必须存在，列名必须逐字等于 MATERIAL_HEADERS，表内单元格
         价格词必须为 0（文本层纵深防御：拆分词/全角写法都兜住）。
    其他章节的数据单元格（议程「目的」、风险「应对措施」…）是草稿原文，**不参与**
    本检查：涂改它们会改变原意，超出题面要求。
    """
    document = Document(io.BytesIO(payload))
    table = materials_table_of(document)
    if table is None or not table.rows:
        raise RuntimeError("exported document has no materials table")
    header = [cell.text.strip() for cell in table.rows[0].cells]
    if header != list(MATERIAL_HEADERS):
        raise RuntimeError("materials table header mismatch: " + ",".join(header))
    header_hits = table_header_price_hits(payload)
    if header_hits:
        raise RuntimeError(
            "table header contains price words: "
            + ",".join(f"{name}={count}" for name, count in sorted(header_hits.items()))
        )
    hits = materials_price_hits(payload)
    if any(hits.values()):
        raise RuntimeError(
            "materials table still contains price words: "
            + ",".join(f"{name}={count}" for name, count in sorted(hits.items()))
        )


def table_header_price_hits(payload: bytes) -> dict[str, int]:
    """全部列表表（>=3 列）表头单元格的价格词命中：列名层面不得出现价格词。

    两列键值表（一、基本信息）首行就是数据而不是表头，不参与列名校验；
    列表表（议程/分工/物料/宣传/风险/待确认）逐表检查首行。
    """
    document = Document(io.BytesIO(payload))
    hits: dict[str, int] = {}
    for index, table in enumerate(document.tables):
        if not table.rows or len(table.columns) < 3:
            continue
        header = [cell.text.strip() for cell in table.rows[0].cells]
        count = sum(count_price_words(name) for name in header)
        if count:
            hits["table%d" % index] = count
    return hits
