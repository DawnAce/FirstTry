"""经营分析为只读查询，期号、月份、年度三种范围互斥。"""
from datetime import date

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.finance_overview import FinanceSummary
from app.schemas.financial_entity import EntityFilter
from app.schemas.operating_circulation import CirculationIssue, OperatingCirculation
from app.schemas.operating_cost import OperatingCost
from app.schemas.operating_finance import OperatingChannel, OperatingFinance


class OperatingFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    issue_id: int | None = Field(None, gt=0)
    month: str | None = Field(None, pattern=r"^[1-9][0-9]{3}-(0[1-9]|1[0-2])$")
    year: int | None = Field(None, ge=1000, le=9999)
    entity_code: EntityFilter | None = None
    channel: OperatingChannel | None = None

    @model_validator(mode="after")
    def one_period(self) -> "OperatingFilters":
        if sum(v is not None for v in (self.issue_id, self.month, self.year)) > 1:
            raise ValueError("请选择刊期、月份或年度其中一项")
        return self


class OperatingReport(BaseModel):
    date_from: date
    date_to: date
    issue_id: int | None
    issue_number: int | None
    circulation: OperatingCirculation
    finance: OperatingFinance
    cost: OperatingCost


class OperatingHome(BaseModel):
    as_of: date
    issue: CirculationIssue | None
    finance: FinanceSummary
    pending_shipping: int
    freight_pending: int
    freight_drafts: int
    freight_month: str | None
