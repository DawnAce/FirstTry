"""发行经营统计，单位为份，缺项以刊期、分项或库位计。"""
from datetime import date

from pydantic import BaseModel

from app.schemas.circulation import SceneTotal


class CirculationMetrics(BaseModel):
    demand: int | None
    reported: int
    printed: int | None
    planned: int
    delivered: int
    settlement: int | None
    paid: int
    free: int
    internal: int
    inventory: int
    makeup: int
    pending: int
    excluded: int
    retail_delivered: int
    retail_returns: int
    retail_sales: int
    return_rate: float | None
    unaccounted: int | None
    missing_prints: int
    missing_deliveries: int
    unsettled_rows: int
    channel_alerts: int
    office_balance: int
    zto_balance: int
    inventory_used: int
    missing_openings: int
    zto_planned: int
    zto_shipped: int
    pending_shipping: int
    stopped: int
    deferred: int
    postal_expected: int
    postal_delivered: int | None


class CirculationIssue(CirculationMetrics):
    issue_id: int
    issue_number: int
    publish_date: date
    scenes: list[SceneTotal]


class OperatingCirculation(BaseModel):
    draft_count: int
    totals: CirculationMetrics
    issues: list[CirculationIssue]
    scenes: list[SceneTotal]
