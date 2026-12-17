"""部署自检（发布流水线必须在发布前执行，未通过不得上线）。

用法：python -m tools.preflight_deploy

返修第 1 轮后，本脚本只检查**可静态验证的导出准入配置**：
  - 生产（APP_ENV=production）缺 APP_EXPORT_TOKEN -> 非 0 退出（不允许裸导出接口上线）；
  - APP_EXPORT_TOKEN 非法（含空白/控制字符或超过 512 字符）-> 非 0 退出；
  - 非生产未配置令牌 -> 放行（auth_mode=disabled）并打印 warning。

操作人身份已改为「每次请求的当前用户」（鉴权工单接口/鉴权中间件），不再是进程级配置，
因此本脚本不再检查、也不读 APP_EXPORT_OPERATOR_ID 或任何逃生开关；它无法静态证明鉴权对接
已接通，只能声明对接点与契约：部署时必须在 create_app(current_user_provider=...) 注入
CurrentUserProvider（默认 RequestStateCurrentUserProvider 读 request.state.current_user），
拿不到当前用户时导出接口返回 401 CURRENT_USER_REQUIRED 且不写审计。

口径：令牌值本身**绝不打印**——只报 auth_mode 与是否已配置。
"""
from __future__ import annotations

import sys

from event_plan_export.config import (
    AUTH_MODE_DISABLED,
    DEPLOY_ENV_ENV,
    EXPORT_TOKEN_ENV,
    resolve_export_auth,
)


def main() -> int:
    try:
        auth_token, auth_mode = resolve_export_auth()
    except SystemExit:
        print("PREFLIGHT_OK = False")
        print(
            "reason = 生产环境（"
            + DEPLOY_ENV_ENV
            + "=production）必须显式设置 "
            + EXPORT_TOKEN_ENV
            + "；或该取值非法（不允许空白/控制字符，长度 1-512）"
        )
        return 2
    print("identity_source = current_user_provider")
    print("operator_resolution = current_user（每次请求向鉴权工单接口解析；preflight 无法静态验证）")
    print("current_user_integration = create_app(current_user_provider=...)，默认读 request.state.current_user")
    # 只报模式与「有没有配」，绝不打印令牌值、长度或指纹
    print("auth_mode = " + auth_mode)
    print(
        "export_token_configured = "
        + ("True" if auth_token else "False（非生产放行，响应头会写 auth_mode=disabled）")
    )
    if auth_mode == AUTH_MODE_DISABLED:
        print("warning = 准入未启用；生产部署必须显式设置 " + EXPORT_TOKEN_ENV)
    print("secrets_printed = False（本脚本不打印任何令牌值）")
    print("PREFLIGHT_OK = True")
    return 0


if __name__ == "__main__":
    sys.exit(main())
