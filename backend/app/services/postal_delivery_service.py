"""邮局投递 · 投递明细（全部投递记录）列表 —— 筛选 + 分页。

邮局记录不进「订单列表 / 客户管理」，这里是它们完整名册的家。
"""

from collections import defaultdict
from collections.abc import Iterable
from datetime import date, datetime, timedelta
from typing import List, Optional, Tuple

from app.services.order_source_identity import canonical_platform, platform_filter

from fastapi import HTTPException
from sqlalchemy import ColumnElement, and_, case, func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Query, Session, aliased, load_only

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
from app.services.order_delivery_policy import NON_SHIPPABLE_COMMERCIAL_STATUSES, targets_by_date

DELIVERY_STATUSES = {"pending", "active", "expiring", "completed"}
EXPIRING_DAYS = 30


def _changed_or_renewed(db: Session, applied: Query) -> ColumnElement[bool]:
    """续投段可能承接上一个投递段的预约工单，包括转投链中更早的地址。"""
    earlier = aliased(PostalDelivery)
    changed_items = db.query(FulfillmentTarget.order_item_id).join(
        earlier, earlier.fulfillment_target_id == FulfillmentTarget.id,
    ).filter(earlier.id.in_(applied))
    return or_(
        PostalDelivery.id.in_(applied),
        and_(PostalDelivery.source_type == PostalDeliverySourceType.order_generated,
             PostalDelivery.order_item_id.is_not(None), PostalDelivery.order_item_id.in_(changed_items)),
    )


def _recipient_search(query: Query, search: str) -> ColumnElement[bool]:
    """普通记录按列筛选，有换址工单的记录按列表同一有效版本筛选。"""
    applied = query.session.query(PostalAddressChange.postal_delivery_id).filter(
        PostalAddressChange.applied_to_order.is_(True),
        PostalAddressChange.postal_delivery_id.is_not(None),
    )
    raw_match = or_(
        PostalDelivery.recipient_name.contains(search, autoescape=True),
        PostalDelivery.recipient_phone.contains(search, autoescape=True),
        PostalDelivery.recipient_address.contains(search, autoescape=True),
        PostalDelivery.recipient_postal_code.contains(search, autoescape=True),
    )
    # 先按数据库字段缩小范围，只有原值或工单曾出现过搜索词的变更记录需要取版。
    ticket = PostalAddressChange
    matched = applied.filter(or_(*(field.contains(search, autoescape=True) for field in (
        ticket.snap_name, ticket.snap_phone, ticket.snap_address, ticket.snap_postal_code,
        ticket.old_name, ticket.old_phone, ticket.old_address,
        ticket.new_name, ticket.new_phone, ticket.new_address,
    ))))
    changed = _changed_or_renewed(query.session, applied)
    affected = query.filter(or_(
        and_(changed, raw_match), _changed_or_renewed(query.session, matched),
    )).options(load_only(
        PostalDelivery.source_type, PostalDelivery.order_item_id, PostalDelivery.fulfillment_target_id,
        PostalDelivery.coverage_start_date, PostalDelivery.coverage_end_date, PostalDelivery.recipient_name,
        PostalDelivery.recipient_phone, PostalDelivery.recipient_address, PostalDelivery.recipient_postal_code,
    )).order_by(PostalDelivery.id)
    matching_ids = []
    last_id = 0
    while True:
        rows = affected.filter(PostalDelivery.id > last_id).limit(500).all()
        if not rows:
            break
        for row_id, fields in delivery_recipients(query.session, rows).items():
            if any(search.casefold() in (value or "").casefold() for value in fields):
                matching_ids.append(row_id)
        if len(rows) < 500:
            break
        last_id = rows[-1].id
    return or_(and_(~changed, raw_match), PostalDelivery.id.in_(matching_ids))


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
            _recipient_search(q, s),
            PostalDelivery.delivery_no.contains(s, autoescape=True),
            PostalDelivery.external_order_no.contains(s, autoescape=True),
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


def order_slots_to_vacate(
    db: Session,
    order: Order,
    *,
    postal_item_ids: set[int],
    order_item_ids: list[int] | None = None,
    stop_from_issue: int | None = None,
    require_schedule: bool = False,
    lock: bool = False,
) -> tuple[list[PostalDelivery], date]:
    """预览和提交共用同一批台账；正式操作在写入前锁定这些行。"""
    scope = PostalDelivery.order_id == order.id
    if order_item_ids is not None:
        targets = db.query(FulfillmentTarget.id).filter(FulfillmentTarget.order_item_id.in_(order_item_ids))
        item_scope = or_(
            PostalDelivery.order_item_id.in_(order_item_ids),
            PostalDelivery.fulfillment_target_id.in_(targets),
        )
        if postal_item_ids and postal_item_ids <= set(order_item_ids):
            # Some legacy records link at order level only; safe to mark when
            # every postal item in the order is explicitly in scope.
            item_scope = or_(item_scope, and_(
                PostalDelivery.order_item_id.is_(None), PostalDelivery.fulfillment_target_id.is_(None),
            ))
        scope = and_(scope, item_scope)

    query = db.query(PostalDelivery).filter(
        scope, PostalDelivery.is_archived.is_(False), PostalDelivery.slot_status.in_(["normal", "pending_replacement"]),
    ).order_by(PostalDelivery.id)
    rows = (query.populate_existing().with_for_update() if lock else query).all()
    vacated_on = date.today()
    covers_postal = bool(postal_item_ids if order_item_ids is None else postal_item_ids.intersection(order_item_ids))
    if stop_from_issue is not None and (require_schedule or rows or covers_postal):
        schedules = db.query(PublicationSchedule.publish_date).filter(
            PublicationSchedule.issue_number == stop_from_issue, PublicationSchedule.is_suspended.is_(False),
        ).order_by(PublicationSchedule.publish_date)
        row = (schedules.with_for_update() if lock else schedules).first()
        if row is None:
            raise HTTPException(422, f"第 {stop_from_issue} 期未在有效刊期表中，无法确定停发日")
        vacated_on = row.publish_date
    # 已结束的历史坑位不再交接，跨年订单只处理生效日之后仍在履行的记录。
    return [
        row for row in rows
        if (row.coverage_end_date or date(row.year, 12, 31)) >= vacated_on
        and (row.slot_status == "normal" or row.vacated_from_date is None or vacated_on < row.vacated_from_date)
    ], vacated_on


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


def address_effective_date(change: PostalAddressChange) -> date | None:
    """整条履约用主去向的起投日；后续补充的其他份数去向各自留在工单。"""
    from app.services.postal_change_service import _start_date

    start = _start_date(change, change.effective_start_month)
    rows = change.copy_allocations or []
    if not start and len(rows) == 1 and rows[0]["kind"] == "changed":
        start = rows[0].get("start_date")
    return date.fromisoformat(start) if start else None


def postal_recipient_on(
    target: FulfillmentTarget | PostalDelivery, on_date: date, changes: list[PostalAddressChange],
) -> tuple[str, str | None, str, str | None]:
    """按实际起投日逐字段取版。兼容旧版提前写入新地址和多张工单交错生效。"""
    current = [target.recipient_name, target.recipient_phone, target.recipient_address]
    postal_code = target.recipient_postal_code
    dated = [(address_effective_date(change), change) for change in changes if change.applied_to_order]
    if not any(start for start, _ in dated):
        return current[0], current[1], current[2], postal_code
    timeline = sorted(dated, key=lambda pair: (
        pair[0] or (pair[1].applied_at.date() if pair[1].applied_at else date.min),
        pair[1].applied_at or pair[1].created_at or datetime.min, pair[1].id,
    ))
    for index, field in enumerate(("name", "phone", "address")):
        updates = [(start, change) for start, change in timeline if getattr(change, f"new_{field}")]
        if not updates:
            continue
        applicable = [change for start, change in updates if start is None or start <= on_date]
        if applicable:
            current[index] = getattr(applicable[-1], f"new_{field}")
            if field == "address" and current[index] != target.recipient_address:
                postal_code = None
        else:
            first = updates[0][1]
            current[index] = getattr(first, f"snap_{field}") or getattr(first, f"old_{field}")
            if field == "address":
                postal_code = first.snap_postal_code
    return current[0] or "", current[1], current[2] or "", postal_code


def address_histories(
    db: Session, item_ids: Iterable[int], *, lock: bool = False,
) -> dict[int, list[PostalAddressChange]]:
    """按目标加载工单，沿已应用的转投链传递，隔离同单不同读者与已撤回安排。"""
    from app.models.order_source import OrderSourceDeliveryChange

    ids = set(item_ids)
    result = defaultdict(list)
    if not ids:
        return result
    query = db.query(FulfillmentTarget.id, PostalAddressChange).select_from(FulfillmentTarget).join(
        PostalDelivery, PostalDelivery.fulfillment_target_id == FulfillmentTarget.id,
    ).join(PostalAddressChange, PostalAddressChange.postal_delivery_id == PostalDelivery.id).filter(
        FulfillmentTarget.order_item_id.in_(ids), PostalAddressChange.applied_to_order.is_(True),
    ).order_by(PostalAddressChange.id)
    for target_id, change in (query.populate_existing().with_for_update() if lock else query):
        result[target_id].append(change)
    if result:
        links = db.query(OrderSourceDeliveryChange).join(
            FulfillmentTarget, FulfillmentTarget.id == OrderSourceDeliveryChange.from_target_id,
        ).filter(FulfillmentTarget.order_item_id.in_(ids), OrderSourceDeliveryChange.status == "applied").order_by(
            OrderSourceDeliveryChange.id)
        for link in (links.with_for_update() if lock else links):
            if link.from_target_id != link.to_target_id:
                result[link.to_target_id].extend(result[link.from_target_id])
    return result


def delivery_recipients(db: Session, rows: list[PostalDelivery]) -> dict[int, tuple]:
    """投递详情和列表共用当日收件信息。已截止记录按截止时点展示。"""
    by_delivery = defaultdict(list)
    if rows:
        changes = db.query(PostalAddressChange).filter(
            PostalAddressChange.postal_delivery_id.in_([row.id for row in rows]),
            PostalAddressChange.applied_to_order.is_(True),
        )
        for change in changes:
            by_delivery[change.postal_delivery_id].append(change)
    today = date.today()
    # 新生成的续投段保存起投当日的地址。承接同一目标在此前工单中预约的段内变更。
    generated = [
        row for row in rows if row.source_type == PostalDeliverySourceType.order_generated
        and row.order_item_id and row.fulfillment_target_id and row.coverage_start_date
    ]
    histories = address_histories(db, [row.order_item_id for row in generated])
    for row in generated:
        through = min(today, row.coverage_end_date or today)
        for change in histories[row.fulfillment_target_id]:
            if change.postal_delivery_id == row.id:
                continue
            start = address_effective_date(change)
            if start and row.coverage_start_date <= start <= through:
                by_delivery[row.id].append(change)
    return {
        row.id: postal_recipient_on(row, min(today, row.coverage_end_date or today), by_delivery[row.id])
        for row in rows
    }


def _replacement_link(
    db: Session, body: PostalDeliveryReplaceIn, old: PostalDelivery,
) -> tuple[Order | None, OrderItem | None, FulfillmentTarget | None, str | None]:
    from app.services.postal_renewal_service import diagnose_exact_delivery_link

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
        _, _, order, item, _ = diagnose_exact_delivery_link(db, PostalDelivery(
            external_order_no=external_no, recipient_name=body.recipient_name,
            recipient_phone=body.recipient_phone, coverage_start_date=body.handover_start_date,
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

    from app.services.postal_renewal_service import _unique_target

    # 顶替交接段与正式段可能落在不同履约版本，各自锁定当时有效的目标。
    versions = targets_by_date(db, [(item.id, start) for start, _, _ in segments]) if item else {}
    if target and not any(target in candidates for candidates in versions.values()):
        raise HTTPException(422, "新履约目标不属于本次交接或正式订期的有效邮局目标")
    histories = address_histories(db, [item.id], lock=True) if item else {}
    reader = PostalDelivery(recipient_name=body.recipient_name, recipient_phone=body.recipient_phone)
    seq = {year: next_delivery_number(db, year) for year in sorted({begin.year for begin, _, _ in segments})}
    original_end = old.coverage_end_date
    old.coverage_end_date = (
        old.coverage_start_date if old.coverage_start_date and old.coverage_start_date >= start
        else start - timedelta(days=1)
    )
    old.slot_status = "replaced"
    created = []
    for begin, finish, kind in segments:
        candidates = versions[item.id, begin] if item else []
        effective_target = target if target in candidates else _unique_target(reader, candidates)
        if item and not effective_target:
            raise HTTPException(409, f"{begin} 无法唯一确定有效邮局目标，请核对订期及收件人")
        phone, address, postal_code = None, "", None
        if effective_target:
            _, phone, address, postal_code = postal_recipient_on(
                effective_target, begin, histories[effective_target.id],
            )
        if not (body.recipient_address or address).strip():
            raise HTTPException(422, f"{begin} 缺少收件地址，请核对交接信息")
        row = PostalDelivery(
            year=begin.year, delivery_no=str(seq[begin.year]),
            order_id=order.id if order else None, order_item_id=item.id if item else None,
            fulfillment_target_id=effective_target.id if effective_target else None, external_order_no=external_no,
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
