from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Iterable

from app.services.order_source_identity import normalize_source, SOURCE_CATALOG
from app.models.order_item import BillingType

from fastapi import HTTPException
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload, joinedload

from app.models import (
    Issue,
    Order,
    OrderCommercialStatus,
    OrderStatus,
    PostalAddressChange,
    PublicationSchedule,
    ShippingDetail,
)
from app.models.fulfillment_allocation import FulfillmentAllocation
from app.models.fulfillment_target import FulfillmentTarget, ShippingChannel, TargetStatus
from app.models.order_event import OrderEventType
from app.models.order_item import (
    FulfillmentType,
    OrderItem,
    OrderItemStatus,
    Publication,
    PublicationFormat,
)
from app.models.shipping_detail import (
    ShippingDetailSourceType,
    ShippingDetailSyncStatus,
)
from app.schemas.order import (
    OrderShippingSyncItem,
    OrderShippingSyncPreview,
    OrderShippingSyncSummary,
)
from app.services.address_service import normalize_address
from app.cache import invalidate_overview_cache
from app.services.shipping_plan import shipping_item_id, valid_shipping_plan_row
from app.services.order_event_logger import log_event
from app.services.order_delivery_policy import (
    applies_to_issue,
    has_actual_shipment,
    managed_delivery_targets,
    refund_delivery_stops,
    refund_stops_issue,
    target_channel,
)
from app.services.postal_delivery_service import address_histories, postal_recipient_on


SYNC_FIELDS = (
    "sheet_name",
    "channel",
    "company",
    "transport",
    "frequency",
    "status",
    "name",
    "address",
    "phone",
    "quantity",
    "notes",
    "extra_info",
)
COVERAGE_BASED_FULFILLMENT_TYPES = {
    FulfillmentType.subscription,
    FulfillmentType.gift,
    FulfillmentType.extension,
    FulfillmentType.replacement,
}

# 全退／取消整单停发；部分退款以退款流水记录的明细及起始期为准。
_NON_SHIPPABLE_COMMERCIAL_STATUSES = {
    OrderCommercialStatus.refunded: "订单已退款，不生成发货明细",
    OrderCommercialStatus.cancelled: "订单已取消，不生成发货明细",
}


@dataclass(frozen=True)
class SyncCandidate:
    order: Order
    item: OrderItem
    target: FulfillmentTarget
    data: dict


@dataclass(frozen=True)
class PlannedShippingWrite:
    candidate: SyncCandidate
    detail: ShippingDetail | None
    preview_index: int


@dataclass(frozen=True)
class ShippingSyncPlan:
    preview: OrderShippingSyncPreview
    writes: list[PlannedShippingWrite]


@dataclass(frozen=True)
class ShippingSyncResult:
    preview: OrderShippingSyncPreview
    created_count: int = 0
    updated_count: int = 0


def preview_order_shipping_sync(db: Session, order_id: int, issue_number: int) -> OrderShippingSyncPreview:
    return _build_plan(db, order_id, issue_number).preview


def _build_plan(db: Session, order_id: int, issue_number: int, *, lock: bool = False) -> ShippingSyncPlan:
    order = _get_order(db, order_id, lock=lock)
    issue = _get_issue(db, issue_number)
    if _is_suspended_issue(db, issue):
        return ShippingSyncPlan(
            OrderShippingSyncPreview(
                order_id=order_id,
                issue_number=issue_number,
                summary=OrderShippingSyncSummary(),
                items=[],
                message="目标期号为休刊期，不生成发货明细",
            ),
            [],
        )

    stops = refund_delivery_stops(db, [order_id], lock=lock).get(order_id, ())
    item_ids = [item.id for item in order.items]
    managed, protected = managed_delivery_targets(db, item_ids, issue=issue, lock=lock)
    histories = address_histories(db, item_ids, lock=lock) if managed else {}
    candidates, items = _build_candidates(order, issue_number, issue.publish_date, managed, protected, stops, histories)
    writes: list[PlannedShippingWrite] = []
    summary = OrderShippingSyncSummary(skipped=len(items))
    # 历史换版可能只关闭了旧分配，已有计划仍绑定旧目标。整单一次核对。
    old_target_items = {
        target.id: candidate.item.id for candidate in candidates
        for allocation in candidate.item.allocations if allocation.id != candidate.target.allocation_id
        for target in allocation.targets
    }
    prior_plans = {}
    if old_target_items:
        query = db.query(ShippingDetail).filter(
            ShippingDetail.issue_number == issue_number,
            ShippingDetail.order_id == order.id,
            ShippingDetail.fulfillment_target_id.in_(old_target_items),
            valid_shipping_plan_row(),
        ).order_by(ShippingDetail.id)
        for row in (query.populate_existing().with_for_update() if lock else query):
            prior_plans.setdefault(old_target_items[row.fulfillment_target_id], row)

    for candidate in candidates:
        summary.candidates += 1
        if not candidate.data["channel"]:
            summary.conflicts += 1
            items.append(_preview_item("conflict", candidate, None, "销售来源缺少明确的发货业务分类，请先核对订单来源或履约类型"))
            continue
        if candidate.item.id in prior_plans:
            summary.conflicts += 1
            items.append(_preview_item("conflict", candidate, prior_plans[candidate.item.id],
                                       "本期已有旧履约版本的发货明细，请先核对"))
            continue
        matches = _find_linked_details(db, issue_number, candidate, lock=lock)
        if len(matches) > 1:
            summary.conflicts += 1
            items.append(_preview_item("conflict", candidate, matches[0], "本期同一履约目标已有多条发货明细，请先核对"))
            continue
        linked = matches[0] if matches else None
        if linked is None:
            possible_duplicate = _find_possible_manual_duplicate(db, issue_number, candidate, lock=lock)
            if possible_duplicate is not None:
                summary.conflicts += 1
                items.append(
                    _preview_item(
                        "conflict",
                        candidate,
                        possible_duplicate,
                        "存在疑似重复的手工发货明细",
                    )
                )
            else:
                summary.to_create += 1
                writes.append(PlannedShippingWrite(candidate, None, len(items)))
                items.append(_preview_item("create", candidate, None, None))
            continue

        if has_actual_shipment(linked):
            summary.skipped += 1
            items.append(_preview_item("skip", candidate, linked, "已实寄，保留当期原记录"))
            continue

        if linked.sync_status == ShippingDetailSyncStatus.orphaned:
            summary.skipped += 1
            items.append(_preview_item("skip", candidate, None, "原发货明细已停发（孤儿行），不会重新激活"))
            continue

        if linked.source_type != ShippingDetailSourceType.order_generated:
            summary.conflicts += 1
            items.append(_preview_item("conflict", candidate, linked, "本期履约目标已关联其他来源的发货明细，请先核对"))
            continue

        if linked.sync_status == ShippingDetailSyncStatus.manually_modified:
            summary.conflicts += 1
            items.append(_preview_item("conflict", candidate, linked, "订单生成行已被人工修改"))
            continue

        diff = _diff_detail(linked, candidate.data)
        if diff:
            summary.to_update += 1
            writes.append(PlannedShippingWrite(candidate, linked, len(items)))
            items.append(_preview_item("update", candidate, linked, None, diff))
        else:
            summary.skipped += 1
            items.append(_preview_item("skip", candidate, linked, "已同步，无字段变化"))

    return ShippingSyncPlan(OrderShippingSyncPreview(
        order_id=order_id,
        issue_number=issue_number,
        summary=summary,
        items=items,
    ), writes)


def apply_order_shipping_sync(
    db: Session,
    order_id: int,
    issue_number: int,
    operator_id: int | None,
) -> OrderShippingSyncPreview:
    return apply_order_shipping_sync_with_counts(db, order_id, issue_number, operator_id).preview


def apply_order_shipping_sync_with_counts(
    db: Session,
    order_id: int,
    issue_number: int,
    operator_id: int | None,
    *,
    skip_conflicts: bool = False,
) -> ShippingSyncResult:
    """锁内只生成一次同步计划；批量调用只累计实际提交成功的写入。"""
    plan = _build_plan(db, order_id, issue_number, lock=True)
    preview = plan.preview
    if preview.summary.conflicts:
        if skip_conflicts:
            db.commit()  # 释放本单锁；批量只呈现冲突，保留原有不记失败事件的行为。
            return ShippingSyncResult(preview)
        log_event(
            db,
            order_id=order_id,
            event_type=OrderEventType.shipping_sync_conflict,
            payload={
                "issue_number": issue_number,
                "conflict_count": preview.summary.conflicts,
                "target_ids": [
                    item.fulfillment_target_id
                    for item in preview.items
                    if item.action == "conflict" and item.fulfillment_target_id is not None
                ],
            },
            operator_id=operator_id,
        )
        db.commit()
        raise HTTPException(status_code=409, detail=preview.model_dump())

    created_count = 0
    updated_count = 0
    written: list[tuple[PlannedShippingWrite, ShippingDetail]] = []
    try:
        for write in plan.writes:
            detail = write.detail
            if detail is None:
                detail = ShippingDetail(**write.candidate.data)
                db.add(detail)
                created_count += 1
            else:
                for field in SYNC_FIELDS:
                    setattr(detail, field, write.candidate.data[field])
                detail.source_type = ShippingDetailSourceType.order_generated
                detail.sync_status = ShippingDetailSyncStatus.synced
                updated_count += 1
            written.append((write, detail))

        if written:
            log_event(
                db,
                order_id=order_id,
                event_type=OrderEventType.synced_to_shipping,
                payload={
                    "issue_number": issue_number,
                    "created_count": created_count,
                    "updated_count": updated_count,
                },
                operator_id=operator_id,
            )
            db.flush()
            # 单订单接口仍返回提交后视图，但不再重新查候选或重算计划。
            for write, detail in written:
                preview.items[write.preview_index] = _preview_item("skip", write.candidate, detail, "已同步，无字段变化")
            preview.summary.to_create = preview.summary.to_update = 0
            preview.summary.skipped += len(written)
        db.commit()
        if written:
            invalidate_overview_cache()
    except IntegrityError as exc:
        db.rollback()
        if _is_order_target_issue_unique_violation(exc):
            return ShippingSyncResult(preview_order_shipping_sync(db, order_id, issue_number))
        raise
    return ShippingSyncResult(preview, created_count, updated_count)


def _get_issue(db: Session, issue_number: int) -> Issue:
    issue = db.query(Issue).filter(Issue.issue_number == issue_number).first()
    if issue is None:
        raise HTTPException(status_code=404, detail=f"刊期 {issue_number} 不存在")
    return issue


def _get_order(db: Session, order_id: int, *, lock: bool = False) -> Order:
    # 写入时使用当前读；与转投共用父订单锁，避免 MySQL 快照读取旧目标。
    loaders = [
        selectinload(Order.items).selectinload(OrderItem.allocations).selectinload(FulfillmentAllocation.targets),
        selectinload(Order.items).selectinload(OrderItem.targets),
    ]
    if lock:
        # 发货候选只读 allocation.targets，避免两份目标集合 JOIN 形成乘积。
        loaders = [joinedload(Order.items).joinedload(OrderItem.allocations).joinedload(FulfillmentAllocation.targets)]
    query = db.query(Order).options(*loaders).filter(Order.id == order_id)
    if lock:
        query = query.populate_existing().with_for_update()
    order = query.first()
    if order is None:
        raise HTTPException(status_code=404, detail=f"订单 {order_id} 不存在")
    if order.status != OrderStatus.active:
        raise HTTPException(
            status_code=409,
            detail="仅可将已激活的订单同步至发货明细",
        )
    return order


def _is_suspended_issue(db: Session, issue: Issue) -> bool:
    if getattr(issue, "is_suspended", False):
        return True
    return (
        db.query(PublicationSchedule)
        .filter(
            PublicationSchedule.publish_date == issue.publish_date,
            PublicationSchedule.is_suspended.is_(True),
            or_(
                PublicationSchedule.issue_number == issue.issue_number,
                PublicationSchedule.issue_number.is_(None),
            ),
        )
        .first()
        is not None
    )


def _build_candidates(
    order: Order,
    issue_number: int,
    publish_date: date,
    managed: set[int],
    protected: set[int],
    stops: Iterable[tuple[int | None, int | None]],
    histories: dict[int, list[PostalAddressChange]],
) -> tuple[list[SyncCandidate], list[OrderShippingSyncItem]]:
    candidates: list[SyncCandidate] = []
    skipped: list[OrderShippingSyncItem] = []
    non_shippable_reason = _NON_SHIPPABLE_COMMERCIAL_STATUSES.get(
        order.commercial_status
    )
    if non_shippable_reason is not None:
        for item in order.items:
            skipped.append(_skip_item(order.id, item.id, None, non_shippable_reason))
        return candidates, skipped
    for item in order.items:
        if item.status != OrderItemStatus.active:
            skipped.append(_skip_item(order.id, item.id, None, "订单明细已取消"))
            continue
        if item.publication_format != PublicationFormat.paper:
            skipped.append(_skip_item(order.id, item.id, None, "非纸刊明细不生成中通发货"))
            continue
        if item.publication != Publication.cbj:
            skipped.append(_skip_item(order.id, item.id, None, "本期仅同步《中国经营报》纸刊"))
            continue
        if _is_coverage_based_item(item) and (
            item.coverage_start_date is None or item.coverage_end_date is None
        ):
            skipped.append(_skip_item(order.id, item.id, None, "覆盖期缺失"))
            continue
        if not _item_applies_to_issue(item, issue_number, publish_date):
            continue
        if refund_stops_issue(stops, item.id, issue_number):
            skipped.append(_skip_item(order.id, item.id, None, "退款已对该明细的本期停发"))
            continue
        allocation = _select_allocation(item.allocations, issue_number)
        if allocation is None:
            skipped.append(_skip_item(order.id, item.id, None, "当期没有生效的履约方案"))
            continue
        for target in allocation.targets:
            if target.status != TargetStatus.active:
                skipped.append(_skip_item(order.id, item.id, target.id, "履约目标非 active"))
                continue
            if target_channel(item, target, managed) != ShippingChannel.zto_outsource:
                skipped.append(_skip_item(order.id, item.id, target.id, "非中通外包目标"))
                continue
            if not applies_to_issue(target, issue_number):
                continue
            if target.id in protected:
                skipped.append(_skip_item(order.id, item.id, target.id, "历史履约已补录，保留本期原发货记录"))
                continue
            recipient = postal_recipient_on(target, publish_date, histories.get(target.id, []))
            if not recipient[0] or not recipient[2]:
                skipped.append(_skip_item(order.id, item.id, target.id, "收件人姓名或地址缺失"))
                continue
            candidates.append(
                SyncCandidate(
                    order=order,
                    item=item,
                    target=target,
                    data=_candidate_data(order, item, target, issue_number, recipient),
                )
            )
    return candidates, skipped


def _item_applies_to_issue(
    item: OrderItem,
    issue_number: int,
    publish_date: date,
) -> bool:
    if item.fulfillment_type in {FulfillmentType.single_issue, FulfillmentType.makeup}:
        return item.issue_number == issue_number
    if _is_coverage_based_item(item) and (
        item.coverage_start_date is None or item.coverage_end_date is None
    ):
        return False
    if item.coverage_start_date and publish_date < item.coverage_start_date:
        return False
    if item.coverage_end_date and publish_date > item.coverage_end_date:
        return False
    return True


def _is_coverage_based_item(item: OrderItem) -> bool:
    return item.fulfillment_type in COVERAGE_BASED_FULFILLMENT_TYPES


def _is_order_target_issue_unique_violation(exc: IntegrityError) -> bool:
    text = " ".join(str(part) for part in exc.args)
    return "uq_shipping_detail_order_target_issue" in text


def _select_allocation(
    allocations: Iterable[FulfillmentAllocation],
    issue_number: int,
) -> FulfillmentAllocation | None:
    candidates = [
        alloc
        for alloc in allocations
        if applies_to_issue(alloc, issue_number)
    ]
    if not candidates:
        return None
    return sorted(candidates, key=lambda alloc: alloc.version_no, reverse=True)[0]


def _candidate_data(
    order: Order,
    item: OrderItem,
    target: FulfillmentTarget,
    issue_number: int,
    recipient: tuple[str, str | None, str, str | None] | None = None,
) -> dict:
    name, phone, address, _ = recipient or (
        target.recipient_name, target.recipient_phone, target.recipient_address, target.recipient_postal_code,
    )
    parsed_address = _normalize_address(address)
    notes = f"订单 {order.order_code or order.id}；明细 {item.id}；履约类型 {item.fulfillment_type.value}"
    platform, store = normalize_source(order.source_platform, order.source_store)
    if platform:
        notes += f"；销售来源：{platform}" + (f"／{store}" if store else "")
    if target.notes:
        notes = f"{notes}；目标备注：{target.notes}"
    return {
        "issue_number": issue_number,
        "sheet_name": "ZTO-MF",
        "channel": (
            "赠阅" if item.fulfillment_type == FulfillmentType.gift or item.billing_type in {BillingType.free_gift, BillingType.bundle_gift}
            else "个人订阅" if not platform or platform in {row["platform"] for row in SOURCE_CATALOG}
            else None
        ),
        "company": None,
        "transport": "中通物流",
        "frequency": "周",
        "status": "正常",
        "name": name,
        "address": parsed_address,
        "phone": phone,
        "quantity": target.quantity,
        "notes": notes,
        "extra_info": f"order_item_id={item.id}; fulfillment_target_id={target.id}",
        "order_id": order.id,
        "order_item_id": item.id,
        "fulfillment_target_id": target.id,
        "source_type": ShippingDetailSourceType.order_generated,
        "sync_status": ShippingDetailSyncStatus.synced,
    }


def _normalize_address(address: str) -> str:
    try:
        parsed = normalize_address(address)
    except Exception:
        return address
    if isinstance(parsed, dict) and parsed.get("address"):
        return parsed["address"]
    return address


def rebind_unshipped_plans(
    db: Session, item: OrderItem, effective_from_issue: int,
    replacements: dict[int, FulfillmentTarget], *, can_manage_shipping: bool,
) -> list[int]:
    """一对一换址保留原计划行 ID；实发、人工调整或份数拆合都不能被自动重写。"""
    plans = db.query(ShippingDetail).filter(
        ShippingDetail.order_id == item.order_id, shipping_item_id() == item.id,
        ShippingDetail.issue_number >= effective_from_issue,
        ShippingDetail.complaint_makeup_item_id.is_(None),
        ShippingDetail.source_type.is_distinct_from(ShippingDetailSourceType.complaint_makeup),
        ShippingDetail.sync_status != ShippingDetailSyncStatus.orphaned,
    ).order_by(ShippingDetail.id).populate_existing().with_for_update().all()
    if plans and not can_manage_shipping:
        raise HTTPException(403, "换址范围内已有发货计划，请由管理员处理")
    if len({(row.issue_number, row.fulfillment_target_id) for row in plans}) != len(plans):
        raise HTTPException(409, "同一期同一履约目标已有多条发货明细，请先核对")
    for row in plans:
        if has_actual_shipment(row):
            raise HTTPException(409, f"第 {row.issue_number} 期已实寄，请选择尚未发货的后续生效期")
        if (row.source_type != ShippingDetailSourceType.order_generated
                or row.sync_status != ShippingDetailSyncStatus.synced
                or row.actual_adjusted_at or row.actual_address or row.actual_name or row.actual_phone
                or row.tracking_no or row.deferrals or row.fulfillment_adjustments):
            raise HTTPException(409, f"第 {row.issue_number} 期已有人工调整或合寄安排，请先核对发货计划")
        target = replacements.get(row.fulfillment_target_id)
        if (not target or target.quantity != row.quantity
                or target.shipping_channel != ShippingChannel.zto_outsource
                or not applies_to_issue(target, row.issue_number)):
            raise HTTPException(409, f"第 {row.issue_number} 期已有计划，无法一一对应新收件目标，请先核对")
        row.fulfillment_target_id = target.id
        row.extra_info = f"order_item_id={item.id}; fulfillment_target_id={target.id}"
        row.name = target.recipient_name
        row.phone = target.recipient_phone
        row.address = _normalize_address(target.recipient_address)
    return [row.id for row in plans]


def _find_linked_details(
    db: Session,
    issue_number: int,
    candidate: SyncCandidate,
    *,
    lock: bool = False,
) -> list[ShippingDetail]:
    # 旧行可能仅关联目标。可空明细键允许同一目标出现多行，不能直接取第一条覆盖。
    query = db.query(ShippingDetail).filter(
        ShippingDetail.issue_number == issue_number,
        ShippingDetail.order_id == candidate.order.id,
        shipping_item_id() == candidate.item.id,
        ShippingDetail.fulfillment_target_id == candidate.target.id,
    ).order_by(ShippingDetail.id).limit(2)
    return (query.populate_existing().with_for_update() if lock else query).all()


def _find_possible_manual_duplicate(
    db: Session,
    issue_number: int,
    candidate: SyncCandidate,
    *,
    lock: bool = False,
) -> ShippingDetail | None:
    query = db.query(ShippingDetail).filter(
        ShippingDetail.issue_number == issue_number,
        ShippingDetail.order_id.is_(None),
        valid_shipping_plan_row(),
        ShippingDetail.name == candidate.data["name"],
        ShippingDetail.phone == candidate.data["phone"],
    )
    return (query.populate_existing().with_for_update() if lock else query).first()


def _diff_detail(detail: ShippingDetail, data: dict) -> dict:
    diff = {}
    for field in SYNC_FIELDS:
        old = getattr(detail, field)
        new = data[field]
        if old != new:
            diff[field] = {"old": old, "new": new}
    return diff


def _preview_item(
    action: str,
    candidate: SyncCandidate,
    detail: ShippingDetail | None,
    reason: str | None,
    diff: dict | None = None,
) -> OrderShippingSyncItem:
    return OrderShippingSyncItem(
        action=action,
        order_id=candidate.order.id,
        order_item_id=candidate.item.id,
        fulfillment_target_id=candidate.target.id,
        shipping_detail_id=detail.id if detail else None,
        name=detail.name if action == "skip" and detail else candidate.data["name"],
        quantity=candidate.target.quantity,
        reason=reason,
        diff=diff,
    )


def _skip_item(
    order_id: int,
    item_id: int | None,
    target_id: int | None,
    reason: str,
) -> OrderShippingSyncItem:
    return OrderShippingSyncItem(
        action="skip",
        order_id=order_id,
        order_item_id=item_id,
        fulfillment_target_id=target_id,
        reason=reason,
    )
