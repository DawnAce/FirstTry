"""Order management REST API (V1.1).

All endpoints are mounted under ``/api/orders`` and require authentication
(applied at router-include time in ``main.py``). They are thin wrappers
around ``app.services.order_service`` — business rules, validation and
HTTP error semantics live there; this module just maps HTTP verbs to
service calls and serialises the result with the ``order`` schemas.

Endpoint map:

* ``GET    /api/orders``                              — list + filter + paginate
* ``GET    /api/orders/{id}``                         — detail (eager-loaded)
* ``POST   /api/orders``                              — create draft (201)
* ``PUT    /api/orders/{id}``                         — patch editable fields
* ``POST   /api/orders/{id}/confirm``                 — draft → active
* ``POST   /api/orders/{id}/void``                    — active/draft → void
* ``POST   /api/orders/{id}/{refund|cancel|void}/preview`` — 只读试算财务和停发影响
* ``PUT    /api/orders/{id}/items``                   — batch-edit active items
* ``GET    /api/orders/{id}/shipping-sync/preview``   — preview ZTO-MF rows
* ``POST   /api/orders/{id}/shipping-sync/apply``     — create/update ZTO-MF rows
* ``GET    /api/orders/{id}/events``                  — audit log
* ``GET    /api/orders/{id}/fulfillment-progress``    — per-item progress

The list endpoint returns ``{"rows": [...], "total": N}`` so the frontend
can render pagination metadata without an extra round-trip.
"""

from datetime import date
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.services.order_source_identity import canonical_platform, normalize_source

from app.auth import get_current_user, require_admin, require_order_editor
from app.database import get_db
from app.models import Invoice, Order, OrderEntryMethod, OrderStatus, User, UserRole
from app.schemas.financial_entity import EntityFilter, OrderEntityConfirmation
from app.services.financial_entity_service import confirm_order_entity
from app.schemas.order import (
    BatchSyncSummary,
    BulkConfirmIn,
    BulkDeleteIn,
    BulkOpResult,
    BulkVoidIn,
    FulfillmentProgress,
    IssueGapReport,
    IssueReconciliation,
    IssueShipAllIn,
    OrderAllIssuesSyncSummary,
    OrderActionPreview,
    OrderCancelIn,
    OrderCreate,
    OrderEventOut,
    OrderShippingSyncApplyIn,
    OrderShippingSyncPreview,
    OrderItemsUpdate,
    OrderListRow,
    OrderPortalSummary,
    OrderOut,
    OrderUpdate,
    OrderVoidIn,
    OrderCashAdjustmentIn,
    PaymentIn,
    PricingPreviewIn,
    PricingPreviewOut,
    CoveragePreviewIn,
    CoveragePreviewOut,
    RefundIn,
    ShipBatchResult,
)
from app.services import finance_service, order_service
from app.services.order_action_service import preview_order_action
from app.services.order_timeline_service import list_order_timeline
from app.services.order_shipping_batch_service import (
    apply_all_for_issue,
    apply_all_issues_for_order,
    gap_report,
    reconcile_issue,
    ship_all_for_issue,
)
from app.services.order_shipping_sync_service import (
    apply_order_shipping_sync,
    preview_order_shipping_sync,
)
from app.services.order_pricing_service import build_pricing_preview
from app.services.order_subscription_coverage import preview_coverage
from app.services.excel_service import export_orders_excel

router = APIRouter(prefix="/api/orders", tags=["orders"])


@router.get("", response_model=dict)
def list_orders(
    status: Optional[OrderStatus] = None,
    entry_method: Optional[OrderEntryMethod] = None,
    payer_name_like: Optional[str] = None,
    campaign: Optional[str] = None,
    source_platform: Optional[str] = None,
    entity_code: EntityFilter | None = None,
    coverage_start: Optional[date] = None,
    coverage_end: Optional[date] = None,
    order_date_start: Optional[date] = None,
    order_date_end: Optional[date] = None,
    unpaid: Optional[bool] = None,
    has_drift: Optional[bool] = None,
    needs_attention: Optional[bool] = None,
    search: Optional[str] = None,
    sort: Optional[str] = None,
    order: str = Query(default="desc", pattern="^(asc|desc)$"),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    include_view_counts: bool = False,
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    """Return ``{"rows": [...], "total": N}``.

    With ``has_drift`` / ``needs_attention`` unset, ``total`` is the DB-side
    filter count and paging is done in SQL. Either computed filter materialises
    the filtered set first, so ``total`` reflects the post-filter count and
    every page stays full (see ``order_service.list_orders``).
    """
    kwargs = dict(
        status=status,
        entry_method=entry_method,
        payer_name_like=payer_name_like,
        campaign=campaign,
        source_platform=source_platform,
        entity_code=entity_code,
        coverage_start=coverage_start,
        coverage_end=coverage_end,
        order_date_start=order_date_start,
        order_date_end=order_date_end,
        unpaid=unpaid,
        has_drift=has_drift,
        needs_attention=needs_attention,
        search=search,
        sort=sort,
        order=order,
        skip=skip,
        limit=limit,
    )
    if include_view_counts:
        rows, total, view_counts = order_service.list_orders_with_view_counts(db, **kwargs)
        return {"rows": rows, "total": total, "view_counts": view_counts}
    rows, total = order_service.list_orders(db, **kwargs)
    return {"rows": rows, "total": total}


@router.get("/portal-summary", response_model=OrderPortalSummary)
def order_portal_summary(
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    """One-query metrics for the commerce portal.

    The portal previously loaded two full order lists (including fulfillment
    drift context) just to show a total, a pending count and channel bars.
    Grouping the fields it actually renders keeps this navigation lightweight.
    """
    grouped = (
        db.query(Order.source_platform, Order.status, func.count(Order.id))
        .group_by(Order.source_platform, Order.status)
        .all()
    )
    total = sum(int(count) for _platform, _status, count in grouped)
    pending = sum(
        int(count)
        for _platform, status, count in grouped
        if status == OrderStatus.pending_confirmation
    )
    channel_counts: dict[str, int] = {}
    for platform, _status, count in grouped:
        label = canonical_platform(platform) or "未记录平台"
        channel_counts[label] = channel_counts.get(label, 0) + int(count)
    channels = [
        {"label": label, "count": count}
        for label, count in sorted(
            channel_counts.items(), key=lambda item: (-item[1], item[0])
        )[:4]
    ]
    return {"total": total, "pending_confirmation": pending, "channels": channels}


@router.get("/view-counts", response_model=dict[str, int])
def order_view_counts(
    entry_method: Optional[OrderEntryMethod] = None,
    payer_name_like: Optional[str] = None,
    campaign: Optional[str] = None,
    source_platform: Optional[str] = None,
    entity_code: EntityFilter | None = None,
    coverage_start: Optional[date] = None,
    coverage_end: Optional[date] = None,
    order_date_start: Optional[date] = None,
    order_date_end: Optional[date] = None,
    unpaid: Optional[bool] = None,
    has_drift: Optional[bool] = None,
    search: Optional[str] = None,
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    """All status-tab counts in one request and one bulk aggregation pass."""
    return order_service.count_order_views(
        db,
        entry_method=entry_method,
        payer_name_like=payer_name_like,
        campaign=campaign,
        source_platform=source_platform,
        entity_code=entity_code,
        coverage_start=coverage_start,
        coverage_end=coverage_end,
        order_date_start=order_date_start,
        order_date_end=order_date_end,
        unpaid=unpaid,
        has_drift=has_drift,
        search=search,
    )


@router.get("/export")
def export_orders(
    status: Optional[OrderStatus] = None,
    entry_method: Optional[OrderEntryMethod] = None,
    payer_name_like: Optional[str] = None,
    campaign: Optional[str] = None,
    source_platform: Optional[str] = None,
    entity_code: EntityFilter | None = None,
    coverage_start: Optional[date] = None,
    coverage_end: Optional[date] = None,
    order_date_start: Optional[date] = None,
    order_date_end: Optional[date] = None,
    unpaid: Optional[bool] = None,
    has_drift: Optional[bool] = None,
    needs_attention: Optional[bool] = None,
    search: Optional[str] = None,
    sort: Optional[str] = None,
    order: str = Query(default="desc", pattern="^(asc|desc)$"),
    db: Session = Depends(get_db),
    _user: User = Depends(require_admin),
):
    """Export the filtered order list (no pagination) as an .xlsx. Same filters
    as ``GET /api/orders``; capped at 50000 rows."""
    rows, _ = order_service.list_orders(
        db,
        status=status,
        entry_method=entry_method,
        payer_name_like=payer_name_like,
        campaign=campaign,
        source_platform=source_platform,
        entity_code=entity_code,
        coverage_start=coverage_start,
        coverage_end=coverage_end,
        order_date_start=order_date_start,
        order_date_end=order_date_end,
        unpaid=unpaid,
        has_drift=has_drift,
        needs_attention=needs_attention,
        search=search,
        sort=sort,
        order=order,
        skip=0,
        limit=50000,
    )
    output = export_orders_excel(rows)
    return StreamingResponse(
        output,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=orders.xlsx"},
    )


@router.post("/bulk-confirm", response_model=BulkOpResult)
def bulk_confirm(
    payload: BulkConfirmIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_order_editor),
):
    """Batch confirm orders (draft → active). Per-order failure collected, not
    aborting the batch."""
    return order_service.bulk_confirm_orders(
        db, payload.order_ids, operator_id=user.id
    )


@router.post("/bulk-void", response_model=BulkOpResult)
def bulk_void(
    payload: BulkVoidIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    """批量作废，携带预览校验值时逐笔核对，分别报告成功或失败。"""
    return order_service.bulk_void_orders(
        db, payload.order_ids, reason=payload.reason, operator_id=user.id, preview_tokens=payload.preview_tokens,
    )


@router.post("/bulk-delete", response_model=BulkOpResult)
def bulk_delete(
    payload: BulkDeleteIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    """Batch hard-delete orders. Only draft/void orders with no shipping details
    are removed; per-order failure is collected, not aborting the batch."""
    return order_service.bulk_delete_orders(
        db, payload.order_ids, operator=user
    )


@router.post("/coverage-preview", response_model=CoveragePreviewOut)
def preview_subscription_coverage(
    data: CoveragePreviewIn,
    db: Session = Depends(get_db),
    _user: User = Depends(require_order_editor),
):
    """按实际日期预览中国经营报首末刊期和期数；不改写日期、价格或订单。"""
    return preview_coverage(db, data.coverage_start_date, data.coverage_end_date)


@router.post("/pricing-preview", response_model=PricingPreviewOut)
def preview_pricing(
    data: PricingPreviewIn,
    db: Session = Depends(get_db),
    _user: User = Depends(require_order_editor),
):
    try:
        return build_pricing_preview(
            db,
            subscription_term=data.subscription_term,
            delivery_method=data.delivery_method,
            term_start_month=data.term_start_month,
            total_quantity=data.total_quantity,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get(
    "/{order_id}/shipping-sync/preview",
    response_model=OrderShippingSyncPreview,
)
def preview_shipping_sync(
    order_id: int,
    issue_number: int = Query(...),
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    """Preview order-generated shipping detail changes for one issue."""
    return preview_order_shipping_sync(db, order_id, issue_number)


@router.post(
    "/{order_id}/shipping-sync/apply",
    response_model=OrderShippingSyncPreview,
)
def apply_shipping_sync(
    order_id: int,
    data: OrderShippingSyncApplyIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    """Apply the locked synchronization plan for one issue and return the resulting preview."""
    return apply_order_shipping_sync(
        db,
        order_id,
        data.issue_number,
        operator_id=user.id,
    )


@router.get(
    "/shipping-sync/issues/{issue_number}/gap-report",
    response_model=IssueGapReport,
)
def issue_shipping_gap_report(
    issue_number: int,
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    """某期「谁该排却没排」报表（只读，不写库）。"""
    return gap_report(db, issue_number)


@router.post(
    "/shipping-sync/issues/{issue_number}/apply-all",
    response_model=BatchSyncSummary,
)
def apply_all_orders_for_issue(
    issue_number: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    """某期一键排发所有活跃订单。冲突单只报告、不覆盖、不中断整批。"""
    return apply_all_for_issue(db, issue_number, operator_id=user.id)


@router.post(
    "/{order_id}/shipping-sync/apply-all-issues",
    response_model=OrderAllIssuesSyncSummary,
)
def apply_all_issues_for_one_order(
    order_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    """单订单覆盖期内所有期一次排齐（仅 `issues` 表已存在的期）。"""
    return apply_all_issues_for_order(db, order_id, operator_id=user.id)


@router.get(
    "/shipping-sync/issues/{issue_number}/reconciliation",
    response_model=IssueReconciliation,
)
def issue_shipping_reconciliation(
    issue_number: int,
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    """某期「应发 vs 实发」对账（只读）：应发/已发/缺口 + 未发清单。"""
    return reconcile_issue(db, issue_number)


@router.post(
    "/shipping-sync/issues/{issue_number}/ship-all",
    response_model=ShipBatchResult,
)
def ship_all_orders_for_issue(
    issue_number: int,
    payload: IssueShipAllIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    """按期一键标已发：把本期已生成且未发的行标为已发（实发=计划份数）。"""
    return ship_all_for_issue(
        db, issue_number, shipped_at=payload.shipped_at, operator_id=user.id
    )


@router.get("/{order_id}", response_model=OrderOut)
def get_order(
    order_id: int,
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    """Return order with items/allocations/targets all eagerly loaded.

    The per-item ``progress`` field is computed on the fly because it
    depends on the live schedule snapshot — not persisted.
    """
    order = order_service.get_order_detail(db, order_id)
    return _build_order_out(db, order)


@router.post("", response_model=OrderOut, status_code=201)
def create_order(
    data: OrderCreate,
    db: Session = Depends(get_db),
    user: User = Depends(require_order_editor),
):
    """创建草稿及首版履约明细。运营手工录单时由管理员另行登记收款。"""
    if user.role != UserRole.admin and data.paid_amount != 0:
        raise HTTPException(403, "手工登记已付金额需要管理员权限")
    if data.entity_code is not None and user.role != UserRole.admin:
        raise HTTPException(403, "我方主体仅限管理员确认")
    order = order_service.create_order_draft(db, data, created_by=user.id)
    return _build_order_out(db, order)


@router.put("/{order_id}", response_model=OrderOut)
def update_order(
    order_id: int,
    data: OrderUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(require_order_editor),
):
    """运营可编辑订单，草稿收款及解除邮局关联由管理员办理。"""
    is_admin = user.role == UserRole.admin
    order = order_service.update_order(
        db, order_id, data, operator_id=user.id,
        can_manage_finance=is_admin, can_manage_postal=is_admin,
    )
    # update_order returns the bare Order; re-load with eager fields for the response.
    fresh = order_service.get_order_detail(db, order.id)
    return _build_order_out(db, fresh)


@router.put("/{order_id}/entity", response_model=OrderOut)
def set_order_entity(
    order_id: int,
    data: OrderEntityConfirmation,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> OrderOut:
    """确认或更正收款及开票主体，校验旧归属并记录变更。"""
    order = order_service._get_order_for_update(db, order_id)
    confirm_order_entity(db, order, data, admin.id)
    db.commit()
    return _build_order_out(db, order_service.get_order_detail(db, order_id))


@router.post("/{order_id}/confirm", response_model=OrderOut)
def confirm_order(
    order_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_order_editor),
):
    """Transition a draft order to active. Idempotent: 409 if already active."""
    order = order_service.confirm_order(db, order_id, operator_id=user.id)
    fresh = order_service.get_order_detail(db, order.id)
    return _build_order_out(db, fresh)


@router.post("/{order_id}/void/preview", response_model=OrderActionPreview)
def preview_void(
    order_id: int,
    payload: OrderVoidIn,
    db: Session = Depends(get_db),
    _user: User = Depends(require_admin),
):
    """预览作废对未寄明细、合寄、邮局和发票的影响。"""
    return preview_order_action(db, order_id, payload)


@router.post("/{order_id}/cancel/preview", response_model=OrderActionPreview)
def preview_cancel(
    order_id: int,
    payload: OrderCancelIn,
    db: Session = Depends(get_db),
    _user: User = Depends(require_admin),
):
    """预览取消所需退款及后续停发范围。"""
    return preview_order_action(db, order_id, payload)


@router.post("/{order_id}/refund/preview", response_model=OrderActionPreview)
def preview_refund(
    order_id: int,
    payload: RefundIn,
    db: Session = Depends(get_db),
    _user: User = Depends(require_admin),
):
    """预览退款、冲红、停发和可选中通库存补发，返回提交校验值。"""
    return preview_order_action(db, order_id, payload)


@router.post("/{order_id}/void", response_model=OrderOut)
def void_order(
    order_id: int,
    payload: OrderVoidIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    """作废订单，保留实发与资金流水，预览过期返回 409。"""
    order = order_service.void_order(
        db, order_id, reason=payload.reason, operator_id=user.id, preview_token=payload.preview_token,
    )
    fresh = order_service.get_order_detail(db, order.id)
    return _build_order_out(db, fresh)


@router.delete("/{order_id}")
def delete_order(
    order_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    """Hard-delete a draft/void order that has no generated shipping details.
    Active orders must be voided first (409); shipped orders are refused (409)."""
    result = order_service.delete_order(db, order_id, operator=user)
    return {"message": "订单已删除", **result}


@router.post("/{order_id}/refund", response_model=OrderOut)
def refund_order(
    order_id: int,
    payload: RefundIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    """在锁内复核退款、停发与补发，预览过期返回 409，多项结果一起提交。"""
    order = order_service.refund_order(
        db,
        order_id,
        amount=payload.amount,
        reason=payload.reason,
        order_item_id=payload.order_item_id,
        item_ids=payload.item_ids,
        makeup=payload.makeup,
        stop_from_issue=payload.stop_from_issue,
        refunded_at=payload.refunded_at,
        preview_token=payload.preview_token,
        operator_id=user.id,
    )
    fresh = order_service.get_order_detail(db, order.id)
    return _build_order_out(db, fresh)


@router.post("/{order_id}/cancel", response_model=OrderOut)
def cancel_order(
    order_id: int,
    payload: OrderCancelIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    """取消订单并退还尚未退回的实付余额，预览过期返回 409。"""
    order = order_service.cancel_order(
        db, order_id, reason=payload.reason, operator_id=user.id, preview_token=payload.preview_token,
    )
    fresh = order_service.get_order_detail(db, order.id)
    return _build_order_out(db, fresh)


@router.post("/{order_id}/payments", response_model=OrderOut)
def record_order_payment(
    order_id: int,
    payload: PaymentIn,
    user: User = Depends(require_admin),
    db: Session = Depends(get_db, use_cache=False),
):
    """管理员逐笔收款。提供请求号时重复提交仅入账一次，可同时校验收款前余额。"""
    order = order_service.record_payment(
        db,
        order_id,
        amount=payload.amount,
        method=payload.method,
        request_id=payload.request_id,
        expected_paid_amount=payload.expected_paid_amount,
        collected_at=payload.collected_at,
        notes=payload.notes,
        operator_id=user.id,
    )
    fresh = order_service.get_order_detail(db, order.id)
    return _build_order_out(db, fresh)


@router.post("/{order_id}/cash-adjustments", response_model=OrderOut)
def adjust_order_cash(
    order_id: int,
    payload: OrderCashAdjustmentIn,
    user: User = Depends(require_admin),
    db: Session = Depends(get_db, use_cache=False),
) -> OrderOut:
    """按单条收退款当前版本更正金额，零元即作废。保留原凭证、停发和补发记录。"""
    order_service.adjust_order_cash(db, order_id, payload, user)
    return _build_order_out(db, order_service.get_order_detail(db, order_id))


@router.put("/{order_id}/items", response_model=OrderOut)
def update_items(
    order_id: int,
    data: OrderItemsUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(require_order_editor),
):
    """编辑草稿或已生效订单明细；已生效订单必须指定版本生效期。"""
    order = order_service.update_order_items(db, order_id, data, operator_id=user.id,
                                             can_manage_shipping=user.role == UserRole.admin)
    fresh = order_service.get_order_detail(db, order.id)
    return _build_order_out(db, fresh)


@router.get("/{order_id}/events", response_model=List[OrderEventOut])
def list_events(
    order_id: int,
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    """Return the order's audit trail, newest first."""
    if db.query(Order.id).filter(Order.id == order_id).first() is None:
        raise HTTPException(status_code=404, detail=f"订单 {order_id} 不存在")
    return list_order_timeline(db, order_id)


@router.get(
    "/{order_id}/fulfillment-progress",
    response_model=List[FulfillmentProgress],
)
def get_progress(
    order_id: int,
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    """Return one ``FulfillmentProgress`` per order item, in item order."""
    order = order_service.get_order_detail(db, order_id)
    progress = order_service.compute_fulfillment_progresses(db, order)
    return [progress[item.id] for item in order.items]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _build_order_out(db: Session, order) -> OrderOut:
    """Serialise an Order with per-item progress injected.

    Pydantic's ``from_attributes`` mode handles the nested ORM
    traversal for items/allocations/targets/events automatically, but
    the per-item ``progress`` field is computed and has no ORM source —
    we splice it in by building each ``OrderItemOut`` explicitly.
    """
    from app.schemas.order import (
        EffectiveRecipientOut,
        FulfillmentAllocationOut,
        DeliverySegmentOut,
        OrderItemOut,
        PaymentOut,
        RefundOut,
    )

    invoices = (
        db.query(Invoice)
        .filter(Invoice.order_id == order.id)
        .order_by(Invoice.id)
        .all()
    )
    invoice_summary = finance_service.summarize_order_invoices(order, invoices)

    from app.models.order_source import OrderSourceDeliveryChange, OrderSourceLink
    changes = db.query(OrderSourceDeliveryChange).join(OrderSourceLink,
        OrderSourceLink.id == OrderSourceDeliveryChange.link_id).filter(OrderSourceLink.order_id == order.id).all()
    managed_targets = {change.to_target_id for change in changes if change.status == "applied"} | {
        change.from_target_id for change in changes if change.status == "applied"}
    from app.services.order_delivery_policy import target_channel, item_segments
    from app.services.postal_delivery_service import address_histories, postal_recipient_on
    histories = address_histories(db, [item.id for item in order.items])
    segments = item_segments(db, order.items, managed_targets)
    progress_by_item = order_service.compute_fulfillment_progresses(db, order)
    item_outs = []
    for item in order.items:
        progress = progress_by_item[item.id]
        allocations = [
            FulfillmentAllocationOut.model_validate(a) for a in item.allocations
        ]
        for allocation in allocations:
            for target in allocation.targets:
                target.source_delivery_managed = target.id in managed_targets
                target.resolved_shipping_channel = target_channel(item, target, managed_targets)
                if histories.get(target.id):
                    name, phone, address, code = postal_recipient_on(target, date.today(), histories[target.id])
                    target.effective_recipient = EffectiveRecipientOut(
                        recipient_name=name, recipient_phone=phone, recipient_address=address,
                        recipient_postal_code=code,
                    )
                if target.resolved_shipping_channel != target.shipping_channel:
                    target.delivery_warning = "历史目标渠道与订阅配置不一致，按原邮局订阅处理；如已补中通运费，请核对投递范围。"
        item_out = OrderItemOut.model_construct(
            id=item.id,
            publication=item.publication,
            publication_format=item.publication_format,
            fulfillment_type=item.fulfillment_type,
            billing_type=item.billing_type,
            subscription_term=item.subscription_term,
            delivery_method=item.delivery_method,
            term_start_month=item.term_start_month,
            coverage_start_mode=item.coverage_start_mode,
            coverage_start_issue=item.coverage_start_issue,
            coverage_start_date=item.coverage_start_date,
            coverage_end_date=item.coverage_end_date,
            issue_number=item.issue_number,
            issue_label=item.issue_label,
            total_quantity=item.total_quantity,
            unit_price=item.unit_price,
            subtotal=item.subtotal,
            expected_issues_at_creation=item.expected_issues_at_creation,
            status=item.status,
            notes=item.notes,
            allocations=allocations,
            delivery_segments=[DeliverySegmentOut(**segment) for segment in segments.get(item.id, [])],
            progress=progress,
        )
        item_outs.append(item_out)

    return OrderOut.model_construct(
        id=order.id,
        order_code=order.order_code,
        external_order_no=order.external_order_no,
        order_date=order.order_date,
        entry_method=order.entry_method,
        source_platform=normalize_source(order.source_platform, order.source_store)[0],
        source_store=normalize_source(order.source_platform, order.source_store)[1],
        payer_name=order.payer_name,
        payer_contact=order.payer_contact,
        payment_method=order.payment_method,
        entity_code=order.entity_code,
        entity_confirmed=order.entity_confirmed,
        payment_collector=order.payment_collector,
        total_amount=order.total_amount,
        paid_amount=order.paid_amount,
        invoice_required=order.invoice_required,
        invoice_title=order.invoice_title,
        invoice_tax_no=order.invoice_tax_no,
        invoice_recipient_email=order.invoice_recipient_email,
        invoice_state=invoice_summary.state,
        normal_invoiced_amount=invoice_summary.normal_invoiced_amount,
        remaining_invoice_amount=invoice_summary.remaining_invoice_amount,
        effective_invoicable_amount=invoice_summary.effective_invoicable_amount,
        required_red_reversal_amount=invoice_summary.required_red_reversal_amount,
        needs_red_reversal=invoice_summary.needs_red_reversal,
        status=order.status,
        commercial_status=order.commercial_status,
        refunded_amount=order.refunded_amount,
        outstanding_amount=order.outstanding_amount,
        notes=order.notes,
        created_at=order.created_at,
        updated_at=order.updated_at,
        items=item_outs,
        refunds=[RefundOut.model_validate(r) for r in order.refunds],
        payments=[PaymentOut.model_validate(p) for p in order.payments],
    )
