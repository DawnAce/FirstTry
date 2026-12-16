"""退款、取消和作废的影响计算。预览只读，提交在订单锁内重算同一份计划。"""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from hashlib import sha256
import json

from fastapi import HTTPException
from sqlalchemy.orm import Session, joinedload, noload

from app.models import (
    Invoice, Issue, Order, OrderCommercialStatus, OrderItem, OrderItemStatus, OrderStatus,
    PostalDelivery, ShippingDeferral, ShippingDetail, ShippingDetailSourceType,
    ShippingDetailSyncStatus, ShippingPackage,
)
from app.models.order_item import DeliveryMethod, Publication, PublicationFormat
from app.schemas.order import OrderActionPreview, OrderCancelIn, OrderVoidIn, RefundIn
from app.services.finance_service import summarize_order_invoices
from app.services.order_delivery_policy import actual_shipment_quantity, has_actual_shipment, targets_by_date
from app.services.order_shipping_sync_service import _item_applies_to_issue
from app.services.postal_complaint_makeup_service import validate_makeup_issues
from app.services.postal_delivery_service import order_slots_to_vacate
from app.services.postal_overlap_service import possible_overlaps, unlinked_deliveries
from app.services.shipping_plan import shipping_item_id
from app.services.shipping_suspension_service import stop_unshipped_remainder


ActionPayload = RefundIn | OrderCancelIn | OrderVoidIn
STALE_PREVIEW = "订单、财务或履约信息已变化，请重新预览后提交"
ZERO = Decimal("0.00")


@dataclass
class DeliveryStop:
    unshipped: list[ShippingDetail] = field(default_factory=list)
    partial: list[tuple[ShippingDetail, int, int]] = field(default_factory=list)
    retained_quantity: int = 0
    deferrals: list[ShippingDeferral] = field(default_factory=list)
    postal: list[PostalDelivery] = field(default_factory=list)
    postal_review: list[PostalDelivery] = field(default_factory=list)
    postal_date: date | None = None

    @property
    def stopped_quantity(self) -> int:
        unshipped = sum(max(row.quantity - row.fulfillment_adjustment_quantity, 0) for row in self.unshipped)
        return unshipped + sum(quantity for _, _, quantity in self.partial)

    def apply(self, db: Session, stop_from_issue: int | None, operator_id: int | None) -> None:
        for row in self.unshipped:
            row.sync_status = ShippingDetailSyncStatus.orphaned
        for row, issue_id, quantity in self.partial:
            stop_unshipped_remainder(
                db, detail=row, issue_id=issue_id, quantity=quantity, operator_id=operator_id,
            )
        for deferral in self.deferrals:
            deferral.status = "cancelled"
        for rec in self.postal:
            rec.slot_status = "pending_replacement"
            rec.vacated_from_issue = stop_from_issue
            rec.vacated_from_date = self.postal_date


@dataclass
class OrderActionPlan:
    impact: OrderActionPreview
    stop: DeliveryStop
    status: OrderStatus
    commercial_status: OrderCommercialStatus | None

    def event_fields(self) -> dict:
        """沿用历史事件字段，另存停发余量、补发责任和本次需冲红差额。"""
        impact = self.impact
        payload = {
            "orphaned_shipping_details": len(self.stop.unshipped),
            "cancelled_shipping_deferrals": impact.cancelled_deferrals,
        }
        if self.stop.postal or impact.action != "void":
            payload["vacated_postal_delivery_ids"] = impact.vacated_postal_delivery_ids
        if self.stop.postal_review:
            payload["unlinked_postal_review_ids"] = [row.id for row in self.stop.postal_review]
        if impact.stopped_quantity or impact.retained_shipped_quantity:
            payload["stopped_quantity"] = impact.stopped_quantity
            payload["retained_shipped_quantity"] = impact.retained_shipped_quantity
        if self.stop.partial:
            payload["stopped_remainders"] = [
                {"detail_id": row.id, "quantity": quantity} for row, _, quantity in self.stop.partial
            ]
        if impact.makeup_quantity:
            payload.update(makeup_quantity=impact.makeup_quantity,
                           makeup_responsibility=impact.makeup_responsibility, freight_exempt=impact.freight_exempt)
        if impact.required_red_reversal_amount:
            payload["required_red_reversal_amount"] = str(impact.required_red_reversal_amount)
        return payload


def _load(query, lock: bool) -> list:
    return (query.populate_existing().with_for_update() if lock else query).all()


def _postal_stop_review(
    db: Session, order: Order, items: list[OrderItem], selected_ids: list[int], day: date, *, lock: bool,
) -> list[PostalDelivery]:
    """仅提醒核对未挂单的可能坑位，不把模糊匹配送进正式停发名单。"""
    covered = [
        item for item in items
        if item.delivery_method == DeliveryMethod.post_office and (not selected_ids or item.id in selected_ids)
        and item.coverage_end_date and item.coverage_end_date >= day
    ]
    if not covered:
        return []
    targets = targets_by_date(db, [(item.id, max(day, item.coverage_start_date or day)) for item in covered])
    names = {target.recipient_name for group in targets.values() for target in group}
    rows = unlinked_deliveries(db, names, day, max(item.coverage_end_date for item in covered), lock=lock)
    matches = {}
    for item in covered:
        start = max(day, item.coverage_start_date or day)
        for target in targets[item.id, start]:
            for row in possible_overlaps(
                rows, publication=item.publication, platform=order.source_platform,
                name=target.recipient_name, phone=target.recipient_phone, address=target.recipient_address,
                start=start, end=item.coverage_end_date,
            ):
                matches[row.id] = row
    return [matches[key] for key in sorted(matches)]


def shipping_stop(
    db: Session,
    order: Order,
    selected_ids: list[int],
    stop_from_issue: int | None,
    *,
    lock: bool,
) -> DeliveryStop:
    """退款、取消及移除明细共用相同的中通停发范围和锁顺序。"""
    result = DeliveryStop()
    scope = [
        ShippingDetail.order_id == order.id,
        ShippingDetail.source_type.is_distinct_from(ShippingDetailSourceType.complaint_makeup),
    ]
    if selected_ids:
        scope.append(shipping_item_id().in_(selected_ids))
    if stop_from_issue is not None:
        scope.append(ShippingDetail.issue_number >= stop_from_issue)

    # 包裹及分摊必须和明细一起当前读，避免在 MySQL 旧快照中漏掉刚登记的实寄。
    details = _load(db.query(ShippingDetail).options(
        joinedload(ShippingDetail.packages).joinedload(ShippingPackage.allocations),
        joinedload(ShippingDetail.package_allocations),
        joinedload(ShippingDetail.fulfillment_adjustments),
        noload(ShippingDetail.deferrals),
    ).filter(*scope).order_by(ShippingDetail.id), lock)
    remainders = []
    for row in details:
        actual = actual_shipment_quantity(row)
        result.retained_quantity += actual
        if row.sync_status == ShippingDetailSyncStatus.orphaned:
            continue
        if not has_actual_shipment(row):
            result.unshipped.append(row)
            continue
        remaining = row.quantity - actual - row.fulfillment_adjustment_quantity
        if remaining > 0:
            remainders.append((row, remaining))
    if remainders:
        numbers = {row.issue_number for row, _ in remainders}
        issue_ids = dict(_load(db.query(Issue.issue_number, Issue.id).filter(
            Issue.issue_number.in_(numbers),
        ).order_by(Issue.id), lock))
        for row, remaining in remainders:
            if row.issue_number not in issue_ids:
                raise HTTPException(409, f"第 {row.issue_number} 期不存在，无法核销已寄明细的剩余份数")
            result.partial.append((row, issue_ids[row.issue_number], remaining))

    # 已寄过一部分或原先就已失效的明细也可能残留尚未执行的合寄记录。
    result.deferrals = _load(db.query(ShippingDeferral)
        .join(ShippingDetail, ShippingDetail.id == ShippingDeferral.shipping_detail_id)
        .filter(*scope, ShippingDeferral.status == "pending")
        .order_by(ShippingDeferral.id), lock)
    return result


def _delivery_stop(
    db: Session,
    order: Order,
    items: list[OrderItem],
    selected_ids: list[int],
    stop_from_issue: int | None,
    *,
    lock: bool,
    require_schedule: bool,
) -> DeliveryStop:
    result = shipping_stop(db, order, selected_ids, stop_from_issue, lock=lock)
    result.postal, result.postal_date = order_slots_to_vacate(
        db, order,
        postal_item_ids={item.id for item in items if item.delivery_method == DeliveryMethod.post_office},
        order_item_ids=selected_ids or None, stop_from_issue=stop_from_issue, lock=lock,
        require_schedule=require_schedule,
    )
    result.postal_review = _postal_stop_review(db, order, items, selected_ids, result.postal_date, lock=lock)
    if stop_from_issue is not None and require_schedule:
        covered = [
            _item_applies_to_issue(item, stop_from_issue, result.postal_date)
            for item in items
            if (not selected_ids or item.id in selected_ids)
            and item.publication == Publication.cbj and item.publication_format == PublicationFormat.paper
        ]
        if not any(covered) or (selected_ids and not all(covered)):
            raise HTTPException(422, f"第 {stop_from_issue} 期不在所选订单明细的正式订期内，请核对停发范围")
    return result


def _plan(db: Session, order: Order, payload: ActionPayload, *, lock: bool) -> OrderActionPlan:
    action = {RefundIn: "refund", OrderCancelIn: "cancel", OrderVoidIn: "void"}[type(payload)]
    if order.status == OrderStatus.void:
        raise HTTPException(409, {"refund": "已作废的订单无法退款", "cancel": "已作废的订单无法取消",
                                  "void": "订单已作废"}[action])
    if action != "void" and order.commercial_status == OrderCommercialStatus.cancelled:
        raise HTTPException(409, "订单已取消")
    if action != "void" and order.status != OrderStatus.active:
        raise HTTPException(409, "只有生效订单可以退款或取消")
    if action == "refund" and order.commercial_status == OrderCommercialStatus.refunded:
        raise HTTPException(409, "订单已经全额退款")

    paid = order.paid_amount or ZERO
    already = order.refunded_amount or ZERO
    amount = ZERO
    status = order.status
    commercial = order.commercial_status
    selected_ids: list[int] = []
    stop_from_issue = None
    makeup = None
    warnings = []
    items = _load(db.query(OrderItem).filter(OrderItem.order_id == order.id).order_by(OrderItem.id), lock)
    active_items = [item for item in items if item.status == OrderItemStatus.active]
    if isinstance(payload, RefundIn):
        amount = payload.amount.quantize(Decimal("0.01"))
        if already + amount > paid:
            raise HTTPException(422, f"退款额超过可退余额（实付 {paid}、已退 {already}）")
        selected_ids = list(dict.fromkeys(payload.item_ids or ([payload.order_item_id] if payload.order_item_id else [])))
        missing = set(selected_ids) - {item.id for item in active_items}
        if missing:
            raise HTTPException(422, f"明细 {min(missing)} 不属于该订单的有效明细")
        stop_from_issue = payload.stop_from_issue
        makeup = payload.makeup
        if makeup:
            validate_makeup_issues(db, makeup.issue_numbers, lock=lock)
        if already + amount == paid:
            commercial = OrderCommercialStatus.refunded
            if selected_ids or stop_from_issue is not None:
                warnings.append("累计退款已达到实付金额，整单全部未寄部分将停发。")
            selected_ids = []
            stop_from_issue = None
        else:
            commercial = OrderCommercialStatus.partial_refund
    elif action == "cancel":
        commercial = OrderCommercialStatus.cancelled
        amount = max(paid - already, ZERO)
    else:
        status = OrderStatus.void
        if paid > already:
            warnings.append("作废仅停止履约，已收款项仍保留在账，作废后无法再登记退款。")

    stops_delivery = (action != "refund" or commercial == OrderCommercialStatus.refunded
                      or bool(selected_ids) or stop_from_issue is not None)
    stop = DeliveryStop()
    if stops_delivery:
        # 旧中通调用允许预先指定未建表的未来期号；邮局停发始终要有正式日期。
        stop = _delivery_stop(
            db, order, active_items, selected_ids, stop_from_issue, lock=lock,
            require_schedule=not lock or payload.preview_token is not None,
        )
        if stop.partial:
            warnings.append("部分明细已经寄出，仅对尚未寄出的剩余份数登记停发核销。")
        if stop.postal:
            warnings.append("邮局台账转为待顶替，原读者可收至交接或当年结束。")
        if stop.postal_review:
            numbers = "、".join(f"{row.year}-{row.delivery_no}" for row in stop.postal_review)
            warnings.append(f"邮局台账 {numbers} 可能属于本单，未关联，暂不标记待顶替。"
                            "请先在投递明细核对来源单号，补齐关联后重新预览。")
    # 临时对象只供财务已有规则推导状态，预览过程中不改写 ORM 实体。
    projected = Order(status=status, commercial_status=commercial, total_amount=order.total_amount,
                      refunded_amount=already + amount, invoice_required=order.invoice_required)
    invoices = _load(db.query(Invoice).filter(Invoice.order_id == order.id).order_by(Invoice.id), lock)
    invoice = summarize_order_invoices(projected, invoices)
    impact = OrderActionPreview(
        action=action, order_id=order.id, preview_token="",
        refund_amount=amount, refunded_amount_after=already + amount, net_paid_after=paid - already - amount,
        effective_invoicable_amount=invoice.effective_invoicable_amount,
        remaining_invoice_amount=invoice.remaining_invoice_amount, invoice_state=invoice.state,
        required_red_reversal_amount=invoice.required_red_reversal_amount,
        stop_scope="selected" if selected_ids else "all" if stops_delivery else "none",
        stop_from_issue=stop_from_issue, item_ids=selected_ids,
        stopped_shipping_details=len(stop.unshipped) + len(stop.partial),
        stopped_quantity=stop.stopped_quantity, retained_shipped_quantity=stop.retained_quantity,
        cancelled_deferrals=len(stop.deferrals),
        vacated_postal_delivery_ids=[row.id for row in stop.postal],
        makeup_quantity=len(makeup.issue_numbers) * makeup.copies if makeup else 0,
        makeup_responsibility=makeup.responsibility if makeup else None,
        freight_exempt=bool(makeup and makeup.responsibility == "zto"), warnings=warnings,
    )
    # 包含操作内容及受影响行的身份，合计相同而明细被替换也须重新确认。
    state = [
        payload.model_dump(mode="json", exclude={"preview_token"}), impact.model_dump(mode="json"),
        (order.status, order.commercial_status, order.total_amount, order.paid_amount, order.refunded_amount,
         order.entity_code, order.invoice_required, order.updated_at),
        [(item.id, item.status, item.total_quantity, item.updated_at) for item in items],
        [(row.id, row.invoice_type, row.amount, row.updated_at) for row in invoices],
        [(row.id, row.issue_number, row.quantity, row.sync_status, row.updated_at) for row in stop.unshipped],
        [(row.id, issue_id, quantity, row.updated_at) for row, issue_id, quantity in stop.partial],
        [(row.id, row.shipping_detail_id, row.quantity, row.target_issue_number) for row in stop.deferrals],
        [(row.id, row.coverage_start_date, row.coverage_end_date, row.slot_status,
          row.vacated_from_date, row.updated_at) for row in stop.postal],
        [(row.id, row.updated_at) for row in stop.postal_review],
        stop.postal_date,
    ]
    impact.preview_token = sha256(json.dumps(state, sort_keys=True, default=str).encode()).hexdigest()
    return OrderActionPlan(impact, stop, status, commercial)


def preview_order_action(db: Session, order_id: int, payload: ActionPayload) -> OrderActionPreview:
    order = db.query(Order).filter(Order.id == order_id).first()
    if order is None:
        raise HTTPException(404, f"订单 {order_id} 不存在")
    return _plan(db, order, payload, lock=False).impact


def locked_order_action(db: Session, order: Order, payload: ActionPayload) -> OrderActionPlan:
    """调用方已锁定订单；预览过期或执行时不再满足条件均阻断写入。"""
    try:
        plan = _plan(db, order, payload, lock=True)
    except HTTPException as exc:
        if payload.preview_token is not None:
            raise HTTPException(409, STALE_PREVIEW) from exc
        raise
    if payload.preview_token is not None and plan.impact.preview_token != payload.preview_token:
        raise HTTPException(409, STALE_PREVIEW)
    return plan
