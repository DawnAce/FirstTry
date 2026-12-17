"""Order service.

Implements the V1.1 lifecycle for订单管理:

* ``create_order_draft`` — Persists Order + items + **v1 allocation** + targets
  in a single transaction. Status starts as ``draft``.
* ``confirm_order``      — Generates ``order_code``, computes
  ``expected_issues_at_creation`` per item, transitions to ``active``.
* ``update_order``       — Patches editable fields. Active orders restrict
  edits to non-structural fields only (V1.2 will introduce a
  version-switching flow for structural edits).
* ``void_order``         — Terminal soft-delete; the row stays for audit.
* ``list_orders``        — Filterable + paginated list view with derived
  coverage range + per-order drift detection.
* ``get_order_detail``   — Eager-loaded order with items/allocations/targets.
* ``compute_fulfillment_progress`` — Per-item progress summary including
  linked shipping detail counts.

Design decision (V1.1): we create the v1 ``FulfillmentAllocation`` during
``create_order_draft`` rather than at confirm time, because
``fulfillment_targets.allocation_id`` is ``NOT NULL`` in the schema and
targets are supplied in the draft payload. ``confirm_order`` therefore
does not re-create the allocation — it only stamps the code, snapshots
``expected_issues_at_creation`` against the live schedule, and flips
status. Reverting this requires relaxing the FK in a future migration.

All mutating helpers log an ``order_events`` row through
``order_event_logger.log_event`` so the audit trail is single-source.
"""

import enum
from bisect import bisect_left, bisect_right
from calendar import monthrange
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, List, Optional, Tuple

from fastapi import HTTPException
from sqlalchemy import case, func, or_
from sqlalchemy.orm import Session, joinedload, selectinload

from app.models import (
    FulfillmentAllocation,
    FulfillmentTarget,
    BsIssue,
    Order,
    OrderCashAdjustment,
    OrderCommercialStatus,
    OrderEntryMethod,
    OrderEventType,
    OrderItem,
    OrderStatus,
    Payment,
    PostalDelivery,
    PublicationSchedule,
    Refund,
    ShippingDetail,
)
from app.models.fulfillment_target import TargetStatus, ShippingChannel
from app.models.order_item import (
    DeliveryMethod,
    FulfillmentType,
    OrderItemStatus,
    Publication,
    SubscriptionTerm,
)
from app.models.shipping_detail import (
    ShippingDetailSourceType,
    ShippingDetailSyncStatus,
)
from app.schemas.financial_entity import EntityFilter
from app.schemas.order import (
    FulfillmentProgress,
    OrderCashAdjustmentIn,
    OrderCreate,
    OrderCancelIn,
    OrderItemsUpdate,
    OrderListRow,
    OrderUpdate,
    OrderVoidIn,
    RefundIn,
    RefundMakeupIn,
)
from app.services.expected_issues_calculator import compute_expected_issues
from app.cache import invalidate_overview_cache
from app.services.shipping_plan import (
    require_unlinked_shipping, shipped_detail_row, shipping_item_id, valid_shipping_plan_row,
)
from app.services.order_code_service import generate_order_code
from app.services.order_delivery_policy import december_delivery_pairs
from app.services.order_action_service import ActionPayload, locked_order_action, shipping_stop
from app.services.order_event_logger import log_event
from app.services.financial_entity_service import order_entity, refresh_order_entity, validate_collection
from app.services.order_pricing_service import build_pricing_preview
from app.services.postal_complaint_makeup_service import create_makeup_for_refund
from app.services.order_subscription_coverage import validate_start_selection

from app.services.order_source_identity import normalize_source, unique_order, serialized_identity, canonical_platform, platform_filter

if TYPE_CHECKING:
    from app.models.user import User


# Fields safe to edit on an ``active`` order. Structural fields
# (items / payer_name / order_date) are blocked until V1.2 introduces
# version-switching. ``entry_method`` is provenance metadata — set by
# the entry-point on creation and never editable in any status.
ACTIVE_EDITABLE_FIELDS = frozenset(
    {
        "notes",
        "payer_contact",
        "invoice_required",
        "invoice_title",
        "invoice_tax_no",
        "invoice_recipient_email",
        "payment_method",
        "payment_collector",
        "external_order_no",
        "source_platform",
        "source_store",
        "total_amount",
    }
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _serialize_for_event(val):
    """Convert a value to JSON-safe format for event payloads."""
    if val is None:
        return None
    if isinstance(val, enum.Enum):
        return val.value
    if isinstance(val, Decimal):
        return str(val)
    if isinstance(val, (date, datetime)):
        return val.isoformat()
    return val


def _targets_differ(
    current_targets: list,
    new_targets: list,
) -> bool:
    """Compare current targets with submitted targets to detect changes.

    Uses multiset comparison of normalized signatures covering all
    semantically meaningful fields.
    """
    from collections import Counter

    if len(current_targets) != len(new_targets):
        return True

    def sig(t):
        return (
            t.recipient_name,
            getattr(t, "recipient_phone", None),
            t.recipient_address,
            getattr(t, "recipient_postal_code", None),
            t.quantity,
            getattr(t, "shipping_channel", ShippingChannel.zto_outsource),
            getattr(t, "effective_from_issue", None),
            getattr(t, "effective_until_issue", None),
            getattr(t, "notes", None),
        )

    return Counter(sig(t) for t in current_targets) != Counter(sig(t) for t in new_targets)


def _update_existing_item(
    db: Session,
    order: Order,
    item: OrderItem,
    item_data,
    effective_from_issue: Optional[int],
    change_reason: Optional[str],
    operator_id: Optional[int],
    can_manage_shipping: bool,
) -> None:
    """Update an existing item's fields and create new allocation if targets changed."""
    from app.services.order_delivery_progress import has_delivery_history
    protected = has_delivery_history(db, [item.id])
    if protected:
        live_targets = [target for allocation in item.allocations if allocation.effective_until_issue is None
                        for target in allocation.targets if target.status == TargetStatus.active and target.replaced_by_target_id is None]
        immutable = ("publication", "publication_format", "fulfillment_type", "delivery_method",
                     "coverage_start_date", "coverage_end_date", "total_quantity")
        if _targets_differ(live_targets, item_data.targets) or any(getattr(item, field) != getattr(item_data, field) for field in immutable):
            raise HTTPException(409, "此订阅有转投历史，请在来源交易中撤回未执行安排或从后续刊期更正投递；不能覆盖原履约范围")
    item_diff: dict = {}
    if (item.coverage_start_date, item.coverage_end_date) != (item_data.coverage_start_date, item_data.coverage_end_date):
        outside = []
        if item_data.coverage_start_date:
            outside.append(PublicationSchedule.publish_date < item_data.coverage_start_date)
        if item_data.coverage_end_date:
            outside.append(PublicationSchedule.publish_date > item_data.coverage_end_date)
        linked = db.query(ShippingDetail.id).join(
            PublicationSchedule, PublicationSchedule.issue_number == ShippingDetail.issue_number,
        ).filter(ShippingDetail.order_id == order.id, shipping_item_id() == item.id,
                 ShippingDetail.sync_status != ShippingDetailSyncStatus.orphaned)
        if outside and item_data.coverage_start_date and item_data.coverage_end_date:
            linked = linked.filter(or_(*outside))
        if (outside or not item_data.coverage_start_date or not item_data.coverage_end_date) and linked.first():
            raise HTTPException(409, "新的覆盖日期会排除已关联发货刊期，请先核对发货计划或已发货记录，不能直接缩短覆盖范围")
    field_map = {
        "publication": item_data.publication,
        "publication_format": item_data.publication_format,
        "fulfillment_type": item_data.fulfillment_type,
        "billing_type": item_data.billing_type,
        "subscription_term": item_data.subscription_term,
        "delivery_method": item_data.delivery_method,
        "term_start_month": item_data.term_start_month,
        "coverage_start_mode": item_data.coverage_start_mode,
        "coverage_start_issue": item_data.coverage_start_issue,
        "coverage_start_date": item_data.coverage_start_date,
        "coverage_end_date": item_data.coverage_end_date,
        "issue_number": item_data.issue_number,
        "total_quantity": item_data.total_quantity,
        "unit_price": item_data.unit_price,
        "subtotal": item_data.subtotal,
        "notes": item_data.notes,
    }
    for field, new_val in field_map.items():
        old_val = getattr(item, field)
        if old_val != new_val:
            item_diff[field] = {
                "from": _serialize_for_event(old_val),
                "to": _serialize_for_event(new_val),
            }
            setattr(item, field, new_val)

    current_alloc = max(
        (a for a in item.allocations if a.effective_until_issue is None),
        key=lambda a: a.version_no,
        default=None,
    )
    current_targets = live_targets if protected else (current_alloc.targets if current_alloc else [])

    targets_changed = _targets_differ(current_targets, item_data.targets)

    version_change = {}
    if targets_changed and current_alloc:
        if order.status == OrderStatus.draft:
            # 草稿未开始履约，保留初始 allocation；收件配置可原位编辑。
            for old_target in list(current_alloc.targets):
                item.targets.remove(old_target)
                current_alloc.targets.remove(old_target)
                db.delete(old_target)
            new_alloc = current_alloc
        else:
            if current_alloc.effective_from_issue and effective_from_issue <= current_alloc.effective_from_issue:
                raise HTTPException(409, f"换址生效期须晚于已有版本起始期 {current_alloc.effective_from_issue}")
            current_alloc.effective_until_issue = effective_from_issue - 1
            new_alloc = FulfillmentAllocation(
                order_item_id=item.id,
                version_no=current_alloc.version_no + 1,
                effective_from_issue=effective_from_issue,
                effective_until_issue=None,
                change_reason=change_reason or "item targets updated",
                operator_id=operator_id,
            )
            db.add(new_alloc)
            db.flush()
            item.allocations.append(new_alloc)
            new_alloc.targets = []

        for tgt_data in item_data.targets:
            target = FulfillmentTarget(
                order_item_id=item.id,
                allocation_id=new_alloc.id,
                recipient_name=tgt_data.recipient_name,
                recipient_phone=tgt_data.recipient_phone,
                recipient_address=tgt_data.recipient_address,
                recipient_postal_code=tgt_data.recipient_postal_code,
                quantity=tgt_data.quantity,
                shipping_channel=(ShippingChannel.post_office if item_data.delivery_method == DeliveryMethod.post_office else tgt_data.shipping_channel),
                distribution_unit_id=tgt_data.distribution_unit_id,
                effective_from_issue=tgt_data.effective_from_issue,
                effective_until_issue=tgt_data.effective_until_issue,
                notes=tgt_data.notes,
            )
            db.add(target)
            new_alloc.targets.append(target)
            item.targets.append(target)

        if order.status == OrderStatus.active:
            from app.services.order_shipping_sync_service import rebind_unshipped_plans

            db.flush()
            # 先按收件信息匹配原样保留的目标。剩余目标只有一对时才可确定换址关系。
            unmatched = list(new_alloc.targets)
            replaced = {}
            remaining = []
            for old in current_targets:
                same = [new for new in unmatched if not _targets_differ([old], [new])]
                if len(same) == 1:
                    replaced[old.id] = same[0]
                    unmatched.remove(same[0])
                else:
                    remaining.append(old)
            if len(remaining) == len(unmatched) == 1:
                replaced[remaining[0].id] = unmatched[0]
            affected = rebind_unshipped_plans(
                db, item, effective_from_issue, replaced, can_manage_shipping=can_manage_shipping,
            )
            for old in current_targets:
                if old.id in replaced:
                    old.replaced_by_target_id = replaced[old.id].id
            version_change = {
                "previous_allocation_id": current_alloc.id, "allocation_id": new_alloc.id,
                "target_replacements": [{"from": old_id, "to": new.id} for old_id, new in replaced.items()],
                "updated_shipping_ids": affected,
            }

    if item_diff or targets_changed:
        log_event(
            db,
            order_id=order.id,
            event_type=OrderEventType.item_modified,
            payload={
                "item_id": item.id,
                "field_diff": item_diff if item_diff else None,
                "targets_changed": targets_changed,
                **version_change,
                "effective_from_issue": effective_from_issue,
                "change_reason": change_reason,
            },
            operator_id=operator_id,
        )


def _add_new_item(
    db: Session,
    order: Order,
    item_data,
    effective_from_issue: Optional[int],
    change_reason: Optional[str],
    operator_id: Optional[int],
) -> None:
    """Create a brand new item + allocation v1 + targets."""
    item = OrderItem(
        order_id=order.id,
        publication=item_data.publication,
        publication_format=item_data.publication_format,
        fulfillment_type=item_data.fulfillment_type,
        billing_type=item_data.billing_type,
        subscription_term=item_data.subscription_term,
        delivery_method=item_data.delivery_method,
        term_start_month=item_data.term_start_month,
        coverage_start_mode=item_data.coverage_start_mode,
        coverage_start_issue=item_data.coverage_start_issue,
        coverage_start_date=item_data.coverage_start_date,
        coverage_end_date=item_data.coverage_end_date,
        issue_number=item_data.issue_number,
        issue_label=item_data.issue_label,
        total_quantity=item_data.total_quantity,
        unit_price=item_data.unit_price,
        subtotal=item_data.subtotal,
        notes=item_data.notes,
    )
    db.add(item)
    db.flush()
    order.items.append(item)
    item.allocations = []
    item.targets = []

    alloc = FulfillmentAllocation(
        order_item_id=item.id,
        version_no=1,
        effective_from_issue=effective_from_issue,
        effective_until_issue=None,
        change_reason=change_reason or "new item added to active order",
        operator_id=operator_id,
    )
    db.add(alloc)
    db.flush()
    item.allocations.append(alloc)
    alloc.targets = []

    for tgt_data in item_data.targets:
        target = FulfillmentTarget(
            order_item_id=item.id,
            allocation_id=alloc.id,
            recipient_name=tgt_data.recipient_name,
            recipient_phone=tgt_data.recipient_phone,
            recipient_address=tgt_data.recipient_address,
            recipient_postal_code=tgt_data.recipient_postal_code,
            quantity=tgt_data.quantity,
            shipping_channel=(ShippingChannel.post_office if item_data.delivery_method == DeliveryMethod.post_office else tgt_data.shipping_channel),
            distribution_unit_id=tgt_data.distribution_unit_id,
            effective_from_issue=tgt_data.effective_from_issue,
            effective_until_issue=tgt_data.effective_until_issue,
            notes=tgt_data.notes,
        )
        db.add(target)
        alloc.targets.append(target)
        item.targets.append(target)

    log_event(
        db,
        order_id=order.id,
        event_type=OrderEventType.item_added,
        payload={
            "item_id": item.id,
            "effective_from_issue": effective_from_issue,
            "change_reason": change_reason,
        },
        operator_id=operator_id,
    )


# ---------------------------------------------------------------------------
# Writes
# ---------------------------------------------------------------------------


def _build_order_items(
    db: Session,
    order: Order,
    items_data,
    operator_id: Optional[int],
    *,
    apply_package_pricing: bool,
) -> List[OrderItem]:
    """Create OrderItem + v1 FulfillmentAllocation + FulfillmentTargets for each
    item under ``order`` (which must already be flushed so ``order.id`` is set).
    Returns the created items.

    When ``apply_package_pricing`` is True (manual entry), a standard
    subscription item (term != custom, with delivery_method + term_start_month)
    has its coverage/price auto-filled from ``build_pricing_preview``. Import
    paths pass False: they carry the actual paid price/coverage resolved upstream
    and must not be overwritten by the standard package price table.
    """
    created: List[OrderItem] = []
    for item_data in items_data:
        validate_start_selection(db, item_data)
        coverage_start_date = item_data.coverage_start_date
        coverage_end_date = item_data.coverage_end_date
        unit_price = item_data.unit_price
        subtotal = item_data.subtotal
        if (
            apply_package_pricing
            and item_data.coverage_start_mode is None
            and item_data.subscription_term is not None
            and item_data.subscription_term != SubscriptionTerm.custom
            and item_data.delivery_method is not None
            and item_data.term_start_month is not None
        ):
            preview = build_pricing_preview(
                db,
                subscription_term=item_data.subscription_term,
                delivery_method=item_data.delivery_method,
                term_start_month=item_data.term_start_month,
                total_quantity=item_data.total_quantity,
            )
            coverage_start_date = preview.coverage_start_date
            coverage_end_date = preview.coverage_end_date
            unit_price = preview.unit_price
            subtotal = preview.subtotal

        item = OrderItem(
            order_id=order.id,
            publication=item_data.publication,
            publication_format=item_data.publication_format,
            fulfillment_type=item_data.fulfillment_type,
            billing_type=item_data.billing_type,
            subscription_term=item_data.subscription_term,
            delivery_method=item_data.delivery_method,
            term_start_month=item_data.term_start_month,
            coverage_start_mode=item_data.coverage_start_mode,
            coverage_start_issue=item_data.coverage_start_issue,
            coverage_start_date=coverage_start_date,
            coverage_end_date=coverage_end_date,
            issue_number=item_data.issue_number,
            issue_label=item_data.issue_label,
            total_quantity=item_data.total_quantity,
            unit_price=unit_price,
            subtotal=subtotal,
            notes=item_data.notes,
        )
        db.add(item)
        db.flush()

        allocation = FulfillmentAllocation(
            order_item_id=item.id,
            version_no=1,
            effective_from_issue=None,
            effective_until_issue=None,
            change_reason="initial",
            operator_id=operator_id,
        )
        db.add(allocation)
        db.flush()

        for tgt_data in item_data.targets:
            target = FulfillmentTarget(
                order_item_id=item.id,
                allocation_id=allocation.id,
                recipient_name=tgt_data.recipient_name,
                recipient_phone=tgt_data.recipient_phone,
                recipient_address=tgt_data.recipient_address,
                recipient_postal_code=tgt_data.recipient_postal_code,
                quantity=tgt_data.quantity,
                shipping_channel=(ShippingChannel.post_office if item_data.delivery_method == DeliveryMethod.post_office else tgt_data.shipping_channel),
                distribution_unit_id=tgt_data.distribution_unit_id,
                effective_from_issue=tgt_data.effective_from_issue,
                effective_until_issue=tgt_data.effective_until_issue,
                notes=tgt_data.notes,
            )
            db.add(target)

        created.append(item)

    db.flush()
    return created


@serialized_identity
def create_order_draft(
    db: Session,
    data: OrderCreate,
    created_by: Optional[int] = None,
) -> Order:
    """Persist a new draft order with items + v1 allocation + targets.

    Returns the refreshed ``Order`` after a successful commit. Caller is
    expected to surface validation errors via the Pydantic schema before
    calling this function — there is no business validation here beyond
    what the model constraints enforce.
    """
    platform, store = normalize_source(data.source_platform, data.source_store, validate=True)
    if data.external_order_no and unique_order(db, data.external_order_no.strip(), platform, store, lock=True):
        raise HTTPException(409, "该来源交易已有订单，请打开原订单核对，不要重复新建")
    order = Order(
        order_date=data.order_date,
        # 录入方式 provenance 由服务端控制，不信任客户端传入值。
        # 本路径仅服务于手工录入入口（FastAPI 前端表单），固定写 manual。
        # Excel 批量导入 / API 同步由各自的入口函数固定写 `excel_import` / `api_sync`。
        entry_method=OrderEntryMethod.manual,
        source_platform=platform,
        source_store=store,
        entity_code=data.entity_code or order_entity(platform, store, data.payment_method),
        entity_confirmed=data.entity_code is not None,
        external_order_no=(data.external_order_no or "").strip() or None,
        payer_name=data.payer_name,
        payer_contact=data.payer_contact,
        payment_method=data.payment_method,
        payment_collector=data.payment_collector,
        total_amount=data.total_amount,
        paid_amount=data.paid_amount,
        original_amount=data.original_amount,
        invoice_required=data.invoice_required,
        invoice_title=data.invoice_title,
        invoice_tax_no=data.invoice_tax_no,
        invoice_recipient_email=data.invoice_recipient_email,
        notes=data.notes,
        status=OrderStatus.draft,
        created_by=created_by,
    )
    if order.paid_amount:
        validate_collection(order)
    db.add(order)
    db.flush()

    _build_order_items(db, order, data.items, created_by, apply_package_pricing=True)

    log_event(
        db,
        order_id=order.id,
        event_type=OrderEventType.created,
        payload={
            # 与 order.entry_method 保持一致（服务端硬设的 manual），不读 data
            "entry_method": OrderEntryMethod.manual.value,
            "items_count": len(data.items),
            **({"entity_code": data.entity_code} if data.entity_code else {}),
        },
        operator_id=created_by,
    )
    from app.services.postal_renewal_service import link_deliveries_for_order

    link_deliveries_for_order(db, order)
    db.commit()
    db.refresh(order)
    return order


def create_imported_order(
    db: Session,
    data: OrderCreate,
    *,
    order_code: str,
    import_batch_id: Optional[int] = None,
    import_row_no: Optional[int] = None,
    import_source_sheet: Optional[str] = None,
    commercial_status: Optional[OrderCommercialStatus] = None,
    source_status_raw: Optional[str] = None,
    is_historical_archive: bool = False,
    operator_id: Optional[int] = None,
) -> Order:
    """Create an **active** order from one batch-import row.

    Unlike :func:`create_order_draft` this entry point:

    * forces ``entry_method=excel_import`` (provenance is owned by the entry
      point, never trusted from the row);
    * stamps the import hook columns and emits the ``imported`` audit event;
    * assigns the (pre-allocated) ``order_code`` and snapshots
      ``expected_issues_at_creation`` — i.e. confirm-on-commit straight to
      ``active`` so the order is list-visible and shipping-syncable;
    * carries the actual paid price / coverage as-is (no package-price override);
    * **does not commit** — the import service builds many orders and commits
      the whole batch once, so a mid-batch failure rolls the entire batch back.

    The caller is responsible for allocating a unique ``order_code`` (see
    ``order_code_service.allocate_order_codes``) and for committing.
    """
    platform, store = normalize_source(data.source_platform, data.source_store, validate=True)
    order = Order(
        order_code=order_code,
        order_date=data.order_date,
        entry_method=OrderEntryMethod.excel_import,
        source_platform=platform,
        source_store=store,
        entity_code=data.entity_code or order_entity(platform, store, data.payment_method),
        entity_confirmed=data.entity_code is not None,
        campaign=data.campaign,
        external_order_no=(data.external_order_no or "").strip() or None,
        payer_name=data.payer_name,
        payer_contact=data.payer_contact,
        payment_method=data.payment_method,
        payment_collector=data.payment_collector,
        total_amount=data.total_amount,
        paid_amount=data.paid_amount,
        original_amount=data.original_amount,
        invoice_required=data.invoice_required,
        invoice_title=data.invoice_title,
        invoice_tax_no=data.invoice_tax_no,
        invoice_recipient_email=data.invoice_recipient_email,
        notes=data.notes,
        status=OrderStatus.active,
        commercial_status=commercial_status,
        source_status_raw=source_status_raw,
        is_historical_archive=is_historical_archive,
        import_batch_id=import_batch_id,
        import_row_no=import_row_no,
        import_source_sheet=import_source_sheet,
        created_by=operator_id,
    )
    db.add(order)
    db.flush()

    items = _build_order_items(
        db, order, data.items, operator_id, apply_package_pricing=False
    )

    for item in items:
        item.expected_issues_at_creation = compute_expected_issues(
            db,
            coverage_start=item.coverage_start_date,
            coverage_end=item.coverage_end_date,
            fulfillment_type=item.fulfillment_type,
            publication=item.publication,
        )

    log_event(
        db,
        order_id=order.id,
        event_type=OrderEventType.imported,
        payload={
            "entry_method": OrderEntryMethod.excel_import.value,
            "order_code": order.order_code,
            "external_order_no": data.external_order_no,
            "import_batch_id": import_batch_id,
            "import_row_no": import_row_no,
            "items_count": len(data.items),
        },
        operator_id=operator_id,
    )
    from app.services.postal_renewal_service import link_deliveries_for_order

    link_deliveries_for_order(db, order)
    db.flush()
    return order


def confirm_order(
    db: Session,
    order_id: int,
    operator_id: Optional[int] = None,
) -> Order:
    """Generate code, snapshot expected_issues, transition draft → active.

    Idempotency: HTTP 409 if the order is already ``active`` or ``void``.
    """
    order = db.query(Order).filter(Order.id == order_id).first()
    if order is None:
        raise HTTPException(status_code=404, detail=f"订单 {order_id} 不存在")
    if order.status == OrderStatus.active:
        raise HTTPException(status_code=409, detail="订单已激活")
    if order.status == OrderStatus.void:
        raise HTTPException(
            status_code=409, detail="已作废的订单无法确认"
        )

    if not order.order_code:
        order.order_code = generate_order_code(db, order.order_date.year)

    for item in order.items:
        validate_start_selection(db, item)
        item.expected_issues_at_creation = compute_expected_issues(
            db,
            coverage_start=item.coverage_start_date,
            coverage_end=item.coverage_end_date,
            fulfillment_type=item.fulfillment_type,
            publication=item.publication,
        )

    order.status = OrderStatus.active
    log_event(
        db,
        order_id=order.id,
        event_type=OrderEventType.confirmed,
        payload={"order_code": order.order_code},
        operator_id=operator_id,
    )
    from app.services.postal_renewal_service import link_deliveries_for_order

    link_deliveries_for_order(db, order)
    db.commit()
    db.refresh(order)
    return order


def _get_order_for_update(db: Session, order_id: int) -> Order:
    order = db.query(Order).filter(Order.id == order_id).populate_existing().with_for_update().first()
    if order is None:
        raise HTTPException(status_code=404, detail=f"订单 {order_id} 不存在")
    return order


@serialized_identity
def update_order(
    db: Session,
    order_id: int,
    data: OrderUpdate,
    operator_id: Optional[int] = None,
    *,
    can_manage_finance: bool = True,
    can_manage_postal: bool = True,
) -> Order:
    """Patch editable fields. Active orders restrict to ACTIVE_EDITABLE_FIELDS.

    The diff is recorded in the ``modified`` event payload so the audit
    log shows exactly what changed. Voided orders cannot be updated.
    """
    order = _get_order_for_update(db, order_id)
    if order.status == OrderStatus.void:
        raise HTTPException(status_code=409, detail="已作废的订单无法修改")

    update_dict = data.model_dump(exclude_unset=True)
    is_active = order.status == OrderStatus.active
    if "paid_amount" in update_dict and (is_active or not can_manage_finance):
        if update_dict.pop("paid_amount") != order.paid_amount:
            if not can_manage_finance:
                raise HTTPException(403, "手工修改已付金额需要管理员权限")
            raise HTTPException(status_code=422, detail="生效订单不能直接修改已付金额，请通过收款/退款流水操作")

    deliveries_to_unlink: list[PostalDelivery] = []
    if {"source_platform", "source_store", "external_order_no"} & update_dict.keys():
        platform, store = normalize_source(update_dict.get("source_platform", order.source_platform),
                                           update_dict.get("source_store", order.source_store), validate=True)
        number = (update_dict.get("external_order_no", order.external_order_no) or "").strip() or None
        from app.services.order_source_identity import matching_orders
        if number and any(row.id != order.id for row in matching_orders(db, number, platform, store, lock=True)):
            raise HTTPException(409, "该来源交易已有其他订单，请先核对重复订单")
        before = (*normalize_source(order.source_platform, order.source_store), order.external_order_no)
        if before != (platform, store, number):
            from app.models.order_source import OrderSourceLink
            if db.query(OrderSourceLink.id).filter_by(order_id=order.id, active=1).first():
                raise HTTPException(409, "订单已关联来源交易，不能直接改写交易身份，请先在来源交易核对关联")
        if "external_order_no" in update_dict and order.external_order_no != number:
            linked = db.query(PostalDelivery).filter_by(order_id=order.id).with_for_update().all()
            deliveries_to_unlink = [row for row in linked if row.external_order_no != number]
            if deliveries_to_unlink and not can_manage_postal:
                raise HTTPException(403, "修改来源单号会解除邮局关联，请由管理员处理")
        update_dict.update(source_platform=platform, source_store=store)

    diff: dict = {}
    refresh_order_entity(db, order, update_dict, diff)
    items_update = update_dict.pop("items_update", None)
    for field, new_val in update_dict.items():
        if field == "external_order_no":
            new_val = (new_val or "").strip() or None
        if is_active and field not in ACTIVE_EDITABLE_FIELDS:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"字段「{field}」不可在已激活订单上修改"
                    "（结构性修改将于 V1.2 版本支持）"
                ),
            )
        old_val = getattr(order, field, None)
        if old_val != new_val:
            diff[field] = {
                "from": _serialize_for_event(old_val),
                "to": _serialize_for_event(new_val),
            }
            setattr(order, field, new_val)

    if "paid_amount" in diff and order.paid_amount:
        validate_collection(order)
    if diff:
        log_event(
            db,
            order_id=order.id,
            event_type=OrderEventType.modified,
            payload={"diff": diff},
            operator_id=operator_id,
        )
        from app.services.postal_renewal_service import link_deliveries_for_order, sync_delivery_ticket_order

        for delivery in deliveries_to_unlink:
            delivery.order_id = None
            delivery.order_item_id = None
            delivery.fulfillment_target_id = None
            sync_delivery_ticket_order(db, delivery)
        link_deliveries_for_order(db, order)
    if items_update is not None:
        update_order_items(db, order.id, data.items_update, operator_id=operator_id, commit=False,
                           can_manage_shipping=can_manage_postal)
    db.commit()
    if items_update is not None:
        invalidate_overview_cache()
    db.refresh(order)
    return order


def _execute_order_action(
    db: Session,
    order_id: int,
    payload: ActionPayload,
    operator_id: int | None,
    *,
    cancelled_at: date | None = None,
) -> Order:
    order = _get_order_for_update(db, order_id)
    plan = locked_order_action(db, order, payload)
    impact = plan.impact
    try:
        previous_status = order.commercial_status
        order.status = plan.status
        order.commercial_status = plan.commercial_status
        order.refunded_amount = impact.refunded_amount_after
        plan.stop.apply(db, impact.stop_from_issue, operator_id)
        event_data = {"reason": payload.reason, **plan.event_fields()}
        if isinstance(payload, RefundIn):
            event_type = OrderEventType.refunded
            refund = Refund(
                order_id=order.id, amount=impact.refund_amount, reason=payload.reason,
                commercial_status_before=previous_status.value if previous_status else None,
                order_item_id=impact.item_ids[0] if impact.item_ids else None,
                stop_from_issue=impact.stop_from_issue, refunded_at=payload.refunded_at or date.today(),
                operator_id=operator_id,
            )
            db.add(refund)
            db.flush()
            event_data["refund_id"] = refund.id
            makeup_task_id = None
            if payload.makeup:
                makeup_task_id = create_makeup_for_refund(db, order, refund, payload.makeup, operator_id).id
            event_data.update(
                amount=str(impact.refund_amount), order_item_id=refund.order_item_id,
                additional_stop_item_ids=impact.item_ids[1:], stop_from_issue=impact.stop_from_issue,
                is_full=plan.commercial_status == OrderCommercialStatus.refunded,
                refunded_amount_total=str(order.refunded_amount), makeup_task_id=makeup_task_id,
            )
        elif isinstance(payload, OrderCancelIn):
            event_type = OrderEventType.cancelled
            event_data["refund_amount"] = str(impact.refund_amount)
            if impact.refund_amount > 0:
                db.add(Refund(
                    order_id=order.id, amount=impact.refund_amount, reason=f"订单取消：{payload.reason}",
                    refunded_at=cancelled_at or date.today(), operator_id=operator_id,
                ))
        else:
            event_type = OrderEventType.voided
        log_event(db, order_id=order.id, event_type=event_type, payload=event_data, operator_id=operator_id)
        db.commit()
    except Exception:
        db.rollback()
        raise
    invalidate_overview_cache()
    db.refresh(order)
    return order


def void_order(
    db: Session,
    order_id: int,
    reason: str,
    operator_id: Optional[int] = None,
    *,
    preview_token: str | None = None,
) -> Order:
    """作废只停止未寄履约，保留财务和已寄历史。"""
    return _execute_order_action(
        db, order_id, OrderVoidIn(reason=reason, preview_token=preview_token), operator_id,
    )


# Statuses a hard delete is allowed from. Business/active orders must be voided
# first — deletion is for clearing drafts, mistakes and test leftovers, not for
# retiring live subscriptions (those keep their audit trail via 作废).
_DELETABLE_STATUSES = {OrderStatus.draft, OrderStatus.void}


def delete_order(
    db: Session,
    order_id: int,
    operator: Optional["User"] = None,
) -> dict:
    """Hard-delete an order. Only ``draft`` / ``void`` orders with NO generated
    shipping details may be removed.

    Guards (return a friendly 409 instead of a raw DB error):
    * status must be draft or void — active orders must be voided first.
    * the order must have produced no ``shipping_details`` — the ``orders`` FK on
      that table is ``ON DELETE RESTRICT`` at the DB level, so deleting one that
      shipped would fail anyway; we surface a clear message first.

    Orders with payment, refund or invoice records are retained for audit.
    ``postal_*`` rows survive with their ``order_id`` set
    NULL (real delivery records, not owned by the order). The removal is logged
    to ``operation_logs`` (the order's own event rows are gone with it).
    """
    from app.services.operation_log_service import record_operation

    from app.models import Invoice
    from app.models.order_source import OrderSourceLink
    order = _get_order_for_update(db, order_id)
    if db.query(OrderSourceLink.id).filter(OrderSourceLink.order_id == order_id).first():
        raise HTTPException(409, "订单存在原始交易或关联历史，需保留记录；如需停发请使用作废")

    if order.status not in _DELETABLE_STATUSES:
        raise HTTPException(
            status_code=409,
            detail="仅草稿或已作废订单可删除，请先作废后再删除",
        )
    for model in (Payment, Refund, Invoice):
        if db.query(model.id).filter(model.order_id == order_id).with_for_update().first():
            raise HTTPException(409, "订单已有收退款或发票记录，需保留原始凭证")
    shipped = (
        db.query(ShippingDetail)
        .filter(ShippingDetail.order_id == order_id)
        .count()
    )
    if shipped > 0:
        raise HTTPException(
            status_code=409,
            detail=f"该订单已生成 {shipped} 条发货明细，不能删除；如需停发请改用作废",
        )

    label = order.order_code or order.external_order_no or f"#{order.id}"
    record_operation(
        db,
        user=operator,
        table_name="orders",
        record_id=order.id,
        record_name=label,
        action="delete_order",
    )
    db.delete(order)
    db.commit()
    return {"id": order_id, "label": label}


def bulk_delete_orders(
    db: Session,
    order_ids: List[int],
    operator: Optional["User"] = None,
) -> dict:
    """Delete many orders. Per-order failure (404 / 409 — not deletable) is
    collected, not aborting the batch; each delete commits independently."""
    succeeded: List[int] = []
    failed: List[dict] = []
    for oid in order_ids:
        try:
            delete_order(db, oid, operator=operator)
            succeeded.append(oid)
        except HTTPException as exc:
            failed.append({"order_id": oid, "detail": str(exc.detail)})
    return {"succeeded": succeeded, "failed": failed}


def _as_money(value) -> Decimal:
    """Coerce a possibly-None/int/float DB amount to a 2-dp Decimal."""
    return Decimal(str(value if value is not None else 0))


def refund_order(
    db: Session,
    order_id: int,
    *,
    amount: Decimal,
    reason: Optional[str] = None,
    order_item_id: Optional[int] = None,
    item_ids: Optional[list[int]] = None,
    stop_from_issue: Optional[int] = None,
    refunded_at: Optional[date] = None,
    operator_id: Optional[int] = None,
    makeup: Optional[RefundMakeupIn] = None,
    preview_token: str | None = None,
) -> Order:
    """部分退款按明细和起始期停发，纯退钱保留履约，累计全退停止全部未寄。"""
    try:
        payload = RefundIn(
            amount=amount, reason=reason, order_item_id=order_item_id, item_ids=item_ids,
            stop_from_issue=stop_from_issue, refunded_at=refunded_at, makeup=makeup, preview_token=preview_token,
        )
    except ValueError as exc:
        raise HTTPException(422, "请核对退款金额、明细及停发范围") from exc
    return _execute_order_action(db, order_id, payload, operator_id)


def cancel_order(
    db: Session,
    order_id: int,
    *,
    reason: str,
    refunded_at: Optional[date] = None,
    operator_id: Optional[int] = None,
    preview_token: str | None = None,
) -> Order:
    """取消时按实收减已退登记剩余退款，停止全部未寄履约。"""
    return _execute_order_action(
        db, order_id, OrderCancelIn(reason=reason, preview_token=preview_token), operator_id,
        cancelled_at=refunded_at,
    )


def record_payment(
    db: Session,
    order_id: int,
    *,
    amount: Decimal,
    method: Optional[str] = None,
    collected_at: Optional[date] = None,
    notes: Optional[str] = None,
    operator_id: Optional[int] = None,
    request_id: str | None = None,
    expected_paid_amount: Decimal | None = None,
) -> Order:
    """记一笔收款（到账）：建收款流水行 + 累加 ``paid_amount`` + 记审计事件。

    收款是商业事件，不动内部 ``OrderStatus``。允许超付应收（预付/定金/应收后调），
    不硬拦；欠款按 max(0, 应收 − 实付) 展示。
    """
    order = _get_order_for_update(db, order_id)
    if order.status == OrderStatus.void:
        raise HTTPException(status_code=409, detail="已作废的订单无法收款")
    if order.commercial_status == OrderCommercialStatus.cancelled:
        raise HTTPException(status_code=409, detail="已取消的订单无法收款")

    amount = _as_money(amount)
    if amount <= 0:
        raise HTTPException(status_code=422, detail="收款金额必须大于 0")

    if request_id:
        existing = db.query(Payment).filter_by(order_id=order_id, request_id=request_id).with_for_update().first()
        if existing:
            if (existing.amount != amount or existing.method != method or existing.notes != notes
                    or existing.operator_id != operator_id or (collected_at and collected_at != existing.collected_at)):
                raise HTTPException(409, "收款请求已使用，请核对原流水")
            return order
    if expected_paid_amount is not None and order.paid_amount != expected_paid_amount:
        raise HTTPException(409, "已有新的收款记录，请刷新订单并核对到账金额")
    if _as_money(order.paid_amount) + amount >= Decimal("100000000"):
        raise HTTPException(422, "累计收款超过可登记金额")
    validate_collection(order, method)
    payment = Payment(
        order_id=order.id, amount=amount, method=method, collected_at=collected_at or date.today(),
        notes=notes, operator_id=operator_id, request_id=request_id,
    )
    db.add(payment)
    db.flush()
    order.paid_amount = _as_money(order.paid_amount) + amount
    log_event(
        db,
        order_id=order.id,
        event_type=OrderEventType.payment_recorded,
        payload={
            "payment_id": payment.id,
            "amount": str(amount),
            "method": method,
            "paid_amount_total": str(order.paid_amount),
            "notes": notes,
        },
        operator_id=operator_id,
    )
    db.commit()
    db.refresh(order)
    return order


def adjust_order_cash(db: Session, order_id: int, data: OrderCashAdjustmentIn, user: "User") -> None:
    """按原流水的有效金额差额更新累计值，保留订单录入或导入时已有的实付基数。"""
    from app.services.operation_log_service import record_operation

    order = _get_order_for_update(db, order_id)
    if order.status != OrderStatus.active or order.commercial_status in (
        OrderCommercialStatus.refunded, OrderCommercialStatus.cancelled,
    ):
        raise HTTPException(409, "只能更正生效且未全退、未取消的订单流水")
    payment = data.kind == "payment"
    model = Payment if payment else Refund
    entry = db.query(model).filter_by(order_id=order_id, id=data.entry_id).with_for_update().first()
    if not entry:
        raise HTTPException(404, "本订单找不到该收退款流水")
    source = {"payment_id" if payment else "refund_id": entry.id}
    last = (db.query(OrderCashAdjustment).filter_by(**source)
            .order_by(OrderCashAdjustment.version.desc()).with_for_update().first())
    before = last.amount_after if last else entry.amount
    if data.expected_version != (last.version if last else 0) or before == 0:
        raise HTTPException(409, "该流水已更正或作废，请刷新订单后核对")
    if before == data.amount:
        raise HTTPException(422, "更正金额与当前金额相同")

    delta = data.amount - before
    paid = order.paid_amount + (delta if payment else 0)
    refunded = order.refunded_amount + (0 if payment else delta)
    if min(paid, refunded) < 0 or paid < refunded or paid >= Decimal("100000000"):
        raise HTTPException(409, "更正后金额超出范围或退款超过累计实收，请核对流水")
    if paid == refunded and refunded > 0:
        raise HTTPException(409, "更正会触发全额退款，请通过记退款核对停发影响")
    if payment and delta > 0:
        validate_collection(order, entry.method)
    if not payment and not refunded and order.commercial_status == OrderCommercialStatus.partial_refund:
        # 多次部分退款可按任意顺序作废。最初的非部分退款状态才是本轮售后前的状态。
        original = (db.query(Refund).filter(Refund.order_id == order_id, or_(
            Refund.commercial_status_before.is_(None),
            Refund.commercial_status_before != OrderCommercialStatus.partial_refund.value,
        )).order_by(Refund.id.desc()).with_for_update().first())
        order.commercial_status = OrderCommercialStatus(original.commercial_status_before) if (
            original and original.commercial_status_before
        ) else None
    order.paid_amount, order.refunded_amount = paid, refunded
    revision = OrderCashAdjustment(
        **source, version=data.expected_version + 1, amount_before=before, amount_after=data.amount,
        reason=data.reason, operator_id=user.id,
    )
    db.add(revision)
    action = "order_cash_adjustment" if data.amount else "order_cash_void"
    audit = {
        **source, "action": action, "version": revision.version, "reason": data.reason,
        "amount_before": str(before), "amount_after": str(data.amount),
        "paid_amount_total": str(paid), "refunded_amount_total": str(refunded),
    }
    record_operation(db, user=user, table_name="orders", record_id=order.id, record_name=order.order_code,
                     action=action, changes=audit)
    log_event(db, order_id, OrderEventType.modified, payload=audit, operator_id=user.id)
    db.commit()
    invalidate_overview_cache()


def bulk_confirm_orders(
    db: Session,
    order_ids: List[int],
    operator_id: Optional[int] = None,
) -> dict:
    """Confirm many orders. Each is committed independently; a per-order failure
    (404 / 409 — e.g. already active) is collected, not aborting the batch."""
    succeeded: List[int] = []
    failed: List[dict] = []
    for oid in order_ids:
        try:
            confirm_order(db, oid, operator_id=operator_id)
            succeeded.append(oid)
        except HTTPException as exc:
            failed.append({"order_id": oid, "detail": str(exc.detail)})
    return {"succeeded": succeeded, "failed": failed}


def bulk_void_orders(
    db: Session,
    order_ids: List[int],
    reason: str,
    operator_id: Optional[int] = None,
    *,
    preview_tokens: dict[int, str] | None = None,
) -> dict:
    """Void many orders (with one shared reason). Per-order failure collected,
    batch continues; each void commits independently (orphans its shipping rows)."""
    if preview_tokens is not None and set(order_ids) != set(preview_tokens):
        raise HTTPException(422, "批量作废预览须覆盖本次选择的每一笔订单")
    succeeded: List[int] = []
    failed: List[dict] = []
    for oid in order_ids:
        try:
            token = preview_tokens[oid] if preview_tokens is not None else None
            void_order(db, oid, reason=reason, operator_id=operator_id, preview_token=token)
            succeeded.append(oid)
        except HTTPException as exc:
            db.rollback()
            failed.append({"order_id": oid, "detail": str(exc.detail)})
    return {"succeeded": succeeded, "failed": failed}


def update_order_items(
    db: Session,
    order_id: int,
    data: "OrderItemsUpdate",
    operator_id: Optional[int] = None,
    *,
    commit: bool = True,
    can_manage_shipping: bool = True,
) -> Order:
    """Edit draft items or update active items with versioned allocations.

    For each submitted item:
    - Items with ``id`` matching an existing item: update item-level fields
      in place; if targets changed, close current allocation and create a
      new version.
    - Items without ``id``: create as new (item + allocation v1 + targets).
    - Existing items NOT in the submitted list: mark as cancelled.

    ``data.effective_from_issue`` controls the boundary between the old
    and new allocation versions.
    """
    order = (
        db.query(Order)
        .options(
            selectinload(Order.items)
            .selectinload(OrderItem.allocations)
            .selectinload(FulfillmentAllocation.targets)
        )
        .filter(Order.id == order_id)
        .with_for_update()
        .first()
    )

    if order is None:
        raise HTTPException(status_code=404, detail=f"订单 {order_id} 不存在")
    if order.status not in {OrderStatus.draft, OrderStatus.active}:
        raise HTTPException(409, "仅可编辑草稿或已生效订单的明细")
    if order.status == OrderStatus.active and data.effective_from_issue is None:
        raise HTTPException(422, "已生效订单必须填写生效起始期号")
    for item_data in data.items:
        validate_start_selection(db, item_data)

    existing_items = {
        item.id: item for item in order.items if item.status == OrderItemStatus.active
    }
    submitted_ids = {it.id for it in data.items if it.id is not None}
    from app.services.order_delivery_progress import has_delivery_history
    removed = set(existing_items) - submitted_ids
    if removed and has_delivery_history(db, list(removed)):
        raise HTTPException(409, "含转投历史的订阅不能直接移除，请使用订单退款或停发流程")

    unknown_ids = submitted_ids - set(existing_items.keys())
    if unknown_ids:
        raise HTTPException(
            status_code=422,
            detail=f"以下明细不属于该已激活订单：{sorted(unknown_ids)}",
        )

    id_list = [it.id for it in data.items if it.id is not None]
    if len(id_list) != len(set(id_list)):
        raise HTTPException(
            status_code=422,
            detail="请求中存在重复的明细 ID",
        )

    orphaned_by_item: dict[int, list[int]] = {}
    if removed and order.status == OrderStatus.active:
        stop = shipping_stop(db, order, sorted(removed), data.effective_from_issue, lock=True)
        if stop.retained_quantity or stop.partial:
            raise HTTPException(409, "移除范围内已有实寄，请选择尚未发货的后续生效期")
        if (stop.unshipped or stop.deferrals) and not can_manage_shipping:
            raise HTTPException(403, "移除范围内已有发货或合寄计划，请由管理员处理")
        require_unlinked_shipping(db, [row.id for row in stop.unshipped])
        stop.apply(db, data.effective_from_issue, operator_id)
        item_for_target = {
            target.id: item_id for item_id in removed
            for allocation in existing_items[item_id].allocations for target in allocation.targets
        }
        for row in stop.unshipped:
            removed_id = row.order_item_id or item_for_target[row.fulfillment_target_id]
            orphaned_by_item.setdefault(removed_id, []).append(row.id)

    for item_id, item in existing_items.items():
        if item_id not in submitted_ids:
            item.status = OrderItemStatus.cancelled
            for alloc in item.allocations:
                if alloc.effective_until_issue is None:
                    if data.effective_from_issue is not None:
                        alloc.effective_until_issue = data.effective_from_issue - 1
            log_event(
                db,
                order_id=order.id,
                event_type=OrderEventType.item_removed,
                payload={
                    "item_id": item_id,
                    "orphaned_shipping_ids": orphaned_by_item.get(item_id, []),
                    "effective_from_issue": data.effective_from_issue,
                    "change_reason": data.change_reason,
                },
                operator_id=operator_id,
            )

    for item_data in data.items:
        if item_data.id is not None and item_data.id in existing_items:
            item = existing_items[item_data.id]
            _update_existing_item(
                db,
                order,
                item,
                item_data,
                data.effective_from_issue,
                data.change_reason,
                operator_id,
                can_manage_shipping,
            )
        else:
            _add_new_item(
                db,
                order,
                item_data,
                data.effective_from_issue,
                data.change_reason,
                operator_id,
            )

    from app.services.postal_renewal_service import link_deliveries_for_order

    link_deliveries_for_order(db, order)
    if commit:
        db.commit()
        invalidate_overview_cache()
        db.refresh(order)
    return order


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


def get_order_detail(db: Session, order_id: int) -> Order:
    """Return order with items/allocations/targets eagerly loaded."""
    order = (
        db.query(Order)
        .options(
            joinedload(Order.items)
            .joinedload(OrderItem.allocations)
            .joinedload(FulfillmentAllocation.targets),
            selectinload(Order.refunds).selectinload(Refund.adjustments),
            selectinload(Order.payments).selectinload(Payment.adjustments),
        )
        .filter(Order.id == order_id)
        .first()
    )
    if order is None:
        raise HTTPException(status_code=404, detail=f"订单 {order_id} 不存在")
    return order


def compute_fulfillment_progress(
    db: Session,
    order_item: OrderItem,
    *,
    as_of: Optional[date] = None,
) -> FulfillmentProgress:
    """Snapshot per-item fulfillment progress.

    Computes ``current_expected`` against the live schedule, derives
    ``drift`` from ``expected_issues_at_creation``. 中通按已同步、已发的
    ``shipping_details`` 统计；邮局投递按截至 ``as_of`` 已出刊的期数统计
    履约进度。休刊-skip count remains a V1.3 placeholder.
    """
    expected_at_creation = order_item.expected_issues_at_creation
    current_expected = compute_expected_issues(
        db,
        coverage_start=order_item.coverage_start_date,
        coverage_end=order_item.coverage_end_date,
        fulfillment_type=order_item.fulfillment_type,
        publication=order_item.publication,
    )
    drift = None
    if expected_at_creation is not None and current_expected is not None:
        drift = current_expected - expected_at_creation
    from app.services.order_delivery_progress import mixed_progresses
    mixed = mixed_progresses(db, [order_item], as_of or date.today())
    if order_item.id in mixed:
        synced_count, shipped_count = mixed[order_item.id]
    elif order_item.delivery_method == DeliveryMethod.post_office:
        synced_count = 0
        shipped_count = _count_published_postal_issues(
            db,
            order_item,
            as_of=as_of or date.today(),
        )
    else:
        linked = db.query(ShippingDetail).filter(
            ShippingDetail.order_id == order_item.order_id,
            shipping_item_id() == order_item.id,
            ShippingDetail.complaint_makeup_item_id.is_(None),
        )
        synced_count = linked.filter(valid_shipping_plan_row()).count()
        shipped_count = linked.filter(
            ShippingDetail.source_type.is_distinct_from(ShippingDetailSourceType.complaint_makeup),
            shipped_detail_row(),
        ).count()
    return FulfillmentProgress(
        expected_at_creation=expected_at_creation,
        current_expected=current_expected,
        drift=drift,
        synced_count=synced_count,
        shipped_count=shipped_count,
        skipped_count=0,
    )


def _count_published_postal_issues(
    db: Session,
    order_item: OrderItem,
    *,
    as_of: date,
) -> int:
    """Count newspaper issues whose publication date has arrived.

    邮局没有逐期 ``shipping_details``，所以中国经营报等周报以刊期表为
    履约事实来源。商学院目前只有月份刊历、没有精确出刊日，暂不在这里
    推断，以免把“进入月份”误判为“已经出刊”。
    """
    coverage_start = order_item.coverage_start_date
    coverage_end = order_item.coverage_end_date
    if (
        coverage_start is None
        or coverage_end is None
        or order_item.publication == Publication.business_school
    ):
        return 0

    cutoff = min(as_of, coverage_end)
    if cutoff < coverage_start:
        return 0

    return (
        db.query(func.count(PublicationSchedule.id))
        .filter(
            PublicationSchedule.publish_date >= coverage_start,
            PublicationSchedule.publish_date <= cutoff,
            PublicationSchedule.issue_number.isnot(None),
        )
        .scalar()
        or 0
    )


class _OrderListContext:
    """Bulk data shared while serialising one order-list result set."""

    def __init__(
        self,
        *,
        schedule_issue_dates: list[date],
        schedule_all_dates: list[date],
        bs_issues: list[BsIssue],
        shipping_counts: dict[int, tuple[int, int]],
        source_counts: dict[int, int] | None = None,
        mixed_progress: dict[int, tuple[int, int]] | None = None,
        december_pairs: dict[int, int] | None = None,
    ):
        self.schedule_issue_dates = schedule_issue_dates
        self.schedule_all_dates = schedule_all_dates
        self.bs_issues = bs_issues
        self.shipping_counts = shipping_counts
        self.source_counts = source_counts or {}
        self.mixed_progress = mixed_progress or {}
        self.december_pairs = december_pairs or {}


def _build_order_list_context(db: Session, orders: list[Order]) -> _OrderListContext:
    """Load schedule and shipping aggregates once for the whole list.

    The former implementation queried publication schedule and shipping rows
    for every order item.  On a remote database the network round-trips dwarf
    the actual aggregation cost, so a few bounded bulk queries are much faster
    and stay constant as the page grows.
    """
    items = [item for order in orders for item in order.items]
    needs_schedule = any(
        item.fulfillment_type == FulfillmentType.subscription
        or item.delivery_method == DeliveryMethod.post_office
        for item in items
    )
    schedule_issue_dates: list[date] = []
    schedule_all_dates: list[date] = []
    if needs_schedule:
        schedule_rows = db.query(
            PublicationSchedule.publish_date,
            PublicationSchedule.issue_number,
        ).all()
        schedule_all_dates = sorted(row.publish_date for row in schedule_rows)
        schedule_issue_dates = sorted(
            row.publish_date for row in schedule_rows if row.issue_number is not None
        )

    bs_issues: list[BsIssue] = []
    if any(
        item.fulfillment_type == FulfillmentType.subscription
        and item.publication == Publication.business_school
        for item in items
    ):
        bs_issues = db.query(BsIssue).all()

    zto_item_ids = [
        item.id
        for item in items
        if item.id is not None and item.delivery_method != DeliveryMethod.post_office
    ]
    shipping_counts: dict[int, tuple[int, int]] = {}
    if zto_item_ids:
        rows = (
            db.query(
                OrderItem.id,
                func.sum(case((valid_shipping_plan_row(), 1), else_=0)),
                func.coalesce(
                    func.sum(
                        case((shipped_detail_row(), 1), else_=0)
                    ),
                    0,
                ),
            )
            .select_from(ShippingDetail)
            .join(OrderItem, OrderItem.id == shipping_item_id())
            .filter(
                OrderItem.id.in_(zto_item_ids),
                ShippingDetail.order_id == OrderItem.order_id,
                ShippingDetail.complaint_makeup_item_id.is_(None),
                ShippingDetail.source_type.is_distinct_from(ShippingDetailSourceType.complaint_makeup),
            )
            .group_by(OrderItem.id)
            .all()
        )
        shipping_counts = {
            int(item_id): (int(synced or 0), int(shipped or 0))
            for item_id, synced, shipped in rows
        }

    from app.models.order_source import OrderSourceLink
    from app.services.order_delivery_progress import mixed_progresses
    source_counts = dict(db.query(OrderSourceLink.order_id, func.count(func.distinct(OrderSourceLink.source_id))).filter(
        OrderSourceLink.active == 1, OrderSourceLink.order_id.in_([o.id for o in orders])).group_by(OrderSourceLink.order_id).all())
    return _OrderListContext(
        schedule_issue_dates=schedule_issue_dates,
        schedule_all_dates=schedule_all_dates,
        bs_issues=bs_issues,
        shipping_counts=shipping_counts,
        source_counts=source_counts,
        mixed_progress=mixed_progresses(db, items, date.today()),
        december_pairs=december_delivery_pairs(db, items),
    )


def _expected_issues_from_context(
    item: OrderItem, context: _OrderListContext
) -> Optional[int]:
    if item.fulfillment_type == FulfillmentType.single_issue:
        return 1
    if item.fulfillment_type != FulfillmentType.subscription:
        return None
    start = item.coverage_start_date
    end = item.coverage_end_date
    if start is None or end is None:
        return None
    if end < start:
        return 0

    if item.publication == Publication.business_school:
        years = set(range(start.year, end.year + 1))
        relevant = [issue for issue in context.bs_issues if issue.year in years]
        count = 0
        for issue in relevant:
            issue_start = date(issue.year, issue.month_start, 1)
            issue_end = date(
                issue.year,
                issue.month_end,
                monthrange(issue.year, issue.month_end)[1],
            )
            if issue_start <= end and issue_end >= start:
                count += 1
        if count == 0 and not relevant:
            return max(0, (end.year - start.year) * 12 + end.month - start.month + 1)
        return count

    known = bisect_right(context.schedule_issue_dates, end) - bisect_left(
        context.schedule_issue_dates, start
    )
    latest_index = bisect_right(context.schedule_all_dates, end) - 1
    if latest_index < 0:
        return known + max(0, (end - start).days // 7)
    latest = context.schedule_all_dates[latest_index]
    if latest < end:
        return known + max(0, (end - latest).days // 7)
    return known


def _published_postal_count_from_context(
    item: OrderItem, context: _OrderListContext, *, as_of: date
) -> int:
    start = item.coverage_start_date
    end = item.coverage_end_date
    if start is None or end is None or item.publication == Publication.business_school:
        return 0
    cutoff = min(as_of, end)
    if cutoff < start:
        return 0
    return bisect_right(context.schedule_issue_dates, cutoff) - bisect_left(
        context.schedule_issue_dates, start
    )


def compute_fulfillment_progresses(
    db: Session, order: Order
) -> dict[int, FulfillmentProgress]:
    """Compute every item progress projection with shared bulk data."""
    context = _build_order_list_context(db, [order])
    result: dict[int, FulfillmentProgress] = {}
    for item in order.items:
        current_expected = _expected_issues_from_context(item, context)
        drift = None
        if item.expected_issues_at_creation is not None and current_expected is not None:
            drift = current_expected - item.expected_issues_at_creation
        if item.id in context.mixed_progress:
            synced_count, shipped_count = context.mixed_progress[item.id]
        elif item.delivery_method == DeliveryMethod.post_office:
            synced_count = 0
            shipped_count = _published_postal_count_from_context(
                item, context, as_of=date.today()
            )
        else:
            synced_count, shipped_count = context.shipping_counts.get(item.id, (0, 0))
        result[item.id] = FulfillmentProgress(
            expected_at_creation=item.expected_issues_at_creation,
            current_expected=current_expected,
            drift=drift,
            synced_count=synced_count,
            shipped_count=shipped_count,
            skipped_count=0,
        )
    return result


def _build_list_row(
    db: Session,
    order: Order,
    context: _OrderListContext | None = None,
) -> OrderListRow:
    """Build one ``OrderListRow`` for ``order``, computing the derived
    coverage span, per-order drift, and ``expected_total`` against the live
    schedule. Drift compares each item's ``expected_issues_at_creation`` with
    the freshly-computed expectation."""
    items = list(order.items)
    total_quantity = sum((i.total_quantity or 0) for i in items if not context or i.id not in context.december_pairs)

    paid = _as_money(order.paid_amount)
    total = _as_money(order.total_amount)

    starts = [i.coverage_start_date for i in items if i.coverage_start_date]
    ends = [i.coverage_end_date for i in items if i.coverage_end_date]
    coverage_start_d = min(starts) if starts else None
    coverage_end_d = max(ends) if ends else None

    order_drift = False
    expected_total: Optional[int] = 0
    fulfilled_total = 0
    any_expected = False
    for item in items:
        if context is None:
            progress = compute_fulfillment_progress(db, item)
            current = progress.current_expected
            fulfilled_total += progress.shipped_count
        else:
            current = _expected_issues_from_context(item, context)
            if item.id in context.mixed_progress:
                fulfilled_total += context.mixed_progress[item.id][1]
            elif item.delivery_method == DeliveryMethod.post_office:
                fulfilled_total += _published_postal_count_from_context(
                    item, context, as_of=date.today()
                )
            else:
                fulfilled_total += context.shipping_counts.get(item.id, (0, 0))[1]
        if current is not None:
            expected_total += current
            any_expected = True
        if (
            item.expected_issues_at_creation is not None
            and current is not None
            and current != item.expected_issues_at_creation
        ):
            order_drift = True

    return OrderListRow(
        id=order.id,
        order_code=order.order_code,
        external_order_no=order.external_order_no,
        order_date=order.order_date,
        payer_name=order.payer_name,
        entry_method=order.entry_method,
        source_platform=canonical_platform(order.source_platform),
        entity_code=order.entity_code,
        campaign=order.campaign,
        total_quantity=total_quantity,
        total_amount=order.total_amount,
        paid_amount=paid,
        outstanding_amount=order.outstanding_amount,
        coverage_start_date=coverage_start_d,
        coverage_end_date=coverage_end_d,
        status=order.status,
        commercial_status=order.commercial_status,
        # column default (0) only applies on flush; coerce for unflushed/None rows
        refunded_amount=_as_money(order.refunded_amount),
        has_drift=order_drift,
        synced_count=0,
        fulfilled_count=fulfilled_total,
        expected_total=expected_total if any_expected else None,
        source_count=context.source_counts.get(order.id, 0) if context else 0,
    )


def _filtered_order_query(
    db: Session,
    *,
    status: Optional[OrderStatus] = None,
    entry_method: Optional[OrderEntryMethod] = None,
    payer_name_like: Optional[str] = None,
    campaign: Optional[str] = None,
    source_platform: Optional[str] = None,
    coverage_start: Optional[date] = None,
    coverage_end: Optional[date] = None,
    order_date_start: Optional[date] = None,
    order_date_end: Optional[date] = None,
    unpaid: Optional[bool] = None,
    search: Optional[str] = None,
    entity_code: EntityFilter | None = None,
):
    """Build the SQL-filterable portion shared by list and view counts."""
    q = db.query(Order)
    if status is not None:
        q = q.filter(Order.status == status)
    if entry_method is not None:
        q = q.filter(Order.entry_method == entry_method)
    if payer_name_like:
        q = q.filter(Order.payer_name.ilike(f"%{payer_name_like}%"))
    if campaign:
        q = q.filter(Order.campaign == campaign)
    if entity_code:
        q = q.filter(Order.entity_code == (None if entity_code == "pending" else entity_code))
    if source_platform:
        q = q.filter(platform_filter(Order.source_platform, source_platform))
    if order_date_start is not None:
        q = q.filter(Order.order_date >= order_date_start)
    if order_date_end is not None:
        q = q.filter(Order.order_date <= order_date_end)
    if unpaid is True:
        q = q.filter(Order.outstanding_amount > 0)
    elif unpaid is False:
        q = q.filter(Order.outstanding_amount == 0)
    if search:
        like = f"%{search.strip()}%"
        from app.services.order_source_service import source_order_ids
        q = q.filter(
            or_(
                Order.id.in_(source_order_ids(search)),
                Order.order_code.ilike(like),
                Order.external_order_no.ilike(like),
                Order.payer_name.ilike(like),
            )
        )
    if coverage_start is not None or coverage_end is not None:
        item_q = db.query(OrderItem.order_id).distinct()
        if coverage_start is not None:
            item_q = item_q.filter(
                or_(
                    OrderItem.coverage_end_date.is_(None),
                    OrderItem.coverage_end_date >= coverage_start,
                )
            )
        if coverage_end is not None:
            item_q = item_q.filter(
                or_(
                    OrderItem.coverage_start_date.is_(None),
                    OrderItem.coverage_start_date <= coverage_end,
                )
            )
        q = q.filter(Order.id.in_(item_q))
    return q


def count_order_views(
    db: Session,
    *,
    entry_method: Optional[OrderEntryMethod] = None,
    payer_name_like: Optional[str] = None,
    campaign: Optional[str] = None,
    source_platform: Optional[str] = None,
    coverage_start: Optional[date] = None,
    coverage_end: Optional[date] = None,
    order_date_start: Optional[date] = None,
    order_date_end: Optional[date] = None,
    unpaid: Optional[bool] = None,
    has_drift: Optional[bool] = None,
    search: Optional[str] = None,
    entity_code: EntityFilter | None = None,
) -> dict[str, int]:
    """Return all six order-list tab counts from one materialised result."""
    q = _filtered_order_query(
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
        search=search,
    )
    loaded = q.options(selectinload(Order.items)).all()
    context = _build_order_list_context(db, loaded)
    all_rows = [_build_list_row(db, item, context) for item in loaded]
    return _count_order_view_rows(all_rows, has_drift=has_drift)


def _count_order_view_rows(
    all_rows: list[OrderListRow],
    *,
    has_drift: Optional[bool],
) -> dict[str, int]:
    """Derive tab counts from rows already aggregated for an order page."""
    visible = (
        all_rows
        if has_drift is None
        else [row for row in all_rows if row.has_drift == has_drift]
    )
    return {
        "all": len(visible),
        "active": sum(row.status == OrderStatus.active for row in visible),
        "pending_confirmation": sum(
            row.status == OrderStatus.pending_confirmation for row in visible
        ),
        "draft": sum(row.status == OrderStatus.draft for row in visible),
        # The attention tab deliberately ignores the drift filter, matching
        # buildQueryParams in the frontend.
        "attention": sum(
            row.has_drift or row.outstanding_amount > 0 for row in all_rows
        ),
        "void": sum(row.status == OrderStatus.void for row in visible),
    }


def list_orders_with_view_counts(
    db: Session,
    status: Optional[OrderStatus] = None,
    entry_method: Optional[OrderEntryMethod] = None,
    payer_name_like: Optional[str] = None,
    campaign: Optional[str] = None,
    source_platform: Optional[str] = None,
    coverage_start: Optional[date] = None,
    coverage_end: Optional[date] = None,
    order_date_start: Optional[date] = None,
    order_date_end: Optional[date] = None,
    unpaid: Optional[bool] = None,
    has_drift: Optional[bool] = None,
    needs_attention: Optional[bool] = None,
    search: Optional[str] = None,
    sort: Optional[str] = None,
    order: str = "desc",
    skip: int = 0,
    limit: int = 50,
    entity_code: EntityFilter | None = None,
) -> tuple[list[OrderListRow], int, dict[str, int]]:
    """Build list rows and every tab count from one materialised query.

    The order page always needs both results.  Sharing the eager load and bulk
    aggregation avoids a second concurrent request opening another expensive
    remote MySQL connection.
    """
    q = _filtered_order_query(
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
        search=search,
    )
    sort_col = {
        "order_date": Order.order_date,
        "total_amount": Order.total_amount,
        "outstanding": Order.outstanding_amount,
    }.get(sort)
    if sort_col is not None:
        primary = sort_col.asc() if order == "asc" else sort_col.desc()
        base = q.options(selectinload(Order.items)).order_by(primary, Order.id.desc())
    else:
        base = q.options(selectinload(Order.items)).order_by(Order.id.desc())

    loaded = base.all()
    context = _build_order_list_context(db, loaded)
    all_rows = [_build_list_row(db, loaded_order, context) for loaded_order in loaded]
    counts = _count_order_view_rows(all_rows, has_drift=has_drift)

    matched = all_rows
    if status is not None:
        matched = [row for row in matched if row.status == status]
    if needs_attention:
        matched = [
            row for row in matched
            if row.has_drift or row.outstanding_amount > 0
        ]
    elif has_drift is not None:
        matched = [row for row in matched if row.has_drift == has_drift]
    return matched[skip : skip + limit], len(matched), counts


def list_orders(
    db: Session,
    status: Optional[OrderStatus] = None,
    entry_method: Optional[OrderEntryMethod] = None,
    payer_name_like: Optional[str] = None,
    campaign: Optional[str] = None,
    source_platform: Optional[str] = None,
    coverage_start: Optional[date] = None,
    coverage_end: Optional[date] = None,
    order_date_start: Optional[date] = None,
    order_date_end: Optional[date] = None,
    unpaid: Optional[bool] = None,
    has_drift: Optional[bool] = None,
    needs_attention: Optional[bool] = None,
    search: Optional[str] = None,
    sort: Optional[str] = None,
    order: str = "desc",
    skip: int = 0,
    limit: int = 50,
    entity_code: EntityFilter | None = None,
) -> Tuple[List[OrderListRow], int]:
    """Filtered, paginated order list.

    Filters:

    * ``status``           — exact match.
    * ``entry_method``     — exact match.
    * ``payer_name_like``  — case-insensitive substring (LIKE %s%).
    * ``coverage_start`` / ``coverage_end`` — orders whose item coverage
      overlaps the provided range. NULL coverage on an item counts as
      open-ended on that side.
    * ``order_date_start`` / ``order_date_end`` — 下单日期闭区间（含端点），
      DB 层过滤（不再前端逐页客户端过滤，避免跨页不准）。
    * ``has_drift``        — per-order drift computed against the live
      schedule snapshot.
    * ``needs_attention``  — orders with schedule drift or an outstanding
      balance; computed after row aggregation.

    Returns ``(rows, total)``.

    Pagination semantics depend on ``has_drift`` / ``needs_attention``:

    * both unset — paginate at the SQL level; ``total`` is the DB-level count.
    * either set — computed predicates can't be fully pushed into SQL, so the
      filtered set is materialised and paginated in memory. ``total`` reflects
      the post-filter count so every page is full and counts stay accurate.
    """
    q = _filtered_order_query(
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
        search=search,
    )

    # 排序：仅限 DB 列（偏差/份数是 Python 端聚合算的，不进 SQL 排序）。默认 id 倒序。
    sort_col = {
        "order_date": Order.order_date,
        "total_amount": Order.total_amount,
        "outstanding": Order.outstanding_amount,
    }.get(sort)
    if sort_col is not None:
        primary = sort_col.asc() if order == "asc" else sort_col.desc()
        base = q.options(selectinload(Order.items)).order_by(primary, Order.id.desc())
    else:
        base = q.options(selectinload(Order.items)).order_by(Order.id.desc())

    if has_drift is None and not needs_attention:
        # 不按偏差筛 → 直接在 SQL 层分页（每行的偏差仅用于展示，按本页逐单算）。
        total = q.count()
        loaded = base.offset(skip).limit(limit).all()
        context = _build_order_list_context(db, loaded) if isinstance(db, Session) else None
        rows = [_build_list_row(db, item, context) for item in loaded]
        return rows, total

    # 偏差 / 需关注由聚合行计算，无法完整下推 SQL。取整批过滤后的订单、逐单计算，
    # 再在内存里筛选和分页，保证每页填满且 total 与当前视图一致。
    loaded = base.all()
    context = _build_order_list_context(db, loaded) if isinstance(db, Session) else None
    all_rows = [_build_list_row(db, item, context) for item in loaded]
    if needs_attention:
        matched = [
            row for row in all_rows
            if row.has_drift or row.outstanding_amount > 0
        ]
    else:
        matched = [row for row in all_rows if row.has_drift == has_drift]
    return matched[skip : skip + limit], len(matched)
