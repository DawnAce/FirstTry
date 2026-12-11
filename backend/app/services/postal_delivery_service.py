"""邮局投递 · 投递明细（全部投递记录）列表 —— 筛选 + 分页。

邮局记录不进「订单列表 / 客户管理」，这里是它们完整名册的家。
"""

from datetime import date, timedelta
from typing import List, Optional, Tuple

from app.services.order_source_identity import canonical_platform, platform_filter

from fastapi import HTTPException
from sqlalchemy import and_, case, func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import (
    FulfillmentTarget,
    Order,
    OrderItem,
    OrderStatus,
    Partner,
    PostalAddressChange,
    PostalDelivery,
    PublicationSchedule,
    User,
)
from app.models.postal_delivery import PostalDeliverySourceType
from app.models.order_item import DeliveryMethod, FulfillmentType, OrderItemStatus
from app.schemas.postal import PostalDeliveryReplaceIn
from app.services import postal_common as pc
from app.services.operation_log_service import record_operation
from app.services.order_delivery_policy import NON_SHIPPABLE_COMMERCIAL_STATUSES

DELIVERY_STATUSES = {"pending", "active", "expiring", "completed"}
EXPIRING_DAYS = 30


def _deliveries_query(
    db: Session,
    *,
    order_id: Optional[int] = None,
    year: Optional[int] = None,
    channel: Optional[str] = None,
    distribution_unit_id: Optional[int] = None,
    month: Optional[int] = None,
    status: Optional[str] = None,
    slot_status: Optional[str] = None,
    search: Optional[str] = None,
):
    q = db.query(PostalDelivery).filter(PostalDelivery.is_archived.is_(False))
    if slot_status is not None:
        q = q.filter(PostalDelivery.slot_status == slot_status)
    if order_id:
        q = q.filter(PostalDelivery.order_id == order_id)
    if year:
        q = q.filter(PostalDelivery.year == year)
    if channel and channel.strip():
        q = q.filter(platform_filter(PostalDelivery.source_channel, channel.strip(), partial_unknown=True))
    if distribution_unit_id:
        q = q.filter(PostalDelivery.distribution_unit_id == distribution_unit_id)
    if year and month and 1 <= month <= 12:
        # 起投月：coverage_start_date ∈ [当月1号, 次月1号)。
        month_start = date(year, month, 1)
        month_end = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
        q = q.filter(
            PostalDelivery.coverage_start_date >= month_start,
            PostalDelivery.coverage_start_date < month_end,
        )
    if status:
        if status not in DELIVERY_STATUSES:
            raise HTTPException(status_code=400, detail=f"未知投递状态：{status}")
        today = date.today()
        expiring_end = today + timedelta(days=EXPIRING_DAYS)
        start = PostalDelivery.coverage_start_date
        end = PostalDelivery.coverage_end_date
        if status == "completed":
            q = q.filter(end < today)
        elif status == "pending":
            q = q.filter(start > today, or_(end.is_(None), end >= today))
        elif status == "expiring":
            q = q.filter(end >= today, end <= expiring_end, or_(start.is_(None), start <= today))
        else:
            q = q.filter(
                or_(start.is_not(None), end.is_not(None)),
                or_(end.is_(None), end >= today),
                or_(start.is_(None), start <= today),
                or_(end.is_(None), end > expiring_end),
            )
    if search and search.strip():
        s = search.strip()
        matches = [
            PostalDelivery.recipient_name.contains(s),
            PostalDelivery.delivery_no.contains(s),
            PostalDelivery.recipient_phone.contains(s),
            PostalDelivery.recipient_address.contains(s),
            PostalDelivery.recipient_postal_code.contains(s),
            PostalDelivery.external_order_no.contains(s),
        ]
        if s.isdigit():
            matches.append(PostalDelivery.delivery_no == pc.norm_no(s))
        year_text, separator, number_text = s.replace("－", "-").partition("-")
        number = pc.norm_no(number_text) if separator else None
        if len(year_text) == 4 and year_text.isdigit() and number:
            matches.append(and_(
                PostalDelivery.year == int(year_text),
                PostalDelivery.delivery_no == number,
            ))
        q = q.filter(or_(*matches))
    return q


def list_deliveries(
    db: Session,
    *,
    order_id: Optional[int] = None,
    year: Optional[int] = None,
    channel: Optional[str] = None,
    distribution_unit_id: Optional[int] = None,
    month: Optional[int] = None,
    status: Optional[str] = None,
    slot_status: Optional[str] = None,
    search: Optional[str] = None,
    page: int = 1,
    page_size: int = 50,
) -> Tuple[List[PostalDelivery], int]:
    q = _deliveries_query(
        db, order_id=order_id, year=year, channel=channel,
        distribution_unit_id=distribution_unit_id, month=month, status=status, slot_status=slot_status, search=search,
    )
    total = q.count()
    order = (
        (PostalDelivery.coverage_end_date.asc(), PostalDelivery.id.desc())
        if status == "expiring"
        else (PostalDelivery.year.desc(), PostalDelivery.id.desc())
    )
    rows = (
        q.order_by(*order)
        .offset(max(0, (page - 1) * page_size))
        .limit(page_size)
        .all()
    )
    return rows, total


def list_deliveries_with_summary(
    db: Session,
    *,
    order_id: Optional[int] = None,
    year: Optional[int] = None,
    channel: Optional[str] = None,
    distribution_unit_id: Optional[int] = None,
    month: Optional[int] = None,
    status: Optional[str] = None,
    slot_status: Optional[str] = None,
    search: Optional[str] = None,
    page: int = 1,
    page_size: int = 50,
) -> tuple[list[tuple[PostalDelivery, str | None, str | None]], int, dict]:
    """Return the paged rows, labels and overview in two SQL statements."""
    q = _deliveries_query(
        db,
        order_id=order_id,
        year=year,
        channel=channel,
        distribution_unit_id=distribution_unit_id,
        month=month,
        status=status,
        slot_status=slot_status,
        search=search,
    )
    total, total_copies, unit_count, missing_unit_count, nearest_expiry_date = (
        q.with_entities(
            func.count(PostalDelivery.id),
            func.coalesce(func.sum(PostalDelivery.copies), 0),
            func.count(func.distinct(PostalDelivery.distribution_unit_id)),
            func.coalesce(
                func.sum(
                    case((PostalDelivery.distribution_unit_id.is_(None), 1), else_=0)
                ),
                0,
            ),
            func.min(PostalDelivery.coverage_end_date),
        ).one()
    )
    order = (
        (PostalDelivery.coverage_end_date.asc(), PostalDelivery.id.desc())
        if status == "expiring"
        else (PostalDelivery.year.desc(), PostalDelivery.id.desc())
    )
    rows = (
        q.outerjoin(Partner, Partner.id == PostalDelivery.distribution_unit_id)
        .outerjoin(Order, Order.id == PostalDelivery.order_id)
        .with_entities(PostalDelivery, Partner.name, Order.order_code)
        .order_by(*order)
        .offset(max(0, (page - 1) * page_size))
        .limit(page_size)
        .all()
    )
    return rows, int(total or 0), {
        "total_copies": int(total_copies or 0),
        "unit_count": int(unit_count or 0),
        "missing_unit_count": int(missing_unit_count or 0),
        "nearest_expiry_date": nearest_expiry_date if status == "expiring" else None,
    }


def summarize_deliveries(
    db: Session,
    *,
    order_id: Optional[int] = None,
    year: Optional[int] = None,
    channel: Optional[str] = None,
    distribution_unit_id: Optional[int] = None,
    month: Optional[int] = None,
    status: Optional[str] = None,
    slot_status: Optional[str] = None,
    search: Optional[str] = None,
) -> dict:
    """概览行：合计份数 / 投递单位数 / 未填投递单位条数（同筛选口径）。"""
    q = _deliveries_query(
        db, order_id=order_id, year=year, channel=channel,
        distribution_unit_id=distribution_unit_id, month=month, status=status, slot_status=slot_status, search=search,
    )
    total_copies, unit_count, missing_unit_count, nearest_expiry_date = (
        q.with_entities(
            func.coalesce(func.sum(PostalDelivery.copies), 0),
            func.count(func.distinct(PostalDelivery.distribution_unit_id)),
            func.coalesce(
                func.sum(
                    case((PostalDelivery.distribution_unit_id.is_(None), 1), else_=0)
                ),
                0,
            ),
            func.min(PostalDelivery.coverage_end_date),
        ).one()
    )
    return {
        "total_copies": int(total_copies),
        "unit_count": int(unit_count),
        "missing_unit_count": int(missing_unit_count),
        "nearest_expiry_date": nearest_expiry_date if status == "expiring" else None,
    }


# --- 手工 CRUD --------------------------------------------------------

def create_delivery(db: Session, payload: dict, operator_id: Optional[int] = None) -> PostalDelivery:
    """手工新增一条投递记录；来源单号可唯一匹配时立即挂订单。"""
    d = dict(payload)
    year = d["year"]
    raw_no = d.get("delivery_no") or ""
    no = pc.norm_no(raw_no)
    if not no:
        raise HTTPException(status_code=400, detail="编号必须为数字且不能为空")
    d["delivery_no"] = no
    d["external_order_no"] = (d.get("external_order_no") or "").strip() or None
    exists = (
        db.query(PostalDelivery.id)
        .filter(PostalDelivery.year == year, PostalDelivery.delivery_no == no)
        .first()
    )
    if exists:
        raise HTTPException(status_code=409, detail=f"编号 {year}-{no} 已存在")
    d["source_type"] = PostalDeliverySourceType.manual
    d["order_id"] = None
    d["created_by"] = operator_id
    rec = PostalDelivery(**d)
    db.add(rec)
    db.flush()
    from app.services.postal_renewal_service import try_link_delivery_exact

    try_link_delivery_exact(db, rec)
    db.commit()
    db.refresh(rec)
    return rec


def update_delivery(db: Session, delivery_id: int, patch: dict) -> PostalDelivery:
    rec = _lock_delivery(db, delivery_id)
    if rec.slot_status != "normal":
        raise HTTPException(409, "已停投或顶替的台账只读")
    patch = dict(patch)
    source_no_changed = "external_order_no" in patch
    if source_no_changed:
        patch["external_order_no"] = (patch.get("external_order_no") or "").strip() or None
    if "delivery_no" in patch:
        raw = patch["delivery_no"] or ""
        no = pc.norm_no(raw)
        if not no:
            raise HTTPException(status_code=400, detail="编号必须为数字且不能为空")
        patch["delivery_no"] = no
    # 必填列显式传 null 视为「不修改」，避免落到 NOT NULL 列触发 500。
    for req in ("year", "recipient_name", "recipient_address", "copies"):
        if req in patch and patch[req] is None:
            patch.pop(req)
    new_year = patch.get("year", rec.year)
    new_no = patch.get("delivery_no", rec.delivery_no)
    if new_year != rec.year or new_no != rec.delivery_no:
        dup = (
            db.query(PostalDelivery.id)
            .filter(
                PostalDelivery.year == new_year,
                PostalDelivery.delivery_no == new_no,
                PostalDelivery.id != delivery_id,
            )
            .first()
        )
        if dup:
            raise HTTPException(status_code=409, detail=f"编号 {new_year}-{new_no} 已存在")
    for k, v in patch.items():
        setattr(rec, k, v)
    if source_no_changed:
        # 来源单号是正式关联的业务键；修改或清空后不能保留旧订单关系。
        rec.order_id = None
        rec.order_item_id = None
        rec.fulfillment_target_id = None
    db.flush()
    from app.services.postal_renewal_service import (
        sync_delivery_ticket_order,
        try_link_delivery_exact,
    )

    if rec.order_id is None:
        try_link_delivery_exact(db, rec)
    # Also clears stale ticket ownership when the changed source number no
    # longer resolves to an order.
    sync_delivery_ticket_order(db, rec)
    db.commit()
    db.refresh(rec)
    return rec


def delete_delivery(db: Session, delivery_id: int) -> None:
    """删除投递记录。"""
    rec = _lock_delivery(db, delivery_id)
    if rec.slot_status != "normal" or rec.replaced_from_delivery_id is not None:
        raise HTTPException(409, "已停投或交接的台账须保留，不可删除")
    db.delete(rec)
    db.commit()



def _lock_delivery(db: Session, delivery_id: int) -> PostalDelivery:
    rec = (db.query(PostalDelivery).filter(PostalDelivery.id == delivery_id)
           .populate_existing().with_for_update().first())
    if rec is None:
        raise HTTPException(404, f"投递记录 {delivery_id} 不存在")
    if rec.is_archived:
        raise HTTPException(409, "已归档的投递记录不可修改")
    return rec


def vacate_order_slots(
    db: Session,
    order: Order,
    *,
    order_item_ids: list[int] | None = None,
    stop_from_issue: int | None = None,
) -> list[int]:
    """Lock and mark the order's postal ledger. The caller owns the transaction."""
    scope = PostalDelivery.order_id == order.id
    if order_item_ids is not None:
        targets = db.query(FulfillmentTarget.id).filter(FulfillmentTarget.order_item_id.in_(order_item_ids))
        item_scope = or_(
            PostalDelivery.order_item_id.in_(order_item_ids),
            PostalDelivery.fulfillment_target_id.in_(targets),
        )
        postal_items = [item.id for item in order.items if item.delivery_method == DeliveryMethod.post_office]
        if postal_items and set(postal_items) <= set(order_item_ids):
            # Some legacy records link at order level only; safe to mark when
            # every postal item in the order is explicitly in scope.
            item_scope = or_(item_scope, and_(
                PostalDelivery.order_item_id.is_(None), PostalDelivery.fulfillment_target_id.is_(None),
            ))
        scope = and_(scope, item_scope)

    vacated_on = None
    if stop_from_issue is not None:
        vacated_on = db.query(PublicationSchedule.publish_date).filter(
            PublicationSchedule.issue_number == stop_from_issue, PublicationSchedule.is_suspended.is_(False),
        ).order_by(PublicationSchedule.publish_date).limit(1).scalar()
    vacated_on = vacated_on or date.today()
    rows = (db.query(PostalDelivery).filter(
        scope, PostalDelivery.is_archived.is_(False), PostalDelivery.slot_status == "normal",
    ).order_by(PostalDelivery.id).populate_existing().with_for_update().all())
    for rec in rows:
        rec.slot_status = "pending_replacement"
        rec.vacated_from_issue = stop_from_issue
        rec.vacated_from_date = vacated_on
    return [rec.id for rec in rows]


def mark_gift_kept(db: Session, delivery_id: int, user: User) -> PostalDelivery:
    rec = _lock_delivery(db, delivery_id)
    if rec.slot_status != "pending_replacement":
        raise HTTPException(409, "只有待顶替台账可以标记由原读者收完")
    rec.slot_status = "gift_kept"
    record_operation(db, user=user, table_name="postal_delivery", record_id=rec.id,
                     record_name=f"{rec.year}-{rec.delivery_no}", action="postal_mark_gift_kept",
                     changes={"slot_status": rec.slot_status})
    db.commit()
    return rec


def next_delivery_number(db: Session, year: int) -> int:
    """Current, locked read of the shared yearly sequence (unique key is the final guard)."""
    rows = (db.query(PostalDelivery.delivery_no).filter(PostalDelivery.year == year)
            .order_by(PostalDelivery.id).with_for_update().all())
    numeric = [int(value) for (value,) in rows if value and value.isdigit()]
    return max(numeric, default=0) + 1


def period_mismatch_detail(
    order_start: date | None, order_end: date | None, proposed_start: date, proposed_end: date,
) -> dict:
    return {
        "message": "订单正式订期与邮局拟登记起止范围不一致，请确认后再提交",
        "entitlement_start_date": order_start.isoformat() if order_start else None,
        "entitlement_end_date": order_end.isoformat() if order_end else None,
        "proposed_start_date": proposed_start.isoformat(),
        "proposed_end_date": proposed_end.isoformat(),
    }


def postal_recipient_on(
    target: FulfillmentTarget, on_date: date, changes: list[PostalAddressChange],
) -> tuple[str, str | None, str, str | None]:
    """Use the prior snapshot if an applied address ticket only takes effect later."""
    from app.services.postal_change_service import _start_date

    future = []
    for change in changes:
        effective = [row["start_date"] for row in (change.copy_allocations or [])
                     if row["kind"] == "changed" and row.get("start_date")]
        if not effective:
            effective = [_start_date(change, change.effective_start_month)]
        for start in effective:
            if start and start > on_date.isoformat():
                future.append((start, change.id, change))
    if future:
        _, _, first_future = min(future, key=lambda row: row[:2])
        return (
            first_future.old_name or target.recipient_name,
            first_future.old_phone or (None if first_future.new_phone else target.recipient_phone),
            first_future.old_address or ("" if first_future.new_address else target.recipient_address),
            None if first_future.new_address else target.recipient_postal_code,
        )
    return target.recipient_name, target.recipient_phone, target.recipient_address, target.recipient_postal_code


def _replacement_link(
    db: Session, body: PostalDeliveryReplaceIn, old: PostalDelivery,
) -> tuple[Order | None, OrderItem | None, FulfillmentTarget | None, str | None]:
    from app.services.postal_renewal_service import _latest_targets_for_item, _unique_target, diagnose_exact_delivery_link

    external_no = (body.external_order_no or "").strip() or None
    target = db.get(FulfillmentTarget, body.new_fulfillment_target_id) if body.new_fulfillment_target_id else None
    if body.new_fulfillment_target_id and target is None:
        raise HTTPException(404, "新履约目标不存在")
    if target and body.new_order_item_id and target.order_item_id != body.new_order_item_id:
        raise HTTPException(422, "新履约目标不属于指定明细")
    item_id = target.order_item_id if target else body.new_order_item_id
    item = db.get(OrderItem, item_id) if item_id else None
    if item_id and item is None:
        raise HTTPException(404, "新订单明细不存在")
    if item and body.new_order_id and item.order_id != body.new_order_id:
        raise HTTPException(422, "新订单明细不属于指定订单")
    order_id = item.order_id if item else body.new_order_id
    if not order_id and external_no:
        # External-only records may remain independent. Compare periods if that
        # number can be mapped to an existing order and item without guessing.
        _, _, order, item, target = diagnose_exact_delivery_link(db, PostalDelivery(
            external_order_no=external_no, recipient_name=body.recipient_name,
            recipient_phone=body.recipient_phone,
        ))
        if order:
            order_id = order.id
    if not order_id:
        return None, None, None, external_no
    order = db.query(Order).filter(Order.id == order_id).populate_existing().with_for_update().first()
    if order is None:
        raise HTTPException(404, "新订单不存在")
    if order.id == old.order_id or order.status != OrderStatus.active or order.commercial_status in NON_SHIPPABLE_COMMERCIAL_STATUSES:
        raise HTTPException(409, "换人顶替须关联不同于原单的有效新订单")
    if external_no and order.external_order_no and external_no != order.external_order_no:
        raise HTTPException(422, "外部订单号与指定新订单不一致")
    eligible = [row for row in order.items if row.status == OrderItemStatus.active
                and row.fulfillment_type == FulfillmentType.subscription
                and row.delivery_method == DeliveryMethod.post_office]
    if item is None and len(eligible) == 1:
        item = eligible[0]
    if item is None or item not in eligible:
        raise HTTPException(422, "请指定新订单中唯一有效的邮局订阅明细")
    targets = _latest_targets_for_item(db, item.id)
    if target is not None and target not in targets:
        raise HTTPException(422, "新履约目标不是当前有效的邮局收件目标")
    if target is None:
        target = _unique_target(PostalDelivery(recipient_name=body.recipient_name, recipient_phone=body.recipient_phone), targets)
    return order, item, target, external_no or order.external_order_no


def replace_delivery(
    db: Session, delivery_id: int, body: PostalDeliveryReplaceIn, user: User,
) -> tuple[PostalDelivery, list[PostalDelivery]]:
    """Retain A's history, then atomically register B's handover/formal segments."""
    old = _lock_delivery(db, delivery_id)
    if old.slot_status not in {"normal", "pending_replacement"}:
        raise HTTPException(409, "只有正常或待顶替台账可以换人顶替")
    start = body.handover_start_date
    if old.coverage_end_date is not None and start > old.coverage_end_date:
        raise HTTPException(422, "交接开始日期晚于原坑位截止日期")
    if old.vacated_from_issue is not None and old.vacated_from_date and start < old.vacated_from_date:
        raise HTTPException(422, "交接开始日期不能早于已登记的停发日期")
    if (body.formal_start_date is None) != (body.formal_end_date is None):
        raise HTTPException(422, "正式订期的起止日期必须同时填写")

    default_end = old.coverage_end_date or date(start.year, 12, 31)
    end = body.handover_end_date or default_end
    if body.formal_start_date is not None:
        formal_start, formal_end = body.formal_start_date, body.formal_end_date
        if formal_start <= start or formal_start > formal_end:
            raise HTTPException(422, "正式订期必须晚于交接开始日，且起止日期顺序正确")
        day_before_formal = formal_start - timedelta(days=1)
        if body.handover_end_date is None:
            end = min(default_end, day_before_formal)
        if end != day_before_formal or end > default_end:
            raise HTTPException(422, "交接段必须在原坑位范围内，并与正式订期连续且不重叠")
        segments = [(start, end, "replacement_handover"), (formal_start, formal_end, "formal")]
    else:
        segments = [(start, end, body.segment_kind)]
    if end < start:
        raise HTTPException(422, "交接截止日期不能早于开始日期")

    order, item, target, external_no = _replacement_link(db, body, old)
    if item is not None and not body.confirm_period_mismatch:
        proposed_start, proposed_end, _ = segments[-1]
        if (item.coverage_start_date, item.coverage_end_date) != (proposed_start, proposed_end):
            raise HTTPException(409, period_mismatch_detail(
                item.coverage_start_date, item.coverage_end_date, proposed_start, proposed_end,
            ))

    # Do not silently use the previous reader's address (or a new target's future address).
    # When a target is explicitly linked, only default from it if effective by this segment.
    seq = {year: next_delivery_number(db, year) for year in sorted({begin.year for begin, _, _ in segments})}
    original_end = old.coverage_end_date
    old.coverage_end_date = (
        old.coverage_start_date if old.coverage_start_date and old.coverage_start_date >= start
        else start - timedelta(days=1)
    )
    old.slot_status = "replaced"
    changes = (db.query(PostalAddressChange).join(PostalDelivery, PostalDelivery.id == PostalAddressChange.postal_delivery_id)
               .filter(PostalDelivery.fulfillment_target_id == target.id, PostalAddressChange.applied_to_order.is_(True)).all()
               if target else [])
    created = []
    for begin, finish, kind in segments:
        effective_target = target
        if target and target.effective_from_issue is not None:
            effective_date = db.query(PublicationSchedule.publish_date).filter(
                PublicationSchedule.issue_number == target.effective_from_issue,
            ).order_by(PublicationSchedule.publish_date).limit(1).scalar()
            if effective_date is None or begin < effective_date:
                effective_target = None
        _, phone, address, postal_code = postal_recipient_on(effective_target, begin, changes) if effective_target else (None, None, "", None)
        row = PostalDelivery(
            year=begin.year, delivery_no=str(seq[begin.year]),
            order_id=order.id if order else None, order_item_id=item.id if item else None,
            fulfillment_target_id=target.id if target else None, external_order_no=external_no,
            recipient_name=body.recipient_name,
            recipient_phone=body.recipient_phone or phone,
            recipient_address=body.recipient_address or address,
            recipient_postal_code=body.recipient_postal_code or postal_code,
            copies=body.copies if body.copies is not None else old.copies, product=old.product,
            distribution_unit_id=old.distribution_unit_id,
            source_type=PostalDeliverySourceType.order_generated if order else PostalDeliverySourceType.manual,
            source_channel=canonical_platform(order.source_platform) if order else old.source_channel,
            coverage_start_date=begin, coverage_end_date=finish, segment_kind=kind,
            replaced_from_delivery_id=old.id, notes=body.notes, created_by=user.id,
        )
        db.add(row)
        created.append(row)
        seq[begin.year] += 1
    try:
        db.flush()
        record_operation(db, user=user, table_name="postal_delivery", record_id=old.id,
                         record_name=f"{old.year}-{old.delivery_no}", action="postal_replace_delivery", changes={
                             "old_coverage_end_date": original_end, "new_coverage_end_date": old.coverage_end_date,
                             "created_delivery_ids": [row.id for row in created], "new_order_id": order.id if order else None,
                             "confirm_period_mismatch": body.confirm_period_mismatch,
                         })
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "投递编号或关联已变动，请刷新后重试") from exc
    return old, created
