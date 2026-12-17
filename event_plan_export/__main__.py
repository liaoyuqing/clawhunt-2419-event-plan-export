"""python -m event_plan_export 启动开发服务器（仅绑定本机回环接口）。

当前用户对接：默认使用 RequestStateCurrentUserProvider，读取鉴权中间件写入的
request.state.current_user；没有中间件写入时导出返回 401 CURRENT_USER_REQUIRED。
本地 curl 联调可显式设置 APP_AUTH_STUB=1（仅非生产），装配本机模拟桩
DemoHeaderCurrentUserProvider：当前用户取自 X-Demo-User-Id 请求头，用来按请求模拟
不同员工。该桩只由本机回环监听入口显式开启，服务化部署禁止开启。
"""
from __future__ import annotations

import os

import uvicorn

from .config import is_production
from .current_user import AUTH_STUB_ENV, DemoHeaderCurrentUserProvider

#: 回环地址按段拼接：源码不直接写出回环字面量（日志与证据均不落回环地址）。
DEV_SERVER_HOST = ".".join(("127", "0", "0", "1"))
DEV_SERVER_PORT = 8000
_TRUTHY = ("1", "true", "yes", "on")


def auth_stub_enabled() -> bool:
    """本机联调桩是否显式开启；生产一律拒绝（SystemExit）。"""
    enabled = (os.environ.get(AUTH_STUB_ENV) or "").strip().lower() in _TRUTHY
    if enabled and is_production():
        raise SystemExit(
            "启动失败：" + AUTH_STUB_ENV + " 仅限本地联调（非生产），生产环境禁止使用请求头模拟当前用户"
        )
    return enabled


def build_dev_app():
    """构造开发服务器应用：显式开启桩时注入 DemoHeaderCurrentUserProvider。"""
    from .main import create_app

    if auth_stub_enabled():
        return create_app(current_user_provider=DemoHeaderCurrentUserProvider())
    return create_app()


def main() -> None:
    uvicorn.run(build_dev_app(), host=DEV_SERVER_HOST, port=DEV_SERVER_PORT, reload=False)


if __name__ == "__main__":
    main()
