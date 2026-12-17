"""管理员核实从首期就中通周寄的订阅。只确认原目标的渠道，实寄凭证仍由发货模块管理。"""
from datetime import date

from fastapi import HTTPException
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.models import (
    FulfillmentTarget, Issue, Order, OrderCommercialStatus, OrderEventType, OrderItem,
    PublicationSchedule, ShippingDetail, ShippingDetailSourceType,
)
from app.models.fulfillment_target import ShippingChannel
from app.models.issue import IssueStatus
from app.models.order_source import OrderSource, OrderSourceDeliveryChange, OrderSourceLink
from app.models.postal_delivery import PostalDelivery
from app.schemas.order_source import SourceDeliveryHistoryIn
from app.services.order_delivery_policy import fee_arrangement_available, managed_target_ids
from app.services.order_event_logger import log_event
from app.services.order_source_delivery_service import (
    DeliveryContext, _cutoff, _digest, _load, _reader_match, original_postal_target,
)
from app.services.order_source_finance_service import finance_state
from app.services.order_source_service import (
    _sql_normalize, bump_version, normalize, source_event, target_version,
)
from app.services.shipping_plan import shipped_detail_row


def _schedule(db: Session, item: OrderItem, today: date, lock: bool) -> list[PublicationSchedule]:
    calendar = db.query(PublicationSchedule).filter(
        PublicationSchedule.publish_date.between(item.coverage_start_date, item.coverage_end_date),
        PublicationSchedule.is_suspended.is_(False),
    ).order_by(PublicationSchedule.publish_date).populate_existing()
    rows = (calendar.with_for_update() if lock else calendar).all()
    if not rows or rows[0].publish_date > today:
        raise HTTPException(409, "订期内尚无已到出版日的正式刊期，请核对刊期或使用未来投递安排")
    numbers = [row.issue_number for row in rows]
    if None in numbers or numbers != sorted(set(numbers)):
        raise HTTPException(409, "订期内期号缺失、重复或顺序异常，请先核对正式刊期表")
    duplicates = db.query(PublicationSchedule.id).filter(
        PublicationSchedule.issue_number.in_(numbers),
        ~PublicationSchedule.id.in_([row.id for row in rows]),
    )
    if (duplicates.with_for_update() if lock else duplicates).first():
        raise HTTPException(409, "期号与其他刊期重复，请先核对正式刊期表")
    dates = {row.issue_number: row.publish_date for row in rows}
    issues = db.query(Issue).filter(or_(
        Issue.publish_date.between(item.coverage_start_date, item.coverage_end_date),
        Issue.issue_number.in_(numbers),
    )).populate_existing()
    for issue in (issues.with_for_update() if lock else issues):
        if dates.get(issue.issue_number) != issue.publish_date:
            raise HTTPException(409, f"第 {issue.issue_number} 期与正式刊期表不符，请先核对")
        if issue.publish_date > today and issue.status != IssueStatus.draft:
            raise HTTPException(409, f"后续第 {issue.issue_number} 期已确认报数或导出，请先核对发货安排")
    return rows


def _check_postal(db: Session, order: Order, item: OrderItem, target: FulfillmentTarget, lock: bool) -> None:
    # 已归档、已顶替等记录同样可能是曾走邮局的证据。此入口不处理台账交接。
    postal = PostalDelivery
    matches = [postal.fulfillment_target_id == target.id, postal.order_item_id == item.id,
               (postal.order_id == order.id) & postal.order_item_id.is_(None)]
    if order.external_order_no:
        matches.append(postal.external_order_no == order.external_order_no)
    same_reader = _reader_match(postal.recipient_name, postal.recipient_address, target, None)
    if normalize(target.recipient_phone):
        same_reader |= ((_sql_normalize(postal.recipient_phone) == normalize(target.recipient_phone))
                        & (_sql_normalize(postal.recipient_name) == normalize(target.recipient_name)))
    matches.append(postal.order_id.is_(None) & same_reader)
    query = db.query(postal.id).filter(
        or_(*matches),
        or_(postal.coverage_end_date.is_(None), postal.coverage_end_date >= item.coverage_start_date),
        or_(postal.coverage_start_date.is_(None), postal.coverage_start_date <= item.coverage_end_date),
    )
    row = (query.with_for_update() if lock else query).first()
    if row:
        raise HTTPException(409, f"订期内存在疑似邮局投递记录 #{row.id}，请先核对台账及停投、顶替历史")


def _shipments(db: Session, item: OrderItem, target: FulfillmentTarget,
               schedules: list[PublicationSchedule], today: date, lock: bool) -> list[int]:
    detail = ShippingDetail
    future = [row.issue_number for row in schedules if row.publish_date > today]
    if future:
        conflicts = db.query(detail.id).filter(detail.issue_number.in_(future), or_(
            detail.fulfillment_target_id == target.id, detail.order_item_id == item.id,
            detail.order_id.is_(None) & _reader_match(detail.name, detail.address, target, None),
        ))
        row = (conflicts.with_for_update() if lock else conflicts).first()
        if row:
            raise HTTPException(409, f"后续刊期已有发货计划或实发记录 #{row.id}，请先在发货页面核对")
    # 与混合履约进度相同，仅统计已有明确归属的实际寄出期数，不按姓名认领手工行。
    shipped = db.query(detail.issue_number).filter(
        detail.issue_number.in_([row.issue_number for row in schedules if row.publish_date <= today]),
        detail.order_id == item.order_id, detail.fulfillment_target_id == target.id,
        or_(detail.order_item_id.is_(None), detail.order_item_id == item.id),
        detail.complaint_makeup_item_id.is_(None),
        detail.source_type.is_distinct_from(ShippingDetailSourceType.complaint_makeup),
        shipped_detail_row(),
    )
    return sorted({row.issue_number for row in (shipped.with_for_update() if lock else shipped)})


def _review(db: Session, data: SourceDeliveryHistoryIn, context: DeliveryContext, today: date, *, lock: bool) -> dict:
    source, link, order, item, target, allocation = context
    if not data.reason.strip():
        raise HTTPException(422, "请填写从首期中通周寄的原始寄送依据")
    links = db.query(OrderSourceLink).filter_by(source_id=source.id, active=1).populate_existing()
    active = (links.with_for_update() if lock else links).all()
    if (not fee_arrangement_available(source) or not finance_state(source, active)["allocation_valid"]
            or link.amount <= 0 or link.refund_amount):
        raise HTTPException(409, "请先核对运费付款、分配与退款记录")
    if (order.commercial_status == OrderCommercialStatus.pending_payment
            or _cutoff(db, order, item, lock=lock) <= item.coverage_end_date):
        raise HTTPException(409, "订阅待付款或存在退款停发，请先核对订阅")
    rows = _schedule(db, item, today, lock)
    first = rows[0]
    if not original_postal_target(context, first, managed_target_ids(db, [item.id], lock=lock)):
        raise HTTPException(409, "仅可补录原邮局订阅中未经换版或转投的单一收件目标，请核对履约方案")
    other = db.query(FulfillmentTarget.id).filter(
        FulfillmentTarget.order_item_id == item.id, FulfillmentTarget.id != target.id)
    if (other.with_for_update() if lock else other).first():
        raise HTTPException(409, "存在多个收件目标或历史版本，请先核对履约方案")
    if not target.recipient_name.strip() or not target.recipient_address.strip():
        raise HTTPException(409, "请先补齐收件人和地址")
    _check_postal(db, order, item, target, lock)
    shipped = _shipments(db, item, target, rows, today, lock)
    past = [row for row in rows if row.publish_date <= today]
    upcoming = next((row for row in rows if row.publish_date > today), None)
    state = [source.id, source.lock_version, link.id, link.amount, target_version(order, item, target),
             allocation.effective_from_issue, today, data.reason.strip(), shipped,
             [(row.id, row.issue_number, row.publish_date) for row in rows]]
    return {
        "expected_state": _digest(state), "effective_from_issue": first.issue_number,
        "effective_date": first.publish_date, "history_through_issue": past[-1].issue_number,
        "history_count": len(past), "recorded_shipped_count": len(shipped),
        "next_issue": upcoming.issue_number if upcoming else None,
        "next_date": upcoming.publish_date if upcoming else None, "delivery_end": item.coverage_end_date,
        "quantity": target.quantity, "recipient_name": target.recipient_name,
        "recipient_phone": target.recipient_phone, "recipient_address": target.recipient_address,
    }


def preview(db: Session, source_id: int, data: SourceDeliveryHistoryIn) -> dict:
    context = _load(db, source_id, data.link_id, data.version)
    return _review(db, data, context, date.today(), lock=False)


def apply(db: Session, source_id: int, data: SourceDeliveryHistoryIn, operator_id: int) -> OrderSource:
    if not data.history_confirmed:
        raise HTTPException(422, "请确认已核对原始寄送依据及首期中通周寄事实")
    context = _load(db, source_id, data.link_id, data.version, lock=True)
    today = date.today()
    result = _review(db, data, context, today, lock=True)
    if data.expected_state != result["expected_state"]:
        raise HTTPException(409, "历史履约预览已变化，请重新核对后确认")
    source, link, order, item, target, allocation = context
    # 确认同一目标的实际渠道，保留旧实寄外键。没有发生收件人替换或邮局停投。
    prior = {
        "target_channel": target.shipping_channel.value, "target_version": target_version(order, item, target),
        "link_delivery_from": link.delivery_from_issue, "allocation_version": allocation.version_no,
        "history_as_of": today.isoformat(), "history_through_issue": result["history_through_issue"],
        "expected_state": data.expected_state,
    }
    target.shipping_channel = ShippingChannel.zto_outsource
    link.delivery_from_issue = result["effective_from_issue"]
    change = OrderSourceDeliveryChange(
        source_id=source.id, link_id=link.id, from_target_id=target.id, to_target_id=target.id,
        effective_from_issue=link.delivery_from_issue, effective_date=result["effective_date"],
        status="applied", previous_state=prior, reason=data.reason.strip(), created_by=operator_id,
    )
    db.add(change)
    bump_version(db, source, data.version)
    db.flush()
    payload = {
        "change_id": change.id, "source_id": source.id, "order_item_id": item.id, "target_id": target.id,
        "scope": "historical_full_period", "to_channel": target.shipping_channel.value, "frequency": "周",
        "effective_from_issue": link.delivery_from_issue, "history_through_issue": result["history_through_issue"],
        "history_count": result["history_count"], "recorded_shipped_count": result["recorded_shipped_count"],
        "reason": change.reason, "history_confirmed": True,
    }
    source_event(db, source, "delivery_history_confirmed", payload, operator_id)
    log_event(db, order.id, OrderEventType.allocation_updated, payload=payload, operator_id=operator_id)
    return source
