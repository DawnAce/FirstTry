from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.models.channel_settlement import SettlementDirection, SettlementType
from app.models.financial_entity import EntityCode


Category = Literal["postal", "retail", "guangzhou", "chengdu"]
SalesMode = Literal["buyout", "consignment"]
Amount = Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=2)]


class BillingPartner(BaseModel):
    partner_id: int
    name: str
    category: Category
    entity_code: EntityCode | None


class BillingScope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    partner_id: int = Field(gt=0)
    category: Category
    period: date
    settlement_type: SalesMode | None = None
    contract_id: int | None = Field(None, gt=0)
    entity_code: EntityCode | None = None


class BillingSource(BaseModel):
    source_key: str
    issue_id: int
    issue_number: int
    publish_date: date
    sub_category: str
    demand_id: int | None
    line_id: int | None
    contract_id: int | None
    return_id: int | None
    event_date: date | None
    source_ids: list[int]
    event_ids: list[int]
    detail_ids: list[int]
    reported: int
    delivered: int | None
    returned: int
    supplement: int
    supplement_shipped: int
    quantity: int | None
    warnings: list[str]
    blocked: str | None


class BillingCandidate(BillingSource):
    allocated: int
    available: int | None
    batch_ids: list[int]


class ExistingSettlement(BaseModel):
    id: int
    system_no: str
    external_no: str | None
    direction: SettlementDirection
    amount_due: Decimal | None
    gross_amount: Decimal | None
    return_deduction_amount: Decimal
    entity_code: EntityCode | None
    contract_id: int | None
    settlement_type: SettlementType | None
    settlement_start_date: date | None
    settlement_end_date: date | None
    return_start_date: date | None
    return_end_date: date | None

    model_config = ConfigDict(from_attributes=True)


class BillingSources(BaseModel):
    period_start: date
    period_end: date
    partner_name: str
    entity_code: EntityCode | None
    rows: list[BillingCandidate]
    existing: list[ExistingSettlement]
    settled_batch_id: int | None
    include_legacy: bool = Field(exclude=True)


class Allocation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_key: str = Field(pattern="^[0-9a-f]{64}$")
    quantity: int = Field(strict=True, ge=-2_147_483_647, le=2_147_483_647)


class BillingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    scope: BillingScope
    lines: list[Allocation] = Field(min_length=1, max_length=1000)
    gross_amount: Amount
    return_deduction_amount: Amount = Decimal("0")
    fee_amount: Amount | None = None
    external_no: str | None = Field(None, max_length=128)
    settlement_id: int | None = Field(None, gt=0)
    fee_settlement_id: int | None = Field(None, gt=0)
    confirmed_legacy: bool = False
    confirmed_existing: bool = False
    reason: str = Field(min_length=1, max_length=500)


class BillingPreview(BaseModel):
    token: str
    period_start: date
    period_end: date
    partner_name: str
    entity_code: EntityCode
    contract_id: int | None
    quantity: int
    amount_due: Decimal
    fee_amount: Decimal | None
    rows: list[BillingCandidate]


class BillingApply(BaseModel):
    request: BillingRequest
    token: str = Field(pattern="^[0-9a-f]{64}$")
    reviewed: bool


class BillingSummary(BaseModel):
    id: int
    category: Category
    partner_name: str
    period_start: date
    period_end: date
    entity_code: EntityCode
    settlement_type: SalesMode | None
    settlement_id: int
    system_no: str
    fee_settlement_id: int | None
    fee_system_no: str | None
    quantity: int
    amount_due: Decimal
    fee_amount: Decimal | None
    created_at: datetime


class BillingHistory(BaseModel):
    total: int
    items: list[BillingSummary]


class BillingLineOut(BaseModel):
    quantity: int
    source: BillingSource
    current: BillingSource | None
    changed: bool


class BillingDetail(BillingSummary):
    reason: str
    operator: str
    external_no: str | None
    gross_amount: Decimal
    return_deduction_amount: Decimal
    lines: list[BillingLineOut]
    new_sources: list[BillingSource]
