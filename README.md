# 活动方案导出 · Word 内部执行版（工单 S5-OPS-013）

把复核队列中 **已生效** 的活动方案草稿导出成员工内部使用的 Word 执行版，全部数据为虚构演示数据。

- 导出接口：`GET /api/ops/event-plans/{draft_id}/export.docx`（`draft_id` 只接受 UUID）。
- 只有复核队列 `status = effective` 的草稿可导出，其它状态一律 `409`；草稿不存在 `404`。`409` 只由 `status` 决定：`effective` 但缺 `effective_at` 属于数据缺失，仍导出 `200`，页脚写「生效时间未记录」。
- 内容取最终稿 `current_content`（人工复核后的版本），不取 AI 原稿 `ai_content`。
- 物料清单固定为 `名称 / 数量 / 负责角色` 三列：结构层用白名单列元组，物料表文本层再遮蔽价格类词；草稿中价格类键在渲染前被丢弃，只留计数（响应头 `X-Export-Pruned-Fields: <n>`、审计 `remark=materials_pruned=<n>`），键名与键值不外泄。其它章节（议程、风险应对等）按原文导出，不涂改正文。
- 每次成功导出恰好新增 1 条审计；409/404/401/422/403 类拒绝不写审计。仓库不保存任何调用方令牌或数据库口令。
- **操作人只来自每次请求的当前用户**：路由在请求期通过 `current_user_provider` 解析 user_id，审计写 `operator` 与 `operator_resolution=current_user`，响应头 `X-Export-Operator-Id` 同值；没有操作人环境变量、没有默认操作人、没有 unconfigured/fallback 回落。拿不到合法当前用户 → `401 CURRENT_USER_REQUIRED`，不写审计、不改草稿。
- 准入令牌（`APP_EXPORT_TOKEN`）是可选的第二层、默认关闭：它只表示「有准入」，不表示「是谁」；与操作人身份分开校验、分列记录。

---

## 0. 离线最小复现（不联网、不需要任何账号）

```bash
git clone https://github.com/liaoyuqing/clawhunt-2419-event-plan-export && cd clawhunt-2419-event-plan-export
python -m venv .venv && .venv/Scripts/pip install -r requirements.txt   # 无任何私有源
python -m pytest -q        # 本轮实测：253 passed, 1 warning（具体耗时以日志为准）
```

**离线确定性演示**（进程内 TestClient + 内存 SQLite + 真实 python-docx 解析；不联网、不监听端口、不需要任何环境变量，当前用户由演示显式注入的桩模拟）：

```bash
python -m event_plan_export.demo                              # 人工演示：8 行，不是 AC 判据
python -m event_plan_export.demo --now 2026-09-18T10:00:00Z   # 追加 DOCX_SHA256 与文件名，固定生效时间后字节可复现
```

本轮 `--now` 实测输出（纯虚构数据）：

```text
AC1 生效草稿导出 status=200 体积≈39.1KB（实际 39100 字节，已归一化）议程行=5 物料行=4
AC2 未生效草稿导出 status=409 审计新增=0
AC3 未知草稿导出 status=404 审计新增=0
AC4 物料清单无价格列=True 白名单挡掉字段=12 个（草稿 4 条物料同时带 unit_price 与 单价，另带 amount/total_amount 变体）
PRUNED_FIELDS=12
AUDIT_REMARK=materials_pruned=12
OPERATOR_RESOLUTION=current_user
DOCX_SHA256=cb4480296a5c2426444fb94a3f1178a6017ab91e36e58026db7b326ff8c8d9ef 文件名=活动方案_会员企业产业对接沙龙_20260918.docx
SAMPLE_DOCX 议程行=5 物料行=4 价格列=0 价格词=0
```

三条离线确定性自检（末行是机器可读结论）：

```bash
python scripts/pipeline_check.py            # 全新临时库 -> seed_demo_data.seed() -> 导出；末行 RESULT: PASS pipeline_deterministic=1
python scripts/determinism_check.py         # 同输入三次导出 + 与仓库样例逐字节比对；末行 RESULT: PASS runs=3 identical=3 sample_match=1 bytes_identical=3 sha256=cb4480296a5c
python scripts/normalization_modes_check.py # 归一化开/关对比；末行 RESULT: PASS normalization_modes_ok=1
```

**字节确定性有边界**：`APP_EXPORT_NORMALIZE=1`（默认）时渲染后会归一化 docx 容器（条目排序、固定 zip `date_time`/`external_attr`、重写 `docProps/core.xml` 与 `app.xml`、按固定规则删除 `w:rsid*` 并用 uuid5 替换花括号 GUID），五道保险（逐份 XML 的 `<w:t>` 文本前后一致、被改 zip 条目集合断言、CRC testzip、python-docx 重开与七章标题齐全、残留随机标识扫描）任一失败即抛 `RuntimeError`；归一化只动容器与随机标识、不改正文。设 `APP_EXPORT_NORMALIZE=0` 时跳过归一化，字节带生成时刻，sha256 不固定。不承诺跨 lxml / python-docx 版本的字节一致，跨版本请重跑三个脚本。

---

## 0b. 三步复现（seed → 起服务 → curl 导出 / 409）

```bash
# ① 装依赖（不需要任何密钥环境变量）
python -m pip install -r requirements.txt

# ② 建表并 seed 一个 effective 草稿（幂等）
python scripts/seed_demo_data.py --database-url sqlite:///./data/event_plans.db
#   SEEDED draft_id=6f1c2a9e-8b3d-4c1a-9f2e-7a5d3c1b0e44 status=effective agenda=5 materials=4
#   IN_REVIEW draft_id=6f1c2a9e-8b3d-4c1a-9f2e-7a5d3c1b0e45（用于 409 取证）

# ③ 本机联调起服务：显式开启仅绑定本机回环接口的模拟桩（非生产）
APP_AUTH_STUB=1 python -m event_plan_export
#   PowerShell: $env:APP_AUTH_STUB='1'; python -m event_plan_export
#   不开桩的默认启动不认任何请求头，没有鉴权中间件写入当前用户时导出返回 401：
#   python -m event_plan_export

# ④ 导出：先把 APP_BASE 设成本次本地服务地址（协议、主机、端口），再请求
#   本机桩用 X-Demo-User-Id 模拟「鉴权工单确认的当前用户」；不是生产对接方式
curl -i -H 'X-Demo-User-Id: ops_2026' "$APP_BASE/api/ops/event-plans/6f1c2a9e-8b3d-4c1a-9f2e-7a5d3c1b0e44/export.docx" -o out.docx
curl -i -H 'X-Demo-User-Id: ops_2026' "$APP_BASE/api/ops/event-plans/6f1c2a9e-8b3d-4c1a-9f2e-7a5d3c1b0e45/export.docx"
```

预期第一条 `200 OK`、`content-type: application/vnd.openxmlformats-officedocument.wordprocessingml.document`、`X-Export-Operator-Id: ops_2026`、`X-Export-Operator-Resolution: current_user`；`Content-Disposition` 的 `filename` 是纯 ASCII 兜底名 `event-plan-20260918.docx`，`filename*` 按 RFC 5987 给出中文规范名 `活动方案_会员企业产业对接沙龙_20260918.docx`。第二条 `409`，审计不增。真机实测见 `evidence/curl-repro.log`（`python scripts/curl_repro_check.py` 自动跑出，进程内起服务并显式注入当前用户桩）。

> `APP_AUTH_STUB=1` 只由 `python -m event_plan_export` 识别且仅限非生产；生产设置它启动即失败。真实部署不要开桩，按下面「当前用户对接点」由鉴权工单提供当前用户。`uvicorn event_plan_export.main:app` 走默认 `RequestStateCurrentUserProvider`，不会启用任何请求头桩。

---

## 1. 目录结构

```text
event_plan_export/
  api/routes.py               # GET 导出路由；请求期解析当前用户 → 服务层 → 响应头
  current_user.py             # CurrentUser / CurrentUserProvider 协议 / 默认适配器 / 测试桩
  config.py                   # Settings 与可选准入令牌（不含任何操作人配置）
  security.py                 # 准入令牌校验、identity 头格式体检、client_scope_of（不做身份认证）
  main.py                     # create_app(settings=None, current_user_provider=None) 装配
  services/export_service.py  # 用例层：校验操作人 → 取最终稿 → 渲染 → 写审计（同一事务）
  services/export_docx.py     # python-docx 渲染 + 容器归一化
  gateway/review_queue.py     # 复核队列接口与本地镜像实现（对接点见第 7 节）
  models.py / schemas.py / db.py / demo.py / demo_seed.py / __main__.py
migrations/                   # Alembic 迁移 0001~0013（SQLite 与 PG16 共用）
templates/                    # Word 模板
samples/                      # 1 份静态样例与机器可读摘要
tests/                        # pytest 253 条；PG16 隔离脚手架 tests/pg_isolation.py
evidence/                     # 实测日志（含本轮新增 pg16-alembic.log、pg16-pytest.log）
scripts/                      # 样例/证据/接口实测脚本
tools/preflight_deploy.py     # 发布前静态自检（仅可静态验证的准入配置）
```

---

## 2. 环境与依赖

| 项 | 说明 |
| --- | --- |
| 本地数据库 | SQLite（内存或文件）；默认跑全部单测 |
| 生产数据库 | PostgreSQL 16.16 已实跑（本轮实例附有 pgvector 0.8.7，本方案未使用向量能力） |
| Web / ORM | FastAPI + Uvicorn；SQLAlchemy 2.x + Alembic；python-docx；pydantic v2 |
| 测试 | pytest + httpx；PG16 全量用 pytest-xdist 6 个 worker（`pip install pytest-xdist`，已装在验证环境） |
| 可选证据渲染 | Pillow（仅 `scripts/render_preview.py`） |

`requirements.txt` 是交付固定版本清单。本轮实际验证环境为 Python 3.11.9，安装的版本为：fastapi 0.168.0、uvicorn 0.56.0、sqlalchemy 2.0.36、alembic 1.14.0、pydantic 2.10.4、python-docx 1.2.0、psycopg 3.2.3、pytest 9.2.0、pytest-xdist 3.6.1。外部账号/权限：**无**；数据库口令只在运行时通过环境变量注入，仓库与文档中没有任何真实口令。

---

## 3. 运行与环境变量

| 环境变量 | 默认 | 说明 |
| --- | --- | --- |
| `APP_DATABASE_URL` | `sqlite:///./data/event_plans.db` | 数据库 URL；PG16 用 `postgresql+psycopg://` 连接串，账号、口令、主机、端口与库名由运行时环境注入 |
| `APP_EXPORT_TIMEZONE` | `Asia/Shanghai` | 文件名日期与页脚生效时间使用的时区 |
| `APP_AUTO_CREATE_TABLES` | `1` | 启动时 `create_all`；生产建议 `0`，由 `alembic upgrade head` 建表 |
| `APP_EXPORT_TEMPLATE` | 空（用仓库模板） | 模板路径 |
| `APP_EXPORT_TOKEN` | 空 | 可选准入令牌；非空才启用令牌校验。生产为空 → 启动 `SystemExit(2)` |
| `APP_EXPORT_NORMALIZE` | `1` | 容器归一化开关 |
| `APP_ENV` | 空 | `production` / `prod`（大小写与首尾空白不敏感）触发生产门禁 |
| `APP_AUTH_STUB` | 空 | **仅本机联调桩**：设 truthy 且非生产时，`python -m event_plan_export` 用 `X-Demo-User-Id` 模拟当前用户；生产设置即启动失败 |

**已移除的身份配置**：不再读取 `APP_EXPORT_OPERATOR_ID`、`APP_EXPORT_OPERATOR_ALLOW_UNCONFIGURED`，也不存在默认操作人、`unconfigured` 或 `fallback_default` 回落；即使把旧变量或旧占位符塞进当前用户上下文也不会生效（`unconfigured`/`fallback_default` 被保留为非法 user_id）。

```bash
# 建表（本地 SQLite；生产换成 PG16 的 APP_DATABASE_URL）
APP_DATABASE_URL=sqlite:///./data/event_plans.db python -m alembic upgrade head
# 起服务（默认监听本机回环 8000 端口；未装鉴权中间件时 /healthz 可访问，导出返回 401 CURRENT_USER_REQUIRED）
python -m event_plan_export
# 发布前静态自检（只检查准入；不读操作人环境变量，也无法静态验证鉴权对接是否已接通）
python -m tools.preflight_deploy
```

`/healthz` 返回示例：`{"status":"ok","identity_source":"current_user_provider","current_user_provider":"request_state","signature_required":false,"auth_mode":"disabled"}`。它不报任何进程级 `operator_id`；`current_user_provider` 是提供方 `name`（未装配则 `unset`）。

生产（`APP_ENV=production/prod`）必须显式设置非空合法 `APP_EXPORT_TOKEN`，否则 `create_app` 启动即 `SystemExit(2)` 并打印缺失项；token 模式是唯一生产允许的准入模式。preflight 对非生产未配令牌打印 warning 并返回 0；生产缺/非法令牌打印 `PREFLIGHT_OK = False` 并返回 2。

### 当前用户对接点（鉴权工单 / 认证中间件）

操作人**不是**进程启动时固定的配置，也不是请求头里的 `X-Operator-Id`。`operator` 的唯一来源是导出路由 `get_current_user(request)`（`event_plan_export/api/routes.py`）在**每次请求**调用 `app.state.current_user_provider.resolve(request)` 的结果；默认实现为 `RequestStateCurrentUserProvider`（`event_plan_export/current_user.py`）。对接方式二选一：

**方式 A（默认，推荐鉴权中间件）**：鉴权工单在验票通过后、路由处理前，把当前用户写入服务端请求上下文 `request.state.current_user`（支持 `CurrentUser` 实例、带 `user_id` 属性的用户对象、含 `user_id` 的映射，或 user_id 字符串）：

```python
from event_plan_export.current_user import CurrentUser

@app.middleware("http")
async def attach_current_user(request, call_next):
    ticket = request.headers.get("authorization")  # 示意：真正的验票由鉴权工单完成
    claims = verify_ticket(ticket)               # 对接鉴权工单接口；失败返回 None
    request.state.current_user = (
        CurrentUser(user_id=claims["sub"], display_name=claims.get("name")) if claims else None
    )
    return await call_next(request)

# app = create_app()  # 默认即 RequestStateCurrentUserProvider；不加中间件时导出 401
```

**方式 B（自定义 provider）**：当鉴权工单提供的是依赖函数/接口而不是中间件，实现 `name: str` 与 `resolve(request) -> CurrentUser | None`，传给 `create_app(current_user_provider=...)`（`event_plan_export/main.py:31-34`）：

```python
from event_plan_export.current_user import CurrentUser

class TicketUserProvider:
    name = "auth_ticket"
    def resolve(self, request):
        claims = current_user_from_auth_ticket(request)  # 对接点：调用鉴权工单的取当前用户接口
        if not claims:
            return None
        return CurrentUser(user_id=claims["user_id"])

app = create_app(current_user_provider=TicketUserProvider())
```

契约与失败口径：

| 情形 | 行为 |
| --- | --- |
| 每次导出请求 | 调用一次 `resolve(request)`；解析在任何库读写/渲染之前完成，结果只用于本次请求 |
| 同一应用先后两个已认证用户 | 审计各记本次 user_id、响应头各为本次 user_id（`tests/test_operator_resolution.py`：alice_2026 / bob_2026，两次解析） |
| 返回 `None`、空值、非法 user_id、provider 抛异常 | `401 {"detail":{"code":"CURRENT_USER_REQUIRED","message":"…"}}`；**不写审计**、不改草稿、无操作人响应头 |
| user_id 合法性 | 匹配 `^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$`，且不能是旧占位符 `unconfigured` / `fallback_default` |
| `app.state.current_user_provider` 缺失/为 None（装配缺失） | `503 {"code":"EXPORT_AUTH_NOT_READY","message":"…"}`；**不写审计** |
| 请求带 `X-Operator-Id` 等 identity 头 | 不参与身份判定；合法值被忽略（导出字节与不带头相同）；空值/超长/控制字符 → `400 INVALID_IDENTITY_HEADER` |
| 审计字段 | `operator` = 本次 user_id；`operator_resolution` = `current_user`；`auth_mode` 单独记准入模式，三者互不推断 |
| 响应头 | `X-Export-Operator-Id` = 本次 user_id；`X-Export-Operator-Resolution: current_user` |
| 不使用当前用户的其他入口 | 离线 demo、单元测试、`scripts/*_check.py` 显式注入 `StubCurrentUserProvider`；本机联调显式开启 `APP_AUTH_STUB=1` 后用 `X-Demo-User-Id`。二者都不是生产默认值，不读环境变量决定操作人 |

服务层 `EventPlanExportService.export` 还有第二道校验：`operator` 必须是合法当前用户 user_id、`operator_resolution` 必须为 `current_user`，否则抛 `ValueError`，不会写审计；这防止绕过路由注入固定值或旧枚举。

### 可选准入令牌（与身份分开）

| 环节 | 实现 |
| --- | --- |
| 开关 | `APP_EXPORT_TOKEN`：空 = 未启用；非空 = 启用令牌校验 |
| 出示方式 | 首选 `X-Export-Token: <token>`；网关只透传 `Authorization` 时用 `Authorization: Bearer <token>`；两者同时出现以专用头为准 |
| 校验 | `security.verify_export_token()` 常量时间比较；比较前后都不打印、不入库令牌；路由中先于 identity 头体检与当前用户解析 |
| 失败 | `401 {"detail":{"code":"EXPORT_TOKEN_INVALID","reason":"missing_token"|"wrong_scheme"|"mismatch"}}`，不写审计、不改草稿 |
| 成功/未启用 | 成功响应头 `X-Export-Auth-Mode: token`；非生产未启用为 `disabled`；生产未启用启动失败 |
| 审计 | `auth_mode` 只记 `token`/`disabled`；不存令牌、不回显、不进 `/healthz` |
| 取值 | 不允许空白或控制字符，长度 1–512；非法值启动 `SystemExit(2)` 并打印项名（不打印值） |
| 两层关系 | 令牌只回答「有没有准入」；回答「是谁」的永远是本次请求的当前用户，二者不互相替代也不互相推断 |

---

## 4. 接口说明

`GET /api/ops/event-plans/{draft_id}/export.docx`

| 项 | 内容 |
| --- | --- |
| 路径入参 | `draft_id` 为 `uuid.UUID`；非 UUID 直接 `422`（业务编号、截断 UUID 均不接受） |
| 准入 | 默认非生产未启用令牌；启用后须出示 `X-Export-Token` 或 `Authorization: Bearer` |
| 当前用户 | 路由在本次请求向 provider 解析；失败 `401 CURRENT_USER_REQUIRED`；未装配 provider `503 EXPORT_AUTH_NOT_READY` |
| 200 | Word 文档流；响应头 `X-Export-Audit-Id`、`X-Export-Draft-Id`、`X-Export-File-Name`（percent-encoded 中文规范名）、`X-Export-Operator-Id`（本次当前用户）、`X-Export-Operator-Resolution: current_user`、`X-Export-Channel: internal_download`、`X-Export-Pruned-Fields`（纯数字）、`X-Export-Auth-Mode`、`Content-Disposition` |
| 400 | identity 头取值非法：`{"detail":{"code":"INVALID_IDENTITY_HEADER","header":"x-operator-id","reason":"empty value|value too long|control characters"}}` |
| 401 | 准入失败 `EXPORT_TOKEN_INVALID` 或当前用户缺失 `CURRENT_USER_REQUIRED`；都不写审计 |
| 404 | 草稿不存在或已软删除 |
| 409 | 草稿存在但 `review_status != effective`（`draft`/`in_review`/`rejected`）；只由 status 决定 |
| 422 | `draft_id` 不是合法 UUID |
| 500 | 模板缺失：`{"detail":{"code":"TEMPLATE_MISSING","message":"…"}}`（不静默退回程序化拼版） |
| 503 | 当前用户提供方/服务装配缺失：`{"code":"EXPORT_AUTH_NOT_READY","message":"…"}` |

文件名规则：中文规范名 `活动方案_{活动标题}_{yyyyMMdd}.docx`；标题白名单（汉字/字母/数字与 `.` `_` `-`）外逐字符替换 `_`、去首尾分隔符、截断不切多字节字符，Windows 保留名与空名回落 `event_plan`；`filename` 仅纯 ASCII 兜底，中文名放 RFC 5987 `filename*`。`effective_at` 为空时日期段用导出时刻、页脚写「生效时间未记录」。

文档结构：页眉「内部执行版，不对外」；七章为 基本信息（2 列键值表）/ 议程表（时间·环节·目的·形式·负责角色，5 列）/ 分工表 / 物料清单（名称·数量·负责角色，固定 3 列）/ 宣传节奏 / 风险预案 / 待确认事项；页脚 `draft_id=<uuid> effective_at=yyyy-MM-dd HH:MM:SS CST`（缺失时不伪造时间）。

---

## 5. 测试、PostgreSQL 16 与证据

### 5.1 SQLite 全量

```bash
python -m pytest -q
```

本轮实跑：`253 passed, 1 warning`，EXIT=0。那个 warning 来自 Pydantic 对 `test_ac3_no_price_columns.py::test_nested_dict_in_agenda_does_not_leak_price_key` 中嵌套 dict 的序列化提示，不影响结果。原始输出 `evidence/pytest-output.log`（由 `python scripts/collect_evidence.py` 以 `-v` 采集，同时生成 `evidence/ac-states.log`、`evidence/proof004.json` 等）。

### 5.2 PostgreSQL 16 实跑（本轮新增）

验证实例：PostgreSQL 16.16（x86_64-pc-linux-gnu，数据库 `dazi_test16`，经本机隧道访问，口令运行时注入、不落仓库/日志）。原始日志均为 UTF-8：

- **迁移往返** `evidence/pg16-alembic.log`：在独立 schema `alembic_2419_roundtrip4` 中执行 `alembic upgrade head`（0001→0013，13 个 revision）→ `alembic current`（`0013_audit_auth_mode (head)`）→ `alembic downgrade base` → `current` → 再次 `upgrade head` → `current`；每步 `EXIT = 0`，日志末行 `PG16_ALEMBIC_EXIT = 0`。结束时 `PG_VERSION_AFTER = PostgreSQL 16.16…`、`CURRENT_SCHEMA_SEARCH_PATH = ('alembic_2419_roundtrip4', 'alembic_2419_roundtrip4,public')`、`ALEMBIC_VERSION_ROW = ('0013_audit_auth_mode',)`、`TABLES_IN_SCHEMA = ['alembic_version', 'event_plan_draft', 'event_plan_export_audit']`，独立 schema 已回滚清理（`SCHEMA_DROPPED (remaining count) = 0`）。
- **全量测试** `evidence/pg16-pytest.log`：`253 passed, 1 warning in 292.52s (0:04:52)`，末行 `PG16_PYTEST_EXIT = 0`；6 个 xdist worker、随机顺序关闭，结果与 SQLite 全量一致。日志中唯一的 warning 与 SQLite 相同（Pydantic 嵌套 dict 序列化提示）；为不在交付物暴露本机环境，仅把该行虚拟环境绝对路径替换为 `<venv>` 占位符，测试结果数字与 EXIT 未改。
- 旧日志 `evidence/pg16-alembic.log` 前两轮（roundtrip1/2）的失败已被成功往返覆盖；本轮同时修复两个仅在真实 PostgreSQL 暴露的问题：`migrations/env.py` 对 `set_main_option` 的 `%` 转义（避免 URL 编码触发 ConfigParser 插值 ValueError），以及在 PostgreSQL 上把 `alembic_version` 固定到 `connection.dialect.default_schema_name`（当前 schema），避免 `search_path` 后部 public 中已有的他人 `alembic_version` 被误读而跳过 0001。没有改动迁移业务语义或任何已验收导出行为。

运行 PG16 全量（需在环境里安装 `pytest-xdist` 才能用 `-n 6`；`TEST_DATABASE_URL` 只在运行时给，不写进仓库/日志）：

```bash
# 先在当前 shell 将 TEST_DATABASE_URL 设为运行时注入的 postgresql+psycopg 连接串
python -m pytest -q -n 6 -p no:randomly
```

`tests/pg_isolation.py` 的行为：未设 `TEST_DATABASE_URL` 时每个用例用内存 SQLite；设置后每个 pytest worker 用自己的 `pytest_2419_<随机>` schema（`search_path=<schema>,public`）建表，每个用例前 `TRUNCATE ... RESTART IDENTITY CASCADE`，进程退出 `atexit` 删自己的 schema。不读写 public 的业务表/`alembic_version`，不删非本前缀的 schema。`tests/conftest.py` 的 `engine` fixture 走这套隔离；身份用例与并发用例在 SQLite 与 PG16 都通过。

### 5.3 证据索引

| 文件 | 内容 |
| --- | --- |
| `evidence/pytest-output.log` | SQLite 全量 pytest `-v` 原始输出（由 collect_evidence 本轮重采集） |
| `evidence/pg16-alembic.log` / `evidence/pg16-pytest.log` | PG16 迁移往返 / 全量测试原始日志（本轮新增） |
| `evidence/db-migration.log` | SQLite `upgrade head → check → downgrade base` 实跑（本轮重生成，`MIGRATION_OK = True`） |
| `evidence/demo-output.log`、`evidence/proof004.json` | 离线 demo 逐字输出与机器可读 AC 证据（collect_evidence 生成） |
| `evidence/http-check.log` | TestClient 真接口检查：200/409/404/422、伪造 identity 头同字节、可选令牌、两个请求不同当前用户各自归属、缺当前用户 401 且审计不增 |
| `evidence/export-auth-mode.log` | 准入复核（`tests/test_export_auth_ready.py`）本轮重跑输出；身份归因另见 `evidence/pytest-output.log` |
| `evidence/curl-repro.log` | 进程内 uvicorn + curl 实测：200 / 409 / 审计 / 服务终止 |
| `evidence/no-secret-check.log` | 零密钥核对：身份头忽略、旧操作人 env 无效、生产门禁、库中无密钥列等 |
| `evidence/export-concurrency.log` | 4 路并发导出：4×200、4 条审计、产物唯一 sha256=1 |
| `evidence/ac-states.log`、`evidence/table-rows.log`、`evidence/no-price-words.log` 等 | AC 状态表与既有渲染口径证据（collect_evidence 重新采集） |

### 5.4 逐条 AC 对照

| AC | 行为 | 用例/证据 |
| --- | --- | --- |
| AC1 | 未生效 409、生效 200、不存在 404；effective_at 缺失仍 200 | `tests/test_ac1_not_effective_returns_409.py`，`evidence/http-check.log` |
| AC2 | docx 议程表数据行 = 最终稿 agenda 项数（5 行），不取 AI 原稿 | `tests/test_ac2_agenda_rows_match.py`，`evidence/table-rows.log`、demo |
| AC3 | 物料清单无价格列、表内无价格词；全表列名白名单，其它章节正文保留 | `tests/test_ac3_no_price_columns.py`、`tests/test_materials_pruning_no_key_names.py`、`tests/test_no_price_words_in_export.py` |
| AC4 | 每次成功导出新增恰好 1 条审计，operator 为本次当前用户、resolution=current_user，remark 只含聚合数字 | `tests/test_ac4_audit_record.py`、`tests/test_export_concurrency.py`、`evidence/http-check.log` |
| 返修① | PG16 迁移往返 + 全量测试 | `evidence/pg16-alembic.log`、`evidence/pg16-pytest.log`、`migrations/env.py` |
| 返修② | operator 按每次请求当前用户；拿不到即 401 不写审计、不固定替代；README 写明对接点 | `event_plan_export/current_user.py`、`api/routes.py`、`services/export_service.py`、`tests/test_operator_resolution.py`、`tests/test_export_auth_ready.py`、`tests/test_security_identity_and_input.py` |

---

## 6. 已知边界与遗留风险

- 仓库只提供 `CurrentUserProvider` 对接协议与默认的 `request.state.current_user` 适配器，**不包含真实鉴权工单/验票中间件**；上线必须由鉴权工单接入（写入中间件或注入自定义 provider），否则导出按设计全部 401，不会以固定身份放行。
- 本地桩 `APP_AUTH_STUB=1` + `X-Demo-User-Id` 只用于本机联调/证据；生产设置桩开关会启动失败，生产也不得用请求头充当当前用户。
- 准入令牌默认关闭仅因原题面要求不带头可导出；生产由启动门禁强制要求 `APP_EXPORT_TOKEN`。若暴露面需要更强认证，应在鉴权工单/网关层完成，导出接口只消费已认证的当前用户。
- 导出件字节一致性依赖固定 `python-docx`/`lxml` 版本及归一化开启；跨版本需重跑确定性脚本。
- 测试环境 `requirements.txt` 为交付固定版本，但本轮实际执行环境的 fastapi/sqlalchemy/alembic/pydantic/psycopg/pytest 版本较该清单新（见第 2 节），未在独立全新 venv 中按锁定清单重装复测；旧版兼容性未在本轮重新证明。
