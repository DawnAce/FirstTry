"""财务 · 订单发票额度校验与工作台聚合。

展示「需开票 (invoice_required) 或已登记过发票」的订单：
正票可分次登记，净已开上限为应收扣退款（全额退款、取消、作废时归零）。
只有已开正票且有退款，已开正票超出当前上限的金额尚未冲完时，才列为「需冲红」。
作废单仅在「仍需冲红」时保留（``order_voided`` 标记）；其余只看 active。
渠道结算的 CRUD 在 ``api/settlements`` 内联（与 contracts 同风格），不在此。
"""

from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.models.invoice import Invoice, InvoiceType
from app.models.order import Order, OrderCommercialStatus, OrderStatus
from app.schemas.financial_entity import EntityFilter
from app.schemas.finance import InvoiceOrderRow, InvoiceOrdersOut, InvoiceOut

# 工作台状态排序：需冲红最紧急 → 待开票 → 已开票。
_STATE_RANK = {"needs_red_reversal": 0, "pending": 1, "issued": 2}
_ZERO = Decimal("0.00")


def _money(value) -> Decimal:
    return Decimal(str(value or 0)).quantize(Decimal("0.01"))


def invoiceable_amount(order: Order) -> Decimal:
    """有效可开正票上限：先票后款，按应收扣退款，不按实收扣退款。"""
    if order.status == OrderStatus.void or order.commercial_status in (
        OrderCommercialStatus.refunded,
        OrderCommercialStatus.cancelled,
    ):
        return _ZERO
    return max(_money(order.total_amount) - _money(order.refunded_amount), _ZERO)


def _invoice_totals(invoices: list[Invoice]) -> tuple[Decimal | None, Decimal | None]:
    """正票原额与冲红绝对额分开汇总。历史票缺金额时不推算可补开余额。"""
    normal = [i.amount for i in invoices if i.invoice_type == InvoiceType.normal]
    red = [i.amount for i in invoices if i.invoice_type == InvoiceType.red_reversal]
    issued = None if None in normal else sum((_money(v) for v in normal), _ZERO)
    reversed_total = None if None in red else sum((abs(_money(v)) for v in red), _ZERO)
    return issued, reversed_total


def validate_invoice_change(
    db: Session,
    order: Order,
    invoice_type: InvoiceType | None,
    amount: Decimal | None,
    *,
    previous: Invoice | None = None,
) -> None:
    """在订单锁内按变更后的净额校验。编辑时先移除旧票，删除时无新票。"""
    query = db.query(Invoice).filter(Invoice.order_id == order.id)
    if previous is not None:
        query = query.filter(Invoice.id != previous.id)
    # MySQL REPEATABLE READ 下需当前读，避免按旧快照重复补开。
    existing = query.populate_existing().with_for_update().all()
    issued, reversed_total = _invoice_totals(existing)
    if invoice_type == InvoiceType.normal:
        if not order.entity_code:
            raise HTTPException(422, "开票前请管理员在订单详情确认我方主体")
        if amount is None or amount <= 0:
            raise HTTPException(400, "开票金额必须大于 0")
        limit = invoiceable_amount(order)
        if not limit:
            raise HTTPException(400, "该订单的可开正票额度为零，不能登记正票")
        if issued is None or reversed_total is None:
            raise HTTPException(400, "已有发票未填写金额，请先核对并补全原记录")
        # 编辑正票时，暂时移除该票可能令净额为负，必须在放回新金额后再校验。
        net = issued - reversed_total
        if net < 0 and (previous is None or previous.invoice_type != InvoiceType.normal):
            raise HTTPException(400, "已有冲红超过正票金额，请先核对原记录")
        remaining = limit - net
        if remaining <= 0:
            raise HTTPException(400, "该订单已足额开票，不能继续登记正票")
        if amount > remaining:
            raise HTTPException(400, f"开票金额超过待开金额 ¥{remaining:.2f}")
        issued += amount
    elif invoice_type == InvoiceType.red_reversal:
        if amount is None:
            if previous is not None:
                raise HTTPException(400, "不能清空已登记的发票金额")
            # 兼容早期仅登记红票票号的调用，不以缺失金额抵减正票。
            return
        if not amount:
            raise HTTPException(400, "冲红金额不能为零")
        if reversed_total is None:
            raise HTTPException(400, "已有红票未填写金额，请先核对并补全原记录")
        reversed_total += abs(amount)
    if issued is None:
        issued = _money(order.total_amount)
    if reversed_total is not None and reversed_total > issued:
        raise HTTPException(400, "累计冲红金额不能超过正票金额")
    if (
        previous is not None and previous.invoice_type == InvoiceType.red_reversal
        and reversed_total is not None and issued - reversed_total > _money(order.total_amount)
    ):
        raise HTTPException(400, "该红票对应额度已用于补开，请先核对补开的正票")


@dataclass(frozen=True)
class OrderInvoiceSummary:
    """One shared invoice-state calculation for finance and order detail."""

    state: str
    normal_invoiced_amount: Decimal
    remaining_invoice_amount: Decimal
    needs_red_reversal: bool
    effective_invoicable_amount: Decimal = _ZERO
    required_red_reversal_amount: Decimal = _ZERO


def summarize_order_invoices(
    order: Order,
    invoices: list[Invoice],
) -> OrderInvoiceSummary:
    """Derive the order invoice state from its invoice records.

    ``not_required`` means no positive invoice balance and no historical
    normal invoice. These orders do not need a finance-workbench row.
    """
    has_normal = any(i.invoice_type == InvoiceType.normal for i in invoices)
    issued, reversed_total = _invoice_totals(invoices)
    normal_invoiced = _money(order.total_amount) if issued is None else issued
    invoiceable = invoiceable_amount(order)
    relevant = bool(order.invoice_required or invoices)
    remaining_invoice = _ZERO
    if relevant and issued is not None and reversed_total is not None and issued >= reversed_total:
        remaining_invoice = max(invoiceable - (issued - reversed_total), _ZERO)

    refunded = _money(order.refunded_amount)
    remaining_red_reversal = _ZERO
    # 历史红票金额未知时沿用已覆盖处理，历史正票缺金额按退款额核对。
    if has_normal and refunded > 0 and reversed_total is not None:
        required_reversal = refunded if issued is None else issued - invoiceable
        remaining_red_reversal = max(required_reversal - reversed_total, _ZERO)
    needs_red = remaining_red_reversal > 0

    if needs_red:
        state = "needs_red_reversal"
    elif remaining_invoice > 0:
        state = "pending"
    elif has_normal:
        state = "issued"
    else:
        state = "not_required"

    return OrderInvoiceSummary(
        state=state,
        normal_invoiced_amount=normal_invoiced,
        remaining_invoice_amount=remaining_invoice,
        needs_red_reversal=needs_red,
        effective_invoicable_amount=invoiceable,
        required_red_reversal_amount=remaining_red_reversal,
    )


def list_invoice_orders(
    db: Session,
    status: Optional[str] = None,
    q: Optional[str] = None,
    entity_code: EntityFilter | None = None,
) -> InvoiceOrdersOut:
    """发票工作台：相关订单 + 每单发票登记 + 派生状态。

    ``status`` ∈ {pending, issued, needs_red_reversal} 过滤显示行；``q`` 模糊匹配
    订单号 / 付款方。``pending_count`` / ``needs_red_reversal_count`` 为全量汇总，不随筛选变化。
    """
    invoice_query = db.query(Invoice)
    order_query = db.query(Order)
    if entity_code:
        condition = Order.entity_code == (None if entity_code == "pending" else entity_code)
        order_query = order_query.filter(condition)
        invoice_query = invoice_query.join(Order).filter(condition)
    invoices = invoice_query.order_by(Invoice.id).all()
    by_order: dict[int, list[Invoice]] = {}
    for inv in invoices:
        by_order.setdefault(inv.order_id, []).append(inv)

    conds = [Order.invoice_required.is_(True)]
    if by_order:
        conds.append(Order.id.in_(by_order.keys()))
    # 含 void：作废不会清退款 / 删正票，已开正票+退款仍需冲红是合规待办，不能因作废而消失。
    orders = (
        order_query
        .filter(Order.status.in_((OrderStatus.active, OrderStatus.void)))
        .filter(or_(*conds))
        .all()
    )

    rows: list[InvoiceOrderRow] = []
    pending_count = 0
    needs_red_count = 0
    issued_count = 0
    for o in orders:
        invs = by_order.get(o.id, [])
        summary = summarize_order_invoices(o, invs)
        order_total = _money(o.total_amount)
        refunded = _money(o.refunded_amount)

        is_void = o.status == OrderStatus.void
        state = summary.state
        # 无额度又无正票的订单不进工作台；作废单仅在「仍需冲红」时保留。
        if state == "not_required" or (is_void and not summary.needs_red_reversal):
            continue

        if state == "pending":
            pending_count += 1
        if summary.needs_red_reversal:
            needs_red_count += 1
        if state == "issued":
            issued_count += 1

        rows.append(
            InvoiceOrderRow(
                order_id=o.id,
                order_code=o.order_code,
                entity_code=o.entity_code,
                payer_name=o.payer_name,
                order_date=o.order_date,
                total_amount=order_total,
                refunded_amount=refunded,
                invoice_required=o.invoice_required,
                invoice_title=o.invoice_title,
                invoice_tax_no=o.invoice_tax_no,
                invoice_recipient_email=o.invoice_recipient_email,
                normal_invoiced_amount=summary.normal_invoiced_amount,
                remaining_invoice_amount=summary.remaining_invoice_amount,
                invoices=[InvoiceOut.model_validate(i) for i in invs],
                invoice_state=state,
                needs_red_reversal=summary.needs_red_reversal,
                order_voided=is_void,
                commercial_status=(
                    o.commercial_status.value
                    if hasattr(o.commercial_status, "value")
                    else str(o.commercial_status) if o.commercial_status is not None else None
                ),
                effective_invoicable_amount=summary.effective_invoicable_amount,
                required_red_reversal_amount=summary.required_red_reversal_amount,
            )
        )

    if q and q.strip():
        ql = q.strip().lower()
        rows = [
            r
            for r in rows
            if (r.order_code and ql in r.order_code.lower())
            or ql in r.payer_name.lower()
        ]
    if status in _STATE_RANK:
        rows = [r for r in rows if r.invoice_state == status]

    # 稳定排序：先按下单日期 desc，再按状态紧急度（needs_red → pending → issued）。
    rows.sort(key=lambda r: r.order_date, reverse=True)
    rows.sort(key=lambda r: _STATE_RANK.get(r.invoice_state, 3))

    return InvoiceOrdersOut(
        rows=rows,
        total=len(rows),
        pending_count=pending_count,
        needs_red_reversal_count=needs_red_count,
        issued_count=issued_count,
    )
