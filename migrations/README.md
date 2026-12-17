# 迁移说明

- 迁移脚本用 Alembic 管理，目标数据库由环境变量 `APP_DATABASE_URL` 决定，不写死任何连接信息。
- 本地演示：`APP_DATABASE_URL=sqlite:///./data/event_plans.db`，`alembic upgrade head` 即可建表。
- 生产接 PostgreSQL 16：把 `APP_DATABASE_URL` 指向 `postgresql+psycopg://<user>:<password>@<host>:5432/<db>`
  （口令只放环境变量或密钥管理，不入库、不入仓），再跑 `alembic upgrade head`。
- 本轮已在 PostgreSQL 16.16 实测 `upgrade head` → `downgrade base` → `upgrade head`（13 个 revision 往返全部 EXIT=0，
  head 为 `0013_audit_auth_mode`），原始日志见 `evidence/pg16-alembic.log`。
- `migrations/env.py` 在 PostgreSQL 上把 `alembic_version` 固定到连接的 `current_schema()`：
  这样当 `search_path` 后部有 public（或其它 schema）且其中已有别人的 `alembic_version` 时，
  不会读错版本号而跳迁移。URL 在 `set_main_option` 前会把 `%` 转义为 `%%`，
  避免数据库口令/查询参数经 URL 编码后触发 ConfigParser 插值报错。
- 表结构与 `event_plan_export/models.py` 一致：两张业务表都带 id(UUID)、org_id、site_id、created_at、created_by、updated_at、deleted_at（软删除）。
