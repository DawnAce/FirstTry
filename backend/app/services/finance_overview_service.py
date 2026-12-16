"""应收应付按业务单据汇总。款项只读已同步的累计额，不把流水或附件再次加到单据上。"""
from datetime import date
from decimal import Decimal

import sqlalchemy as sa
from sqlalchemy import and_, case, func, literal, or_, select
from sqlalchemy.orm import Session, aliased
from sqlalchemy.sql import ColumnElement, Select, Subquery

from app.models.channel_return_receipt import ChannelReturnReceipt
from app.models.channel_settlement import ChannelSettlement
from app.models.invoice import Invoice, InvoiceType
from app.models.issue import Issue
from app.models.order import Order, OrderCommercialStatus, OrderStatus
from app.models.order_source import OrderSource, OrderSourceLink
from app.models.partner import Partner
from app.models.settlement_ledger import SettlementLedgerEntry
from app.schemas.finance_overview import FinanceKind, FinanceOverviewOut, FinanceRow, FinanceSummary, FinanceTask
from app.schemas.financial_entity import EntityFilter
from app.schemas.operating_finance import OperatingChannel
from app.services.financial_entity_service import order_entity
from app.services.order_source_finance_service import REFUND_STATUSES
from app.services.order_source_identity import SOURCE_CATALOG, identity_filter

MONEY = sa.Numeric(18, 2)
ZERO = literal(Decimal("0.00"), MONEY)


def _positive(amount: ColumnElement) -> ColumnElement:
    return case((amount > 0, amount), else_=ZERO)


def _matches(q: str, *columns: ColumnElement) -> ColumnElement:
    return or_(*(func.lower(column).contains(q.lower(), autoescape=True) for column in columns))


def _same_origin(
    platform: ColumnElement, store: ColumnElement, other_platform: ColumnElement, other_store: ColumnElement,
) -> ColumnElement:
    """同号时再核对标准平台和店铺，兼容旧别名及未填销售来源的订单。"""
    matches = []
    for rule in SOURCE_CATALOG:
        name, shop = rule["platform"], rule["store"]
        matches.append(and_(
            identity_filter(platform, store, name, shop),
            identity_filter(other_platform, other_store, name, shop),
        ))
    return or_(
        *matches,
        and_(platform == other_platform, func.coalesce(store, "") == func.coalesce(other_store, "")),
        and_(platform.is_(None), func.coalesce(store, "") == ""),
        and_(other_platform.is_(None), func.coalesce(other_store, "") == ""),
    )


def _orders(q: str) -> Select:
    # 与 summarize_order_invoices 逐单对账，兼容未存金额的历史正票和红票。
    normal = Invoice.invoice_type == InvoiceType.normal
    red = Invoice.invoice_type == InvoiceType.red_reversal
    invoices = select(
        Invoice.order_id,
        func.count(case((normal, 1))).label("normal_count"),
        func.max(case((normal & Invoice.amount.is_(None), 1), else_=0)).label("unknown_normal"),
        func.max(case((red & Invoice.amount.is_(None), 1), else_=0)).label("unknown_red"),
        func.sum(case((normal, Invoice.amount), else_=ZERO)).label("issued"),
        func.sum(case((red, func.abs(Invoice.amount)), else_=ZERO)).label("reversed"),
    ).group_by(Invoice.order_id).subquery()
    inv = invoices.c
    voided = Order.status == OrderStatus.void
    cancelled_or_refunded = Order.commercial_status.in_([
        OrderCommercialStatus.cancelled, OrderCommercialStatus.refunded,
    ])
    closed = or_(voided, cancelled_or_refunded)
    limit = case((closed, ZERO), else_=_positive(Order.total_amount - Order.refunded_amount))
    issued = func.coalesce(inv.issued, ZERO)
    # SQLite 的分次冲红汇总可能产生浮点尾差，先按分取整再判断正负。
    net_invoiced = func.round(issued - func.coalesce(inv.reversed, ZERO), 2, type_=MONEY)
    balance = func.round(limit - net_invoiced, 2, type_=MONEY)
    invoice_balance = case(
        (or_(inv.unknown_normal == 1, inv.unknown_red == 1, net_invoiced < 0), ZERO),
        (or_(Order.invoice_required, inv.order_id.is_not(None)), _positive(balance)),
        else_=ZERO,
    )
    excess = case(
        (inv.unknown_normal == 1, func.round(Order.refunded_amount - inv.reversed, 2, type_=MONEY)),
        else_=-balance,
    )
    reversal_balance = case(
        (and_(inv.normal_count > 0, Order.refunded_amount > 0, inv.unknown_red == 0),
         _positive(excess)),
        else_=ZERO,
    )
    net = Order.paid_amount - Order.refunded_amount
    # 作废只停履约，账上实收及已退仍保留。同一来源重建时优先核对旧单，避免重复计款。
    other = aliased(Order)
    conflicting_order = select(other.id).where(
        other.id != Order.id, other.external_order_no == Order.external_order_no,
        or_(other.paid_amount > 0, other.refunded_amount > 0),
        _same_origin(Order.source_platform, Order.source_store, other.source_platform, other.source_store),
    ).exists()
    review = case(
        (net < 0, "退款超过实收"),
        (and_(cancelled_or_refunded, net != 0), "已取消或全退，收退款金额不一致"),
        (and_(Order.commercial_status == OrderCommercialStatus.partial_refund,
              or_(Order.refunded_amount == 0, net == 0)), "部分退款金额待核对"),
        (and_(voided, Order.external_order_no != "", conflicting_order), "同号订单存在，核对作废单是否重复计款"),
    )
    statement = select(
        literal("order").label("kind"), Order.id.label("source_id"), Order.order_code.label("document_no"),
        Order.external_order_no.label("external_no"), Order.payer_name.label("counterparty"),
        Order.entity_code, Order.order_date.label("business_date"), literal(None).label("period"),
        literal(None).label("related_settlement_id"), voided.label("order_voided"),
        sa.cast(Order.commercial_status, sa.String(32)).label("commercial_status"),
        literal("receivable").label("direction"),
        case((closed, ZERO), else_=Order.total_amount).label("amount_due"),
        Order.paid_amount.label("cash_amount"), Order.refunded_amount,
        case((review.is_(None), net)).label("net_amount"),
        case(
            (reversal_balance > 0, "needs_red_reversal"), (invoice_balance > 0, "pending"),
            (inv.normal_count > 0, "issued"), else_="not_required",
        ).label("invoice_state"),
        invoice_balance.label("invoice_balance"), reversal_balance.label("reversal_balance"),
        review.label("review_reason"),
    ).outerjoin(invoices, inv.order_id == Order.id).where(
        or_(Order.status == OrderStatus.active, and_(voided, or_(Order.paid_amount > 0, Order.refunded_amount > 0))),
    )
    if q:
        statement = statement.where(or_(
            _matches(q, Order.order_code, Order.external_order_no, Order.payer_name, Order.invoice_title),
            select(Invoice.id).where(
                Invoice.order_id == Order.id, _matches(q, Invoice.invoice_no, Invoice.buyer_title),
            ).exists(),
        ))
    return statement


def _settlements(q: str) -> Select:
    s = ChannelSettlement
    paid = func.coalesce(s.paid_amount, ZERO)
    # 未开票的 invoice_amount 是申请预估额。历史已开票待补全时不生成第二张票的待办。
    issued = or_(s.invoice_status == "issued", s.invoice_received)
    incomplete = and_(issued, or_(
        s.invoice_date.is_(None), s.invoice_amount.is_(None), s.invoice_amount != s.amount_due,
        s.amount_due <= 0,
    ))
    statement = select(
        literal("settlement").label("kind"), s.id.label("source_id"), s.system_no.label("document_no"),
        func.coalesce(s.external_no, s.settlement_no).label("external_no"), Partner.name.label("counterparty"),
        s.entity_code, s.settlement_end_date.label("business_date"), s.period,
        literal(None).label("related_settlement_id"), literal(False).label("order_voided"),
        literal(None).label("commercial_status"), sa.cast(s.direction, sa.String(16)).label("direction"),
        s.amount_due, paid.label("cash_amount"), ZERO.label("refunded_amount"), paid.label("net_amount"),
        case(
            (or_(s.amount_due.is_(None), incomplete), "review"), (issued, "issued"),
            (s.amount_due > 0, "pending"), else_="not_required",
        ).label("invoice_state"),
        case((and_(~issued, s.amount_due > 0), s.amount_due), else_=ZERO).label("invoice_balance"),
        ZERO.label("reversal_balance"),
        case(
            (s.amount_due.is_(None), "待补应结金额"),
            (incomplete, "已登记发票日期或金额待核对"),
            (paid > _positive(s.amount_due), "收付款超过应结金额"),
        ).label("review_reason"),
    ).join(Partner, s.partner_id == Partner.id)
    if q:
        ledger = SettlementLedgerEntry
        statement = statement.where(or_(
            _matches(q, s.system_no, s.external_no, s.settlement_no, s.period, Partner.name,
                     s.invoice_no, s.invoice_title),
            select(ledger.id).where(
                ledger.settlement_id == s.id, ledger.voided_at.is_(None), _matches(q, ledger.reference),
            ).exists(),
        ))
    return statement


def _returns(q: str) -> Select:
    receipt = ChannelReturnReceipt
    statement = select(
        literal("channel_return").label("kind"), receipt.id.label("source_id"),
        receipt.reference_no.label("document_no"), ChannelSettlement.system_no.label("external_no"),
        Partner.name.label("counterparty"), receipt.entity_code, receipt.received_date.label("business_date"),
        receipt.period, receipt.settlement_id.label("related_settlement_id"),
        literal(False).label("order_voided"), literal(None).label("commercial_status"),
        literal("receipt").label("direction"), literal(None, MONEY).label("amount_due"),
        receipt.amount.label("cash_amount"), ZERO.label("refunded_amount"), receipt.amount.label("net_amount"),
        literal("not_required").label("invoice_state"), ZERO.label("invoice_balance"),
        ZERO.label("reversal_balance"), literal(None).label("review_reason"),
    ).select_from(receipt).join(Partner, receipt.partner_id == Partner.id).outerjoin(
        ChannelSettlement, receipt.settlement_id == ChannelSettlement.id,
    )
    if q:
        statement = statement.where(_matches(
            q, receipt.reference_no, receipt.period, Partner.name, ChannelSettlement.system_no,
        ))
    return statement


def _shipping_fees(q: str) -> Select:
    # 只计独立运费原件；联到多个目标仍只算一次。与订阅订单同号同来源时先核对。
    source = OrderSource
    link = OrderSourceLink
    splits = select(
        link.source_id, func.sum(link.amount).label("allocated"),
        func.sum(link.refund_amount).label("refunded"),
        func.count(case((or_(link.refund_amount.is_(None), link.refund_amount > link.amount), 1))).label("invalid"),
    ).where(link.active == 1).group_by(link.source_id).subquery()
    refund = func.coalesce(source.verified_refund_amount, ZERO)
    pending = or_(source.finance_review_required, and_(
        source.commercial_status.in_(REFUND_STATUSES), source.verified_refund_amount.is_(None),
    ))
    mismatch = and_(splits.c.source_id.is_not(None), or_(
        func.round(splits.c.allocated, 2) != source.paid_amount,
        and_(refund > 0, or_(splits.c.invalid > 0, func.round(splits.c.refunded, 2) != refund)),
    ))
    entities = []
    for rule in SOURCE_CATALOG:
        platform, store = rule["platform"], rule["store"]
        match = identity_filter(source.platform, source.store, platform, store)
        entities.append((match, order_entity(platform, store, None)))
    duplicate = select(Order.id).where(
        Order.external_order_no == source.external_order_no,
        or_(Order.status != OrderStatus.void, Order.paid_amount > 0, Order.refunded_amount > 0),
        _same_origin(source.platform, source.store, Order.source_platform, Order.source_store),
    ).exists()
    other = aliased(OrderSource)
    conflicting_source = select(other.id).where(
        other.id != source.id, other.external_order_no == source.external_order_no,
        _same_origin(source.platform, source.store, other.platform, other.store),
    ).exists()
    refund_conflict = or_(
        refund > source.paid_amount,
        and_(refund > 0, source.verified_refund_date.is_(None)),
        and_(source.commercial_status == "refunded", refund != source.paid_amount),
        and_(source.commercial_status == "partial_refund", or_(refund == 0, refund >= source.paid_amount)),
    )
    entity = case(*entities)
    review = case(
        (entity.is_(None), "来源平台或店铺待核对"), (duplicate, "同号订单存在，核对是否已计运费"),
        (conflicting_source, "同号来源原件重复，核对运费"),
        (or_(pending, refund_conflict), "运费退款待核对"), (mismatch, "运费或退款分摊待核对"),
    )
    statement = select(
        literal("shipping_fee").label("kind"), source.id.label("source_id"),
        source.external_order_no.label("document_no"), literal(None).label("external_no"),
        source.platform.label("counterparty"), entity.label("entity_code"),
        source.order_date.label("business_date"), literal(None).label("period"),
        literal(None).label("related_settlement_id"), literal(False).label("order_voided"),
        literal(None).label("commercial_status"), literal("receipt").label("direction"),
        literal(None, MONEY).label("amount_due"), source.paid_amount.label("cash_amount"),
        case((pending, source.verified_refund_amount), else_=refund).label("refunded_amount"),
        case((review.is_(None), source.paid_amount - refund)).label("net_amount"),
        literal("not_required").label("invoice_state"), ZERO.label("invoice_balance"),
        ZERO.label("reversal_balance"), review.label("review_reason"),
    ).outerjoin(splits, splits.c.source_id == source.id).where(source.kind == "shipping_fee")
    if q:
        statement = statement.where(_matches(q, source.external_order_no, source.platform, source.store))
    return statement


def _sum(amount: ColumnElement, condition: ColumnElement | None = None) -> ColumnElement:
    value = case((condition, amount), else_=ZERO) if condition is not None else amount
    return sa.type_coerce(func.coalesce(func.sum(value), ZERO), MONEY)


def finance_queries(
    db: Session, *, entity_code: EntityFilter | None, kind: FinanceKind | None, task: FinanceTask | None,
    q: str, date_from: date | None, date_to: date | None, channel: OperatingChannel | None,
    issue: Issue | None, allocation_pending: bool | None,
) -> tuple[Subquery, Select, Select]:
    """经营汇总和财务下钻使用同一套单据、筛选及金额表达式。"""
    sources = {
        "order": _orders, "settlement": _settlements, "channel_return": _returns,
        "shipping_fee": _shipping_fees,
    }
    statements = {name: build(q) for name, build in sources.items() if kind is None or name == kind}
    # 经营分组需同时返回已归属与待分摊，普通财务入口不增加来源关联。
    if channel or issue or allocation_pending is None:
        from app.services.operating_finance import attributed_documents

        statements = attributed_documents(db, statements, issue)
    documents = statements[kind] if kind else sa.union_all(*statements.values())
    entries = documents.subquery()
    row = entries.c
    receivable = row.direction == "receivable"
    payable = row.direction == "payable"
    # 退款只影响净收与可开票额度。欠款沿用订单详情中的应收减累计实收。
    outstanding = case(
        (row.direction == "receipt", ZERO), (row.amount_due.is_(None), None),
        else_=_positive(row.amount_due - row.cash_amount),
    )
    review = or_(row.entity_code.is_(None), row.review_reason.is_not(None))
    collected = and_(~payable, row.net_amount.is_not(None))
    tasks = {
        "receivable": and_(receivable, outstanding > 0),
        "payable": and_(payable, outstanding > 0),
        "invoice": and_(receivable, row.invoice_balance > 0),
        "receive_invoice": and_(payable, row.invoice_balance > 0),
        "reversal": row.reversal_balance > 0,
        "carry": row.amount_due < 0,
        "review": review,
        "collected": and_(collected, row.cash_amount > 0),
        "paid": and_(payable, row.net_amount > 0),
        "refunded": and_(collected, row.refunded_amount > 0),
    }
    filters = []
    if entity_code:
        filters.append(row.entity_code == (None if entity_code == "pending" else entity_code))
    if date_from:
        filters.append(row.business_date >= date_from)
    if date_to:
        filters.append(row.business_date <= date_to)
    if task:
        filters.append(tasks[task])
    if channel:
        filters.append(row.channel == channel)
    if issue and allocation_pending is not None:
        filters.append(row.allocation_pending == int(allocation_pending))
    totals = select(
        func.count().label("total"),
        _sum(_positive(row.amount_due), receivable).label("receivable"),
        _sum(_positive(row.amount_due), payable).label("payable"),
        _sum(outstanding, receivable).label("outstanding_receivable"),
        _sum(outstanding, payable).label("outstanding_payable"),
        _sum(row.cash_amount, collected).label("collected"),
        _sum(row.refunded_amount, collected).label("refunded"),
        _sum(row.net_amount, collected).label("net_collected"),
        _sum(row.net_amount, payable).label("paid"),
        _sum(row.invoice_balance, receivable).label("invoice"),
        _sum(row.invoice_balance, payable).label("receive_invoice"),
        _sum(row.reversal_balance).label("reversal"),
        _sum(row.amount_due, tasks["carry"]).label("carry"),
        _sum(row.net_amount, row.kind == "channel_return").label("return_amount"),
        _sum(row.net_amount, row.kind == "shipping_fee").label("shipping_fee_net"),
        func.count(case((review, 1))).label("review_count"),
        func.count(case((row.entity_code.is_(None), 1))).label("entity_pending_count"),
    ).where(*filters)
    details = select(entries, outstanding.label("outstanding")).where(*filters).order_by(
        row.business_date.desc(), row.kind, row.source_id.desc(),
    )
    return entries, totals, details


def finance_overview(
    db: Session, *, entity_code: EntityFilter | None, kind: FinanceKind | None, task: FinanceTask | None,
    q: str, date_from: date | None, date_to: date | None, page: int, page_size: int,
    channel: OperatingChannel | None = None, issue: Issue | None = None, allocation_pending: bool = False,
) -> FinanceOverviewOut:
    _, totals, details = finance_queries(
        db, entity_code=entity_code, kind=kind, task=task, q=q, date_from=date_from, date_to=date_to,
        channel=channel, issue=issue, allocation_pending=allocation_pending,
    )
    result = db.execute(totals).mappings().one()
    details = details.limit(page_size).offset((page - 1) * page_size)
    return FinanceOverviewOut(
        summary=FinanceSummary.model_validate(result), total=result["total"], page=page, page_size=page_size,
        rows=[FinanceRow.model_validate(item) for item in db.execute(details).mappings()],
    )
