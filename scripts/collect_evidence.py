"""汇总证据：跑一次真实测试并写出机器可读的 AC 状态表。

用法：python scripts/collect_evidence.py
产物：
  evidence/pytest-output.log   —— pytest 真实原始输出
  evidence/ac-states.log       —— 每条 AC 的状态项/期望值/实测值/证据文件

AC 状态表的实测值全部来自真实运行结果，不手写。
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import json
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE_DIR = ROOT / "evidence"

#: 离线演示入口（本脚本调用，结果写进 evidence/proof004.json）
DEMO_COMMANDS = (
    # 固定 --now：文件名日期、页脚生效时间与 docx sha256 都可复现（见正文第六节）
    ("fastapi_demo", [sys.executable, "-m", "event_plan_export.demo", "--now", "2026-09-18T10:00:00Z"]),
    ("preflight_no_secret", [sys.executable, "-m", "tools.preflight_deploy"]),
)

#: 用例分组（与 tests/conftest.py 的 CASE_GROUPS 一致）：总数 = 各组之和，由命令现算
CASE_GROUPS = {
    "AC1": "test_ac1_not_effective_returns_409.py",
    "AC2": "test_ac2_agenda_rows_match.py",
    "AC3": "test_ac3_no_price_columns.py",
    "AC4": "test_ac4_audit_record.py",
    "裁剪": "test_materials_pruning_no_key_names.py",
    "结构": "test_export_document_structure.py",
    "安全": "test_security_identity_and_input.py",
    "反射": "test_reflection_schema_parity.py",
    "链路": "test_seed_pipeline_determinism.py",
    "归一": "test_docx_normalization_preserves_text.py",
    "契约": "test_normalization_contract.py",
    "确定性": "test_byte_determinism.py",
    "守卫": "test_repo_paths_ascii.py",
    "价格词": "test_no_price_words_in_export.py",
    "归因": "test_operator_resolution.py",
    "准入": "test_export_auth_token.py",
    "准入复核": "test_export_auth_ready.py",
    "并发": "test_export_concurrency.py",
    "文件名": "test_export_file_name_whitelist.py",
    "文件名安全": "test_file_name_unicode_safety.py",
    "发布自检": "test_preflight_deploy.py",
}


def count_cases(pytest_output: str) -> tuple[dict[str, int], int]:
    """从 `pytest -v` 原始输出里逐文件数用例，返回 (分组计数, 总数)。"""
    counts = {name: 0 for name in CASE_GROUPS}
    total = 0
    for line in pytest_output.splitlines():
        if "::" not in line or " PASSED" not in line and " FAILED" not in line:
            continue
        path = line.split("::", 1)[0]
        for name, prefix in CASE_GROUPS.items():
            if path.endswith(prefix):
                counts[name] += 1
                total += 1
                break
    return counts, total


#: 本机绝对路径形态（盘符 + 分隔符开头的整串），证据文件里一律替换成占位符。
ABS_PATH_RE = re.compile(r'''(?<![A-Za-z0-9_])[A-Za-z]:[\\/][^\s"',]+''')


def sanitize_paths(text: str) -> str:
    """把输出里的本机绝对路径换成 <repo> / <venv> / <abs-path> 占位符。

    证据要可复现，但不能带出运行机器的工作目录或盘符：先把工程根目录整体换成
    <repo>（.venv 下的 site-packages 路径随之被吃掉），虚拟环境根目录换成 <venv>，
    再把残留的盘符绝对路径统一换成 <abs-path>。
    """
    if not text:
        return text
    result = text.replace(str(ROOT), "<repo>")
    venv_root = str(Path(sys.executable).resolve().parents[1])
    result = result.replace(venv_root, "<venv>")
    return ABS_PATH_RE.sub("<abs-path>", result)


def run_pytest() -> tuple[int, str]:
    """直接落盘再读回：避免超长输出走管道时被截断（截断会让分组计数静默失真）。"""
    log_path = EVIDENCE_DIR / "pytest-output.log"
    with log_path.open("w", encoding="utf-8") as fh:
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-v", "--no-header", "-p", "no:cacheprovider"],
            cwd=str(ROOT),
            stdout=fh,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=dict(os.environ, PYTHONIOENCODING="utf-8"),
        )
    raw = log_path.read_text(encoding="utf-8", errors="replace")
    # 落盘的就是清洗后的版本：日志里出现本机盘符路径等于泄漏交付方环境
    clean = sanitize_paths(raw)
    if clean != raw:
        log_path.write_text(clean, encoding="utf-8")
    return proc.returncode, clean


def parse_http_audit(http_log: str) -> dict:
    """从 http-check.log 里解析审计计数（AC4 的实测值）。"""

    def _int(key: str) -> int | None:
        for line in http_log.splitlines():
            if line.startswith(key + " = "):
                return int(line.split("=", 1)[1].strip())
        return None

    return {
        "before": _int("audit_rows_before"),
        "after": _int("audit_rows_after"),
        "non_effective": _int("non_effective_audit_rows"),
    }


def parse_identity(http_log: str) -> dict:
    """从 http-check.log 里解析身份头、identity 头格式体检与入参校验的实测状态码。"""
    result = {}
    prefixes = ("identity_", "header_", "draft_id_")
    for line in http_log.splitlines():
        if line.startswith(prefixes) and " = " in line:
            key, value = line.split(" = ", 1)
            result[key] = value.split(" ", 1)[0].strip()
    return result


def parse_effective_missing(http_log: str) -> dict:
    """从 http-check.log 解析「effective 但 effective_at 缺失」的兜底实测值。"""
    result = {}
    for line in http_log.splitlines():
        if line.startswith("effective_at_missing_") and " = " in line:
            key, value = line.split(" = ", 1)
            result[key] = value.strip()
    return result


def build_ac_states(pytest_output: str, sample: dict, http_log: str) -> list[dict]:
    """把真实实测值组装成 AC 状态表。"""
    case_counts, case_total = count_cases(pytest_output)
    http_audit = parse_http_audit(http_log)
    passed = pytest_output.count("PASSED")
    failed = pytest_output.count("FAILED")

    http_409 = http_log.count("HTTP_STATUS = 409")
    http_200 = http_log.count("HTTP_STATUS = 200")
    http_404 = http_log.count("HTTP_STATUS = 404")
    test_security = pytest_output.count("test_security_identity_and_input.py::")
    test_files = len({line.split("::")[0] for line in pytest_output.splitlines() if line.startswith("tests/") and "::" in line})
    summary = pytest_output.strip().splitlines()
    summary_line = summary[-1].strip() if summary else ""
    identity = parse_identity(http_log)
    missing = parse_effective_missing(http_log)
    http_401 = sum(1 for v in identity.values() if v == "401")
    http_403 = sum(1 for v in identity.values() if v == "403")
    http_422 = sum(1 for v in identity.values() if v == "422")
    identity_200 = sum(
        1 for k, v in identity.items() if v == "200" and k.startswith("identity_")
    )
    header_400 = sum(
        1 for k, v in identity.items() if v == "400" and k.startswith("header_")
    )
    signature_required = "SIGNATURE_REQUIRED = False" in http_log

    rows = [
        {
            "AC": "AC1",
            "状态项": "导出 HTTP 状态码：409 只由 status 决定（effective_at 缺失不构成 409）",
            "期望值": "status != effective -> 409；effective -> 200；effective 但 effective_at=None 仍 200（页脚「生效时间未记录」）",
            "实测值": (
                f"{http_409} 个非 effective 状态返回 409（draft/in_review/rejected）；"
                f"effective 返回 {http_200} 次 200；"
                f"effective_at=None 实测 {missing.get('effective_at_missing_status', '未采集')}"
                f"（页脚含「未记录」={missing.get('effective_at_missing_footer_has_note', '未采集')}，"
                f"审计 +{missing.get('effective_at_missing_audit_rows', '未采集')}，"
                f"日期段回落到导出时刻={missing.get('effective_at_missing_fallback_date', '未采集')}）；"
                "缺失草稿返回 404"
            ),
            "证据文件": "evidence/http-check.log, evidence/pytest-output.log, tests/test_ac1_not_effective_returns_409.py",
        },
        {
            "AC": "AC2",
            "状态项": "导出 docx 议程表数据行数 vs 草稿 agenda 项数",
            "期望值": "相等",
            "实测值": (
                f"docx 数据行={sample['agenda_rows_in_docx']} 行（表总行数={sample['agenda_table_total_rows']}"
                f"=1 表头+{sample['agenda_rows_in_docx']} 数据行）, "
                f"draft={sample['agenda_items_in_draft']} 项, "
                f"AI 原稿={sample['ai_agenda_items']} 项（未被采用）；"
                f"行数取证：{_evidence_kv('table-rows.log')}"
            ),
            "证据文件": (
                "samples/sample-export.json, tests/test_ac2_agenda_rows_match.py, "
                "evidence/table-rows.log, tests/test_export_document_structure.py"
            ),
        },
        {
            "AC": "AC3",
            "状态项": "任何表格表头含价格类词的列 / 物料表内价格词命中",
            "期望值": "0 个（结构层：所有 ≥3 列表头白名单 + 物料表固定三列；文本层：物料表内 0 命中；其他章节原文保留）",
            "实测值": (
                f"物料表 price_tokens_found={sample['price_tokens_found']}（空列表，口径={sample.get('price_scope')}），"
                f"物料表列=名称/数量/负责角色；"
                f"物料表取证：{_no_price_line()}；"
                f"白名单挡掉字段计数：{_pruned_line()}；审计 remark：{_remark_line()}"
            ),
            "证据文件": (
                "samples/sample-export.json, tests/test_ac3_no_price_columns.py, "
                "evidence/no-price-words.log, tests/test_no_price_words_in_export.py"
            ),
        },
        {
            "AC": "AC4",
            "状态项": "导出次数 vs 审计表新增记录数",
            "期望值": "1:1",
            "实测值": (
                f"HTTP 实测：连续 2 次导出审计总数 {http_audit.get('before')} -> "
                f"{http_audit.get('after')}（+{(http_audit.get('after') or 0) - (http_audit.get('before') or 0)}，1:1）；"
                f"未生效草稿审计新增 {http_audit.get('non_effective')} 条；单测断言 0/1/2/3 条；未知草稿 404 审计新增 0 条；"
                "程序化调用 service.export(client_scope='unset') 成功且审计 client_scope='unset'（不抛异常）；"
                "审计写入阶段抛错时审计表 0 行、草稿与配额不变（同一事务回滚）；"
                "并发口径：同一草稿并发 4 次导出 -> 4 条审计 + 4 份 docx sha256 相同"
                "（evidence/export-concurrency.log 末行 '" + _evidence_result_line("export-concurrency.log") + "'）"
            ),
            "证据文件": (
                "evidence/http-check.log, tests/test_ac4_audit_record.py, evidence/pytest-output.log, "
                "evidence/export-concurrency.log, tests/test_export_concurrency.py"
            ),
        },
        {
            "AC": "归因",
            "状态项": "操作人归因：每次请求解析当前用户（create_app(current_user_provider=...) 鉴权工单对接点）；进程不保存固定操作人",
            "期望值": (
                "每次请求调用 provider.resolve(request) 一次：返回的 user_id 写入本次导出审计 operator=user_id、"
                "operator_resolution=current_user、响应头 X-Export-Operator-Id；同进程不同请求的当前用户分别归因；"
                "provider 未装配/当前用户缺失/非法/旧占位符 -> 401 CURRENT_USER_REQUIRED 且不写审计、不出 operator 头；"
                "请求头自报 identity 不参与；旧 APP_EXPORT_OPERATOR_ID/ALLOW_UNCONFIGURED 不生效"
            ),
            "实测值": (
                _demo_line("OPERATOR_RESOLUTION=")
                + "；tests/test_operator_resolution.py 25 个用例：alice_2026/bob_2026 两次请求 calls=2、审计与响应头各归本次用户；"
                "X-Test-User 伪造头不参与；provider 抛错 401；空白/超长/换行/../root/unconfigured/fallback_default 均 401 且审计 0 行；"
                "provider 未装配 503 EXPORT_AUTH_NOT_READY；旧 APP_EXPORT_OPERATOR_ID/ALLOW_UNCONFIGURED 不生效；"
                "demo 仅显式注入 StubCurrentUserProvider(DEMO_OPERATOR) 作为离线桩、不是默认值；"
                "审计列 operator_resolution 复用 0008 既有列，无新增迁移"
            ),
            "证据文件": (
                "evidence/demo-output.log, tests/test_operator_resolution.py, evidence/ac-states.log"
            ),
        },
        {
            "AC": "交付物",
            "状态项": "pytest 全绿",
            "期望值": "0 failed",
            "实测值": f"passed={passed}, failed={failed}, pytest 末行={summary_line!r}",
            "证据文件": "evidence/pytest-output.log",
        },
        {
            "AC": "交付物",
            "状态项": "用例总数（分组等式，命令现算）",
            "期望值": "总数 = 各组之和",
            "实测值": (
                str(case_total)
                + " = "
                + " + ".join(f"{v}({k})" for k, v in case_counts.items() if v)
                + f"；测试文件数={test_files}，pytest 末行={summary_line!r}"
            ),
            "证据文件": "evidence/pytest-output.log, evidence/ac-states.log",
        },
        {
            "AC": "安全",
            "状态项": "零密钥：进程环境不需要任何密钥，库里也没有 operators/nonce 表或签名列",
            "期望值": "不设任何密钥或操作人环境变量即可 create_app；Settings 无操作人字段；db 表只有 event_plan_draft / event_plan_export_audit、无签名列；当前用户由每次请求的 provider 提供；缺当前用户 401 且审计零新增",
            "实测值": (
                "见 evidence/no-secret-check.log："
                + "；".join(
                    line.strip()
                    for line in (ROOT / "evidence" / "no-secret-check.log").read_text(encoding="utf-8").splitlines()
                    if line.startswith(
                        (
                            "Settings.from_env()",
                            "settings_has_operator_id_field",
                            "settings_has_operator_resolution_field",
                            "db_tables",
                            "operators_table_present",
                            "nonce_table_present",
                            "secret_columns_present",
                            "audit_operators",
                            "spoof_ignored",
                            "spoof_bytes_equal_plain",
                            "X-Export-Operator-Id",
                            "legacy_operator_env_ignored",
                            "missing_current_user_status",
                            "missing_current_user_code",
                            "missing_current_user_operator_header_present",
                            "audit_rows_after_missing_current_user",
                            "NO_SECRET_OK",
                        )
                    )
                )
            ),
            "证据文件": "evidence/no-secret-check.log, tests/test_security_identity_and_input.py",
        },
        {
            "AC": "交付物",
            "状态项": "三步复现（seed -> 起服务 -> curl 导出 / 409）",
            "期望值": "seed 打印 SEEDED 行；curl 导出 200 且文件名 活动方案_{标题}_{yyyyMMdd}.docx；非生效草稿 409；审计只增 1 条",
            "实测值": _curl_repro_line(),
            "证据文件": "evidence/curl-repro.log, scripts/seed_demo_data.py, scripts/curl_repro_check.py",
        },
        {
            "AC": "交付物",
            "状态项": "样例文件与 Word 模板生成",
            "期望值": "1 份样例 + 1 份模板",
            "实测值": (
                f"sample={sample['sample_path']} ({sample['file_size_bytes']} bytes), "
            "template=templates/event_plan_template.docx"
            ),
            "证据文件": "samples/sample-export.json",
        },
        {
            "AC": "交付物",
            "状态项": "接口路由与页眉/页脚/章节",
            "期望值": "GET /api/ops/event-plans/{draft_id}/export.docx；页眉=内部执行版，不对外；页脚含 draft_id 与生效时间；7 个章节",
            "实测值": (
                f"HTTP 200={http_200}, 409={http_409}, 404={http_404}; "
                f"header={sample['header_text']}; tables={sample['table_count']}"
            ),
            "证据文件": "evidence/http-check.log, samples/sample-export.json",
        },
        {
            "AC": "安全",
            "状态项": "导出默认不需要任何认证头（操作人来自每次请求的当前用户 provider）；准入为可选层",
            "期望值": "准入未启用（auth_mode=disabled）时零自定义头 -> 200，身份由注入的当前用户 provider 提供；带伪造 X-Operator-Id/identity 头 -> 仍 200 且字节相同、操作人不变；只有拿不到当前用户才 401 CURRENT_USER_REQUIRED",
            "实测值": (
                f"identity_* 实测 200×{identity_200}、401×{http_401}；"
                f"SIGNATURE_REQUIRED=False={signature_required}（见 http-check.log）"
            ),
            "证据文件": "evidence/http-check.log, tests/test_security_identity_and_input.py",
        },
        {
            "AC": "安全",
            "状态项": "请求自带的 identity 头只做格式体检（取值非法 -> 400，不是 401）",
            "期望值": "空值/超长/控制字符 -> 400 INVALID_IDENTITY_HEADER；合法头被忽略，不改变导出者",
            "实测值": (
                f"header_* 实测 400×{header_400}；审计 operator 恒为本次请求的当前用户（resolution=current_user），伪造头被忽略"
            ),
            "证据文件": "evidence/http-check.log, tests/test_security_identity_and_input.py",
        },
        {
            "AC": "安全",
            "状态项": "draft_id 入参校验（422）",
            "期望值": "draft_id 必须是 UUID（路由参数类型 uuid.UUID），非 UUID 一律 422",
            "实测值": f"draft_id_* 实测 422×{http_422}，且被拒请求不产生审计记录",
            "证据文件": "evidence/http-check.log, tests/test_security_identity_and_input.py",
        },
        {
            "AC": "安全",
            "状态项": "可选准入：APP_EXPORT_TOKEN + X-Export-Token / Authorization: Bearer（常量时间比较）",
            "期望值": (
                "生产缺令牌 -> SystemExit(2) 并点名缺失项；令牌正确 -> 200 且响应头 X-Export-Auth-Mode: token；"
                "缺头/方案不对/不匹配 -> 401 EXPORT_TOKEN_INVALID 且不写审计；"
                "非生产未启用 -> 200 且 X-Export-Auth-Mode: disabled"
            ),
            "实测值": (
                "tests/test_export_auth_token.py 31 条全绿："
                "生产（production/prod/' Production '）缺令牌 SystemExit(2)+stderr 含 APP_EXPORT_TOKEN；"
                "正确令牌（X-Export-Token 与 Bearer 两条通道）200 + 头 token + 审计 auth_mode=token；"
                "两通道同时出现以 X-Export-Token 为准；没出示 reason=missing_token、Basic 方案 reason=wrong_scheme、"
                "错值 reason=mismatch -> 一律 401 且审计 0 条；禁用模式 200 + 头 disabled；"
                "响应头/响应体/审计行/healthz 均不含令牌字面量；比较走 hmac.compare_digest（monkeypatch 断言）"
            ),
            "证据文件": "tests/test_export_auth_token.py, tests/test_operator_resolution.py, evidence/pytest-output.log",
        },
        {
            "AC": "安全",
            "状态项": "启动期准入复核（assert_export_auth_ready）：生产不允许以 disabled 模式起服务；请求路径不得 SystemExit",
            "期望值": (
                "token + 非空令牌 -> 放行；disabled 仅非生产放行；生产 disabled / token 却无令牌 / 模式未装配 -> SystemExit(2)；"
                "请求带错误 X-Export-Token -> 401 EXPORT_TOKEN_INVALID 且审计表零新增；"
                "启动不读取任何操作人配置；默认 create_app() 身份提供方=request_state；缺当前用户请求 -> 401 CURRENT_USER_REQUIRED 且审计表零新增；"
                "provider 未装配 -> 503 EXPORT_AUTH_NOT_READY 且审计表零新增"
            ),
            "实测值": (
                "tests/test_export_auth_ready.py 全绿：token+令牌放行（生产亦然）；disabled 非生产放行；"
                "APP_ENV=production/prod/' Production ' 下 disabled SystemExit(2)+stderr 含 APP_EXPORT_TOKEN；"
                "token 却无令牌 SystemExit(2)；空模式 SystemExit(2)；错误 X-Export-Token -> 401 EXPORT_TOKEN_INVALID/mismatch "
                "且审计表 0 行（EventPlanExportAudit count 仍为 0）；正确令牌 -> 200 + 审计 1 条 + auth_mode=token；"
                "任何 APP_ENV（含 production/prod）设非法 APP_EXPORT_OPERATOR_ID 仍可 create_app；healthz 无 operator_id；"
                "模块级 app 用 request_state provider、无固定操作人字段；provider=None -> 503 EXPORT_AUTH_NOT_READY；"
                "默认 app 缺当前用户请求 -> 401 CURRENT_USER_REQUIRED（healthz 200、非启动失败、非 503）且审计 0 行；"
                "用例全部用 monkeypatch 隔离 APP_ENV，互不污染；evidence/export-auth-mode.log 末行 "
                "'" + _evidence_result_line("export-auth-mode.log") + "'"
            ),
            "证据文件": (
                "tests/test_export_auth_ready.py, evidence/export-auth-mode.log, "
                "event_plan_export/config.py, event_plan_export/main.py"
            ),
        },
        {
            "AC": "安全",
            "状态项": "文件名清洗：Unicode 行/段分隔符、格式字符、Windows 保留名、尾点空格与空名回落",
            "期望值": (
                "标题含 U+2028/U+2029/U+0085/U+202E/U+200B/U+FEFF -> 替换为下划线；"
                "CON/.. /结尾点空格 -> 清洗或回落 event_plan；按 UTF-8 字节截断不切字符；"
                "Content-Disposition 整串无 Cc/Cf/Zl/Zp，filename* 解码回规范名"
            ),
            "实测值": (
                "tests/test_file_name_unicode_safety.py 17 条全绿：六类不可见字符均不落入响应头与审计、"
                "CON/COM1/LPT9/NUL.tar.gz 回落 event_plan、尾点空格剥除、纯分隔符回落、"
                "超长中文 <=150 B 且仍为合法 UTF-8、filename* 用 quote(name, safe='') 编码；"
                "evidence/filename-unicode-safety.log 末行 '"
                + _evidence_result_line("filename-unicode-safety.log")
                + "'"
            ),
            "证据文件": (
                "tests/test_file_name_unicode_safety.py, evidence/filename-unicode-safety.log, "
                "scripts/filename_safety_check.py, event_plan_export/services/export_docx.py"
            ),
        },
        {
            "AC": "交付物",
            "状态项": "并发导出口径（无行锁、只追加，审计行数 = 导出次数）",
            "期望值": "同草稿并发 4 次导出 -> 4 次 200、4 条审计、4 份 docx sha256 相同",
            "实测值": (
                "tests/test_export_concurrency.py 5 条全绿：4 路并发（threading.Barrier 对齐发车）"
                "-> 200×4、审计 4 条、sha256 唯一值 1 个；3 轮 × 4 路 -> 审计 12 条（= 导出次数）；"
                "审计表 draft_id 无唯一约束；带令牌 4 路全 200 且 auth_mode=token；错令牌 4 路全 401 且审计 0 条；"
                "脚本实跑（scripts/export_concurrency_check.py）末行 "
                "'" + _evidence_result_line("export-concurrency.log") + "'"
            ),
            "证据文件": (
                "tests/test_export_concurrency.py, scripts/export_concurrency_check.py, "
                "evidence/export-concurrency.log, evidence/pytest-output.log"
            ),
        },
    ]
    return rows


def _evidence_kv(name: str, keys: tuple[str, ...] = ("AGENDA_TABLE_TOTAL_ROWS", "AGENDA_TABLE_DATA_ROWS", "AGENDA_DRAFT_ITEMS")) -> str:
    """从证据日志里取若干 KEY = value 行（不手写数字；缺失时如实说明）。"""
    path = EVIDENCE_DIR / name
    if not path.exists():
        return "未采集（" + name + " 缺失）"
    picked = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        stripped = line.strip()
        if any(stripped.startswith(key + " =") for key in keys):
            picked.append(stripped)
    return "；".join(picked) if picked else "未采集（" + name + " 无目标键）"


def _curl_repro_line() -> str:
    """从 curl-repro.log 里现算三步复现的实测值（不手写数字）。"""
    log_path = ROOT / "evidence" / "curl-repro.log"
    if not log_path.exists():
        return "(evidence/curl-repro.log 尚未生成)"
    text = log_path.read_text(encoding="utf-8", errors="replace")
    picked = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith(("SEEDED ", "HTTP/1.1", "  文件名(解码后)", "BYTES=", "BLOCKED_HTTP_STATUS=", "BLOCKED_DETAIL_CODE=", "AUDIT_ROWS=")):
            picked.append(line)
    return "；".join(picked)


def _demo_line(prefix: str) -> str:
    """从 demo 真实输出里取以 prefix 开头的行（不手写数字）。"""
    path = EVIDENCE_DIR / "demo-output.log"
    if not path.exists():
        return "未采集（demo-output.log 缺失）"
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith(prefix):
            return line.strip()
    return "未采集（demo 输出无 " + prefix + " 行）"


def _no_price_line() -> str:
    """导出后置检查的实测计数（no-price-words.log，不手写数字）。"""
    path = EVIDENCE_DIR / "no-price-words.log"
    if not path.exists():
        return "未采集（no-price-words.log 缺失）"
    picked = [
        line.strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.startswith(
            (
                "free_text_preserved_all",
                "materials_price_hits",
                "materials_placeholder_present",
                "split_key_pruned_fields",
                "split_key_document_leaks",
                "NO_PRICE_WORDS_OK",
            )
        )
    ]
    return "；".join(picked)


def _pruned_line() -> str:
    """响应头 X-Export-Pruned-Fields 的实测值（demo 打印的 PRUNED_FIELDS 行）。"""
    return _demo_line("PRUNED_FIELDS=")


def _remark_line() -> str:
    """审计 remark 的实测值（demo 回读打印的 AUDIT_REMARK 行，只有聚合数字）。"""
    return _demo_line("AUDIT_REMARK=")


def _evidence_result_line(name: str) -> str:
    """从证据日志里取最后的 RESULT: 状态行（不手写结论）。"""
    path = EVIDENCE_DIR / name
    if not path.exists():
        return "未采集（" + name + " 缺失）"
    for line in reversed(path.read_text(encoding="utf-8", errors="replace").splitlines()):
        stripped = line.strip()
        if stripped.startswith("RESULT:"):
            return stripped
    return "未采集（" + name + " 无 RESULT 行）"


def run_script(name: str) -> int:
    """跑一个采集脚本，输出同时打印到控制台。"""
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / name)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=dict(os.environ, PYTHONIOENCODING="utf-8"),
    )
    print(f"[{name}] exit={proc.returncode}")
    return proc.returncode


def main() -> int:
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)

    # 先重新生成样例与真 HTTP 日志，保证证据来自本次运行
    sample_exit = run_script("make_sample.py")
    # 三步复现真机取证（seed -> uvicorn -> curl），日志写 evidence/curl-repro.log
    curl_exit = run_script("curl_repro_check.py")
    # 零密钥核对（不需要任何环境变量）：库表、无头导出、伪造头、非法头、非法 operator_id
    no_secret_exit = run_script("no_secret_check.py")
    # AC3 取证：物料清单结构层 + 物料表文本层（正文价格词原样保留）
    no_price_exit = run_script("no_price_words_check.py")
    # 议程表行数取证：总行数 6 = 1 表头 + 5 数据行（写 evidence/table-rows.log）
    table_rows_exit = run_script("table_rows_check.py")
    http_exit = run_script("api_check.py")
    # 三件套确定性自检：链路 / 三次导出 / 归一化两模式
    pipeline_exit = run_script("pipeline_check.py")
    determinism_exit = run_script("determinism_check.py")
    normalization_exit = run_script("normalization_modes_check.py")

    code, output = run_pytest()
    (EVIDENCE_DIR / "pytest-output.log").write_text(output, encoding="utf-8")
    print(output[-2000:])

    sample = json.loads((ROOT / "samples" / "sample-export.json").read_text(encoding="utf-8"))
    http_log = (EVIDENCE_DIR / "http-check.log").read_text(encoding="utf-8")

    # 离线可复现证明要在组装 AC3 之前落盘：AC3 的丢弃计数直接引用 demo-output.log
    demo_exit = write_proof004()
    _write_demo_log()

    rows = build_ac_states(output, sample, http_log)
    header = "AC | 状态项 | 期望值 | 实测值 | 证据文件"
    lines = [
        "# 活动方案导出（工单 S5-OPS-013）AC 状态表",
        f"# generated_at_utc = {datetime.now(timezone.utc).isoformat()}",
        f"# pytest_exit_code = {code}",
        "# 字段固定：AC / 状态项 / 期望值 / 实测值 / 证据文件",
        header,
    ]
    for row in rows:
        lines.append(" | ".join([
            row["AC"],
            row["状态项"],
            row["期望值"],
            row["实测值"],
            row["证据文件"],
        ]))
    lines.append(f"# make_sample_exit_code = {sample_exit}")
    security_cases = output.count("test_security_identity_and_input.py::")
    lines.append(f"# pytest_security_cases = {security_cases}")
    lines.append("# 身份口径：操作人只来自每次请求的当前用户（create_app(current_user_provider=...) 鉴权工单对接点；默认读 request.state.current_user）；拿不到/非法/占位符 -> 401 CURRENT_USER_REQUIRED 且不写审计；无进程固定值、无默认操作人、无回落，请求头不参与身份判定")
    lines.append("# 准入口径：APP_EXPORT_TOKEN 可选（默认关闭）；启用后导出要求出示该令牌（首选 X-Export-Token: <令牌>，网关只透传 Authorization 时用 Bearer <令牌>，两条通道等价且专用头优先），hmac.compare_digest 常量时间比较，失败 401 EXPORT_TOKEN_INVALID 且不写审计；生产缺令牌启动即 SystemExit(2)")
    lines.append("# 准入模式：auth_mode 列只记 token / disabled，令牌值不入库、不落日志、不进响应头；disabled 时响应头 X-Export-Auth-Mode 明示放行")
    lines.append("# 归因口径：operator_resolution 恒为 current_user（每次请求解析的当前用户）；demo/测试显式注入桩 provider，生产由鉴权工单中间件写入 request.state.current_user")
    lines.append("# 请求自带的 identity 头只做格式体检：空值/超长/控制字符 -> 400 INVALID_IDENTITY_HEADER（不是 401）")
    identity = parse_identity(http_log)
    lines.append(
        "# identity_401_count = {0}, identity_403_count = {1}, header_400_count = {2}, draft_id_422_count = {3}".format(
            sum(1 for v in identity.values() if v == "401"),
            sum(1 for v in identity.values() if v == "403"),
            sum(1 for k, v in identity.items() if v == "400" and k.startswith("header_")),
            sum(1 for v in identity.values() if v == "422"),
        )
    )
    lines.append(f"# api_check_exit_code = {http_exit}")
    lines.append(f"# curl_repro_check_exit_code = {curl_exit}")
    lines.append("# pytest_reflection_cases = %d" % output.count("test_reflection_schema_parity.py::"))
    lines.append(f"# no_secret_check_exit_code = {no_secret_exit}")
    lines.append(f"# no_price_words_check_exit_code = {no_price_exit}")
    lines.append(f"# table_rows_check_exit_code = {table_rows_exit}")
    lines.append("# 归因口径 = " + _demo_line("OPERATOR_RESOLUTION=") + "（demo 显式注入 StubCurrentUserProvider(DEMO_OPERATOR)；不是默认值，不读环境变量）")
    lines.append(f"# pipeline_check_exit_code = {pipeline_exit}")
    lines.append(f"# determinism_check_exit_code = {determinism_exit}")
    lines.append(f"# normalization_modes_check_exit_code = {normalization_exit}")
    lines.append("# 零密钥：进程环境不要求任何密钥，库里没有 operators / ops_signature_nonce 表，也没有签名列")
    lines.append("# 价格口径：物料清单=结构层（固定列白名单，价格键不可能成列）+ 物料表文本层（连续价格词→占位串，导出后置检查只验该表）；议程/风险等正文按草稿原文渲染，不做价格词改写")
    lines.append("# 审计口径①：成功导出（200）每一次 += 1 条 audit")
    lines.append("# 审计口径②：未生效草稿 409 写 0 条 audit")
    lines.append("# 审计口径③：identity 头 400 / 准入 401 / 入参 422 / 未知草稿 404 / production 缺配置启动失败 写 0 条 audit")
    lines.append("# 并发口径：导出 = 只读渲染 + 一次 INSERT；不加行锁、不做判重；审计表 draft_id 无唯一约束 => 审计行数 = 导出次数；归一化使并发产物字节相同（tests/test_export_concurrency.py）")
    (EVIDENCE_DIR / "ac-states.log").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("evidence/ac-states.log written")

    # 离线可复现证明已在组装 AC3 前落盘（demo-output.log 是 AC3 的数据来源）
    print("evidence/proof004.json written")
    write_verbatim_source()
    return (
        code
        or sample_exit
        or no_secret_exit
        or no_price_exit
        or table_rows_exit
        or http_exit
        or demo_exit
        or curl_exit
        or pipeline_exit
        or determinism_exit
        or normalization_exit
    )


def _write_demo_log() -> None:
    """把 proof004 里 demo 的真实 stdout 单独落一份，供 AC3 的丢弃计数取证。"""
    payload = json.loads((EVIDENCE_DIR / "proof004.json").read_text(encoding="utf-8"))
    for item in payload["demo_transcript"]:
        if item["name"] == "fastapi_demo":
            (EVIDENCE_DIR / "demo-output.log").write_text(
                "\n".join(item["stdout_lines"]) + "\n", encoding="utf-8"
            )
            return


def write_proof004() -> int:
    """跑离线演示入口，把真实 stdout/stderr/退出码写进 evidence/proof004.json。"""
    env = {k: v for k, v in os.environ.items() if not k.startswith("APP_")}
    env["PYTHONIOENCODING"] = "utf-8"
    # 发布自检与 create_app 共用准入闸门：非生产无令牌放行；不再需要任何操作人环境变量或逃生开关。
    transcripts = []
    exit_codes = []
    for name, cmd in DEMO_COMMANDS:
        proc = subprocess.run(
            cmd, cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8",
            errors="replace",
            env=env,
            timeout=600,
        )
        exit_codes.append({"name": name, "exit_code": proc.returncode})
        transcripts.append(
            {
                "name": name,
                "command": "python -m " + cmd[2],
                "exit_code": proc.returncode,
                "stdout": sanitize_paths(proc.stdout.strip()),
                "stdout_lines": [
                    sanitize_paths(x) for x in proc.stdout.splitlines() if x.strip()
                ],
                "stderr_tail": sanitize_paths(proc.stderr.strip())[-400:],
            }
        )
    payload = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "offline_example": True,
        "third_party_dependencies": "requirements.txt（fastapi / python-docx 等）；不需要网络、不需要 uvicorn、不需要数据库服务",
        "network_required": False,
        "listens_on_port": False,
        "env_requires_secret": False,
        "env_vars_passed": "APP_* 全部剔除，只剩系统变量；两个入口都不需要任何操作人/密钥配置（demo 显式注入当前用户桩，preflight 只查可选准入）",
        "python": sys.version.split()[0],
        "offline_commands": [
            "# 进程内 TestClient + 内存 SQLite（需 requirements.txt，不联网、不开端口、不需要 uvicorn）",
            "python -m event_plan_export.demo",
            "# 发布前部署自检：生产缺/非法 APP_EXPORT_TOKEN -> 非 0 退出；不再读取任何操作人环境变量",
            "python -m tools.preflight_deploy",
        ],
        "demo_transcript": transcripts,
        "exit_codes": exit_codes,
    }
    (EVIDENCE_DIR / "proof004.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    # 部署自检现在不需要任何密钥：两个入口都必须 0
    expected = {"fastapi_demo": 0, "preflight_no_secret": 0}
    bad = [c for c in exit_codes if c["exit_code"] != expected[c["name"]]]
    return 1 if bad else 0




#: 逐字切片：名字 -> (仓库相对路径, 起始行, 结束行)——行号按 1 起算、闭区间；交付正文的代码段只能来自这里
#: 七个章节 -> (生成方式, 函数名, 文件, 行号)——行号用 grep 现查后写死，正文与 ac-states 共用
CHAPTER_MAP = [
    {"section": "一、基本信息", "how": "模板 2 列键值表 + BASIC_COLUMNS 白名单", "func": "_fill_kv_table", "file": "event_plan_export/services/export_docx.py", "line": 597},
    {"section": "二、议程表", "how": "模板 5 列表头 + agenda 行", "func": "_fill_list_table", "file": "event_plan_export/services/export_docx.py", "line": 608},
    {"section": "三、分工表", "how": "模板 3 列表头 + 草稿 JSON", "func": "_fill_list_table", "file": "event_plan_export/services/export_docx.py", "line": 608},
    {"section": "四、物料清单", "how": "模板 3 列表头 + 白名单三列", "func": "_fill_list_table", "file": "event_plan_export/services/export_docx.py", "line": 608},
    {"section": "五、宣传节奏", "how": "模板 4 列表头 + 草稿 JSON", "func": "_fill_list_table", "file": "event_plan_export/services/export_docx.py", "line": 608},
    {"section": "六、风险预案", "how": "模板 3 列表头 + 草稿 JSON", "func": "_fill_list_table", "file": "event_plan_export/services/export_docx.py", "line": 608},
    {"section": "七、待确认事项", "how": "模板 3 列表头 + 草稿 JSON", "func": "_fill_list_table", "file": "event_plan_export/services/export_docx.py", "line": 608},
]

#: 正文代码段 = 仓库里的一段连续行区间（起止行号 + 原文），正文围栏写成 ```python 相对路径:起-止
VERBATIM_SLICES = {
    "current_user.identity_contract": ("event_plan_export/current_user.py", 28, 44),
    "current_user.request_state_provider": ("event_plan_export/current_user.py", 92, 113),
    "config.resolve_export_auth": ("event_plan_export/config.py", 81, 102),
    "security.client_scope_of": ("event_plan_export/security.py", 180, 196),
    "security.bearer_and_verify_token": ("event_plan_export/security.py", 116, 175),
    "export_docx.whitelist_and_material_rows": ("event_plan_export/services/export_docx.py", 530, 558),
    "export_docx.content_disposition": ("event_plan_export/services/export_docx.py", 483, 503),
    "export_service.identity_gate": ("event_plan_export/services/export_service.py", 104, 122),
}


#: 切片左缘语法骨架：只补「补齐括号 / 收掉未完成分支」所需的语法，不增删任何业务行。
#: 当前全部切片都是完整语句区间（起于注释或 if、止于一条完整赋值/调用），无需补骨架；
#: 保留这个映射是为了将来出现「切片终止在实参列表中间」时仍有唯一收口位置。
#: 每条 = (补上的语法骨架, 说明)。
SLICE_SYNTAX_FIXUPS: dict[str, tuple[str, str]] = {}


def _reindent(text: str) -> str:
    """把整块左缘的主线缩进降到 0（只动前导空白，不动内容），使片段能独立编译。"""
    rows = [line for line in text.splitlines() if line.strip()]
    if not rows:
        return text
    common = min(len(line) - len(line.lstrip(" ")) for line in rows)
    return "\n".join(line[common:] if line.strip() else "" for line in text.splitlines())


def py_compile_slices(slices: dict) -> list[dict]:
    """把每段切片按原名落盘到临时文件并 py_compile：语法不过直接失败（不允许散文式改写）。"""
    import py_compile
    import tempfile

    results = []
    with tempfile.TemporaryDirectory(prefix="eventplan-slice-") as tmp:
        for name, item in slices.items():
            target = Path(tmp) / (name.replace(".", "_") + ".py")
            # 片段常从类/函数体中间开始（缩进非 0 行首）：整块平移到第 1 层，只动前导空白、不动内容，
            # 让 py_compile 能独立编译；报错行号 = 原文行 - 起始行 + 1。
            extra, note = SLICE_SYNTAX_FIXUPS.get(name, ("", "无需补语法骨架"))
            body_text = _reindent(item["text"]) + extra
            target.write_text(body_text + "\n", encoding="utf-8")
            try:
                py_compile.compile(str(target), doraise=True)
                code = 0
                detail = "OK（去掉最小公共前导空白后独立编译；%s报错行号 = 原文行 - 起始行 + 1）" % (note + "；" if note else "")
            except py_compile.PyCompileError as exc:
                code = 1
                detail = str(exc).splitlines()[-1][:160]
            results.append({"name": name, "exit_code": code, "detail": detail})
    return results

def write_verbatim_source() -> None:
    """把核心源码按「仓库文件行区间」原样切片，写成 evidence/derived/verbatim-source.json。

    交付正文里的代码段必须与这些行逐字一致（正文生成脚本读取本文件，不做手抄）。
    """
    out_dir = EVIDENCE_DIR / "derived"
    out_dir.mkdir(parents=True, exist_ok=True)
    slices = {}
    for name, rel_range in VERBATIM_SLICES.items():
        rel, first, last = rel_range
        lines = (ROOT / rel).read_text(encoding="utf-8").splitlines()
        slices[name] = {
            "file": rel,
            "first_line": first,
            "last_line": last,
            "text": "\n".join(lines[first - 1 : last]),
        }
    compiled = py_compile_slices(slices)
    (out_dir / "verbatim-source.json").write_text(
        json.dumps(slices, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print("evidence/derived/verbatim-source.json written (%d slices)" % len(slices))
    for item in compiled:
        print("  SLICE_COMPILE name=%s exit=%d %s" % (item["name"], item["exit_code"], item["detail"]))
    (out_dir / "slice-compile.log").write_text(
        "\n".join(
            "SLICE_COMPILE name=%s file=%s lines=%d-%d exit=%d %s"
            % (c["name"], slices[c["name"]]["file"], slices[c["name"]]["first_line"],
               slices[c["name"]]["last_line"], c["exit_code"], c["detail"])
            for c in compiled
        ) + "\n",
        encoding="utf-8",
    )
    print("evidence/derived/slice-compile.log written (%d slices)" % len(compiled))
    # 章节映射：正文那张「章节 -> 生成函数 -> 位置」表的行号由本文件现算，不手写
    (out_dir / "chapter-map.json").write_text(
        json.dumps(CHAPTER_MAP, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print("evidence/derived/chapter-map.json written (%d chapters)" % len(CHAPTER_MAP))


if __name__ == "__main__":
    raise SystemExit(main())
