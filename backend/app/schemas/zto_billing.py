"""中通月结的查询、人工处理与锁定凭据。"""
from datetime import datetime
from decimal import Decimal
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.services.issue_label import is_valid_issue_label
from app.services.zto_bill_parser import Publication
from app.services.zto_freight_service import FreightLine

Month = Annotated[str, Field(pattern=r"^[1-9][0-9]{3}-(0[1-9]|1[0-2])$")]
CostPublication = Literal["cbj", "bs", "mixed"]
Money = Annotated[Decimal, Field(max_digits=12, decimal_places=2, allow_inf_nan=False)]
LineStatus = Literal["normal", "pending", "reviewed"]


class Filters(BaseModel):
    status: Literal["all", "normal", "pending", "reviewed"] = "all"
    tracking_no: str | None = Field(None, max_length=100)
    publication: Publication | None = None
    page: int = Field(1, ge=1)
    page_size: int = Field(30, ge=1, le=100)


class WeightKey(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, from_attributes=True)

    publication: Publication
    issue_no: str = Field(max_length=32)

    @model_validator(mode="after")
    def valid_issue(self) -> "WeightKey":
        if self.publication == "cbj" and not re.fullmatch(r"[1-9][0-9]{0,9}", self.issue_no):
            raise ValueError("经营报请填写正整数期号")
        if self.publication == "bs" and not is_valid_issue_label(self.issue_no):
            raise ValueError("商学院请填写 YYYY-MM 或 YYYY-MM~MM 格式的刊期")
        return self


class Weight(WeightKey):
    version: int
    unit_weight_g: Decimal | None


class WeightUpdate(WeightKey):
    version: int = Field(ge=0)
    unit_weight_g: Money = Field(gt=0)


class Version(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    version: int = Field(ge=1)


class Resolution(BaseModel):
    decision: Literal["accept", "adjust", "deduct"]
    amount: Money
    publication: Publication
    cost_publication: CostPublication
    reason: str = Field(min_length=1, max_length=500)


class ReviewRequest(Version, Resolution):
    pass


class Review(Resolution):
    reviewer: str
    reviewed_at: datetime


class ConfirmRequest(Version):
    warning_reason: str | None = Field(None, min_length=1, max_length=500)
    cbj_settlement_id: int | None = Field(None, gt=0)
    bs_settlement_id: int | None = Field(None, gt=0)


class Line(FreightLine):
    id: int
    status: LineStatus
    review: Review | None
    final_amount: Decimal | None


class Batch(BaseModel):
    id: int
    month: Month
    version: int
    partner_id: int
    partner_name: str
    status: Literal["draft", "confirmed"]
    files: list[str]
    warnings: list[str]
    warning_reason: str | None
    total: int
    pending: int
    reviewed: int
    original_amount: Decimal
    calculated_amount: Decimal
    expected_amount: Decimal
    exempt_amount: Decimal
    final_amount: Decimal
    cbj_amount: Decimal
    bs_amount: Decimal
    cbj_cost: Decimal
    bs_cost: Decimal
    mixed_cost: Decimal
    cbj_settlement_id: int | None
    bs_settlement_id: int | None
    confirmed_at: datetime | None


class LogisticsPartner(BaseModel):
    id: int
    name: str


class ExistingSettlement(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    system_no: str
    amount_due: Decimal | None


class BillingPage(BaseModel):
    partners: list[LogisticsPartner]
    batch: Batch | None
    total: int
    rows: list[Line]
    weights: list[Weight]
    existing: list[ExistingSettlement]
