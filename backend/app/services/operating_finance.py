"""经营财务按财务工作台的单据归属汇总，单期另列有联系但未分摊的整单。"""
from collections import defaultdict
from datetime import date
from decimal import Decimal

import sqlalchemy as sa
from sqlalchemy import and_, case, func, literal, or_, select
from sqlalchemy.orm import Session
from sqlalchemy.sql import ColumnElement, Select, Subquery

from app.models.channel_billing import ChannelBillingBatch, ChannelBillingLine
from app.models.channel_demand import ChannelDemandProfile
from app.models.channel_return_receipt import ChannelReturnReceipt
from app.models.channel_settlement import ChannelSettlement
from app.models.issue import Issue
from app.models.order import Order
from app.models.order_item import OrderItem
from app.models.order_source import OrderSource, OrderSourceLink
from app.models.partner import Partner
from app.models.zto_billing import ZtoBillBatch, ZtoBillLine
from app.schemas.financial_entity import EntityFilter
from app.schemas.operating_finance import (
    CHANNEL_LABELS, MonthlyFinance, OperatingChannel, OperatingFinance, OperatingGroup, OperatingTotals,
)
from app.services.finance_overview_service import ZERO, _positive, _sum, finance_queries
from app.services.order_source_identity import SOURCE_CATALOG, identity_filter
from app.services.zto_freight_service import ZTO_CARRIERS


_INSTITUTIONS = ("postal", "retail", "guangzhou", "chengdu")
_PLATFORMS = {"微信小程序": "wechat", "淘宝": "taobao", "有赞": "youzan"}


def _sales_channel(platform: ColumnElement, store: ColumnElement, *, order: bool) -> ColumnElement:
    rules = [
        (identity_filter(platform, store, rule["platform"], rule["store"]), _PLATFORMS[rule["platform"]])
        for rule in SOURCE_CATALOG if rule["platform"] in _PLATFORMS
    ]
    if order:
        rules.append((and_(Order.entry_method == "manual", func.coalesce(platform, "") == "",
                           func.coalesce(store, "") == ""), "manual"))
    return case(*rules, else_="other")


def _paid_items(issue: Issue) -> tuple[ColumnElement, ColumnElement]:
    """已取消明细、赠期和随赠品不产生付费归属。跨期订阅不能按当期份数分配款项。"""
    item = OrderItem
    valid = and_(item.status == "active", item.billing_type == "paid", item.publication == "cbj")
    single = and_(valid, item.fulfillment_type == "single_issue", item.issue_number == issue.issue_number)
    coverage = and_(
        valid, item.fulfillment_type == "subscription",
        item.coverage_start_date <= issue.publish_date, item.coverage_end_date >= issue.publish_date,
    )
    return or_(single, coverage), or_(single, and_(coverage, item.coverage_start_date == item.coverage_end_date))


def _order_scope(issue: Issue) -> Subquery:
    # 仅有效明细确定涉及哪一期。整单收款含其他已退商品时，不能将全部流水归到剩余明细。
    related, exact = _paid_items(issue)
    return select(
        OrderItem.order_id,
        func.max(case((exact, 0), else_=1)).label("pending"),
    ).where(
        OrderItem.billing_type == "paid",
    ).group_by(OrderItem.order_id).having(func.max(case((related, 1), else_=0)) == 1).subquery()


def _shipping_fees(statement: Select, issue: Issue) -> Select:
    """同一运费原件可按目标分摊。只有已核实且明确到本期的部分进入本期净收。"""
    link = OrderSourceLink
    scope = _order_scope(issue)
    orders = scope.c
    item_related, item_exact = _paid_items(issue)
    by_order = link.order_item_id.is_(None)
    covered = or_(link.delivery_from_issue.is_(None), link.delivery_from_issue <= issue.issue_number)
    related = and_(covered, case((by_order, orders.order_id.is_not(None)), else_=item_related))
    exact = case((by_order, orders.pending == 0), else_=item_exact)
    parts = select(
        link.source_id,
        func.max(case((related, case((exact, 0), else_=1)), else_=0)).label("pending"),
        _sum(link.amount, related).label("cash"),
        _sum(link.refund_amount, related).label("refund"),
    ).outerjoin(scope, orders.order_id == link.order_id).outerjoin(
        OrderItem, and_(OrderItem.id == link.order_item_id, OrderItem.order_id == link.order_id),
    ).where(link.active == 1).group_by(link.source_id).having(func.max(case((related, 1), else_=0)) == 1).subquery()
    fees = statement.subquery()
    row = fees.c
    pending = or_(parts.c.pending == 1, row.net_amount.is_(None))
    refund = case((row.refunded_amount > 0, parts.c.refund), else_=ZERO)
    split = {"cash_amount": parts.c.cash, "refunded_amount": refund, "net_amount": parts.c.cash - refund}
    return select(*[
        case((pending, col), else_=split[col.key]).label(col.key) if col.key in split else col for col in row
    ], case((pending, 1), else_=0).label("allocation_pending")).join(parts, parts.c.source_id == row.source_id)


def _zto_scope(issue: Issue, dialect: str) -> Subquery:
    """按开票刊物检查整张应付的全部有效行，同月另一刊不参与本单判断。"""
    from app.services.operating_cost import zto_issue_lines

    matches = zto_issue_lines(issue.issue_number, dialect).subquery()
    batch, line = ZtoBillBatch, ZtoBillLine
    settlement = case((line.publication == "cbj", batch.cbj_settlement_id), else_=batch.bs_settlement_id)
    pending = or_(matches.c.line_id.is_(None), matches.c.shared == 1, line.final_amount.is_(None))
    return select(
        settlement.label("settlement_id"), func.max(case((pending, 1), else_=0)).label("pending"),
        func.round(func.sum(line.final_amount), 2).label("amount"),
    ).select_from(batch).join(
        line, and_(line.batch_id == batch.id, line.revision == batch.revision),
    ).outerjoin(matches, matches.c.line_id == line.id).where(
        batch.status == "confirmed", line.publication.in_(("cbj", "bs")), settlement.is_not(None),
    ).group_by(
        batch.id, batch.cbj_settlement_id, batch.bs_settlement_id, line.publication,
    ).having(func.count(matches.c.line_id) > 0).subquery()


def _agency(statement: Select, issue: Issue | None, dialect: str, *, receipt: bool) -> Select:
    # 渠道收款和广州上摊分别关联同一批次，来源按批归并后再与财务单据连接。
    batch, line = ChannelBillingBatch, ChannelBillingLine
    settlement, profile = ChannelSettlement, ChannelDemandProfile
    zto = ZtoBillBatch
    linked_zto = select(zto.id).where(
        zto.status == "confirmed",
        or_(zto.cbj_settlement_id == settlement.id, zto.bs_settlement_id == settlement.id),
    ).exists()
    logistics = Partner.partner_type == "logistics"
    known_zto = func.lower(Partner.name).in_(sorted(ZTO_CARRIERS | {"中通快递股份有限公司"}))
    channel = case(
        (linked_zto, "zto"), (batch.category.in_(_INSTITUTIONS), batch.category),
        (profile.category.in_(_INSTITUTIONS), profile.category),
        (and_(logistics, known_zto), "zto"), (logistics, "logistics"), else_="other",
    )
    statement = statement.outerjoin(
        batch, or_(batch.settlement_id == settlement.id, batch.fee_settlement_id == settlement.id),
    ).outerjoin(profile, profile.partner_id == Partner.id).add_columns(channel.label("channel"))
    if issue is None:
        return statement.add_columns(literal(0).label("allocation_pending"))

    linked = select(
        line.batch_id, func.count(sa.distinct(line.issue_id)).label("issues"),
    ).group_by(line.batch_id).having(func.max(case((line.issue_id == issue.id, 1), else_=0)) == 1).subquery()
    statement = statement.outerjoin(linked, linked.c.batch_id == batch.id)
    doc = ChannelReturnReceipt if receipt else settlement
    covers = and_(doc.return_start_date <= issue.publish_date, doc.return_end_date >= issue.publish_date)
    if not receipt:
        covers = or_(covers, and_(
            settlement.settlement_start_date <= issue.publish_date, settlement.settlement_end_date >= issue.publish_date,
        ))
    # 未关联来源的手工单据仅以覆盖日期提示核对，不能据此认领整笔。
    manual = and_(batch.id.is_(None), profile.category.in_(_INSTITUTIONS), covers)
    relevant = or_(linked.c.batch_id.is_not(None), manual)
    assigned = linked.c.issues == 1
    if not receipt:
        shipping = _zto_scope(issue, dialect)
        statement = statement.outerjoin(shipping, shipping.c.settlement_id == settlement.id)
        relevant = or_(relevant, shipping.c.settlement_id.is_not(None))
        assigned = or_(assigned, and_(shipping.c.pending == 0, shipping.c.amount == settlement.amount_due))
    return statement.where(relevant).add_columns(case((assigned, 0), else_=1).label("allocation_pending"))


def attributed_documents(db: Session, statements: dict[str, Select], issue: Issue | None) -> dict[str, Select]:
    """为财务工作台单据补齐经营渠道和期数关系，一个来源最多产生一行。"""
    result = {}
    for kind, statement in statements.items():
        if kind in ("settlement", "channel_return"):
            result[kind] = _agency(statement, issue, db.get_bind().dialect.name, receipt=kind == "channel_return")
            continue
        if kind == "order":
            channel = _sales_channel(Order.source_platform, Order.source_store, order=True)
        else:
            channel = _sales_channel(OrderSource.platform, OrderSource.store, order=False)
        statement = statement.add_columns(channel.label("channel"))
        if issue is None:
            result[kind] = statement.add_columns(literal(0).label("allocation_pending"))
        elif kind == "order":
            orders = _order_scope(issue)
            result[kind] = statement.join(orders, orders.c.order_id == Order.id).add_columns(
                orders.c.pending.label("allocation_pending"),
            )
        else:
            result[kind] = _shipping_fees(statement, issue)
    return result


def _empty() -> dict[str, Decimal | int]:
    return {
        name: 0 if field.annotation is int else Decimal("0.00")
        for name, field in OperatingTotals.model_fields.items()
    }


def operating_finance(
    db: Session, *, date_from: date, date_to: date, issue: Issue | None = None,
    entity_code: EntityFilter | None = None, channel: OperatingChannel | None = None,
) -> OperatingFinance:
    """月年按单据业务日汇总，单期按原始关联跨月追溯；不按数量猜测金额。"""
    entries, totals, _ = finance_queries(
        db, entity_code=entity_code, channel=channel, issue=issue, allocation_pending=None,
        kind=None, task=None, q="", date_from=None if issue else date_from, date_to=None if issue else date_to,
    )
    row = entries.c
    annual = not issue and date_from == date(date_from.year, 1, 1) and date_to == date(date_from.year, 12, 31)
    dimensions = [row.channel, row.entity_code, row.allocation_pending]
    if annual:
        dimensions.append(sa.extract("month", row.business_date).label("month"))
    positive = _positive(row.amount_due)
    statement = totals.add_columns(
        *dimensions, func.count(case((row.kind == "order", 1))).label("order_count"),
        _sum(positive, row.kind == "order").label("order_receivable"),
        _sum(positive, and_(row.kind == "settlement", row.direction == "receivable")).label("channel_receivable"),
    ).group_by(*dimensions)

    # 一次 SQL 只取月份 × 经营渠道 × 主体的聚合行，避免多次扫描同一批单据。
    summary, unallocated = _empty(), _empty()
    groups = defaultdict(_empty)
    months = {i: _empty() for i in range(1, 13)} if annual else {}
    for part in db.execute(statement).mappings():
        if part["allocation_pending"]:
            targets = [unallocated]
        else:
            targets = [summary, groups[(part["channel"], part["entity_code"])]]
            if annual:
                targets.append(months[part["month"]])
        for target in targets:
            for key in target:
                target[key] += part[key]
    return OperatingFinance(
        summary=OperatingTotals(**summary), unallocated=OperatingTotals(**unallocated),
        groups=[OperatingGroup(channel=code, channel_label=CHANNEL_LABELS[code], entity_code=entity, **values)
                for (code, entity), values in sorted(groups.items(), key=lambda pair: (pair[0][0], pair[0][1] or ""))],
        monthly=[MonthlyFinance(month=f"{date_from.year:04d}-{month:02d}", **values) for month, values in months.items()],
    )
