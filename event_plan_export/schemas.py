"""最终稿内容的数据结构（pydantic v2）。

说明：
- 除 MaterialItem / BasicInfo 外所有模型 extra="ignore"；两者保留多余键只为计数留痕，
  渲染层按 MATERIAL_COLUMNS / BASIC_COLUMNS 白名单取值，导出结果不可能出现价格类列。
- 键名允许中文：字段用 AliasChoices 同时接受英文键与中文键（议程/时间/单价…），
  与渲染层 _norm_keys 的 KEY_ALIASES 表同一套口径。
- 字段一律用字符串承载展示值；本单不存任何金额。
"""
from __future__ import annotations

from pydantic import AliasChoices, BaseModel, ConfigDict, Field


class BasicInfo(BaseModel):
    #: 与 MaterialItem 同理：多余键照收只为留痕，渲染层按 BASIC_COLUMNS 白名单取值，
    #: 票据外的价格类键（unit_price/total_amount/底价…）连取值机会都没有。
    model_config = ConfigDict(extra="allow", populate_by_name=True)

    theme: str = Field("", validation_alias=AliasChoices("theme", "主题", "活动主题"))
    event_date: str = ""
    location: str = ""
    audience: str = ""
    scale: str = ""
    duration: str = ""
    organizer: str = ""


class AgendaItem(BaseModel):
    #: 键名可能是中文（草稿由人工填写）：中文键经 AliasChoices 直接落到英文字段。
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    time: str = Field("", validation_alias=AliasChoices("time", "时间"))
    segment: str = Field("", validation_alias=AliasChoices("segment", "环节"))
    purpose: str = Field("", validation_alias=AliasChoices("purpose", "目的"))
    #: 字段名用 modality 而不是 format：内部键名避开 Python 内置名，减少阅读混淆
    modality: str = Field("", validation_alias=AliasChoices("modality", "format", "形式"))
    owner_role: str = Field("", validation_alias=AliasChoices("owner_role", "负责角色", "负责人"))


class AssignmentItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    role: str = ""
    responsibility: str = ""
    contact_window: str = ""


class MaterialItem(BaseModel):
    #: 物料条目保留多余键（extra=allow）：渲染层只按 MATERIAL_COLUMNS 白名单取值，
    #: 多余键（price/total_amount/价格…）连取值机会都没有，只用于「挡掉了几个键」的计数留痕。
    model_config = ConfigDict(extra="allow", populate_by_name=True)

    name: str = Field("", validation_alias=AliasChoices("name", "名称"))
    quantity: str = Field("", validation_alias=AliasChoices("quantity", "数量"))
    owner_role: str = Field("", validation_alias=AliasChoices("owner_role", "负责角色", "负责人"))
    # 价格类字段即使出现在草稿 JSON 里也照收，再由渲染层白名单丢弃并计数（AC3）
    price: str = Field("", validation_alias=AliasChoices("price", "价格", "报价"))
    unit_price: str = Field("", validation_alias=AliasChoices("unit_price", "单价"))
    amount: str = Field("", validation_alias=AliasChoices("amount", "金额"))
    total_amount: str = Field("", validation_alias=AliasChoices("total_amount", "总价"))
    floor_price: str = Field("", validation_alias=AliasChoices("floor_price", "底价"))
    discount: str = Field("", validation_alias=AliasChoices("discount", "让利"))


class PromotionBeat(BaseModel):
    model_config = ConfigDict(extra="ignore")

    phase: str = ""
    action: str = ""
    channel: str = ""
    timing: str = ""


class RiskItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    risk: str = ""
    level: str = ""
    countermeasure: str = ""


class PendingItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    item: str = ""
    owner_role: str = ""
    deadline: str = ""


class EventPlanContent(BaseModel):
    """最终稿（current_content）的完整结构。"""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    basic_info: BasicInfo = Field(default_factory=BasicInfo, validation_alias=AliasChoices("basic_info", "基本信息"))
    agenda: list[AgendaItem] = Field(default_factory=list, validation_alias=AliasChoices("agenda", "议程"))
    assignments: list[AssignmentItem] = Field(
        default_factory=list, validation_alias=AliasChoices("assignments", "roles", "分工")
    )
    materials: list[MaterialItem] = Field(default_factory=list, validation_alias=AliasChoices("materials", "物料"))
    promotion: list[PromotionBeat] = Field(
        default_factory=list, validation_alias=AliasChoices("promotion", "promotion_plan", "宣传")
    )
    risks: list[RiskItem] = Field(default_factory=list, validation_alias=AliasChoices("risks", "风险"))
    pending: list[PendingItem] = Field(default_factory=list)