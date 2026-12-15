from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


DeliveryAction = Literal[
    "deliver", "link", "dispatch", "return", "billable_addition", "replacement",
    "reduction", "supplement", "settlement", "void",
]


class DeliveryRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    row_key: str = Field(min_length=1, max_length=180)
    action: DeliveryAction
    event_date: date
    quantity: int | None = Field(None, ge=-10_000_000, le=10_000_000, strict=True)
    reference: str = Field(default="", max_length=100)
    reason: str = Field(min_length=1, max_length=500)
    shipping_detail_id: int | None = Field(None, gt=0)
    related_id: int | None = Field(None, gt=0)


class DeliveryApply(BaseModel):
    request: DeliveryRequest
    token: str = Field(pattern="^[0-9a-f]{64}$")


class DeliveryEventOut(BaseModel):
    id: int
    action: DeliveryAction
    quantity: int
    event_date: date
    reference: str
    reason: str
    related_id: int | None = None
    shipping_detail_id: int | None = None
    combined_id: int | None = None
    voided: bool = False
    pending: int = 0

    model_config = ConfigDict(from_attributes=True)


class ChannelDeliveryRow(BaseModel):
    row_key: str
    category: str
    sub_category: str
    display_name: str
    demand_id: int | None = None
    line_id: int | None = None
    transport: Literal["channel", "zto", "pending"]
    destination: str
    quantity: int
    planned_quantity: int | None = None
    delivered_quantity: int | None = None
    is_retail: bool
    return_quantity: int = 0
    settlement_quantity: int | None = None
    supplement_quantity: int = 0
    supplement_shipped_quantity: int = 0
    shipping_detail_ids: list[int] = Field(default_factory=list)
    source_item_ids: list[int] = Field(default_factory=list)
    events: list[DeliveryEventOut] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    # 数量差异可说明后结算，来源和凭证冲突须先核实。
    unresolved_source: bool = Field(default=False, exclude=True)
    actions: list[DeliveryAction] = Field(default_factory=list)


class DeliveryCandidate(BaseModel):
    id: int
    label: str
    quantity: int


class ChannelDeliveryOut(BaseModel):
    issue_number: int
    publish_date: date
    confirmed: bool
    rows: list[ChannelDeliveryRow]
    candidates: list[DeliveryCandidate]


class DeliveryPreview(BaseModel):
    token: str
    impact: str
    quantity: int


class DeliveryResult(BaseModel):
    event_id: int
