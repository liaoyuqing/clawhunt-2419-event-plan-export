"""请求侧安全工具：准入令牌校验 + 客户端来源分类 + 请求自带身份头的处理。

准入（可选）：部署方设置 APP_EXPORT_TOKEN 后，导出请求必须出示同一个令牌：
优先读专用头 X-Export-Token，没有则回落 Authorization: Bearer <token>（两条通道等价）。
服务端用 hmac.compare_digest 做常量时间比较，没出示或对不上一律 401 EXPORT_TOKEN_INVALID
（路由层映射）。令牌只表示「有准入」，不表示「是谁」——身份仍只由服务端
为每次请求解析的当前用户决定（current_user.py），两者在审计里分开记（operator / auth_mode）；
令牌值不入库、不落日志、不进响应头。未配置令牌（非生产）时不校验，审计 auth_mode=disabled。

身份来自服务端鉴权上下文（current_user.CurrentUserProvider，按请求解析，不读环境变量）：
导出接口**不需要**任何自定义头，缺头不会 401，请求里带的 X-Operator-* 头也不参与身份判定。
这里保留唯一一条输入约束：identity 头若出现，值必须是可打印的短字符串；
明显非法的取值（空值、超长、控制字符）按 400 INVALID_IDENTITY_HEADER 拒绝，
否则直接把任意字节写进日志/审计会变成注入面。
"""
from __future__ import annotations

import hmac
import re
from typing import Mapping

#: 回环地址（审计只记来源类别，不落 IP；回环判定用于 client_scope 归类）。
LOOPBACK_HOSTS = ("127.0.0.1", "::1", "localhost")

#: 请求里可能出现的身份类头（大小写不敏感）；它们**不参与**身份判定，只做格式体检。
IDENTITY_HEADER_NAMES = (
    "x-operator-id",
    "x-operator-signature",
    "x-operator-timestamp",
    "x-operator-nonce",
    "x-signature",
    "x-timestamp",
    "x-nonce",
)
IDENTITY_HEADER_PREFIX = "x-operator-"
#: 身份类头的值上限（字符）：超过即视为非法请求，不做截断。
MAX_IDENTITY_HEADER_LENGTH = 256
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


class InvalidIdentityHeader(ValueError):
    """请求里的 identity 头取值非法（空值/超长/控制字符）。"""

    def __init__(self, header_name: str, reason: str) -> None:
        super().__init__(f"{header_name}: {reason}")
        self.header_name = header_name
        self.reason = reason


def is_loopback_host(host: str | None) -> bool:
    """把 host 归一（去方括号/小写）后判断是否回环；空值按非回环处理。"""
    if not host:
        return False
    candidate = host.strip().strip("[]").lower()
    return candidate in LOOPBACK_HOSTS


def identity_header_names(headers: Mapping[str, str]) -> tuple[str, ...]:
    """请求里出现的身份类头名（原始大小写，按名字排序，便于稳定输出）。"""
    found = {
        name
        for name in headers
        if name.lower().startswith(IDENTITY_HEADER_PREFIX)
        or name.lower() in IDENTITY_HEADER_NAMES
    }
    return tuple(sorted(found))


def validate_identity_headers(headers: Mapping[str, str]) -> tuple[str, ...]:
    """体检请求自带的 identity 头，返回出现过的头名（供日志/证据）。

    只校验格式，不校验「是谁」：身份由服务端决定。取值非法时抛 InvalidIdentityHeader。
    """
    present: list[str] = []
    for name in identity_header_names(headers):
        value = headers.get(name) or ""
        if not value.strip():
            raise InvalidIdentityHeader(name, "empty value")
        if len(value) > MAX_IDENTITY_HEADER_LENGTH:
            raise InvalidIdentityHeader(name, "value too long")
        if _CONTROL_CHARS.search(value):
            raise InvalidIdentityHeader(name, "control characters")
        present.append(name)
    return tuple(present)


#: 专用准入头（优先）：X-Export-Token: <token>，值就是要比对的令牌本身。
EXPORT_TOKEN_HEADER = "x-export-token"
#: 兼容准入方案（回落）：Authorization: Bearer <token>（方案大小写不敏感）。
BEARER_SCHEME = "bearer"
#: Authorization 头名（小写比较）。
AUTHORIZATION_HEADER = "authorization"
#: 准入失败的错误码（路由层映射成 401）。
EXPORT_TOKEN_INVALID_CODE = "EXPORT_TOKEN_INVALID"


class ExportTokenInvalid(ValueError):
    """导出准入失败：没出示令牌 / 方案不对 / 令牌不匹配。

    失败原因只作为审计与日志用的短标签，**绝不回显调用方给的值**（也不回显服务端令牌）。
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _header_value(headers: Mapping[str, str], wanted: str) -> str | None:
    """按大小写不敏感取头值；头不存在返回 None，存在但空值返回空串。"""
    for name in headers:
        if name.lower() == wanted:
            return headers.get(name) or ""
    return None


def bearer_token_of(headers: Mapping[str, str]) -> str:
    """从 Authorization 头取 Bearer 令牌；没有该头或方案不是 Bearer 时返回空串。

    取值只做形态拆解，不做任何长度/字符校验：判定统一交给 verify_export_token。
    """
    raw = _header_value(headers, AUTHORIZATION_HEADER)
    if not raw:
        return ""
    scheme, _, value = raw.strip().partition(" ")
    if scheme.lower() != BEARER_SCHEME:
        return ""
    return value.strip()


def admission_token_of(headers: Mapping[str, str]) -> str:
    """取请求出示的准入令牌：X-Export-Token 优先，没有则回落 Authorization: Bearer。

    两条通道都支持是为了让部署方按自己的网关选：能注入自定义头时用 X-Export-Token，
    只能透传 Authorization 的网关用 Bearer。两者指向同一个令牌、同一套常量时间比较，
    因此「出示了哪个头」不进入身份判定，也不改变审计 auth_mode 的两个取值。
    """
    dedicated = _header_value(headers, EXPORT_TOKEN_HEADER)
    if dedicated is not None and dedicated.strip():
        return dedicated.strip()
    return bearer_token_of(headers)


def _scheme_rejected(headers: Mapping[str, str]) -> bool:
    """Authorization 有值但不是 Bearer 方案（用于区分 missing_token 与 wrong_scheme）。"""
    raw = _header_value(headers, AUTHORIZATION_HEADER)
    if not raw or not raw.strip():
        return False
    scheme, _, value = raw.strip().partition(" ")
    if not value.strip():
        return False
    return scheme.lower() != BEARER_SCHEME


def verify_export_token(headers: Mapping[str, str], expected_token: str) -> str:
    """校验导出准入，返回审计用的 auth_mode（token / disabled）。

    expected_token 为空表示部署方未启用准入（仅非生产允许）：直接放行并返回 disabled。
    启用时：没出示令牌 -> ExportTokenInvalid("missing_token")；Authorization 方案不对
    -> "wrong_scheme"；取值不匹配 -> "mismatch"。比较走 hmac.compare_digest 常量时间，
    避免按字符提前返回泄漏令牌前缀信息。
    """
    if not expected_token:
        return "disabled"
    presented = admission_token_of(headers)
    if not presented:
        raise ExportTokenInvalid(
            "wrong_scheme" if _scheme_rejected(headers) else "missing_token"
        )
    if not hmac.compare_digest(
        presented.encode("utf-8"), expected_token.encode("utf-8")
    ):
        raise ExportTokenInvalid("mismatch")
    return "token"


#: 审计里的来源类别三值：命中回环 / 非回环远端 / 拿不到客户端信息
CLIENT_SCOPES = ("unset", "loopback", "remote")


def client_scope_of(request_or_none: object | None) -> str:
    """把 HTTP 请求（或 None）归为 unset / loopback / remote，任何输入都不抛异常。

    服务可能被程序化调用（单测、后台任务、非 HTTP 上下文）：此时没有 request，
    或 request 上没有 client。来源类别只是审计留痕，不能因为取不到客户端信息
    就让导出失败，也绝不能把「取不到」误记成 loopback。
    """
    if request_or_none is None:
        return "unset"
    try:
        client = getattr(request_or_none, "client", None)
        host = getattr(client, "host", None)
        if not host:
            return "unset"
        return "loopback" if is_loopback_host(host) else "remote"
    except Exception:  # noqa: BLE001 - 分类失败一律按 unset 兜底，绝不冒泡
        return "unset"
