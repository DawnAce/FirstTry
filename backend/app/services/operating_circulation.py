"""按出版日汇总已经确认的经营报刊期。交付、退报与库存归属原刊期。"""
from collections import Counter
from collections.abc import Iterable
from datetime import date

from sqlalchemy.orm import Session

from app.models import Issue, IssueStatus
from app.schemas.circulation import SceneTotal
from app.schemas.operating_circulation import CirculationIssue, CirculationMetrics, OperatingCirculation
from app.services.circulation_service import SCENES, CirculationProjection, iter_circulation


def _issue_metrics(projection: CirculationProjection) -> CirculationIssue:
    summary = projection.summary
    groups: Counter[str] = Counter()
    for total in summary.totals:
        groups[total.group] += total.quantity
    balances = {row.warehouse: row.balance for row in summary.balances}
    # 邮发分项在单期工作台合并展示，但漏登其中一项交付也要提示。
    missing_channels = sum(row.quantity > 0 and row.delivered_quantity is None for row in projection.channels)
    missing_direct = sum(row.action == "deliver" and row.quantity is None for row in summary.rows)
    return CirculationIssue(
        issue_id=summary.issue_id, issue_number=summary.issue_number, publish_date=summary.publish_date,
        demand=summary.demand, reported=summary.reported, printed=summary.printing.quantity,
        planned=summary.planned, delivered=summary.delivered, settlement=summary.settlement,
        paid=groups["付费发行"], free=groups["免费发行"], internal=groups["内部使用"],
        inventory=groups["库存留存"], makeup=groups["单列补发"], pending=groups["待核对"],
        excluded=sum(row.excluded for row in summary.rows),
        retail_delivered=summary.retail_delivered, retail_returns=summary.retail_returns,
        retail_sales=summary.retail_sales, return_rate=summary.return_rate, unaccounted=summary.unaccounted,
        missing_prints=int(summary.printing.quantity is None), missing_deliveries=missing_channels + missing_direct,
        unsettled_rows=summary.unsettled_rows, channel_alerts=summary.channel_alerts,
        office_balance=balances["office"], zto_balance=balances["zto"],
        inventory_used=sum(b.issued + b.lost + b.makeup for b in summary.balances),
        missing_openings=sum(b.opening is None and not b.stocktaken for b in summary.balances),
        zto_planned=summary.zto_planned, zto_shipped=summary.zto_shipped,
        pending_shipping=sum(max(d.quantity - d.handled_quantity, 0) for d in projection.details),
        stopped=summary.stopped, deferred=summary.deferred, postal_expected=summary.postal_expected,
        postal_delivered=summary.postal_delivered, scenes=summary.totals,
    )


def _quantity(values: Iterable[int | None], *, require_all: bool = False) -> int | None:
    """实印、需求和印数差额缺一期即待核。渠道结算和邮发交付按已知凭证小计。"""
    total = None
    for value in values:
        if value is None:
            if require_all:
                return None
        else:
            total = (total or 0) + value
    return total


def _totals(rows: list[CirculationIssue]) -> CirculationMetrics:
    gross = sum(row.retail_delivered for row in rows)
    returned = sum(row.retail_returns for row in rows)
    return CirculationMetrics(
        demand=_quantity((row.demand for row in rows), require_all=True),
        reported=sum(row.reported for row in rows),
        printed=_quantity((row.printed for row in rows), require_all=True),
        planned=sum(row.planned for row in rows),
        delivered=sum(row.delivered for row in rows),
        settlement=_quantity(row.settlement for row in rows),
        paid=sum(row.paid for row in rows),
        free=sum(row.free for row in rows),
        internal=sum(row.internal for row in rows),
        inventory=sum(row.inventory for row in rows),
        makeup=sum(row.makeup for row in rows),
        pending=sum(row.pending for row in rows),
        excluded=sum(row.excluded for row in rows),
        retail_delivered=gross, retail_returns=returned, retail_sales=gross - returned,
        return_rate=round(returned * 100 / gross, 2) if gross else None,
        unaccounted=_quantity((row.unaccounted for row in rows), require_all=True),
        missing_prints=sum(row.missing_prints for row in rows),
        missing_deliveries=sum(row.missing_deliveries for row in rows),
        unsettled_rows=sum(row.unsettled_rows for row in rows),
        channel_alerts=sum(row.channel_alerts for row in rows),
        office_balance=sum(row.office_balance for row in rows),
        zto_balance=sum(row.zto_balance for row in rows),
        inventory_used=sum(row.inventory_used for row in rows),
        missing_openings=sum(row.missing_openings for row in rows),
        zto_planned=sum(row.zto_planned for row in rows),
        zto_shipped=sum(row.zto_shipped for row in rows),
        pending_shipping=sum(row.pending_shipping for row in rows),
        stopped=sum(row.stopped for row in rows),
        deferred=sum(row.deferred for row in rows),
        postal_expected=sum(row.postal_expected for row in rows),
        postal_delivered=_quantity(row.postal_delivered for row in rows),
    )


def get_operating_circulation(
    db: Session, start: date, end: date, *, issue_number: int | None = None,
) -> OperatingCirculation:
    query = db.query(Issue).filter(Issue.publish_date.between(start, end))
    if issue_number is not None:
        query = query.filter(Issue.issue_number == issue_number)
    issues = query.order_by(Issue.publish_date, Issue.issue_number).all()
    confirmed = [issue for issue in issues if issue.status in (IssueStatus.confirmed, IssueStatus.exported)]
    rows = [_issue_metrics(projection) for projection in iter_circulation(db, confirmed)]
    amounts: Counter[str] = Counter()
    for row in rows:
        for scene in row.scenes:
            amounts[scene.scene] += scene.quantity
    scenes = [
        SceneTotal(scene=key, label=label, group=group, quantity=amounts[key])
        for key, (group, label) in SCENES.items()
    ]
    return OperatingCirculation(
        draft_count=len(issues) - len(confirmed), totals=_totals(rows), issues=rows, scenes=scenes,
    )
