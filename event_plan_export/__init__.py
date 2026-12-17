"""会员空间平台 · 活动方案导出服务（工单 S5-OPS-013）。

模块分层：
- event_plan_export.api        HTTP 路由（只做参数解析与错误码映射）
- event_plan_export.services   导出业务（取最终稿 -> 渲染 Word -> 写审计）
- event_plan_export.gateway    外部依赖接口桩（S5-GW 模型网关与 AI 复核队列）
- event_plan_export.models     SQLAlchemy 2 业务表
"""
