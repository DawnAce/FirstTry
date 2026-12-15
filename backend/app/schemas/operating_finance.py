"""经营分析复用应收应付各项口径，按经营渠道和我方主体分组。"""
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel

from app.models.financial_entity import EntityCode
from app.schemas.finance_overview import FinanceSummary


OperatingChannel = Literal[
    "postal", "retail", "guangzhou", "chengdu", "wechat", "taobao", "youzan", "manual", "zto", "logistics", "other",
]
CHANNEL_LABELS: dict[OperatingChannel, str] = {
    "postal": "北京邮发",
    "retail": "北京报零",
    "guangzhou": "广州日报",
    "chengdu": "成都杂志铺",
    "wechat": "微信小程序",
    "taobao": "淘宝",
    "youzan": "有赞",
    "manual": "线下订单",
    "zto": "中通",
    "logistics": "其他物流",
    "other": "其他来源",
}


class OperatingTotals(FinanceSummary):
    total: int
    order_count: int
    order_receivable: Decimal
    channel_receivable: Decimal


class OperatingGroup(OperatingTotals):
    channel: OperatingChannel
    channel_label: str
    entity_code: EntityCode | None


class MonthlyFinance(OperatingTotals):
    month: str


class OperatingFinance(BaseModel):
    summary: OperatingTotals
    groups: list[OperatingGroup]
    monthly: list[MonthlyFinance]
    unallocated: OperatingTotals
