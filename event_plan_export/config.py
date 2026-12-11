"""集中读取环境变量配置。

身份口径：操作人身份**只由服务端决定**——审计与响应头里的 operator_id 取自
APP_EXPORT_OPERATOR_ID（**任何 APP_ENV 都必须显式配置**；未配置时 create_app 启动即
SystemExit(2)，唯一例外是本地 demo/测试显式置 APP_EXPORT_OPERATOR_ALLOW_UNCONFIGURED=1，
此时以 unconfigured 运行、审计 remark 带 operator_unconfigured=1；表示「未配置」，
不是某个具体人），请求头里任何 identity 头都不参与判定；
导出接口不需要签名头，缺头/带头都不会因为「没签名」而 401。

访问控制口径（可选，最小实现）：APP_EXPORT_TOKEN 设置后，导出请求必须出示该令牌
（首选专用头 X-Export-Token: <token>，网关只透传 Authorization 时用 Bearer <token>），
服务端用常量时间比较校验；令牌只表示「有准入」，
不表示「是谁」——操作人仍然只由 APP_EXPORT_OPERATOR_ID 决定，两者在审计里分开记
（auth_mode=token / disabled）。生产环境未设置令牌时启动即 SystemExit(2)（fail-closed）；
非生产未设置时放行并记 auth_mode=disabled。令牌不入库、不落日志、不进响应头。

约定：配置只从环境变量读取，代码、测试与文档里不出现任何真实口令。
"""
from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass

#: 服务端操作人：审计 operator_id 与 X-Export-Operator-Id 都用它。
EXPORT_OPERATOR_ID_ENV = "APP_EXPORT_OPERATOR_ID"
#: 未配置（且显式置本地逃生开关）时的回落值：显式表示「未配置」，不伪造某个具体运营身份。
UNCONFIGURED_OPERATOR_ID = "unconfigured"
DEFAULT_EXPORT_OPERATOR_ID = UNCONFIGURED_OPERATOR_ID
#: 宽松但闭合的运营 ID 形态（只影响配置取值，不参与请求头判定）。
_OPERATOR_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


def _env(name: str, default: str) -> str:
    value = os.environ.get(name)
    return value if value not in (None, "") else default


def read_export_operator_id() -> str:
    """读取服务端操作人；未设置时返回 unconfigured（能否启动由启动闸门决定），非法取值启动即失败。

    这里没有任何密钥：身份是部署方在服务端选定的一个 ID，不需要调用方证明。
    """
    raw = (os.environ.get(EXPORT_OPERATOR_ID_ENV) or "").strip()
    if not raw:
        return DEFAULT_EXPORT_OPERATOR_ID
    if not _OPERATOR_ID_RE.fullmatch(raw):
        raise SystemExit(
            "APP_EXPORT_OPERATOR_ID 取值非法：" + raw + "（只允许字母数字与 _.-，长度 1-64）"
        )
    return raw


#: 部署环境标记：production/prod 视为生产部署。
DEPLOY_ENV_ENV = "APP_ENV"
PRODUCTION_ENV_VALUES = ("production", "prod")
#: operator_resolution 的两个取值：显式配置 / 未配置（仅本地冒烟逃生开关放行）。
OPERATOR_RESOLUTION_ENV = "env"
OPERATOR_RESOLUTION_FALLBACK = "fallback_default"
#: 本地演示/测试专用逃生开关：仅当它显式为 1 时，才允许以 unconfigured 启动。
#: 服务化部署禁止设置：没有它就必须显式配置 APP_EXPORT_OPERATOR_ID，启动期 fail-fast。
EXPORT_OPERATOR_ALLOW_UNCONFIGURED_ENV = "APP_EXPORT_OPERATOR_ALLOW_UNCONFIGURED"


def allow_unconfigured_operator() -> bool:
    """逃生开关是否显式置位（只认 1/true/yes/on，大小写与首尾空白不敏感）。"""
    value = (os.environ.get(EXPORT_OPERATOR_ALLOW_UNCONFIGURED_ENV) or "").strip().lower()
    return value in ("1", "true", "yes", "on")


def is_production() -> bool:
    """APP_ENV 是否表示生产部署（大小写与首尾空白不敏感）。"""
    return (os.environ.get(DEPLOY_ENV_ENV) or "").strip().lower() in PRODUCTION_ENV_VALUES


def resolve_export_operator() -> tuple[str, str]:
    """解析服务端操作人，返回 (操作人 ID, 解析来源)。

    来源只有两种：
      - env              —— 显式配置了 APP_EXPORT_OPERATOR_ID；
      - fallback_default —— 未配置，返回 unconfigured（仅逃生开关放行时才会真的启动）。

    这里只是**取值**，不负责启动闸门：是否允许 unconfigured 由 create_app() 调用的
    assert_export_operator_ready() 决定，所有 APP_ENV 一视同仁。这样 Settings.from_env()
    仍可离线构造（自检/演示可观察解析结果），而任何进程要进入服务态都必须过启动期复核。
    """
    if (os.environ.get(EXPORT_OPERATOR_ID_ENV) or "").strip():
        return read_export_operator_id(), OPERATOR_RESOLUTION_ENV
    return DEFAULT_EXPORT_OPERATOR_ID, OPERATOR_RESOLUTION_FALLBACK


def assert_export_operator_ready(operator_id: str, resolution: str) -> None:
    """启动期复核操作人配置：所有 APP_ENV 默认 fail-fast，只留一个显式逃生开关。

    规则（生产/非生产一致，没有隐式回落路径）：
      - 显式配置（resolution=env）且 operator 非空、非 unconfigured -> 放行；
      - 未配置 + APP_EXPORT_OPERATOR_ALLOW_UNCONFIGURED=1（仅本地 demo/测试）
        -> 放行 unconfigured，resolution 必须是 fallback_default，审计行会带
        operator_unconfigured=1 以便与真实身份区分；
      - 其余一律 SystemExit(2)。

    与 assert_export_auth_ready 同属启动期闸门：**请求处理路径里没有任何 SystemExit**。
    覆盖「直接构造 Settings(...) 绕过 from_env()」的路径（离线 demo 与测试走这个口子）。
    """
    if resolution == OPERATOR_RESOLUTION_ENV and operator_id not in (
        "",
        UNCONFIGURED_OPERATOR_ID,
    ):
        return
    if (
        resolution == OPERATOR_RESOLUTION_FALLBACK
        and operator_id in ("", UNCONFIGURED_OPERATOR_ID)
        and allow_unconfigured_operator()
    ):
        return
    print(
        "启动失败：必须显式设置 "
        + EXPORT_OPERATOR_ID_ENV
        + "（当前 operator_id="
        + str(operator_id or "<unset>")
        + ", resolution="
        + str(resolution or "<unset>")
        + "）。本地 demo/测试可设 "
        + EXPORT_OPERATOR_ALLOW_UNCONFIGURED_ENV
        + "=1 显式放行 unconfigured（服务化部署禁止）",
        file=sys.stderr,
    )
    raise SystemExit(2)


class ExportAuthNotReady(RuntimeError):
    """请求期发现身份/准入配置缺失：由全局异常处理器映射成 503，而不是裸 500。"""

    code = "EXPORT_AUTH_NOT_READY"


#: 导出访问控制令牌（可选）：设置后导出请求必须出示该令牌
#: （首选 X-Export-Token: <token>，或 Authorization: Bearer <token>）。
EXPORT_TOKEN_ENV = "APP_EXPORT_TOKEN"
#: 审计 auth_mode 的两个取值：请求校验过令牌 / 未配置令牌时的放行模式。
AUTH_MODE_TOKEN = "token"
AUTH_MODE_DISABLED = "disabled"
AUTH_MODES = (AUTH_MODE_TOKEN, AUTH_MODE_DISABLED)
#: 令牌长度上限；只接受可打印、无空白的取值（Bearer 头里放不进空白与控制字符）。
MAX_EXPORT_TOKEN_LENGTH = 512
_TOKEN_FORBIDDEN_RE = re.compile(r"[\x00-\x20\x7f]")


def read_export_token() -> str:
    """读取导出准入令牌；未设置返回空串（= 未启用准入校验）。

    令牌只证明「有准入」，不表示「是谁」：操作人仍只由 APP_EXPORT_OPERATOR_ID 决定，
    两者在审计里分开记（operator / auth_mode）。取值含空白或控制字符、或超长一律
    SystemExit(2)：坏配置绝不退化成「配错了就当没配」。
    """
    raw = os.environ.get(EXPORT_TOKEN_ENV) or ""
    if not raw:
        return ""
    if len(raw) > MAX_EXPORT_TOKEN_LENGTH or _TOKEN_FORBIDDEN_RE.search(raw):
        print(
            "启动失败："
            + EXPORT_TOKEN_ENV
            + " 取值非法（不允许空白与控制字符，长度 1-"
            + str(MAX_EXPORT_TOKEN_LENGTH)
            + "）",
            file=sys.stderr,
        )
        raise SystemExit(2)
    return raw


def resolve_export_auth() -> tuple[str, str]:
    """解析导出准入配置，返回 (令牌, auth_mode)；令牌只留在进程内存里。

    auth_mode 只有两种取值：
      - token    —— 配置了 APP_EXPORT_TOKEN：导出必须出示匹配的令牌（X-Export-Token 或 Bearer）；
      - disabled —— 非生产且未配置：放行，响应头 X-Export-Auth-Mode 明示为 disabled。

    生产环境（APP_ENV=production）未配置令牌直接 SystemExit(2)：生产不允许「谁拿到
    draft_id 谁就能导出并写审计」的裸接口；缺失项明文打印到 stderr，便于部署自检定位。
    """
    token = read_export_token()
    if token:
        return token, AUTH_MODE_TOKEN
    if is_production():
        print(
            "启动失败：生产环境（APP_ENV=production）必须显式设置 "
            + EXPORT_TOKEN_ENV
            + "，否则任何拿到 draft_id 的调用方都能触发导出并写审计",
            file=sys.stderr,
        )
        raise SystemExit(2)
    return "", AUTH_MODE_DISABLED




def assert_export_auth_ready(auth_mode: str, auth_token: str) -> None:
    """启动期最后一道闸：按最终装配结果复核准入配置，生产不允许 disabled 模式对外服务。

    resolve_export_auth() 在读环境变量时已经拦过一次；这里再复核装配结果，覆盖
    「直接构造 Settings(...) 绕过 from_env()」的路径（离线 demo 与测试就走这个口子）。
    只允许在应用启动期调用——**请求处理路径里没有任何 SystemExit**：请求侧准入失败一律
    是 401 EXPORT_TOKEN_INVALID，由路由层映射成 HTTP 响应。
    """
    if auth_token and auth_mode == AUTH_MODE_TOKEN:
        return
    if auth_mode == AUTH_MODE_DISABLED and not is_production():
        return
    print(
        "启动失败：生产环境（APP_ENV=production）必须以 token 模式启动，当前 auth_mode="
        + str(auth_mode or "<unset>")
        + "；请显式设置 "
        + EXPORT_TOKEN_ENV
        + "，否则任何拿到 draft_id 的调用方都能触发导出并写审计",
        file=sys.stderr,
    )
    raise SystemExit(2)


#: 导出件字节归一化开关：默认 1（固定 zip 时间戳与 core/app 元数据，字节可复现）。
#: 设 0 时跳过归一化，直接返回 python-docx 生成器给出的原始字节（sha256 每次不同）。
EXPORT_NORMALIZE_ENV = "APP_EXPORT_NORMALIZE"


def export_normalize_enabled() -> bool:
    """APP_EXPORT_NORMALIZE 是否开启（默认开启）；只影响容器元数据，不参与正文内容。"""
    value = (os.environ.get(EXPORT_NORMALIZE_ENV) or "1").strip().lower()
    return value not in ("0", "false", "no", "off")


@dataclass(frozen=True)
class Settings:
    """运行期配置，全部来自环境变量。"""

    database_url: str
    export_timezone: str
    auto_create_tables: bool
    template_path: str
    #: 服务端操作人（审计 operator_id 的唯一来源）；请求头不参与判定
    export_operator_id: str = DEFAULT_EXPORT_OPERATOR_ID
    #: 操作人解析来源：env（显式配置）/ fallback_default（仅本地逃生开关放行 unconfigured）
    export_operator_resolution: str = OPERATOR_RESOLUTION_ENV
    #: 导出准入令牌（只留在进程内存，不入库/不落日志/不进响应头）；空串 = 未启用
    export_auth_token: str = ""
    #: 准入模式：token（校验请求出示的令牌）/ disabled（非生产未配置，放行）
    export_auth_mode: str = AUTH_MODE_DISABLED

    @classmethod
    def from_env(cls) -> "Settings":
        operator_id, operator_resolution = resolve_export_operator()
        auth_token, auth_mode = resolve_export_auth()
        return cls(
            database_url=_env("APP_DATABASE_URL", "sqlite:///./data/event_plans.db"),
            export_timezone=_env("APP_EXPORT_TIMEZONE", "Asia/Shanghai"),
            auto_create_tables=_env("APP_AUTO_CREATE_TABLES", "1").lower()
            not in ("0", "false", "no"),
            template_path=_env("APP_EXPORT_TEMPLATE", ""),
            export_operator_id=operator_id,
            export_operator_resolution=operator_resolution,
            export_auth_token=auth_token,
            export_auth_mode=auth_mode,
        )
