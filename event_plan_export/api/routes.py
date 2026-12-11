"""运营辅助路由：活动方案导出。

对外只提供一个 GET 导出入口：
    GET /api/ops/event-plans/{draft_id}/export.docx

语义：
- draft_id 路径参数声明为 uuid.UUID：非法形态由框架直接 422（不查库、不审计），
  不可能把 ../ 、%2e%2e、引号、分号或业务编号带进查询。
- 操作人身份**只由服务端决定**（APP_EXPORT_OPERATOR_ID；任何 APP_ENV 都必须显式设置，
  未配置即启动失败，只有本地 demo/测试显式打开逃生开关才以 unconfigured 运行），
  审计与 X-Export-Operator-Id 写这个值；
  请求里带不带身份头都不影响判定，缺签名头不会 401（题面没有签名要求）。
- 请求里若出现 identity 头且取值明显非法（空值/超长/控制字符）-> 400 INVALID_IDENTITY_HEADER；
  这是输入合法性校验，不是身份校验。
- 准入（可选，最小实现）：部署方设置 APP_EXPORT_TOKEN 后，请求必须出示该令牌——
  首选专用头 X-Export-Token: <token>，网关只透传 Authorization 时用 Bearer <token>
  （hmac.compare_digest 常量时间比较），没出示/方案不对/不匹配
  -> 401 EXPORT_TOKEN_INVALID，且**不写审计行**。未配置令牌时（仅非生产允许）放行，
  响应头 X-Export-Auth-Mode: disabled 明示当前处于放行模式；校验通过时为 token。
  令牌只表示「有准入」，不表示「是谁」：操作人仍只由 APP_EXPORT_OPERATOR_ID 决定。
- 只有复核队列中 status=effective 的草稿可导出；否则 409。
  409 只由 status 决定：effective 但有效时间缺失（数据缺失）仍导出 200，
  页脚写「生效时间未记录」，文件名日期段回落到导出发生时刻。
- Content-Disposition：filename 给纯 ASCII 兜底名，中文规范名走 RFC 5987 的 filename*。
- 导出是员工内部下载，不经过任何对外发送通道（响应直接回给调用方浏览器）。
"""
from __future__ import annotations

import uuid
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Path, Request
from fastapi.responses import Response

from ..security import (
    EXPORT_TOKEN_INVALID_CODE,
    ExportTokenInvalid,
    InvalidIdentityHeader,
    client_scope_of,
    validate_identity_headers,
    verify_export_token,
)
from ..config import ExportAuthNotReady
from ..services.export_docx import TemplateMissing, content_disposition
from ..services.export_service import (
    DraftNotEffectiveError,
    DraftNotFoundError,
    EventPlanExportService,
)

router = APIRouter(prefix="/api/ops/event-plans", tags=["ops"])

def get_export_service(request: Request) -> EventPlanExportService:
    return request.app.state.export_service


def get_export_operator(request: Request) -> str:
    """服务端操作人：部署方配置的一个 ID，请求侧无法影响它。

    请求期兜底：配置缺失时抛 ExportAuthNotReady（全局处理器映射 503），
    而不是让空身份进入审计、也不是抛裸 500。
    """
    operator = request.app.state.export_operator_id
    if not operator:
        raise ExportAuthNotReady(
            "服务端未配置操作人（APP_EXPORT_OPERATOR_ID），拒绝在无身份的情况下写审计"
        )
    return operator


def get_export_operator_resolution(request: Request) -> str:
    """操作人解析来源：env（显式配置）/ fallback_default（本地逃生开关放行的 unconfigured）。"""
    return request.app.state.export_operator_resolution


def get_export_auth_token(request: Request) -> str:
    """导出准入令牌：只留在进程内存，绝不入库、不落日志、不进响应头。"""
    return request.app.state.export_auth_token


def get_export_auth_mode(request: Request) -> str:
    """当前准入模式：token（校验请求出示的令牌）/ disabled（非生产未配置，放行）。"""
    return request.app.state.export_auth_mode


@router.get(
    "/{draft_id}/export.docx",
    response_class=Response,
    summary="导出已生效活动方案为 Word 内部执行版",
    responses={
        200: {"content": {"application/vnd.openxmlformats-officedocument.wordprocessingml.document": {}}},
        400: {"description": "identity 头取值非法（INVALID_IDENTITY_HEADER）"},
        401: {"description": "导出准入失败（EXPORT_TOKEN_INVALID）：没出示令牌 / 方案不对 / 令牌不匹配"},
        404: {"description": "草稿不存在"},
        409: {"description": "草稿未生效（status != effective，409 只由 status 决定）"},
        422: {"description": "draft_id 不是合法 UUID"},
        503: {"description": "服务端身份/准入配置缺失（EXPORT_AUTH_NOT_READY）"},
        500: {"description": "Word 模板缺失（TEMPLATE_MISSING）"},
    },
)
def export_event_plan_docx(
    request: Request,
    draft_id: uuid.UUID = Path(
        ...,
        description="活动方案草稿 ID（UUID 主键；业务编号不再接受）",
    ),
    service: EventPlanExportService = Depends(get_export_service),
    operator: str = Depends(get_export_operator),
    operator_resolution: str = Depends(get_export_operator_resolution),
    auth_token: str = Depends(get_export_auth_token),
    auth_mode: str = Depends(get_export_auth_mode),
) -> Response:
    # 审计只记来源类别，不存地址：回环 / 远端 / 无客户端信息。
    # 分类抽成纯函数 client_scope_of：非 HTTP 上下文（没有 request.client）也不抛异常。
    client_scope = client_scope_of(request)
    # 准入先于一切读写：没出示令牌/令牌不对就在碰库之前 401，绝不写审计行。
    # 出示通道有两条（X-Export-Token 优先、Authorization: Bearer 兼容），由 verify_export_token 统一判定。
    # 令牌只表示「有准入」；identity 头依旧只是格式体检，两者互不替代。
    try:
        auth_mode = verify_export_token(request.headers, auth_token)
    except ExportTokenInvalid as exc:
        raise HTTPException(
            status_code=401,
            detail={
                "code": EXPORT_TOKEN_INVALID_CODE,
                "reason": exc.reason,
            },
        ) from exc
    # 请求自带的 identity 头只做格式体检：值明显非法 -> 400；合法就忽略（身份不来自请求）
    try:
        validate_identity_headers(request.headers)
    except InvalidIdentityHeader as exc:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "INVALID_IDENTITY_HEADER",
                "header": exc.header_name,
                "reason": exc.reason,
            },
        ) from exc
    try:
        # 传参走 ORM 查询条件（参数化），不做 SQL 字符串拼接
        result = service.export(
            draft_id=draft_id,
            operator=operator,
            operator_resolution=operator_resolution,
            client_scope=client_scope,
            auth_mode=auth_mode,
        )
    except DraftNotFoundError as exc:
        raise HTTPException(status_code=404, detail=f"草稿不存在：{exc}") from exc
    except DraftNotEffectiveError as exc:
        raise HTTPException(
            status_code=409,
            detail=f"草稿尚未生效（复核状态：{exc.status}），仅生效草稿可导出",
        ) from exc
    except TemplateMissing as exc:
        # 模板是交付物：缺失时明确报错，绝不静默退回程序化拼版
        raise HTTPException(
            status_code=500,
            detail={"code": "TEMPLATE_MISSING", "message": str(exc)},
        ) from exc

    filename = result.document.file_name
    ascii_name = result.document.ascii_file_name

    return Response(
        content=result.document.content,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={
            "X-Export-Audit-Id": str(result.audit_id),
            "X-Export-Draft-Id": str(result.draft_id),
            # 题面规范名（percent-encoding；HTTP 头必须是 ASCII）：供调用方核对命名规则
            "X-Export-File-Name": quote(filename),
            "X-Export-Operator-Id": operator,
            # 身份来源：env（显式配置）/ fallback_default（仅逃生开关放行的 unconfigured）
            "X-Export-Operator-Resolution": result.operator_resolution,
            "X-Export-Channel": "internal_download",
            # 准入模式：token（本次带了匹配令牌）/ disabled（部署未启用准入，放行）
            # 这里只写模式名，不写令牌、不写令牌长度、不回显调用方给的值
            "X-Export-Auth-Mode": result.auth_mode,
            # 物料行被固定列元组丢弃的键个数（只有数字：键名/值不进响应头，供验收核对 AC3）
            "X-Export-Pruned-Fields": str(result.materials_pruned),
            # 中文名走 filename*（RFC 5987），filename 只放纯 ASCII 兜底名
            "Content-Disposition": content_disposition(ascii_name, filename),
        },
    )
