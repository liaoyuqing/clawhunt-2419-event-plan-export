"""FastAPI 应用装配。

- 依赖注入点：EventPlanExportService 与复核队列客户端都在这里组装，
  生产环境换成真实 S5-GW 客户端时只改这一处。
- 身份：审计 operator 是**每次请求的当前用户**，由 current_user_provider 在请求期
  解析（默认 RequestStateCurrentUserProvider 读鉴权中间件写入的
  request.state.current_user；对接点见 current_user.py 与 README）。
  本模块不读任何 operator 环境变量、没有默认操作人：拿不到当前用户 -> 401
  CURRENT_USER_REQUIRED，不写审计；装配缺失 -> 请求期 503 EXPORT_AUTH_NOT_READY。
- 配置缺失的兜底：准入配置的启动期 SystemExit(2)（进程不进入服务态）；请求期若仍遇
  缺失，ExportAuthNotReady 由全局异常处理器映射成 503，而不是裸 500。
"""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from .api.routes import router as ops_router
from .config import (
    ExportAuthNotReady,
    Settings,
    assert_export_auth_ready,
    export_normalize_enabled,
)
from .current_user import CurrentUserProvider, RequestStateCurrentUserProvider
from .db import Base, ensure_sqlite_dir, make_engine, make_session_factory
from .gateway.review_queue import LocalMirrorReviewQueueClient
from .services.export_service import EventPlanExportService


def create_app(
    settings: Settings | None = None,
    current_user_provider: CurrentUserProvider | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    # 启动期准入复核（**不是**请求路径校验）：生产不允许以 disabled 模式起来。
    # 覆盖「直接构造 Settings(...) 绕过 from_env()」的路径；请求侧的准入失败只在路由里判 401。
    assert_export_auth_ready(settings.export_auth_mode, settings.export_auth_token)
    ensure_sqlite_dir(settings.database_url)
    engine = make_engine(settings.database_url)
    session_factory = make_session_factory(engine)

    if settings.auto_create_tables:
        # 本地跑通用；生产由 Alembic 迁移建表（migrations/ 目录已给出 PG16 版本）。
        from .models import EventPlanDraft, EventPlanExportAudit  # noqa: F401

        Base.metadata.create_all(bind=engine)

    review_client = LocalMirrorReviewQueueClient(session_factory)
    app = FastAPI(
        title="会员空间平台 · 运营辅助服务",
        version="1.1.0",
        description="活动方案导出（工单 S5-OPS-013）：operator 按每次请求的当前用户记录",
    )
    app.state.engine = engine
    app.state.session_factory = session_factory
    #: 当前用户提供方（鉴权工单对接点）：每次请求调用 resolve(request)，不在启动时固化操作人
    app.state.current_user_provider = (
        current_user_provider
        if current_user_provider is not None
        else RequestStateCurrentUserProvider()
    )
    #: 准入令牌只挂在进程内存（空串 = 未启用）；不进日志、不进响应头、不进库
    app.state.export_auth_token = settings.export_auth_token
    #: 准入模式：token（校验请求出示的令牌）/ disabled（非生产未配置，放行）
    app.state.export_auth_mode = settings.export_auth_mode
    app.state.export_normalize = export_normalize_enabled()
    export_service = EventPlanExportService(
        session_factory=session_factory,
        review_client=review_client,
        template_path=settings.template_path or None,
        tz=settings.export_timezone,
    )
    app.state.export_service = export_service

    @app.exception_handler(ExportAuthNotReady)
    def _export_auth_not_ready(request, exc: ExportAuthNotReady) -> JSONResponse:
        """装配缺失的请求期兜底：503 + 可读错误体，不是 500 traceback。"""
        return JSONResponse(
            status_code=503,
            content={
                "code": ExportAuthNotReady.code,
                "message": str(exc),
            },
        )

    @app.get("/healthz", tags=["ops"], summary="存活探针")
    def healthz() -> dict:
        return {
            "status": "ok",
            "identity_source": "current_user_provider",
            "current_user_provider": getattr(
                app.state.current_user_provider, "name", "unset"
            ),
            "signature_required": False,
            # 只报准入模式（token / disabled），绝不回显令牌值；不报任何"进程级操作人"
            "auth_mode": app.state.export_auth_mode,
        }

    app.include_router(ops_router)
    return app


app = create_app()
