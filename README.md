# 活动方案导出 · Word 内部执行版（工单 S5-OPS-013）

把复核队列中 **已生效** 的活动方案草稿导出成员工内部使用的 Word 执行版，全部数据为虚构演示数据。

- 导出接口：`GET /api/ops/event-plans/{draft_id}/export.docx`
- 只有复核队列 `status = effective` 的草稿可导出，其余状态一律 `409`；草稿不存在 `404`
  （`409` 只由 `status` 决定：`effective` 但缺 `effective_at` 属于数据缺失，仍导出 `200`，页脚写「生效时间未记录」）
- 内容取 **最终稿 `current_content`**（人工复核后的版本），不取 AI 原稿 `ai_content`
- 物料清单只有 `名称 / 数量 / 负责角色` 三列，**物料清单里不会出现任何价格口径**（结构层白名单 + 物料表文本层遮蔽）；
  草稿里价格类键在渲染前被固定列元组挡下；其他章节（议程「目的/形式」、风险「应对措施」等）按草稿原文导出，不涂改正文用词，
  只留一个计数（响应头 `X-Export-Pruned-Fields: <n>`、审计 `remark=materials_pruned=<n>`），**键名与键值都不外泄**
- 下载只走内部 HTTP 响应，不经过任何对外发送通道；每次成功导出恰好写 1 条审计
- **调用方身份由服务端配置决定**：审计 `operator` 列写 `APP_EXPORT_OPERATOR_ID` 的值；
  **任何 `APP_ENV` 都必须显式设置**，缺失时启动即 `SystemExit(2)` 并打印缺失项——服务化部署不允许无身份写审计；
  只有本地 demo/测试显式置 `APP_EXPORT_OPERATOR_ALLOW_UNCONFIGURED=1` 才放行 `unconfigured`（审计 `operator_resolution=fallback_default`、
  `remark` 追加 `operator_unconfigured=1`、响应头 `X-Export-Operator-Resolution: fallback_default`），生产不会走这条路；
  请求里若出现 identity 头（`X-Operator-Id` 等）只做格式体检，取值非法时 `400`，合法时被忽略
- **准入是可选的第二层，默认关闭**：不设 `APP_EXPORT_TOKEN` 时不用任何认证头即可导出（响应头写 `X-Export-Auth-Mode: disabled`）；
  设置后必须出示同一个令牌——首选专用头 `X-Export-Token: <token>`，网关只能透传 `Authorization` 时用
  `Authorization: Bearer <token>`（两条通道等价，同时出现以专用头为准；`hmac.compare_digest` 常量时间比较），
  缺失/方案不对/不匹配一律 `401 EXPORT_TOKEN_INVALID` 且**不写审计行**；令牌只表示「有准入」，不表示「是谁」——
  操作人仍只来自服务端配置，审计用 `auth_mode`（`token`/`disabled`）单独记这一层，令牌不入库、不落日志、不进响应头
- **库里不存任何密钥**：没有 `operators` / `ops_signature_nonce` 表，审计表也没有签名列（迁移 `0011` 已删除）

---

## 0. 离线最小复现（不联网、不需要任何账号）

```bash
git clone https://github.com/liaoyuqing/clawhunt-2419-event-plan-export && cd clawhunt-2419-event-plan-export
python -m venv .venv && .venv/Scripts/pip install -r requirements.txt   # 无任何私有源
python -m pytest -q        # 期望末行：242 passed
```

**离线确定性演示**（进程内 TestClient + 内存 SQLite + 真实 python-docx 解析导出件：
不联网、不监听端口、不需要 uvicorn、不需要数据库服务、不需要任何环境变量；依赖 `requirements.txt`）：

```bash
python -m event_plan_export.demo                              # 人工演示：8 行，不是 AC 判据
python -m event_plan_export.demo --now 2026-09-18T10:00:00Z   # 追加第 9 行（DOCX_SHA256 + 文件名），固定生效时间后字节可复现
```

**三条确定性自检**（都不联网；末行是机器可读结论）：

```bash
python scripts/pipeline_check.py            # 全新临时库 -> seed_demo_data.seed() -> 导出；末行 RESULT: PASS pipeline_deterministic=1
python scripts/determinism_check.py         # 同输入三次导出 + 与仓库样例逐字节比对；末行 RESULT: PASS runs=3 identical=3 sample_match=1 bytes_identical=3 sha256=cb4480296a5c
python scripts/normalization_modes_check.py # 归一化开/关两模式对比（sha256、被改条目、正文文本是否相同）；末行 RESULT: PASS normalization_modes_ok=1
```

实测逐字输出（默认 8 行；`--now` 时追加 `DOCX_SHA256=… 文件名=…` 一行）：

```
AC1 生效草稿导出 status=200 体积≈39.1KB（实际 39100 字节，已归一化）议程行=5 物料行=4
AC2 未生效草稿导出 status=409 审计新增=0
AC3 未知草稿导出 status=404 审计新增=0
AC4 物料清单无价格列=True 白名单挡掉字段=12 个（草稿 4 条物料同时带 unit_price 与 单价，另带 amount/total_amount 变体）
PRUNED_FIELDS=12
AUDIT_REMARK=materials_pruned=12 operator_unconfigured=1
OPERATOR_RESOLUTION=fallback_default
SAMPLE_DOCX 议程行=5 物料行=4 价格列=0 价格词=0
```

发布前自检：`python -m tools.preflight_deploy`（校验 `APP_EXPORT_OPERATOR_ID` 是否合法，并执行与启动**同一道**闸门：
任何 `APP_ENV` 缺该变量都打印原因并退出非 0；只有显式置 `APP_EXPORT_OPERATOR_ALLOW_UNCONFIGURED=1`（本地 demo/测试专用，
服务化部署禁止）才放行 unconfigured 并打印 warning；通过打印 `PREFLIGHT_OK = True` 并退出 0）。
以上命令的机器可读记录见 `evidence/proof004.json`，逐字输出另存 `evidence/demo-output.log`。

**导出件字节确定（reproducibility，有边界）**：`APP_EXPORT_NORMALIZE=1`（默认）时，`render_event_plan_docx` 保存后调用 `normalize_docx` 重写容器——条目按名称排序、`date_time` 固定 `1980-01-01 00:00:00`、`external_attr`/`create_system` 固定，并整体重写 `docProps/core.xml`（created/modified 固定 `2026-09-18T10:00:00Z`、`revision=1`、`lastModifiedBy=internal-export`）与 `docProps/app.xml`（只留固定 `Application`）。同一遍还**归一化全部 XML 部件里的随机标识**：`w:rsid*` 属性/元素与 `<w:rsids>` 容器整体删除，花括号 GUID 按「部件名 + 出现序号」经 `uuid5`（固定命名空间 `6f1c2a9e-8b3d-4c1a-9f2e-7a5d3c1b0e44`）派生后逐项替换，**不使用任何真随机**（对已归一化字节再跑一遍不改任何 GUID，幂等）。**归一化只动容器与随机标识、不动内容**，`normalize_docx` 内设五道保险，任一不成立即抛 `RuntimeError`（fail-closed）：

1. 归一化前后逐份解析 `word/document.xml`、`word/header*.xml`、`word/footer*.xml` 里的全部 `<w:t>` 文本并逐段比对，不同即失败；
2. 被改字节的条目必须恰好是 `docProps/core.xml`、`docProps/app.xml` 与「含 `w:rsid` 或花括号 GUID 的 XML 部件」（当前样例共 7 个：`customXml/itemProps1.xml`、两个 docProps、`word/document.xml`、`word/settings.xml`、`word/styles.xml`、`word/stylesWithEffects.xml`；已归一化输入再归一化不改任何条目，幂等）；
3. 产物再用 `zipfile.ZipFile(...).testzip()` 逐条校验 CRC，返回非 None 即失败；
4. 产物必须能被 `docx.Document(io.BytesIO(...))` 重新打开，且七个章节标题齐全；
5. 残留扫描：任一部件的 XML 仍出现 `w:rsid`，或第 n 个 GUID 不等于派生值 → `RuntimeError("normalize_docx left random identifiers: …")`，不允许「归一化没归一干净」的字节流出去。

这五条由 `tests/test_docx_normalization_preserves_text.py`、`tests/test_normalization_contract.py` 与 `tests/test_byte_determinism.py` 锁定（含「改了哪些 zip 条目」的集合断言与重开断言）。设 `APP_EXPORT_NORMALIZE=0` 时**跳过归一化**，直接返回 python-docx 生成器的原始字节（含生成时刻，sha256 每次不同）——**两种模式的产物不同，sha256 只在归一化开启时才是固定值**。在 `requirements.txt` 全量钉版本（`python-docx==1.2.0`）且归一化开启时，同一输入多次导出字节一致：`scripts/determinism_check.py` 同进程连跑三次（其中一次重新加载模板）实测 3/3 相同、与仓库样例逐字节相等，末行 `RESULT: PASS runs=3 identical=3 sample_match=1 bytes_identical=3 sha256=cb4480296a5c`；`scripts/pipeline_check.py` 再验证复现链路本身——两个彼此独立的全新临时库各跑一次 `seed_demo_data.seed()` 并导出，`draft_id` 与 sha256 都等于固定常量（`6f1c2a9e-8b3d-4c1a-9f2e-7a5d3c1b0e44` / `cb448029…`），末行 `RESULT: PASS pipeline_deterministic=1`。`scripts/normalization_modes_check.py` 把两种模式的差别一次打全，末行 `RESULT: PASS normalization_modes_ok=1`（日志 `evidence/normalization-modes.log`）。**不承诺跨 lxml / python-docx 版本的字节一致**（序列化实现可能变），跨版本请先重跑这三个脚本。

---

## 0b. 三步复现（seed → 起服务 → curl 导出 / 409）

```bash
# ① 装依赖（不需要任何密钥环境变量）
python -m pip install -r requirements.txt

# ② 建表并 seed 一个 effective 草稿（幂等；纯标准库 + SQLAlchemy）
python scripts/seed_demo_data.py --database-url sqlite:///./data/event_plans.db
#   SEEDED draft_id=6f1c2a9e-8b3d-4c1a-9f2e-7a5d3c1b0e44 status=effective agenda=5 materials=4
#   IN_REVIEW draft_id=6f1c2a9e-8b3d-4c1a-9f2e-7a5d3c1b0e45（用于 409 取证）

# ③ 起服务（另一个终端；必须显式设置 APP_EXPORT_OPERATOR_ID，缺失即启动失败——
#    本地随手试可加 APP_EXPORT_OPERATOR_ALLOW_UNCONFIGURED=1 走 unconfigured，服务化部署禁止）
python -m event_plan_export

# ④ 导出：生效草稿 200；in_review 草稿 409 且审计不增（注意：curl 不带任何自定义头）
APP_BASE=http://127.0.0.1:8000
curl -i "$APP_BASE/api/ops/event-plans/6f1c2a9e-8b3d-4c1a-9f2e-7a5d3c1b0e44/export.docx" -o out.docx
curl -i "$APP_BASE/api/ops/event-plans/6f1c2a9e-8b3d-4c1a-9f2e-7a5d3c1b0e45/export.docx"
```

预期：④ 第一条返回 `HTTP/1.1 200 OK`、`content-type: application/vnd.openxmlformats-officedocument.wordprocessingml.document`、
`content-disposition: attachment; filename="event-plan-20260918.docx"; filename*=UTF-8''%E6%B4%BB%E5%8A%A8…`，
其中 `filename` 是纯 ASCII 兜底名，`filename*` 按 RFC 5987 百分号编码给出题面要求的中文规范名
`活动方案_会员企业产业对接沙龙_20260918.docx`（curl 用 `--remote-header-name` 落盘时优先取它）；
`content-length: 39100`（约 39.1KB）。
第二条返回 `409` 且 body 为 `{"detail":"草稿尚未生效（复核状态：in_review），仅生效草稿可导出"}`，审计行数（`SELECT count(*) FROM event_plan_export_audit`）仍为 1。
真机实测的完整日志见 `evidence/curl-repro.log`（由 `python scripts/curl_repro_check.py` 自动跑出）。

---

## 1. 目录结构

```
event_plan_export/            # 业务代码（唯一顶层包，导入名固定）
  api/routes.py               # GET /api/ops/event-plans/{draft_id}/export.docx
  security.py                 # identity 头的格式体检 + 回环判断（不做任何身份认证）
  services/export_service.py  # 取最终稿 -> 渲染 -> 写审计（用例层）
  services/export_docx.py     # python-docx 渲染「内部执行版」+ 容器归一化（含四道保险）
  gateway/review_queue.py     # S5-GW 复核队列接口桩（对接点见第 7 节）
  models.py / schemas.py / db.py / config.py / demo_seed.py / main.py
migrations/                   # Alembic 迁移 0001~0013（SQLite 与 PG16 共用一套）
templates/event_plan_template.docx    # Word 模板（页眉/标题与七章标题/七张表表头/页脚占位）
samples/                      # 1 份用虚构草稿导出的样例文件（纯 ASCII 磁盘名）+ 机器可读摘要
tests/                        # pytest 242 条：AC1~AC4 + 安全裁剪 + 价格口径（全表列名白名单 + 物料表文本层）+ 文件名白名单/Unicode 安全 + 文档结构 + 身份口径 + 身份归因/全环境启动门禁 + 准入令牌 + 启动期准入复核 + 并发导出 + 归一化契约 + 字节确定性 + 复现链路 + 反射比对
evidence/                     # 真实运行日志、AC 状态表、归一化/确定性取证、版式预览 PNG
scripts/                      # 生成模板/样例、接口实测、零密钥核对、证据汇总、预览渲染
```

---

## 2. 环境与依赖

| 项 | 版本 / 说明 |
| --- | --- |
| Python | 3.11+（实测 3.11.9） |
| Web | FastAPI + Uvicorn |
| ORM / 迁移 | SQLAlchemy 2.x + Alembic |
| 文档 | python-docx |
| 校验 | pydantic v2 |
| 测试 | pytest（附带 httpx，TestClient 需要） |
| 预览（仅证据用） | Pillow |
| 生产数据库 | PostgreSQL 16（+pgvector；本单未使用向量能力） |
| 本地数据库 | SQLite（跑通全部测试，迁移说明见第 6 节） |

```bash
python -m venv .venv
.venv/Scripts/activate        # Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
pip install pillow            # 仅生成 evidence/ 预览图时需要
```

依赖确实需要的外部账号/权限：**无**。数据库、复核队列、对象存储都不需要外部账号；
**也不需要任何密钥**——操作人身份是部署方在服务端选定的一个 ID（见第 3 节），仓库不含任何密钥字面量。

---

## 3. 运行

```bash
# 0) 身份：任何 APP_ENV 都必须显式设置（缺失时启动即 SystemExit(2)，不静默回落）
#    本地 demo/测试可设 APP_EXPORT_OPERATOR_ALLOW_UNCONFIGURED=1 放行 unconfigured（审计 remark 带 operator_unconfigured=1）
#    取值必须匹配 ^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$
#    Windows PowerShell: $env:APP_ENV = 'production'; $env:APP_EXPORT_OPERATOR_ID = 'ops_prod_internal'
#    Linux/macOS:        export APP_ENV=production APP_EXPORT_OPERATOR_ID='ops_prod_internal'
#
# 0b) 准入（可选，默认关闭）：设置后导出必须出示令牌（X-Export-Token: <令牌>，或 Authorization: Bearer <令牌>）
#    生产（APP_ENV=production）未设置 => 启动即 SystemExit(2)，不允许裸导出接口上线
#    Windows PowerShell: $env:APP_EXPORT_TOKEN = '<随机长令牌>'
#    Linux/macOS:        export APP_EXPORT_TOKEN='<随机长令牌>'

# 1) 建表（本地 SQLite；生产换成 PG16 的 URL 即可）
python -m alembic upgrade head

# 2) 启动服务
python -m event_plan_export
# 等价于: uvicorn event_plan_export.main:app --host 127.0.0.1 --port 8000
```

预期输出：`Uvicorn running on http://127.0.0.1:8000`。`GET /healthz` 返回
`{"status":"ok","operator_id":"ops_prod_internal","identity_source":"server_env","operator_resolution":"env","signature_required":false,"auth_mode":"disabled"}`：
`operator_id` 来自服务端配置，`operator_resolution` 记这个值的来源（显式配置 `env` / 仅逃生开关放行 `fallback_default`），
`signature_required` 恒为 `false`（题面口径不要求调用方自证身份），`auth_mode` 只报准入模式
（`token` / `disabled`），**不回显令牌本身**。
`APP_EXPORT_OPERATOR_ID` 取值非法（含空格、斜杠、超过 64 字符等）时启动即 `SystemExit`，不会带着坏配置跑起来。
**任何 `APP_ENV`（含未设置）未显式配置操作人时启动即 `SystemExit(2)`**，stderr 打印缺失项；唯一例外是本地逃生开关
`APP_EXPORT_OPERATOR_ALLOW_UNCONFIGURED=1`（仅 demo/测试），此时操作人为 `unconfigured` 且审计 `remark` 带 `operator_unconfigured=1`。

### 身份口径（为什么没有认证头）

| 环节 | 实现 |
| --- | --- |
| 操作人来源 | `resolve_export_operator()`：读 `APP_EXPORT_OPERATOR_ID`；显式设置记 `env`；未设置时任何 `APP_ENV` 都 `SystemExit(2)` 打印缺失项，**仅** `APP_EXPORT_OPERATOR_ALLOW_UNCONFIGURED=1`（本地逃生开关）放行 `unconfigured` 并记 `fallback_default`；非法值 `SystemExit` |
| 请求头 | 不参与身份判定；出现 identity 头只做格式体检（空值 / 超长 / 控制字符 -> `400 INVALID_IDENTITY_HEADER`） |
| 审计归属 | `event_plan_export_audit.operator` 写服务端配置值，`operator_resolution` 记来源（`env` / 仅逃生开关下的 `fallback_default`），不是「验证过没有」 |
| 缺认证头 | 准入未启用（`auth_mode=disabled`）时正常导出（`200` / `409` / `404`），**不会 401**；启用令牌后缺令牌是 `401`（此时是准入，不是身份） |
| 伪造认证头 | identity 头被忽略，导出结果与不带头时逐字节相同（`test_ignored_headers_produce_identical_bytes`） |

题面验收口径是「未生效 409 + 生效可导出 + 物料无价格 + 每次导出 1 条审计」，没有任何一条要求调用方证明身份；
因此「是谁」永远不由请求头决定，导出路径也不内置认证要求，避免把标准导出流程变成 401。
真正需要挡住「任何拿到 `draft_id` 的人都能导出」时，用下面这层**可选准入**，而不是往请求里塞身份头。

### 准入口径（可选，默认关闭）

| 环节 | 实现 |
| --- | --- |
| 开关 | 环境变量 `APP_EXPORT_TOKEN`：空 = 未启用；非空 = 启用准入令牌校验 |
| 出示方式 | 首选专用头 `X-Export-Token: <token>`；网关只透传 `Authorization` 时回落 `Authorization: Bearer <token>`。两条通道**等价**，同时出现以专用头为准 |
| 校验 | `verify_export_token()`（`event_plan_export/security.py`）：取出示的令牌，`hmac.compare_digest` **常量时间比较**；比较前后都不打印、不入库令牌 |
| 失败 | `401 {"detail":{"code":"EXPORT_TOKEN_INVALID","reason":"missing_token"\|"wrong_scheme"\|"mismatch"}}`，**不写审计行**、不改草稿 |
| 成功 | 照常导出并写审计；响应头 `X-Export-Auth-Mode: token` |
| 未启用 | 非生产：照常放行（`200`），响应头 `X-Export-Auth-Mode: disabled`；生产：**启动即 `SystemExit(2)`** 打印缺失项 |
| 审计 | 新增列 `auth_mode`（`token` / `disabled`），只记模式不记令牌；与 `operator`/`operator_resolution` 分列，两件事互不推断 |
| 取值 | 不允许空白/控制字符，长度 1–512；非法值启动即 `SystemExit(2)` 并打印项名 |
| 发布自检 | `python -m tools.preflight_deploy` 同步校验该门禁：通过打印 `auth_mode`、`export_token_configured`、`secrets_printed = False` 与 `PREFLIGHT_OK = True` |

为什么默认关闭：题面验收要求「不带认证头也能导出」，把准入做成强制会直接违反 AC；做成可选后，
部署方按自己的暴露面决定——内部回环直接跑（`disabled`），任何跨网暴露则设一个令牌（`token`），
生产环境由启动门禁兜底，不会出现「以为开了其实没开」的裸奔。

### 导出准入模式（启动期复核 + 请求期判定，两层分工）

`APP_EXPORT_TOKEN` 是**可选的最小访问控制**，不是调用方身份认证：它只回答「这个调用方有没有准入」，
不回答「它是谁」。两层职责严格分开，谁也不替谁做判断：

| 层 | 触发时机 | 实现 | 失败表现 |
| --- | --- | --- | --- |
| 启动期复核 | 应用装配（`create_app` 第一行） | `config.assert_export_auth_ready(auth_mode, auth_token)` | `SystemExit(2)` + stderr 明文原因；进程起不来，**不会带着放行模式对外服务** |
| 请求期判定 | 每次导出请求，**先于任何读写** | `security.verify_export_token()`（`hmac.compare_digest` 常量时间） | `401 EXPORT_TOKEN_INVALID`（`missing_token` / `wrong_scheme` / `mismatch`），**不写审计行**、不改草稿 |

启动期复核是「按最终装配结果再判一次」：`resolve_export_auth()` 在读环境变量时已经拦过一道，
`assert_export_auth_ready()` 覆盖的是「直接构造 `Settings(...)` 绕过 `from_env()`」的路径（离线 demo 与测试就走这个口子）。
判定表：`token` + 非空令牌 → 放行；`disabled` + 非生产 → 放行；其余（生产 `disabled`、模式 `token` 却没有令牌、
模式为空未装配）→ `SystemExit(2)`。**请求路径里没有任何 `SystemExit`**：请求侧的准入失败只会是 HTTP `401`。

身份侧同一套分工（safety）：**任何 `APP_ENV`** 缺 `APP_EXPORT_OPERATOR_ID` 且未置本地逃生开关时，`assert_export_operator_ready()` 在 `create_app` 装配阶段直接 `SystemExit(2)`（stderr 点名变量，**进程不进服务态**）；只有 `APP_EXPORT_OPERATOR_ALLOW_UNCONFIGURED=1` 时回落 `unconfigured`（审计 `remark` 追加 `operator_unconfigured=1`，响应头 `X-Export-Operator-Resolution: fallback_default`），不再回落任何演示身份，生产不会开启该开关。请求期若服务端操作人仍为空（例如直接构造 `Settings(operator_id="")` 绕过启动门禁），路由抛专用 `ExportAuthNotReady`，异常处理器统一映射 `503 {"code":"EXPORT_AUTH_NOT_READY","message":"…APP_EXPORT_OPERATOR_ID…"}`，**不写审计行**、也不把请求打崩。

| 场景 | 行为 |
| --- | --- |
| 未配置 `APP_EXPORT_TOKEN`，非生产 | 放行；响应头 `X-Export-Auth-Mode: disabled`，审计 `auth_mode=disabled` |
| 未配置 `APP_EXPORT_TOKEN`，生产（`APP_ENV=production`/`prod`） | **启动即失败**（`SystemExit(2)`，stderr 点名 `APP_EXPORT_TOKEN`），不允许裸导出接口上线 |
| 配置了令牌 | 请求必须出示同一个令牌：首选 `X-Export-Token: <token>`，网关只透传 `Authorization` 时用 `Bearer <token>`（等价，专用头优先）；成功响应头 `X-Export-Auth-Mode: token` |
| 令牌只表示「有准入」 | 操作人**仍只由 `APP_EXPORT_OPERATOR_ID` 决定**；审计里 `auth_mode`（有没有过准入）与 `operator` / `operator_resolution`（是谁、从哪来）**分列记录**，互不推断 |
| 令牌的去向 | **不入库、不落日志、不进响应头**：审计只写模式名 `token`/`disabled`，`/healthz` 也只报 `auth_mode`；比较走常量时间、失败不回显调用方给的值 |

为什么准入不顺便承担身份：题面对导出只要求「未生效 409 / 生效可导出 / 物料无价格 / 每次导出 1 条审计」，
没有任何一条要求调用方自证身份；把准入做成身份认证会让标准导出路径出现 401。需要更强的调用方认证时应在网关层做，
而不是把身份凭据塞进导出接口。

---

## 4. 接口说明

`GET /api/ops/event-plans/{draft_id}/export.docx`

| 项 | 内容 |
| --- | --- |
| 路径入参 | `draft_id` 必须是 UUID（路由参数类型 `uuid.UUID`），非 UUID 直接 422（业务编号 `demo-effective-0001`、截断 UUID 均 422） |
| 认证 | 默认不需要（准入未启用）；启用 `APP_EXPORT_TOKEN` 后需要出示令牌：首选 `X-Export-Token: <令牌>`，或 `Authorization: Bearer <令牌>`（等价，专用头优先）。identity 头一律只做格式体检、不参与判定 |
| 200 | Word 文档流；头 `X-Export-Audit-Id` / `X-Export-Draft-Id` / `X-Export-File-Name`（percent-encoded 中文规范名）/ `X-Export-Operator-Id` / `X-Export-Channel: internal_download` / `X-Export-Pruned-Fields`（白名单挡掉的键个数，只有数字）/ `X-Export-Auth-Mode`（`token` 或 `disabled`） |
| 401 | 仅当准入启用：`{"detail":{"code":"EXPORT_TOKEN_INVALID","reason":"missing_token"\|"wrong_scheme"\|"mismatch"}}`，不写审计行（准入未启用时不会出现 401） |
| 400 | identity 头取值非法：`{"detail":{"code":"INVALID_IDENTITY_HEADER","header":"x-operator-id","reason":"empty value|value too long|control characters"}}`（入参校验，不是认证失败） |
| 409 | 草稿存在但复核状态不是 `effective`（`draft` / `in_review` / `rejected`）；**409 只由 `status` 决定**，`effective` 但 `effective_at` 缺失不构成 409 |
| 404 | 草稿不存在或已软删除 |
| 422 | `draft_id` 不是合法 UUID |
| 500 | 模板缺失：`{"code":"TEMPLATE_MISSING"}`（不静默退回程序化拼版） |
| 文件名 | 中文规范名 `活动方案_{活动标题}_{yyyyMMdd}.docx`（`build_export_file_name`）。标题按**正白名单**清洗：只保留汉字/字母/数字与 `.` `_` `-`（`FILENAME_CHAR_ALLOWED`），其余字符（空格、`\ / : * ? " < > \|`、换行、emoji，以及 Cc/Cf/Cs/Co/Cn/Zl/Zp 类别——含 U+2028/U+2029/U+202E/U+200B/U+FEFF）**逐字符**替换为 `_`；再剥掉首尾 `.` `_` `-` 与结尾点/空格，标题段先截 60 字符、再按 **150 UTF-8 字节**安全截断（不切断多字节字符）；空名、纯分隔符、Windows 保留名（CON/PRN/AUX/NUL/COM1-9/LPT1-9，含带扩展名形式）回落 `event_plan`；拼头后断言整串无控制/格式/行段分隔符，`filename*` 用 `quote(..., safe="")` 编码；`filename` 参数只放纯 ASCII 兜底名 `event-plan-{yyyyMMdd}.docx`。中文名不放 `filename` 是 HTTP 头 ISO-8859-1 历史约定所致：现代客户端按 RFC 6266/5987 优先取 `filename*`。**数据缺失兜底**：`effective_at` 为空时日期段改用导出发生时刻（`exported_at`），正常链路 `effective` 草稿必有 `effective_at` |
| 时区 | `APP_EXPORT_TIMEZONE`，默认 `Asia/Shanghai`（文件名日期与页脚生效时间同源；`effective_at` 缺失时文件名日期改用 `exported_at`） |

文档结构：页眉 `内部执行版，不对外`；正文依次 基本信息 / 议程表（时间·环节·目的·形式·负责角色）/
分工表 / 物料清单（名称·数量·负责角色）/ 宣传节奏 / 风险预案 / 待确认事项；
页脚 `draft_id=<uuid> effective_at=yyyy-MM-dd HH:MM:SS CST`（模板占位符被真实值替换）；
`effective_at` 为空时为 `draft_id=<uuid> 生效时间未记录`，不伪造时间。

---

## 5. 逐条测试复现（每条都可独立跑）

干净环境（未设置任何环境变量）直接跑即可：`python -m pytest` 开箱 **242 passed**。
`tests/conftest.py` 不注入任何档位，导出夹具是零自定义头的 `client.get(path)`（准入用例自带虚构令牌）；
因此「默认不需要认证头也能导出」这条口径由测试直接锁定，而不是靠测试环境开开关。

```bash
python -m pytest -q                       # 全量：242 passed（无需任何环境变量）
python -m pytest -q tests/test_ac1_not_effective_returns_409.py     # 7 passed
python -m pytest -q tests/test_ac2_agenda_rows_match.py             # 7 passed
python -m pytest -q tests/test_ac3_no_price_columns.py              # 19 passed
python -m pytest -q tests/test_ac4_audit_record.py                  # 10 passed
python -m pytest -q tests/test_export_document_structure.py         # 28 passed
python -m pytest -q tests/test_docx_normalization_preserves_text.py # 8 passed
python -m pytest -q tests/test_normalization_contract.py            # 9 passed（归一化契约）
python -m pytest -q tests/test_byte_determinism.py                  # 2 passed（同进程/跨进程字节确定性）
python -m pytest -q tests/test_security_identity_and_input.py       # 44 passed（零认证头 + 头格式体检 + 入参 + client_scope_of）
python -m pytest -q tests/test_reflection_schema_parity.py          # 3 passed（ORM / 迁移 / 反射逐列一致）
python -m pytest -q tests/test_seed_pipeline_determinism.py         # 4 passed（seed 链路确定性）
python -m pytest -q tests/test_repo_paths_ascii.py                  # 2 passed（仓库路径全 ASCII 守卫）
python -m pytest -q tests/test_operator_resolution.py                # 11 passed（身份归因 + 生产门禁）
python -m pytest -q tests/test_export_auth_token.py                  # 31 passed（可选准入令牌）
python -m pytest -q tests/test_export_auth_ready.py                 # 16 passed（启动期准入复核 + 请求路径 401/503 不写审计 + 全环境操作人门禁/逃生开关）
python -m pytest -q tests/test_export_concurrency.py                 # 5 passed（并发导出口径）
python -m pytest -q tests/test_materials_pruning_no_key_names.py     # 5 passed（键名/数值不外泄）
python -m pytest -q tests/test_no_price_words_in_export.py           # 9 passed（价格口径：全表列名白名单 + 物料表文本层）
python -m pytest -q tests/test_export_file_name_whitelist.py         # 5 passed（文件名白名单/穿越/长度/emoji）
python -m pytest -q tests/test_file_name_unicode_safety.py           # 17 passed（U+2028/U+2029/格式字符/保留名/尾点/字节截断）
```

分组计数等式：7 + 7 + 19 + 10 + 5 + 28 + 44 + 3 + 4 + 8 + 9 + 2 + 9 + 2 + 11 + 31 + 16 + 5 + 5 + 17 = **242 passed**（20 个测试文件，逐文件 `--collect-only` 现算，不手抄）。

### AC1 未生效草稿导出返回 409（接口测试）

- 文件：`tests/test_ac1_not_effective_returns_409.py`
- 输入：`draft` / `in_review` / `rejected` 三种状态的虚构草稿，零自定义头 GET 导出接口
- 预期：三种状态都 `409` 且响应体回显状态名；生效草稿 `200`；**`effective` 但 `effective_at=None` 仍 `200`**
  （页脚含「生效时间未记录」、审计 +1、文件名日期段回落到导出发生时刻）；不存在的 UUID `404`；未生效导出不留审计
- 口径：`409` 只由 `status` 决定，代码里不存在「`effective_at` 为空 -> 409」的额外门禁
- 预期输出：`7 passed`

### AC2 读回样例文件能解析出议程表且行数与草稿一致（单元测试）

- 文件：`tests/test_ac2_agenda_rows_match.py`
- 输入：导出返回的 docx 字节 + 仓库里的样例文件 `samples/event-plan-sample-20260918.docx`
- 预期：按表头 `时间/环节/目的/形式/负责角色` 定位议程表，**数据行（不含表头）= 5 = 草稿 `agenda` 项数**；
  逐格内容与最终稿一致；AI 原稿只有 2 项，证明导出取最终稿；固定 `--now` 时 demo 的 sha256 可复现
- 行数口径（避免误读）：Word 表**总行数 = 1 表头行 + N 数据行**，样例 N=5 所以 `len(table.rows) == 6`；
  断言比较的是 `len(table.rows) - 1 == 5`（去掉表头的数据行数），不是拿 6 去比 5。
  `tests/test_export_document_structure.py::test_agenda_table_total_rows_is_one_header_plus_data_rows`
  同时断言 `(len(table.rows), len(table.rows) - 1) == (6, 5)`；`scripts/table_rows_check.py` 把同一次渲染的
  两个数字写进 `evidence/table-rows.log`（末行 `RESULT: PASS total_rows=6 header_rows=1 data_rows=5 draft_items=5`）
- 预期输出：`7 passed`

### AC3 导出件不存在含「价格」「单价」「金额」的列（单元测试）

- 文件：`tests/test_ac3_no_price_columns.py`
- 输入：导出 docx 的全部表格表头 + 物料清单表单元格
- 预期：表头不含价格类词；物料表列恰为 `名称/数量/负责角色`；物料清单表内不含 `价格`/`单价`/`金额`；
  草稿物料里预埋的价格占位字段在渲染前被固定列元组挡下，只留聚合计数：`material_rows()` 返回
  `(rows, pruned)` → 响应头 `X-Export-Pruned-Fields: <n>` → 审计 `remark=materials_pruned=<n>`，
  `test_pruned_fields_are_counted_and_reported` 回查头与 remark 同值、头值纯数字、旧头已删除；
  **中英文键都覆盖**：种子 4 条物料同时带 `unit_price` 与 `单价`（另带 `amount`/`total_amount`/`金额` 变体），
  `test_demo_seed_covers_all_price_key_spellings` 断言每条都带全形态；
  `test_both_key_forms_are_blocked_and_document_has_zero_price_words` 断言头值 12、所有响应头不含任何键名，且导出件物料表 0 个价格词；
  新增 `tests/test_materials_pruning_no_key_names.py`（5 条）从「键名/数值不外泄」独立复核：列名集合、纯数字头、remark 形状
  `^materials_pruned=\d+$`、全库审计 remark 无键名、导出件 zip 内 XML 与正文无价格数值
- 渲染后置检查（**口径=物料清单表**）：`render_event_plan_docx` 在返回前重新打开产物，定位「四、物料清单」表，
  断言列名逐字等于 `名称/数量/负责角色` 且表内单元格价格词为 0，否则抛 `RuntimeError`（fail-closed）。
  其他章节不参与本检查：议程「目的」、风险「应对措施」里的价格词是草稿正文，按原文保留。
- 两层分工：① 结构层——物料行只按固定列元组取值，任何价格键（含 `价 格`/`单　价`/`ＰＲＩＣＥ` 等拆分/全角写法）
  在渲染前就被丢掉，结构上不可能出现价格列；② 文本层——物料表单元格里连续出现的价格词替换为占位串（纵深防御）。
  `tests/test_no_price_words_in_export.py` 的反向用例锁定「议程/风险原文保留、物料表被遮蔽、篡改物料表会被后置检查拦下」；
  `scripts/no_price_words_check.py` 用脏物料名/议程/风险做反证，末行
  `RESULT: PASS scope=materials_table free_text_preserved=1 materials_hits=0`（`evidence/no-price-words.log`）
- 预期输出：`19 passed`

### AC4 每次导出在审计表新增 1 条记录（单元测试）

- 文件：`tests/test_ac4_audit_record.py`
- 输入：同一生效草稿连续导出 3 次；另有一次未生效导出
- 预期：审计表 0 → 1 → 2 → 3 条；字段含操作人、draft_id、导出时间、文件名、来源通道、身份解析方式 `operator_resolution=env`（显式配置）/ `fallback_default`（仅本地逃生开关）、来源类别 `client_scope`；未生效导出 0 条
- 边界：同一操作人连续导出两次 → 两次 200、审计 2 条、id 不同、`operator` 相同（`test_same_operator_repeat_export_keeps_two_audit_rows`）
- 来源类别：`client_scope` 只写 `loopback`/`remote`/`unset`，不落 IP（`test_audit_records_client_scope_not_ip` 断言该列取值集合且正则扫不到 IP 字面）
- 程序化调用：不走 HTTP 直接 `service.export(client_scope='unset')` → 不抛异常、审计 `client_scope='unset'`（`test_direct_service_call_with_unset_scope_writes_unset_audit`）；
  非法取值在落库前被拒（`test_invalid_client_scope_is_rejected_before_any_write`）；
  审计原子性：写入阶段抛错 → 审计表 0 行、草稿与行数不变（`test_audit_write_failure_leaves_zero_rows_and_draft_untouched`）
- 预期输出：`10 passed`

### 七章填充步骤（章节 → 模板里的表 → 填充函数 → 取材）

| 章节 | 模板里的表 | 填充函数 | 取材 |
| --- | --- | --- | --- |
| 一、基本信息 | 2 列 7 行键值表 | `_fill_kv_table` | `BASIC_COLUMNS` 白名单 |
| 二、议程表 | 5 列表头（时间·环节·目的·形式·负责角色） | `_fill_list_table` | 草稿 JSON（`draft.current_content.agenda`） |
| 三、分工表 | 3 列表头 | `_fill_list_table` | 草稿 JSON |
| 四、物料清单 | 3 列表头（名称·数量·负责角色） | `_fill_list_table` | 草稿 JSON（白名单三列，白名单外键计数） |
| 五、宣传节奏 | 4 列表头 | `_fill_list_table` | 草稿 JSON |
| 六、风险预案 | 3 列表头 | `_fill_list_table` | 草稿 JSON |
| 七、待确认事项 | 3 列表头 | `_fill_list_table` | 草稿 JSON |

起点是 `render_event_plan_docx()`：`load_template()` 打开仓库里的
`templates/event_plan_template.docx`（文件缺失抛 `TemplateMissing` → `500 TEMPLATE_MISSING`，不静默降级），
然后替换标题占位、按上表顺序遍历七段、替换页脚占位、兜底页眉；表头与样式都来自模板，代码只追加数据行。
行号由 `scripts/collect_evidence.py` 现查写入 `evidence/derived/chapter-map.json`。
物料清单走**白名单**：`MATERIAL_COLUMNS = ("name", "quantity", "owner_role")`、
`MATERIAL_HEADERS = ("名称", "数量", "负责角色")`，渲染时只按这三列取值（`_whitelist_row()`）；白名单外的键在进入
表格前就被丢掉，**只留聚合计数**（`rendered.materials_pruned` → 响应头 `X-Export-Pruned-Fields` → 审计 `remark=materials_pruned=<n>`），
键名、键值、原 JSON 片段都不落库、不进日志、不回响应。

**写入前统一清洗**：所有写入 docx 的文本（文档标题、页眉、页脚、章节标题、单元格）都过 `_sanitize_text()`——去控制字符（保留换行与制表）、把 Word 域代码花括号 `{`/`}` 换成圆括号、折叠连续空白、截断 200 字符；嵌套结构只取叶子值、丢掉键名，价格类键名不会因 `repr` 落进文档。

### 补充：文档结构与文件名（28 条）

- 文件：`tests/test_export_document_structure.py`
- 文件名与响应头（6 条）：`test_file_name_pattern`（`filename` = `event-plan-20260918.docx` 且 `isascii()`，`filename*` 解码后仍是中文规范名）、
  `test_content_disposition_filename_param_is_ascii_fallback`、`test_content_disposition_filename_star_is_canonical_chinese_name`、
  `test_content_disposition_matches_regex_pattern`（解码名 `fullmatch 活动方案_.+_\d{8}\.docx`）、
  `test_response_header_uses_whitelist_for_illegal_title_chars`（标题 `季度/复盘:2026*版?` → `活动方案_季度_复盘_2026_版_20260918.docx`，逐字符替换不折叠）、
  `test_content_disposition_header_value_is_pure_ascii`（原始头字节全部 < 0x80）
- 日期与时区：`test_file_name_uses_shanghai_date`、`test_filename_date_uses_asia_shanghai`（UTC 2026-09-18T20:30Z → `20260919`）
- 模板三例：`test_export_starts_from_template`、`test_missing_template_returns_500`、`test_footer_placeholders_replaced`
- 确定性两例：`test_docx_bytes_are_deterministic`、`test_docx_zip_entries_have_fixed_timestamp`
- 预期输出：`28 passed`（含议程表总行数 6 = 1 表头 + 5 数据行那条）

### 补充：导出文件名白名单（5 条）

- 文件：`tests/test_export_file_name_whitelist.py`
- 白名单：`FILENAME_ALLOWED` 只放行汉字/字母/数字与 `.` `_` `-`，其余字符一律换 `_`；随后剥掉首尾的
  `.` `_` `-` 并把标题段截到 `FILENAME_STEM_LIMIT = 60` 字符
- 反例覆盖：①`..\\..\\etc\\passwd` → 标题段 `etc_passwd`（穿越前缀被剥掉，无 `..`）；②`\ / : * ? " < > |`
  逐个变 `_`；③换行/制表/emoji → `_`，文件名保持单行；④超长标题（600 字）→ 标题段 ≤ 60；
  ⑤`content_disposition()` 的 `filename*` 百分号编码解回来 == 规范名，且不含路径字符与控制字符
- 预期输出：`5 passed`

### 补充：文件名 Unicode 类别与保留名安全（17 条）

- 文件：`tests/test_file_name_unicode_safety.py`；实跑证据 `evidence/filename-unicode-safety.log`
- 背景：只挡「禁止字符集」不够——U+2028 行分隔符、U+2029 段分隔符、U+0085 NEL、U+202E RLO、U+200B 零宽、U+FEFF BOM 都不属于控制字符 Cc，
  进入 `Content-Disposition` 文件名后可能造成断行/伪装；Windows 保留名（CON 等）与结尾点空格也会让文件落不了地
- 实现：`FILENAME_CHAR_ALLOWED` 正白名单 + `FILENAME_FORBIDDEN_CATEGORIES`（Cc/Cf/Cs/Co/Cn/Zl/Zp 全挡）；`content_disposition()` 拼头后
  `_assert_header_safe()` 再断言整串无 `ord < 0x20`、`0x7F` 及上述类别；空名/纯分隔符/保留名回落 `event_plan`；按 150 UTF-8 字节安全截断
- 用例：六类不可见字符各一条（导出 200、响应头干净、`filename*` 解码回 `活动方案_季度复盘_第二行_20260918.docx`、审计同源、字符不出现）；
  6 个 Windows 保留名（CON/PRN/AUX/NUL/COM1/LPT9，含 `NUL.tar.gz`）；尾点空格、纯分隔符、超长 300 汉字（截到 50 字/150 B）、
  `filename` 与 `filename*` 两参数格式、正常中文与全角括注
- 预期输出：`17 passed`

### 补充：归一化不改正文（8 + 9 + 2 条）

- 文件：`tests/test_docx_normalization_preserves_text.py`（8 条）、`tests/test_normalization_contract.py`（9 条）、`tests/test_byte_determinism.py`（2 条）
- 契约用例断言：①开/关归一化的 `<w:t>` 文本序列逐段相同；②开归一化 sha256 == `cb4480296a5c2426444fb94a3f1178a6017ab91e36e58026db7b326ff8c8d9ef`；
  ③关归一化 sha256 != 该常量且首字节 `PK`；④被改字节的条目集合恰好「两个 docProps + 含随机标识的 XML 部件」（样例共 7 个）；
  ⑤产物可被 python-docx 重开、七章标题齐全、7 张表；⑥对已归一化字节再归一化幂等；⑦空白文档触发 `RuntimeError`（缺章节）；⑧非 zip 字节抛异常；⑨HTTP 导出与服务层导出的 sha256 相同
- 预期输出：`6 passed` + `9 passed`

### 补充：身份口径（44 条）

- 文件：`tests/test_security_identity_and_input.py`
- 200 组：零自定义头导出 200 + 审计 1 条（`operator=服务端配置值`、`operator_resolution=env`）；全流程不出现 401；
  5 种身份头（他人 ID / 假签名 / `Authorization: Bearer` / 冒充头）都被忽略且字节相同
- 400 组（入参校验）：空值头、超长头、控制字符头 -> `INVALID_IDENTITY_HEADER`，`reason` 分别为 `empty value` / `value too long` / `control characters`
- 422/404 组：非法 `draft_id`、业务编号、截断 UUID、路径穿越（`../../etc/passwd` 与编码形式）、未知草稿 404 且不写审计
- 配置组：`APP_EXPORT_OPERATOR_ID` 从环境变量读取、未配置且未置逃生开关时全环境 `SystemExit(2)`、非法值 `SystemExit`、
  `/healthz` 报 `identity_source=server_env` 与 `operator_resolution`
- `client_scope` 纯函数组：`client_scope_of(None)` → `unset`；`127.0.0.1`/`::1` → `loopback`；`203.0.113.9` → `remote`；`client=None`/取值抛错/非 HTTP 对象 → `unset`，任何输入都不抛异常
- 库表组：审计表无任何密钥/签名列，`metadata` 里没有 `operators` 与 `ops_signature_nonce`，业务代码不出现 `hmac` / `compute_signature` / `X-Operator-Signature`
- 预期输出：`44 passed`

### 补充：价格口径——全表列名白名单 + 物料表文本层（9 条）

- 文件：`tests/test_no_price_words_in_export.py`
- 口径（与题面一致）：题面只要求**物料清单不出现含价格字样的列**，不要求抹掉正文别处的价格词。
  因此结构层用固定列白名单保证「不可能出现价格列」，文本层只在物料表内做纵深防御（连续价格词→占位串
  `（内部执行版不含该项）`），议程/分工/风险/待确认等章节按草稿原文渲染。
- 反向用例（correctness）：往议程「目的」「形式」与风险「风险」注入 `价格谈判环节：先谈单价再谈总价` 等文本，
  导出件里**原样保留**，同时物料表命中仍为 `{"header": 0, "cells": 0}`、`assert_no_price_words()` 不抛错；
  往物料名称注入 `单价 120 元/人的茶歇` → 物料表内被替换为占位串，议程同一份文档里仍保留原文
- 结构层反例（safety）：物料条目额外带 `unit_price`、`总 价`、`价 格`、`单　价`（全角空格）、`ＰＲＩＣＥ`（全角字母），
  `material_rows()` 仍只产出 3 列并回 `pruned=5`，文档里的物料表仍为 3 列、键名与数值都不出现
- 后置检查不是摆设：绕过渲染直接往物料表单元格写「单价 1200 元」，`assert_no_price_words()` 必须 `RuntimeError`
- 拆分文本（如 `价 格 标签打印纸`）作为物料名称的普通文本保留：它不会变成列；文本层只替换连续价格词，
  结构层（列白名单）才是「不出现价格列」的硬保证
- 预期输出：`9 passed`

### 补充：全表列名白名单（correctness）

- 实现：`assert_no_price_words()` 先校验物料表存在且表头 == `MATERIAL_HEADERS`，再调 `table_header_price_hits(payload)` 扫描**全部表格**的列名；
  任何一张 ≥3 列的表，表头任一列命中 `PRICE_TOKENS`（价格 / 单价 / 金额 / 报价 / 费用，全角与拆写先归一）即 `RuntimeError("table header contains price words: tableN=c")`，**fail-closed**；
  两列键值表不参与（首列是字段名，不是列头）
- 用例：`test_table_header_price_hits_is_zero_for_clean_export`（干净导出 → `{}`）、`test_any_table_header_with_price_word_fails_export_and_writes_no_audit`
  （monkeypatch 议程表头「金额」→ 导出抛错，`audit_rows() == []`，HTTP 层不留审计）
- 口径：题面只要求「物料清单不出现含价格字样的列」，因此**不全文替换价格词**；议程/风险等正文章节按草稿原文渲染（见上一节），
  结构层的硬保证是「任何表的列名都不可能是价格口径」

### 补充：身份归因与全环境启动门禁（11 条）

- 文件：`tests/test_operator_resolution.py`
- 启动门禁：**任何 `APP_ENV`**（生产与非生产）缺 `APP_EXPORT_OPERATOR_ID` 且未置本地逃生开关 → `create_app` 与 `Settings.from_env()` 均 `SystemExit(2)`，stderr 点名缺失项
- 逃生开关：`APP_EXPORT_OPERATOR_ALLOW_UNCONFIGURED=1` → `Settings.export_operator_resolution == fallback_default`，HTTP 导出 200，审计 `operator=unconfigured`、`operator_resolution=fallback_default`、remark 追加 `operator_unconfigured=1`，响应头 `X-Export-Operator-Resolution: fallback_default`；
  显式 `APP_ENV=production` + `APP_EXPORT_OPERATOR_ID=ops_2026` → 记 `env`，审计同值
- 取值：空白 / 超长 / 带换行等非法值 → `SystemExit`；`APP_ENV` 取 `production`/`prod`/` Production ` 均判为生产，未设判为非生产
- 预期输出：`11 passed`

### 补充：可选准入令牌（31 条）

- 文件：`tests/test_export_auth_token.py`
- 启动门禁：`APP_ENV` 取 `production`/`prod`/` Production ` 且缺 `APP_EXPORT_TOKEN` → `SystemExit(2)`，stderr 点名缺失项；
  `Settings.from_env()` 同样被拦（不是只有 CLI 才校验）
- 非生产：不设令牌 → `auth_mode=disabled`，导出 200 且响应头写 `disabled`；此时即使带上任意 `Authorization` 也被忽略
- 令牌生效：正确令牌 → 200、`X-Export-Auth-Mode: token`、审计 `auth_mode=token`、**操作人不因令牌改变**
- 两条出示通道：`X-Export-Token`（首选）与 `Authorization: Bearer`（兼容）各自覆盖 200；同时出现以专用头为准
  （专用头对 + Bearer 错 → 200；专用头错 + Bearer 对 → 401），只带专用头不出现 `Authorization` 也不算 `missing_token`
- 失败三分支：没出示令牌 `missing_token`、非 Bearer 方案（如 `Basic`）`wrong_scheme`、值不对 `mismatch` → 一律 `401 EXPORT_TOKEN_INVALID`
- 失败副作用为零：`401` 前后审计行数不变、草稿 `review_status`/`updated_at` 不变
- 不外泄：响应头、响应体、审计行、`/healthz` 里都搜不到令牌字面量；`/healthz` 只报 `auth_mode`
- 取值校验：空白 / 控制字符 / 超过 512 字符 → `SystemExit(2)`（参数化覆盖）
- 纯函数：`bearer_token_of()` / `admission_token_of()` / `verify_export_token()` 单独覆盖；另有 monkeypatch 用例断言比较确实走 `hmac.compare_digest`
- 预期输出：`31 passed`

### 补充：启动期准入复核与身份兜底（16 条）

`tests/test_export_auth_ready.py`：锁定 `config.assert_export_auth_ready()` 这个**启动期**闸门，
并同时证明「请求路径不会 `SystemExit`」。所有用例用 `monkeypatch.setenv/delenv` 管理 `APP_ENV` 与令牌变量，
用完自动还原，互不污染（不依赖测试执行顺序）。

| # | 情形 | 期望 |
| --- | --- | --- |
| 1 | `("token", "some-token")` | 不抛异常（非生产与生产都放行） |
| 2 | `("disabled", "")`，无 `APP_ENV` | 非生产放行 |
| 3 | `("disabled", "")`，`APP_ENV` = `production`/`prod`/` Production ` | `SystemExit(2)`，stderr 点名 `APP_EXPORT_TOKEN` |
| 4 | `("token", "")`（模式是 token 却没令牌，自相矛盾）+ 生产 | `SystemExit(2)` |
| 5 | `("", "")`（未装配）+ 生产 | `SystemExit(2)` |
| 6 | 请求带错误的 `X-Export-Token` | `401` + `EXPORT_TOKEN_INVALID`/`mismatch`，**审计表零新增**（`EventPlanExportAudit` 计数仍为 0） |
| 7 | 未设 `APP_EXPORT_OPERATOR_ID` 且未置逃生开关，`APP_ENV` = 空/`production`/`prod`（3 条参数化） | `create_app` 一律 `SystemExit(2)`，**任何环境都不静默回落** |
| 8 | 显式操作人（`operator_resolution=env`） | 无开关也放行，不抛异常 |
| 9 | 置 `APP_EXPORT_OPERATOR_ALLOW_UNCONFIGURED=1` | 导出 `200`；响应头 `X-Export-Operator-Resolution: fallback_default`；审计 `operator=unconfigured` 且 remark 匹配 `materials_pruned=\d+ operator_unconfigured=1` |
| 10 | 生产 + `Settings(operator_id=unconfigured)` 直接装配 `create_app` | `SystemExit(2)`，进程不进服务态 |
| 11 | 请求期操作人为空（绕过启动门禁） | `503` + `EXPORT_AUTH_NOT_READY`，body 点名 `APP_EXPORT_OPERATOR_ID`，**审计零新增** |

第 6 条是对照「启动期 gate 与请求期 gate 不互相顶替」：启动期判定在装配时做一次，请求期判定永远只回 `401`，
不会因为令牌不对就把进程打掉；另有 1 条正向对照（正确 `X-Export-Token` → `200` + 审计 1 条 + `auth_mode=token`）。
预期输出：`16 passed`（`evidence/export-auth-mode.log` 是该文件的实跑逐字输出，末行 `RESULT: PASS ... operator_gate=all_envs`）。

### 补充：并发导出口径（5 条）

- 文件：`tests/test_export_concurrency.py`
- 口径：导出 = **只读渲染 + 追加一条审计**。代码里不加行锁、也不做「先查后写」的幂等判重；
  审计表对 `draft_id` **没有唯一约束**（用例如实断言这一点），因此同一草稿并发 N 次导出 = **N 条审计**，
  绝不互相吞掉；渲染只依赖草稿内容 + 模板 + 归一化，所以 N 份 docx 的 `sha256` **相同**
- 用例 1：同一生效草稿 **并发 4 路**（`threading.Barrier` 对齐发车）→ 4 次 `200`、4 条审计、4 份 `sha256` 相同
- 用例 2：3 轮 × 4 路 → **12 条审计**（审计行数 = 导出次数），跨轮字节仍一致
- 用例 3：结构前提——`event_plan_export_audit` 在 `draft_id` 上无唯一约束
- 用例 4：启用准入后并发 4 路全 200、全 `auth_mode=token`、4 条审计
- 用例 5：错令牌并发 4 路全 401、审计 0 行（准入失败发生在碰库之前）
- 为什么用**文件库**（`tmp_path` 下 SQLite）而不是内存库：内存库在 `StaticPool` 下所有会话共用同一条连接，
  互相提交/回滚会干扰，那样的「并发」既不真实也测不出审计计数口径；SQLite 另设 `timeout=30`
  的 busy timeout，避免并发写直接 `database is locked`
- 实测：`5 passed`（单跑 2.49s）

### 补充：复现链路与仓库路径（4 + 2 条）

- `tests/test_seed_pipeline_determinism.py`：seed 后的生效草稿 ID == `DEMO_EFFECTIVE_DRAFT_ID`、导出 sha256 == 固定常量、`EventPlanDraft.id` 的 `uuid4` 默认值只在调用方不传 id 时生效
- `tests/test_repo_paths_ascii.py`：所有仓库路径纯 ASCII（避免 Windows 解包把中文名按 GBK 破坏），`samples/` 的磁盘名同样纯 ASCII
- 预期输出：`4 passed` + `2 passed`

---

## 6. 数据库

迁移链 `0001` → `0013`（`alembic upgrade head` 从空库一次跑通）：

| 版本 | 内容 |
| --- | --- |
| `0001`~`0003` | 草稿表、审计表、复核字段 |
| `0004`~`0006` | 历史签名相关表/列（`0011` 已整体删除） |
| `0007` | `event_plan_draft.draft_code` |
| `0008`~`0010` | 审计 `operator_resolution` / `claimed_operator_id` / `client_scope` |
| `0011` | 删除 `ops_signature_nonce`、`operators` 与审计的签名列；身份改由服务端配置决定 |
| `0012` | 审计 `remark` 放宽到 512 字符（预留）；导出 remark 只写聚合计数 `materials_pruned=<n>`，不含任何键名 |
| `0013` | 审计 `auth_mode`（`token`/`disabled`，可空以兼容历史行）：只记准入口径，**不存令牌** |

审计表保留列：`draft_id` / `action` / `operator` / `file_name` / `exported_at` / `source_channel` / `remark` /
`operator_resolution`（`env` 显式配置 / `fallback_default` 仅本地逃生开关放行）/ `client_scope`（`loopback`/`remote`/`unset`）/
`auth_mode`（`token` 准入已校验 / `disabled` 准入未启用）。
`operator_resolution` 记的是「身份从哪来」，`auth_mode` 记的是「过没过准入」，两者都不是「验证过是谁」：
本方案没有任何需要验证调用方身份的凭据，令牌只表示有准入权。

**并发口径**：审计表是**只追加**的，`draft_id` 上没有唯一约束——同一草稿并发导出 N 次就写 N 条审计，
代码不加行锁也不做幂等判重；每条导出只做「只读渲染 + 一次 INSERT」，互斥交给数据库
（SQLite 的写锁 + `busy timeout`；PG 用行级 MVCC），因此不存在部分写入或丢失审计。

---

## 7. 外部对接

复核队列是唯一的外部依赖：`gateway/review_queue.py` 定义 `LocalMirrorReviewQueueClient`（同库镜像实现）作为对接点，
生产替换成 S5-GW 的真实客户端即可，导出用例层不感知。
**没有密钥对接**：不需要密钥管理、不需要密钥轮换、不需要在任何表里存密钥。

---

## 8. 配置项

| 环境变量 | 默认 | 说明 |
| --- | --- | --- |
| `APP_ENV` | 空（非生产） | 部署档位；`production`/`prod` 为生产，此时令牌也强制；操作人门禁与档位无关 |
| `APP_EXPORT_OPERATOR_ID` | 无默认 | 服务端操作人（审计 `operator` 的唯一来源）与 `operator_resolution` 来源；**任何 `APP_ENV` 都必须显式设置**，缺失即 `SystemExit(2)`；`^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$`，非法即 `SystemExit` |
| `APP_EXPORT_OPERATOR_ALLOW_UNCONFIGURED` | 空（关闭） | **仅本地 demo/测试**的逃生开关：`1`/`true`/`yes`/`on` 时放行 `unconfigured`，审计 remark 追加 `operator_unconfigured=1`；服务化部署禁止设置 |
| `APP_DATABASE_URL` | `sqlite:///./data/event_plans.db` | 数据库连接串 |
| `APP_EXPORT_TIMEZONE` | `Asia/Shanghai` | 文件名日期与页脚生效时间的时区 |
| `APP_EXPORT_TEMPLATE` | 空（用仓库模板） | 自定义 Word 模板路径 |
| `APP_AUTO_CREATE_TABLES` | `1` | 启动时自动建表（生产建议 `0`，走迁移） |
| `APP_EXPORT_NORMALIZE` | `1` | 容器归一化开关；设 `0` 返回生成器原始字节（sha256 不再固定） |
| `APP_EXPORT_TOKEN` | 空（准入未启用） | 可选准入令牌；非空时导出要求出示该令牌（`X-Export-Token: <令牌>` 或 `Authorization: Bearer <令牌>`，常量时间比较），失败 `401 EXPORT_TOKEN_INVALID` 且不写审计；**生产必须显式设置**，缺失即 `SystemExit(2)`；不允许空白/控制字符，长度 1–512；不入库、不落日志、不回显 |

---

## 9. 证据索引

| 文件 | 内容 |
| --- | --- |
| `evidence/ac-states.log` | AC 状态表（pytest 计数、身份口径、审计口径，全部命令现算） |
| `evidence/pytest-output.log` | 全量 pytest 原始输出（`collect_evidence.py` 的 `-v` 逐条输出，供分组计数） |
| `evidence/pytest-q.log` | 干净环境（不设任何 `APP_*`）裸跑 `python -m pytest -q` 的最后一行与退出码 |
| `evidence/demo-output.log` | 离线 demo 逐字输出（默认 8 行；本次带 `--now`，9 行含 sha256；`OPERATOR_RESOLUTION=fallback_default`、`AUDIT_REMARK=materials_pruned=12 operator_unconfigured=1` 与中英文价格键分别的丢弃计数） |
| `evidence/proof004.json` | demo 与 preflight 的 stdout/退出码（剔除全部 `APP_*` 环境变量后运行；preflight 一条额外显式置 `APP_EXPORT_OPERATOR_ALLOW_UNCONFIGURED=1`，仅用于零密钥取证，服务化部署禁止） |
| `evidence/http-check.log` | 真 HTTP 实测：零头导出 200（`auth_mode=disabled`）、`effective_at` 缺失仍 200（页脚「未记录」）、头被忽略、空值头 400、非法 `draft_id` 422、审计 6→8 条；第二段另起实例启用令牌：没出示/方案错/令牌错 401、Bearer 与专用头 `X-Export-Token` 各自正确 200（`X-Export-Auth-Mode: token`）、日志与健康检查都不含令牌字面量 |
| `evidence/no-secret-check.log` | 零密钥核对：显式操作人即可启动（响应头 `X-Export-Operator-Resolution=env`、`auth_mode=disabled`）、未配置时启动即拒绝、库表无密钥/无令牌列、伪造头被忽略、非法 `APP_EXPORT_OPERATOR_ID` 启动即拒绝、生产缺 `APP_EXPORT_TOKEN` 启动即拒绝 |
| `evidence/no-price-words.log` | 价格口径取证：议程/风险正文原样保留、物料表内价格词 0、拆分/全角键被结构层挡掉、末行 `RESULT: PASS scope=materials_table ...` |
| `evidence/table-rows.log` | 议程表行数：`AGENDA_TABLE_TOTAL_ROWS = 6`、`AGENDA_TABLE_DATA_ROWS = 5`、末行 `RESULT: PASS total_rows=6 ...` |
| `evidence/curl-repro.log` | 三步复现真机 curl：200 + `Content-Disposition` 两个参数、409、审计行数 |
| `evidence/determinism.log` | 三次导出 sha256 与样例逐字节比对 |
| `evidence/normalization-modes.log` | 归一化开/关两模式对比（sha256、被改条目、正文文本相同） |
| `evidence/pipeline-demo-seed.log` | 两个独立临时库走 seed 链路的 `draft_id`/sha256 固定值 |
| `evidence/db-migration.log` | `alembic upgrade head` 从空库到 `0013`（含 `0013_audit_auth_mode` 升/降级）的完整输出 |
| `evidence/render-preview.log` | 样例 docx 渲染成 PNG 的过程 |
| `evidence/preview/*.png` | 样例 docx 的版式预览（两页） |
| `evidence/solution-selfcheck.log` | 交付正文自检（字符数、禁词、HTML 实体、代码切片逐字节比对） |
| `evidence/codeload-check.log` | 推送后从 codeload 匿名复拉该 commit 复跑 pytest 与离线 demo/seed；另在解包目录之外复制一份再跑，确认与原地解包无关 |
| `evidence/export-auth-mode.log` | 启动期准入复核的实跑逐字输出（`tests/test_export_auth_ready.py` 16 条，含生产 `SystemExit(2)`、请求路径 `401`/`503` 不写审计、全环境操作人门禁/逃生开关），末行 `RESULT: PASS ... operator_gate=all_envs` |
| `evidence/filename-unicode-safety.log` | 文件名清洗实跑（`scripts/filename_safety_check.py`）：U+2028/U+2029/U+0085/U+202E/U+200B/U+FEFF、保留名、尾点空格、纯分隔符、超长中文逐条输出，末行 `RESULT: PASS cases=10 headers_clean=10 fallback_ok=1` |
| `evidence/byte-determinism.log` | 同进程/跨进程两次导出的 sha256 逐字输出（归一化后固定 `cb448029…`），末行 `RESULT: PASS ...` |
| `evidence/export-concurrency.log` | 同一草稿并发 4 次导出的实跑输出（`scripts/export_concurrency_check.py`）：4×`200`、4 条审计、4 份 docx 同一个 sha256，末行 `RESULT: PASS ...` |
| `evidence/derived/verbatim-source.json` | 正文代码段的仓库连续行区间原文（逐字节比对基准） |
| `evidence/derived/chapter-map.json` | 七章 → 填充函数 → 文件行号 |
| `evidence/derived/slice-compile.log` | 每段切片独立 `py_compile` 结果 |

---

## 10. 边界与已知限制

- 字节确定性只承诺「同一 `requirements.txt` 钉版本 + 归一化开启」；跨 lxml / python-docx 版本不承诺（序列化实现可能变），跨版本请先跑第 0 节三个脚本。
- `APP_EXPORT_NORMALIZE=0` 时不承诺任何固定 sha256（ZIP 条目时间来自生成时刻，DOS 时间戳仅 2 秒粒度）。
- 导出**默认**不校验调用方身份，这是题面范围决定的：导出是内部下载动作，身份归属由部署方在服务端确定。
  需要挡住陌生调用方时用可选的 `APP_EXPORT_TOKEN`（只证明「有准入」，不证明「是谁」）；
  若要真正的调用方身份认证，仍应在网关层完成，而不是把身份凭据塞进导出接口。
- 令牌是单值共享令牌，没有轮换、过期、按调用方区分；并发导入导出未做限流（题目未要求）。
  SQLite 只适合单机演示，真实并发部署请切 PostgreSQL 16（`APP_DATABASE_URL`）。
- 仓库全部路径纯 ASCII；样例文件的磁盘名是 `samples/event-plan-sample-20260918.docx`，题面要求的
  中文规范名是**响应头里的下载名**，两者不是同一件事（中文磁盘名在 Windows 解包时会按 GBK 破坏）。
