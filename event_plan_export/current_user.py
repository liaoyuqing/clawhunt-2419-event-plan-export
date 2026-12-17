"""每次请求的当前用户：导出审计 operator 的唯一来源。

对接点（鉴权工单）：

1. 默认适配器 ``RequestStateCurrentUserProvider`` 只在**每次请求**时读取服务端
   鉴权上下文 ``request.state.current_user``（由鉴权中间件/工单在验票通过后写入：
   ``CurrentUser`` 实例、带 ``user_id`` 属性的用户对象、含 ``user_id`` 的映射，或
   user_id 字符串）。导出接口不自己验票，也不从客户端自报的 identity 头推断。
2. 也可以在 ``create_app(current_user_provider=...)`` 传入自定义实现（鸭子类型：
   ``resolve(request) -> CurrentUser | None`` 与 ``name``），适合鉴权工单给的是
   依赖函数而不是中间件的情况——在函数里调用鉴权工单的验票/取当前用户接口即可。
3. 本模块不读任何 operator 环境变量，没有默认操作人、没有 unconfigured 回落。
   取不到当前用户（None、空值、非法 user_id、提供方抛错）时路由返回
   ``401 CURRENT_USER_REQUIRED`` 并拒绝导出，**不写审计行**；
   连提供方都没装配时返回 ``503 EXPORT_AUTH_NOT_READY``，同样不写审计。

本机联调桩 ``DemoHeaderCurrentUserProvider`` 只在 ``APP_AUTH_STUB=1`` 且非生产时由
``python -m event_plan_export`` 显式装配，用来模拟鉴权工单：当前用户取自
``X-Demo-User-Id`` 请求头。它只由本机回环监听入口显式开启，服务化部署禁止使用。
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

#: 审计 operator 列（String(64)）接受的 user_id 形态：1-64 位，字母数字开头，只含字母数字与 _.-
USER_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$"
_USER_ID_RE = re.compile(USER_ID_PATTERN)
#: 旧版占位符不得再充当操作人：即使某人把它塞进当前用户上下文也拒绝（不伪装成某员工）
RESERVED_PLACEHOLDER_USER_IDS = frozenset({"unconfigured", "fallback_default"})

#: 审计 operator_resolution / 响应头 X-Export-Operator-Resolution 的唯一取值：
#: 身份来自本次请求的当前用户（不是进程配置、不是请求里自报的 identity 头）。
OPERATOR_RESOLUTION_CURRENT_USER = "current_user"

#: 取不到当前用户时返回给调用方的业务码（HTTP 401）。
CURRENT_USER_REQUIRED_CODE = "CURRENT_USER_REQUIRED"

#: 本地联调桩的显式开关（仅非生产、仅 python -m event_plan_export）。
AUTH_STUB_ENV = "APP_AUTH_STUB"
#: 本地联调桩模拟「鉴权工单确认的当前用户」所用的请求头。
DEMO_USER_HEADER = "X-Demo-User-Id"


@dataclass(frozen=True)
class CurrentUser:
    """鉴权工单确认的当前用户（至少带 user_id）。"""

    user_id: str
    display_name: str | None = None


def is_valid_user_id(value: object) -> bool:
    """user_id 是否是审计 operator 列可接受的当前用户标识（不猜、不裁剪空白、拒绝旧占位符）。"""
    return (
        isinstance(value, str)
        and bool(_USER_ID_RE.fullmatch(value))
        and value not in RESERVED_PLACEHOLDER_USER_IDS
    )


def coerce_current_user(value: object) -> CurrentUser | None:
    """把鉴权中间件写入的当前用户规范化为 CurrentUser；认不出一律 None（不回落）。"""
    if value is None:
        return None
    if isinstance(value, CurrentUser):
        return value if is_valid_user_id(value.user_id) else None
    if isinstance(value, str):
        return CurrentUser(value) if is_valid_user_id(value) else None
    if isinstance(value, Mapping):
        raw = value.get("user_id")
        if not is_valid_user_id(raw):
            return None
        display_name = value.get("display_name")
        return CurrentUser(raw, display_name if isinstance(display_name, str) else None)
    # 鉴权工单自己的用户模型：只要有 user_id 属性即可，不要求依赖它的类型
    raw = getattr(value, "user_id", None)
    if not is_valid_user_id(raw):
        return None
    display_name = getattr(value, "display_name", None)
    return CurrentUser(raw, display_name if isinstance(display_name, str) else None)


class CurrentUserUnavailable(RuntimeError):
    """本次请求拿不到合法当前用户：路由映射成 401 CURRENT_USER_REQUIRED，不写审计。"""

    code = CURRENT_USER_REQUIRED_CODE


@runtime_checkable
class CurrentUserProvider(Protocol):
    """当前用户提供方对接协议：每次请求调用一次 resolve(request)。"""

    name: str

    def resolve(self, request: Any) -> CurrentUser | None: ...


class RequestStateCurrentUserProvider:
    """默认适配器：读取服务端鉴权中间件写在 request.state.current_user 的当前用户。

    对接方式（鉴权工单）：在验票通过后执行
        request.state.current_user = CurrentUser(user_id=claims["sub"])
    或在 app.add_middleware(...) 里做同样的事；未写入时返回 None -> 401。
    """

    name = "request_state"

    def resolve(self, request: Any) -> CurrentUser | None:
        state = getattr(request, "state", None)
        return coerce_current_user(getattr(state, "current_user", None))


class StubCurrentUserProvider:
    """本地 demo / 测试显式注入的当前用户桩：模拟鉴权工单已确认的用户。

    显式构造、显式传给 create_app(current_user_provider=...)；不是默认值，
    不读环境变量。同一实例每次请求返回同一个模拟用户，用于离线 demo 与单元测试。
    """

    name = "stub"

    def __init__(self, user_id: str | None) -> None:
        self._user = coerce_current_user(user_id)
        #: resolve 被调用的次数，测试用它证明每个请求都重新解析一次
        self.calls = 0

    def resolve(self, request: Any) -> CurrentUser | None:
        self.calls += 1
        return self._user


class DemoHeaderCurrentUserProvider:
    """本机 curl 联调桩（仅 APP_AUTH_STUB=1 且非生产、仅本机回环监听入口）。

    模拟「鉴权工单已把当前用户放进服务端上下文」：从 X-Demo-User-Id 读取当前用户，
    以便按请求模拟不同员工。生产必须换成 RequestStateCurrentUserProvider 或自定义
    CurrentUserProvider，由鉴权工单注入验过票的当前用户。
    """

    name = "demo_header_stub"

    def resolve(self, request: Any) -> CurrentUser | None:
        headers = getattr(request, "headers", None)
        if headers is None:
            return None
        return coerce_current_user(headers.get(DEMO_USER_HEADER))
