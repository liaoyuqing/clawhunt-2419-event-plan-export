"""部署自检（发布流水线必须在发布前执行，未通过不得上线）。

用法：python -m tools.preflight_deploy
  - 任何 APP_ENV 缺 APP_EXPORT_OPERATOR_ID -> 非 0 退出（与 create_app 同一道启动闸门：
    不静默回落 unconfigured；只有本地 demo/测试显式置 APP_EXPORT_OPERATOR_ALLOW_UNCONFIGURED=1 才放行）；
  - APP_EXPORT_OPERATOR_ID 非法（空串以外不符合 ^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$）-> 非 0 退出；
  - 生产（APP_ENV=production）缺 APP_EXPORT_TOKEN -> 非 0 退出（不允许裸导出接口上线）；
  - APP_EXPORT_TOKEN 非法（含空白/控制字符或超过 512 字符）-> 非 0 退出；
  - 通过 -> 打印 PREFLIGHT_OK = True 并以 0 退出；逃生开关放行 unconfigured 时打印 warning。

口径：操作人身份来自服务端配置（APP_EXPORT_OPERATOR_ID），可选准入来自 APP_EXPORT_TOKEN
（Bearer 令牌，只做常量时间比较）。令牌值本身**绝不打印**——只报 auth_mode 与是否已配置。
"""
from __future__ import annotations

import os
import sys

from event_plan_export.config import (
    AUTH_MODE_DISABLED,
    DEPLOY_ENV_ENV,
    EXPORT_OPERATOR_ID_ENV,
    EXPORT_OPERATOR_ALLOW_UNCONFIGURED_ENV,
    EXPORT_TOKEN_ENV,
    OPERATOR_RESOLUTION_ENV,
    assert_export_operator_ready,
    resolve_export_auth,
    resolve_export_operator,
)


def main() -> int:
    try:
        operator_id, operator_resolution = resolve_export_operator()
        # 与 create_app 共用同一道启动期闸门：任何 APP_ENV 未配置都必须在这里被拒绝，
        # 只有显式置本地逃生开关时 assert_export_operator_ready 才会放行 unconfigured。
        assert_export_operator_ready(operator_id, operator_resolution)
    except SystemExit as exc:  # 配置非法：read_export_operator_id 用 SystemExit 表达
        print("PREFLIGHT_OK = False")
        if exc.code == 2:
            print(
                "reason = 任何 APP_ENV（当前 "
                + DEPLOY_ENV_ENV
                + "="
                + repr(os.environ.get(DEPLOY_ENV_ENV))
                + "）都必须显式设置 "
                + EXPORT_OPERATOR_ID_ENV
                + "；仅本地 demo/测试可显式置 "
                + EXPORT_OPERATOR_ALLOW_UNCONFIGURED_ENV
                + "=1 放行 unconfigured（服务化部署禁止）"
            )
        else:
            print("reason = " + str(exc))
        return 2
    try:
        auth_token, auth_mode = resolve_export_auth()
    except SystemExit as exc:
        print("PREFLIGHT_OK = False")
        print(
            "reason = 生产环境（"
            + DEPLOY_ENV_ENV
            + "=production）必须显式设置 "
            + EXPORT_TOKEN_ENV
            + "；或该取值非法（不允许空白/控制字符，长度 1-512）"
        )
        return 2
    print("operator_id = " + operator_id)
    print("operator_resolution = " + operator_resolution)
    print(
        "operator_id_source = "
        + (
            "env:" + EXPORT_OPERATOR_ID_ENV
            if operator_resolution == OPERATOR_RESOLUTION_ENV
            else "fallback_default"
        )
    )
    if operator_resolution != OPERATOR_RESOLUTION_ENV:
        print(
            "warning = 本地逃生开关放行 unconfigured；服务化部署禁止设置 "
            + EXPORT_OPERATOR_ALLOW_UNCONFIGURED_ENV
            + "，必须显式设置 "
            + EXPORT_OPERATOR_ID_ENV
        )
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
