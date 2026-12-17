"""订单各期实际投递的共同口径；历史默认中通不构成转投依据。"""
from collections import defaultdict
from collections.abc import Iterable
from datetime import date, timedelta

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.models import FulfillmentAllocation, FulfillmentTarget, Issue, Order, OrderCommercialStatus, OrderEvent, OrderEventType, OrderItem, PublicationSchedule, Refund, ShippingDetail
from app.models.fulfillment_target import ShippingChannel
from app.models.order_item import DeliveryMethod
from app.models.order_source import OrderSource, OrderSourceDeliveryChange
from app.models.order_item import Publication, PublicationFormat


NON_SHIPPABLE_COMMERCIAL_STATUSES = (
    OrderCommercialStatus.refunded,
    OrderCommercialStatus.cancelled,
)

# 自动拆段后邮局明细使用自定义期限。保留其付费月数供促销赠期核对。
DECEMBER_POSTAL_TERM = "12 月起订转邮局，付费"


def december_delivery_pairs(db: Session, items: list[OrderItem]) -> dict[int, int]:
    """仅按正式拆分事件合并仍然衔接的等份订阅，返回中通明细到邮局明细的映射。"""
    candidates = {item.order_id for item in items if item.coverage_start_date and item.coverage_start_date.month == 12}
    if not candidates or len(items) < 2:
        return {}
    by_id = {item.id: item for item in items if item.order_id in candidates}
    events = db.query(OrderEvent.payload_json).filter(
        OrderEvent.order_id.in_(candidates), OrderEvent.event_type == OrderEventType.split,
    )
    pairs = {}
    for (payload,) in events:
        if not payload or payload.get("operation") != "december_delivery":
            continue
        first = by_id.get(payload["zto_item_id"])
        postal = by_id.get(payload["postal_item_id"])
        if (first and postal and first.total_quantity == postal.total_quantity
                and first.coverage_end_date and postal.coverage_start_date
                and postal.coverage_start_date - first.coverage_end_date == timedelta(days=1)):
            pairs[first.id] = postal.id
    return pairs


def actual_shipment_quantity(detail: ShippingDetail) -> int:
    """优先使用运单/合寄核销量，兼容仅记录实发份数的历史明细。"""
    return detail.physical_shipped_quantity or max(detail.shipped_quantity or 0, 0)


def has_actual_shipment(detail: ShippingDetail) -> bool:
    return detail.shipped_at is not None or actual_shipment_quantity(detail) > 0


def refund_delivery_stops(
    db: Session, order_ids: Iterable[int], *, lock: bool = False,
) -> dict[int, list[tuple[int | None, int | None]]]:
    """退款流水的停发范围；两项均空的纯金额退款不约束履约。"""
    ids = set(order_ids)
    if not ids:
        return {}
    query = db.query(Refund.order_id, Refund.order_item_id, Refund.stop_from_issue).filter(
        Refund.order_id.in_(ids),
        or_(Refund.order_item_id.isnot(None), Refund.stop_from_issue.isnot(None)),
    )
    if lock:
        query = query.with_for_update()
    result = defaultdict(list)
    for order_id, item_id, from_issue in query.all():
        result[order_id].append((item_id, from_issue))
    # A multi-item refund remains a single money transaction. Its extra
    # item-level stop scopes are recorded on the corresponding immutable event.
    events = db.query(OrderEvent.order_id, OrderEvent.payload_json).filter(
        OrderEvent.order_id.in_(ids), OrderEvent.event_type == OrderEventType.refunded,
    )
    if lock:
        events = events.with_for_update()
    for order_id, payload in events:
        if payload and payload.get("additional_stop_item_ids"):
            result[order_id].extend((item_id, payload.get("stop_from_issue"))
                                    for item_id in payload["additional_stop_item_ids"])
    return dict(result)


def refund_stops_issue(
    stops: Iterable[tuple[int | None, int | None]], item_id: int | None, issue_number: int,
) -> bool:
    return any(
        (scope_item is None or scope_item == item_id)
        and (from_issue is None or issue_number >= from_issue)
        for scope_item, from_issue in stops
    )


def refund_cutoffs(
    db: Session, order_ids: set[int], *, lock: bool = False,
) -> dict[tuple[int, int | None], date]:
    """原坑位允许赠阅收完。新投递段只能覆盖停发前的权益。"""
    stops = refund_delivery_stops(db, order_ids, lock=lock)
    issues = {number for entries in stops.values() for _, number in entries if number is not None}
    dates = {}
    if issues:
        query = db.query(PublicationSchedule.issue_number, PublicationSchedule.publish_date).filter(
            PublicationSchedule.issue_number.in_(issues), PublicationSchedule.is_suspended.is_(False),
        )
        dates = dict((query.with_for_update() if lock else query).all())
    cutoffs = {}
    for order_id, entries in stops.items():
        for item_id, number in entries:
            scope = (order_id, item_id)
            # 无期号的整条明细停发，或旧记录无法对应正式期号，都不得自动续投。
            cutoffs[scope] = min(cutoffs.get(scope, date.max), dates.get(number, date.min))
    return cutoffs


def item_cutoff(cutoffs: dict[tuple[int, int | None], date], order_id: int, item_id: int) -> date:
    return min(cutoffs.get((order_id, None), date.max), cutoffs.get((order_id, item_id), date.max))


def managed_target_ids(db: Session, item_ids: Iterable[int], *, lock: bool = False) -> set[int]:
    return managed_delivery_targets(db, item_ids, lock=lock)[0]


def managed_delivery_targets(
    db: Session, item_ids: Iterable[int], *, issue: Issue | None = None, lock: bool = False,
) -> tuple[set[int], set[int]]:
    """一次读取确认过的目标及本期只读的补录目标。按补录当天冻结边界，避免日后补建期重复排发。"""
    ids = list(item_ids)
    if not ids:
        return set(), set()
    change = OrderSourceDeliveryChange
    query = db.query(change.from_target_id, change.to_target_id).join(
        FulfillmentTarget, FulfillmentTarget.id == change.to_target_id).filter(
        FulfillmentTarget.order_item_id.in_(ids), change.status == "applied")
    if issue is not None:
        query = query.add_columns(change.previous_state["history_through_issue"].as_integer(),
                                  change.previous_state["history_as_of"].as_string())
    changes = (query.with_for_update(read=True) if lock else query).all()
    managed = {target for row in changes for target in row[:2]}
    protected = set()
    if issue is not None:
        for _, target_id, through, as_of in changes:
            if through is not None and (issue.issue_number <= through or issue.publish_date.isoformat() <= as_of):
                protected.add(target_id)
    return managed, protected


def target_channel(item: OrderItem, target: FulfillmentTarget, managed: set[int]) -> ShippingChannel:
    if item.delivery_method == DeliveryMethod.post_office and target.id not in managed:
        return ShippingChannel.post_office
    return ShippingChannel(target.shipping_channel)


def fee_arrangement_available(source: OrderSource) -> bool:
    """关联会清除旧退款分配，须先保留费用归属，再核对退款后单独更正投递。"""
    return (source.commercial_status in {"paid", "shipped"}
            and not source.finance_review_required and source.paid_amount > 0
            and not source.verified_refund_amount)


def postal_target_clause():
    """SQL 与 target_channel 保持一致，避免查询列表后再逐行过滤。"""
    managed = select(OrderSourceDeliveryChange.id).where(OrderSourceDeliveryChange.status == "applied",
        or_(OrderSourceDeliveryChange.from_target_id == FulfillmentTarget.id,
            OrderSourceDeliveryChange.to_target_id == FulfillmentTarget.id)).exists()
    return or_(FulfillmentTarget.shipping_channel == ShippingChannel.post_office, ~managed)


def applies_to_issue(row: FulfillmentAllocation | FulfillmentTarget, number: int | None) -> bool:
    if number is None:
        # 缺刊期表时保留无起始限制的原版，不能猜测新版已生效。
        return row.effective_from_issue is None
    return ((row.effective_from_issue is None or row.effective_from_issue <= number)
            and (row.effective_until_issue is None or number <= row.effective_until_issue))


def targets_by_date(
    db: Session, keys: Iterable[tuple[int, date]],
) -> dict[tuple[int, date], list[FulfillmentTarget]]:
    """一次解析多条邮局记录。两次出版之间沿用前一期，首期前交接保留原版。"""
    result = {key: [] for key in keys}
    if not result:
        return result
    rows = db.query(FulfillmentAllocation, FulfillmentTarget, OrderItem.coverage_start_date,
                    OrderItem.coverage_end_date, postal_target_clause()).select_from(OrderItem).join(
        FulfillmentAllocation, FulfillmentAllocation.order_item_id == OrderItem.id,
    ).join(FulfillmentTarget, FulfillmentTarget.allocation_id == FulfillmentAllocation.id).filter(
        OrderItem.id.in_({item_id for item_id, _ in result}),
    ).order_by(FulfillmentTarget.id).all()
    by_item = defaultdict(list)
    dates = {day for _, day in result}
    for allocation, target, start, end, postal in rows:
        by_item[allocation.order_item_id].append((allocation, target, start, end, postal))
        dates.update(day for day in (start, end) if day)
    needs_schedule = any(allocation.effective_from_issue or allocation.effective_until_issue
                         or target.effective_from_issue or target.effective_until_issue
                         for allocation, target, *_ in rows)
    schedule = []
    if needs_schedule:
        schedule = db.query(PublicationSchedule.publish_date, PublicationSchedule.issue_number).filter(
            PublicationSchedule.issue_number.isnot(None), PublicationSchedule.is_suspended.is_(False),
            PublicationSchedule.publish_date.between(min(dates), max(dates)),
        ).order_by(PublicationSchedule.publish_date).all()
    for item_id, day in result:
        versions = by_item[item_id]
        if not versions:
            continue
        _, _, start, end, _ = versions[0]
        issues = [(when, number) for when, number in schedule
                  if (not start or when >= start) and (not end or when <= end)]
        number = next((n for when, n in reversed(issues) if when <= day), None)
        if number is None:
            # 刊期表可能只录入了换址后的期次，不能拿未来首条记录倒推旧址。
            active = [row for row in versions if row[0].version_no == 1]
        else:
            active = [row for row in versions if applies_to_issue(row[0], number)]
        version = max((row[0].version_no for row in active), default=None)
        result[item_id, day] = [
            target for allocation, target, _, _, postal in active
            if allocation.version_no == version and postal and target.status == "active"
            and applies_to_issue(target, number)
        ]
    return result


def targets_on_date(db: Session, item_id: int, on_date: date) -> list[FulfillmentTarget]:
    return targets_by_date(db, [(item_id, on_date)])[item_id, on_date]


def candidate_options(db: Session, values: list[tuple[Order, OrderItem, FulfillmentTarget]]) -> dict[int, dict]:
    """一次读取候选订期内刊期；key 使用对象身份，也支持未入库的导入目标。"""
    eligible = [(order, item, target) for order, item, target in values
        if item.publication == Publication.cbj and item.publication_format == PublicationFormat.paper
        and item.fulfillment_type == "subscription" and item.status == "active" and order.status == "active"
        and target.status == "active" and target.replaced_by_target_id is None
        and item.coverage_start_date and item.coverage_end_date and not order.is_historical_archive
        and order.commercial_status not in {"refunded", "cancelled"}]
    if not eligible:
        return {}
    managed = managed_target_ids(db, [item.id for _, item, _ in eligible if item.id is not None])
    cutoffs = refund_cutoffs(db, {order.id for order, _, _ in eligible if order.id is not None})
    allocation_ids = {target.allocation_id for _, _, target in eligible if target.allocation_id is not None}
    allocations = {row.id: row for row in db.query(FulfillmentAllocation).filter(
        FulfillmentAllocation.id.in_(allocation_ids)).all()} if allocation_ids else {}
    schedules = db.query(PublicationSchedule).filter(PublicationSchedule.issue_number.isnot(None),
        PublicationSchedule.is_suspended.is_(False),
        PublicationSchedule.publish_date >= min(item.coverage_start_date for _, item, _ in eligible),
        PublicationSchedule.publish_date <= max(item.coverage_end_date for _, item, _ in eligible)).order_by(
        PublicationSchedule.publish_date).all()
    result = {}
    for order, item, target in eligible:
        allocation = allocations.get(target.allocation_id)
        if allocation and allocation.effective_until_issue is not None:
            continue
        if target_channel(item, target, managed) != ShippingChannel.post_office:
            continue
        rows = [row for row in schedules if item.coverage_start_date <= row.publish_date <= item.coverage_end_date]
        if not rows:
            continue
        cutoff = item_cutoff(cutoffs, order.id, item.id)
        available = [row for row in rows if date.today() < row.publish_date < cutoff
                     and (allocation is None or applies_to_issue(allocation, row.issue_number))
                     and applies_to_issue(target, row.issue_number)]
        result[id(target)] = {"full_period_issue": rows[0].issue_number,
            "full_period_available": rows[0] in available,
            "issues": [{"issue_number": row.issue_number, "publish_date": row.publish_date.isoformat()}
                       for row in available]}
    return result


def item_segments(db: Session, items: list[OrderItem], managed: set[int]) -> dict[int, list[dict]]:
    dated = [item for item in items if item.publication == Publication.cbj
             and item.publication_format == PublicationFormat.paper
             and item.coverage_start_date and item.coverage_end_date]
    if not dated:
        return {}
    stops = refund_delivery_stops(db, {item.order_id for item in dated})
    schedules = db.query(PublicationSchedule).filter(PublicationSchedule.issue_number.isnot(None),
        PublicationSchedule.is_suspended.is_(False),
        PublicationSchedule.publish_date >= min(item.coverage_start_date for item in dated),
        PublicationSchedule.publish_date <= max(item.coverage_end_date for item in dated)).order_by(
        PublicationSchedule.publish_date).all()
    result = {}
    for item in dated:
        segments = {}
        for schedule in schedules:
            number = schedule.issue_number
            if not item.coverage_start_date <= schedule.publish_date <= item.coverage_end_date:
                continue
            if refund_stops_issue(stops.get(item.order_id, ()), item.id, number):
                continue
            allocations = [a for a in item.allocations if applies_to_issue(a, number)]
            if not allocations:
                continue
            allocation = max(allocations, key=lambda a: a.version_no)
            for target in allocation.targets:
                if target.status != "active" or not applies_to_issue(target, number):
                    continue
                if target.id not in segments:
                    segments[target.id] = {"target_id": target.id, "shipping_channel": target_channel(item, target, managed).value,
                        "from_issue": number, "until_issue": number, "start_date": schedule.publish_date,
                        "end_date": schedule.publish_date}
                segments[target.id]["until_issue"] = number
                segments[target.id]["end_date"] = schedule.publish_date
        result[item.id] = list(segments.values())
    return result
