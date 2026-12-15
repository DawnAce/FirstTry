from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.issue_inventory import WarehouseBalance


Copies = Annotated[int, Field(strict=True, ge=0, le=100_000_000)]


class CirculationInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    key: str = Field(min_length=1, max_length=200)
    token: str = Field(pattern="^[a-f0-9]{64}$")
    reason: str = Field(min_length=1, max_length=500)
    quantity: Copies | None = None
    allocations: dict[str, Copies] = Field(default_factory=dict, max_length=16)


class CirculationItem(BaseModel):
    key: str
    title: str
    basis: str
    action: Literal["print", "demand", "deliver", "classify", "explain"] | None = None
    planned: int | None = None
    quantity: int | None = None
    excluded: int = 0
    allocations: dict[str, int] = Field(default_factory=dict)
    order_id: int | None = None
    demand_id: int | None = None
    token: str = ""
    reason: str | None = None
    operator: str | None = None
    recorded_at: datetime | None = None
    stale: bool = False


class ReportLine(BaseModel):
    key: str
    title: str
    destination: str
    demand: int | None
    reported: int
    source: str
    review: CirculationItem | None = None


class SceneTotal(BaseModel):
    scene: str
    label: str
    group: str
    quantity: int


class CirculationOut(BaseModel):
    issue_id: int
    issue_number: int
    publish_date: date
    draft: bool
    demand: int | None
    reported: int
    printing: CirculationItem
    planned: int
    delivered: int
    unaccounted: int | None
    settlement: int | None
    unsettled_rows: int
    zto_reported: int
    zto_planned: int
    zto_shipped: int
    stopped: int
    deferred: int
    postal_expected: int
    postal_delivered: int | None
    retail_delivered: int
    retail_returns: int
    retail_sales: int
    return_rate: float | None
    supplement: int
    supplement_shipped: int
    channel_alerts: int
    balances: list[WarehouseBalance]
    report_lines: list[ReportLine]
    totals: list[SceneTotal]
    rows: list[CirculationItem]
    reconciliation: CirculationItem
