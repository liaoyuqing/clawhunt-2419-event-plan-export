"""虚构演示数据（测试与样例导出共用）。

全部为虚构内容，不含任何真实企业、人员或联系方式。
AI 原稿与最终稿刻意不同：
- AI 原稿 agenda 只有 2 项，最终稿有 5 项 —— 用来证明导出取的是最终稿；
- AI 原稿与最终稿的物料里都带价格字段 —— 用来证明价格字段不会进入导出件。
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

DEMO_ORG_ID = "org_demo_001"
DEMO_SITE_ID = "site_demo_001"
#: 演示数据的 created_by / reviewed_by（种子作者，不是身份凭证；导出身份来自服务端配置）
DEMO_OPERATOR = "ops_2026"
DEMO_TITLE = "会员企业产业对接沙龙"
#: 样例交付物使用的活动标题（题面口径：文件名 = 活动方案_{活动标题}_{yyyyMMdd}.docx）
DEMO_SAMPLE_TITLE = DEMO_TITLE  # 样例与文档/证据用同一标题，保证样例字节与导出字节完全一致

DEMO_EFFECTIVE_AT = datetime(2026, 9, 18, 9, 0, 0, tzinfo=timezone.utc)

#: 固定演示主键：同一份数据每次种子/演示都得到同一个 draft_id，导出字节因此可复现
#: （页脚与审计都写这个 UUID；导出 URL 只接受 UUID，业务编号不再参与寻址）
DEMO_EFFECTIVE_DRAFT_ID = uuid.UUID("6f1c2a9e-8b3d-4c1a-9f2e-7a5d3c1b0e44")
DEMO_IN_REVIEW_DRAFT_ID = uuid.UUID("6f1c2a9e-8b3d-4c1a-9f2e-7a5d3c1b0e45")

#: 草稿业务编号（仅供人工核对/日志对照，不参与导出寻址）
DEMO_EFFECTIVE_DRAFT_CODE = "demo-effective-0001"
DEMO_IN_REVIEW_DRAFT_CODE = "demo-in-review-0001"



def demo_ai_content() -> dict:
    """AI 原稿（模型网关产出），仅留存，不作为导出内容源。"""
    return {
        "basic_info": {
            "theme": "会员企业产业对接沙龙（AI 原稿）",
            "event_date": "2026-09-18",
            "location": "演示场地 A",
            "audience": "演示会员企业代表",
            "scale": "30 人",
            "duration": "120 分钟",
            "organizer": "演示运营组",
        },
        "agenda": [
            {
                "time": "09:00-09:30",
                "segment": "签到",
                "purpose": "AI 原稿占位环节",
                "modality": "签到",
                "owner_role": "演示接待",
            },
            {
                "time": "09:30-10:00",
                "segment": "开场",
                "purpose": "AI 原稿占位环节",
                "modality": "致辞",
                "owner_role": "演示主持",
            },
        ],
        "assignments": [],
        "materials": [],
        "promotion": [],
        "risks": [],
        "pending": [],
    }


def demo_current_content() -> dict:
    """最终稿（人工复核后），导出的唯一内容源。"""
    return {
        "basic_info": {
            "theme": DEMO_TITLE,
            "event_date": "2026-09-18",
            "location": "演示场地 A（虚构）",
            "audience": "演示会员企业代表",
            "scale": "30 人",
            "duration": "120 分钟",
            "organizer": "演示运营组",
        },
        "agenda": [
            {
                "time": "09:00-09:30",
                "segment": "签到与暖场",
                "purpose": "收集到会情况，安排分组",
                "modality": "签到 + 自由交流",
                "owner_role": "演示接待岗",
            },
            {
                "time": "09:30-09:50",
                "segment": "开场致辞",
                "purpose": "说明活动目标与流程",
                "modality": "主题致辞",
                "owner_role": "演示主持岗",
            },
            {
                "time": "09:50-10:40",
                "segment": "产业需求路演",
                "purpose": "会员企业介绍产业方向",
                "modality": "每家 8 分钟路演",
                "owner_role": "演示招商岗",
            },
            {
                "time": "10:40-11:10",
                "segment": "资源对接洽谈",
                "purpose": "按需求标签匹配资源方",
                "modality": "分组洽谈",
                "owner_role": "演示资源对接岗",
            },
            {
                "time": "11:10-11:30",
                "segment": "总结与后续动作",
                "purpose": "确认下一步跟进人与时间",
                "modality": "圆桌总结",
                "owner_role": "演示运营负责人",
            },
        ],
        "assignments": [
            {
                "role": "演示运营负责人",
                "responsibility": "整体统筹、议程确认、风险兜底",
                "contact_window": "活动前 1 小时至活动结束后 1 小时",
            },
            {
                "role": "演示招商岗",
                "responsibility": "路演顺序、演讲材料收集",
                "contact_window": "活动前 2 天至活动开始",
            },
            {
                "role": "演示资源对接岗",
                "responsibility": "需求标签匹配、洽谈分组",
                "contact_window": "活动前 1 天至活动中场",
            },
        ],
        "materials": [
            {
                "name": "签到台指引牌",
                "quantity": "2 块",
                "owner_role": "演示接待岗",
                "unit_price": "虚构占位字段，应被丢弃",
                "单价": "虚构占位字段，应被丢弃",
                "amount": "虚构占位字段，应被丢弃",
                "total_amount": "虚构占位字段，应被丢弃",
            },
            {
                "name": "路演用折叠桌",
                "quantity": "6 张",
                "owner_role": "演示场地岗",
                "unit_price": "虚构占位字段，应被丢弃",
                "单价": "虚构占位字段，应被丢弃",
                "金额": "虚构占位字段，应被丢弃",
                "total_amount": "虚构占位字段，应被丢弃",
            },
            {
                "name": "洽谈桌卡",
                "quantity": "30 份",
                "owner_role": "演示资源对接岗",
                "unit_price": "虚构占位字段，应被丢弃",
                "单价": "虚构占位字段，应被丢弃",
                "amount": "虚构占位字段，应被丢弃",
                "total_amount": "虚构占位字段，应被丢弃",
            },
            {
                "name": "需求标签贴纸",
                "quantity": "4 板",
                "owner_role": "演示招商岗",
                "unit_price": "虚构占位字段，应被丢弃",
                "单价": "虚构占位字段，应被丢弃",
                "金额": "虚构占位字段，应被丢弃",
                "total_amount": "虚构占位字段，应被丢弃",
            },
        ],
        "promotion": [
            {
                "phase": "预热期",
                "action": "会员社群公告与定向邀请",
                "channel": "演示社群 + 演示邮件",
                "timing": "活动前 5 天",
            },
            {
                "phase": "提醒期",
                "action": "议程确认与到场提醒",
                "channel": "演示消息",
                "timing": "活动前 1 天",
            },
            {
                "phase": "会中",
                "action": "现场速记与需求登记",
                "channel": "演示表单",
                "timing": "议程间隙",
            },
            {
                "phase": "会后",
                "action": "会后纪要分发与跟进提醒",
                "channel": "演示邮件",
                "timing": "活动后 1 天",
            },
        ],
        "risks": [
            {
                "risk": "到会人数不足",
                "level": "中",
                "countermeasure": "提前 1 天二次确认并预留补位",
            },
            {
                "risk": "路演超时挤压洽谈环节",
                "level": "中",
                "countermeasure": "主持人硬性控场，超时则调整路演数量",
            },
            {
                "risk": "现场设备异常",
                "level": "低",
                "countermeasure": "准备备用电脑与离线演示稿",
            },
        ],
        "pending": [
            {
                "item": "确认最终路演企业名单",
                "owner_role": "演示招商岗",
                "deadline": "活动前 3 天",
            },
            {
                "item": "确认场地洽谈区布局",
                "owner_role": "演示场地岗",
                "deadline": "活动前 2 天",
            },
            {
                "item": "确认会后纪要模板",
                "owner_role": "演示运营负责人",
                "deadline": "活动后 1 天",
            },
        ],
    }
