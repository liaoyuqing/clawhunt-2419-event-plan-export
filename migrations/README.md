# 迁移说明

- 迁移脚本用 Alembic 管理，目标数据库由环境变量 `APP_DATABASE_URL` 决定，不写死任何连接信息。
- 本地演示：`APP_DATABASE_URL=sqlite:///./data/event_plans.db`，`alembic upgrade head` 即可建表。
- 生产接 PostgreSQL 16：把 `APP_DATABASE_URL` 指向 `postgresql+psycopg://<user>:<password>@<host>:5432/<db>`
  （口令只放环境变量或密钥管理，不入库、不入仓），再跑 `alembic upgrade head`。
- 表结构与 `event_plan_export/models.py` 一致：两张业务表都带 id(UUID)、org_id、site_id、created_at、created_by、updated_at、deleted_at（软删除）。
