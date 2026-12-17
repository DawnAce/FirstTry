"""按正式刊期确认运费转投；目标保留前后版本，现有发货不可静默覆盖。"""
import hashlib
import json
from datetime import date, timedelta
from app.services.order_source_identity import canonical_platform

from fastapi import HTTPException
from sqlalchemy import or_
from sqlalchemy.orm import Session
from app.models import (Order, OrderItem, FulfillmentAllocation, FulfillmentTarget,
                        OrderStatus, OrderCommercialStatus, Issue, PublicationSchedule)
from app.models.order_item import DeliveryMethod, FulfillmentType, Publication, PublicationFormat, OrderItemStatus
from app.models.fulfillment_target import ShippingChannel, TargetStatus
from app.models.issue import IssueStatus
from app.models.order_source import OrderSource, OrderSourceLink, OrderSourceDeliveryChange
from app.models.postal_delivery import PostalDelivery, PostalDeliverySourceType
from app.models.shipping_detail import ShippingDetail
from app.models.order_event import OrderEventType
from app.schemas.order_source import SourceDeliveryIn, SourceDeliveryUndoIn
from app.services.order_source_service import get_source, bump_version, source_event, target_version, _sql_normalize, normalize
from app.services.order_source_finance_service import finance_state
from app.services.order_event_logger import log_event
from app.services.order_delivery_policy import (
    applies_to_issue, fee_arrangement_available, item_cutoff, managed_target_ids, refund_cutoffs, target_channel,
)
from app.services.postal_delivery_service import address_histories, postal_recipient_on

DeliveryContext = tuple[OrderSource, OrderSourceLink, Order, OrderItem, FulfillmentTarget, FulfillmentAllocation]


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, default=str, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _load(db: Session, source_id: int, link_id: int, version: int | None = None, lock: bool = False,
          proposed_link: OrderSourceLink | None = None) -> DeliveryContext:
    source = get_source(db, source_id, version, lock=lock)
    def current(query):
        return (query.with_for_update() if lock else query).populate_existing()
    link = proposed_link if proposed_link is not None else current(db.query(OrderSourceLink).filter_by(id=link_id, source_id=source_id, active=1)).first()
    if source.kind != "shipping_fee" or link is None or link.target_id is None:
        raise HTTPException(409, "请先将运费关联到具体订阅收件目标")
    order = db.query(Order).filter_by(id=link.order_id).populate_existing()
    if lock:
        order = order.with_for_update()
    order = order.one()
    item = current(db.query(OrderItem).filter_by(id=link.order_item_id)).one()
    target = current(db.query(FulfillmentTarget).filter_by(id=link.target_id)).one()
    seen = set()
    while target.replaced_by_target_id is not None:
        if target.id in seen:
            raise HTTPException(409, "目标历史关系异常，请先核对")
        seen.add(target.id)
        target = current(db.query(FulfillmentTarget).filter_by(id=target.replaced_by_target_id)).one()
    allocation = current(db.query(FulfillmentAllocation).filter_by(id=target.allocation_id)).one()
    latest = current(db.query(FulfillmentAllocation).filter_by(order_item_id=item.id).order_by(
        FulfillmentAllocation.version_no.desc())).first().version_no
    if (order.status != OrderStatus.active or order.is_historical_archive
            or order.commercial_status in {OrderCommercialStatus.refunded, OrderCommercialStatus.cancelled}):
        raise HTTPException(409, "仅可安排有效且非退款、取消、历史归档的订阅投递")
    if (item.status != OrderItemStatus.active or item.fulfillment_type != FulfillmentType.subscription
            or item.publication != Publication.cbj or item.publication_format != PublicationFormat.paper):
        raise HTTPException(409, "此转投入口适用于中国经营报纸刊订阅")
    if target.status != TargetStatus.active or allocation.version_no != latest or allocation.effective_until_issue is not None:
        raise HTTPException(409, "收件目标已换版，请先重新核对关联")
    if item.coverage_start_date is None or item.coverage_end_date is None:
        raise HTTPException(409, "请先补齐订阅起止日期")
    return source, link, order, item, target, allocation


def _channel(db: Session, item: OrderItem, target: FulfillmentTarget) -> str:
    return target_channel(item, target, managed_target_ids(db, [item.id])).value


def first_issue(db: Session, item: OrderItem) -> PublicationSchedule:
    first = db.query(PublicationSchedule).filter(PublicationSchedule.issue_number.isnot(None),
        PublicationSchedule.is_suspended.is_(False), PublicationSchedule.publish_date >= item.coverage_start_date,
        PublicationSchedule.publish_date <= item.coverage_end_date).order_by(PublicationSchedule.publish_date).first()
    if first is None:
        raise HTTPException(422, "订期内没有正式刊期，请先核对刊期表")
    return first


def _cutoff(db: Session, order: Order, item: OrderItem, *, lock: bool = False) -> date:
    if order.id is None:  # 同批导入的订阅草稿尚无退款流水。
        return date.max
    return item_cutoff(refund_cutoffs(db, {order.id}, lock=lock), order.id, item.id)


def original_postal_target(context: DeliveryContext, first: PublicationSchedule, managed: set[int]) -> bool:
    """首期补录仅适用于覆盖全订期、未换版且可明确归属的原始邮局目标。"""
    _, link, order, item, target, allocation = context
    return (
        item.order_id == order.id and allocation.order_item_id == item.id and target.order_item_id == item.id
        and target.id == link.target_id and link.delivery_from_issue is None
        and item.delivery_method == DeliveryMethod.post_office and not managed
        and allocation.version_no == 1 and target.effective_until_issue is None
        and target.distribution_unit_id is None and target.quantity == item.total_quantity
        and target.shipping_channel in {ShippingChannel.post_office, ShippingChannel.zto_outsource}
        and applies_to_issue(allocation, first.issue_number) and applies_to_issue(target, first.issue_number)
    )


def options(db: Session, source_id: int, link_id: int) -> dict:
    context = _load(db, source_id, link_id)
    source, link, order, item, target, allocation = context
    cutoff = _cutoff(db, order, item)
    rows = db.query(PublicationSchedule).filter(
        PublicationSchedule.issue_number.isnot(None), PublicationSchedule.is_suspended.is_(False),
        PublicationSchedule.publish_date > date.today(),
        PublicationSchedule.publish_date < cutoff,
        PublicationSchedule.publish_date >= item.coverage_start_date,
        PublicationSchedule.publish_date <= item.coverage_end_date).order_by(PublicationSchedule.publish_date).all()
    rows = [row for row in rows if applies_to_issue(allocation, row.issue_number)
            and applies_to_issue(target, row.issue_number)]
    first = first_issue(db, item)
    managed = managed_target_ids(db, [item.id])
    channel = target_channel(item, target, managed).value
    history_available = (first.publish_date <= date.today() and cutoff > item.coverage_end_date
                         and order.commercial_status != OrderCommercialStatus.pending_payment
                         and fee_arrangement_available(source) and link.amount > 0
                         and original_postal_target(context, first, managed))
    return {"target_id": target.id, "recipient_name": target.recipient_name,
            "shipping_channel": channel, "history_start_date": first.publish_date if history_available else None,
            "full_period_issue": first.issue_number, "full_period_available": first in rows,
            "issues": [{"issue_number": row.issue_number, "publish_date": row.publish_date} for row in rows[:200]]}


def _schedule(db: Session, item: OrderItem, issue_number: int, lock: bool = False) -> PublicationSchedule:
    query = db.query(PublicationSchedule).filter_by(issue_number=issue_number).populate_existing()
    if lock:
        query = query.with_for_update()
    schedules = query.all()
    if len(schedules) != 1 or schedules[0].is_suspended:
        raise HTTPException(422, "请从正式刊期选择唯一、非休刊的生效期")
    schedule = schedules[0]
    issue_query = db.query(Issue).filter_by(issue_number=issue_number).populate_existing()
    existing = (issue_query.with_for_update() if lock else issue_query).first()
    if existing and existing.publish_date != schedule.publish_date:
        raise HTTPException(409, "刊期日期与正式刊期表冲突，请先核对刊期")
    if schedule.publish_date <= date.today():
        raise HTTPException(409, "已到出刊日的历史不能修改，请选择后续刊期")
    if not item.coverage_start_date <= schedule.publish_date <= item.coverage_end_date:
        raise HTTPException(422, "生效刊期必须在订阅覆盖期内")
    finalized_query = db.query(Issue.id).filter(Issue.issue_number >= issue_number,
        Issue.publish_date <= item.coverage_end_date, Issue.status != IssueStatus.draft)
    finalized = (finalized_query.with_for_update() if lock else finalized_query).first()
    if finalized:
        raise HTTPException(409, "影响范围内已有确认报数或导出的刊期，请从尚未确认的后续刊期调整")
    return schedule


def _reader_match(name, address, target: FulfillmentTarget, recipient: tuple | None):
    """无关联的手工记录可能按原址或已生效工单登记。"""
    pairs = {(normalize(target.recipient_name), normalize(target.recipient_address))}
    if recipient:
        pairs.add((normalize(recipient[0]), normalize(recipient[2])))
    return or_(*[(_sql_normalize(name) == reader) & (_sql_normalize(address) == location)
                 for reader, location in pairs])


def _guard_shipping(db: Session, item: OrderItem, target: FulfillmentTarget, issue_number: int,
                    lock: bool = False, *, recipient: tuple | None = None) -> None:
    same_reader = _reader_match(ShippingDetail.name, ShippingDetail.address, target, recipient)
    bound = []
    if target.id is not None:
        bound.append(ShippingDetail.fulfillment_target_id == target.id)
    if item.id is not None:
        bound.append((ShippingDetail.order_item_id == item.id) & same_reader)
    query = db.query(ShippingDetail.id).filter(ShippingDetail.issue_number >= issue_number,
        or_(*bound, ShippingDetail.order_id.is_(None) & same_reader))
    row = (query.with_for_update() if lock else query).first()
    if row:
        raise HTTPException(409, f"生效范围已有发货计划或实发记录 #{row.id}，请先在发货页面核对处理，再重新预览")


def _postal_candidates(db: Session, item: OrderItem, target: FulfillmentTarget,
                       effective_date: date, lock: bool, *, recipient: tuple) -> list[PostalDelivery]:
    exact_contact = _reader_match(PostalDelivery.recipient_name, PostalDelivery.recipient_address, target, recipient)
    bound = []
    if target.id is not None:
        bound.append(PostalDelivery.fulfillment_target_id == target.id)
    if item.id is not None:
        bound.append((PostalDelivery.order_item_id == item.id) & exact_contact)
    query = db.query(PostalDelivery).filter(PostalDelivery.is_archived.is_(False),
        or_(PostalDelivery.coverage_end_date.is_(None), PostalDelivery.coverage_end_date >= effective_date),
        or_(PostalDelivery.coverage_start_date.is_(None), PostalDelivery.coverage_start_date <= item.coverage_end_date),
        or_(*bound, PostalDelivery.order_id.is_(None) & exact_contact)).order_by(PostalDelivery.id).populate_existing()
    if lock:
        query = query.with_for_update()
    rows = query.limit(101).all()
    if len(rows) > 100:
        raise HTTPException(409, "疑似邮局记录过多，请先在邮局投递台账核对关联")
    return rows


def _postal_state(row: PostalDelivery) -> dict:
    return {"id": row.id, "start": row.coverage_start_date, "end": row.coverage_end_date,
            "archived": row.is_archived, "target_id": row.fulfillment_target_id,
            "order_id": row.order_id, "item_id": row.order_item_id, "updated_at": row.updated_at,
            "name": row.recipient_name, "phone": row.recipient_phone, "address": row.recipient_address,
            "copies": row.copies, "notes": row.notes}


def preview(db: Session, source_id: int, data: SourceDeliveryIn, lock: bool = False, *,
            context: tuple | None = None, links_override: list[OrderSourceLink] | None = None) -> dict:
    source, link, order, item, target, allocation = context or _load(db, source_id, data.link_id, data.version, lock)
    if not data.reason.strip():
        raise HTTPException(422, "请填写转投或更正依据")
    links = links_override if links_override is not None else db.query(OrderSourceLink).filter_by(source_id=source_id, active=1).all()
    state = finance_state(source, links)
    if data.shipping_channel == "zto_outsource" and (
            not state["allocation_valid"] or state["refund_pending"] or link.amount - (link.refund_amount or 0) <= 0 or not state["net_amount"]
            or state["net_amount"] < 0 or source.commercial_status not in {"paid", "shipped", "partial_refund"}):
        raise HTTPException(409, "运费已退、未付款或金额待核，请先核对费用；退款记录可继续留档")
    if _channel(db, item, target) == data.shipping_channel:
        raise HTTPException(409, "当前目标已使用该投递方式，无需重复转换")
    schedule = _schedule(db, item, data.effective_from_issue, lock)
    cutoff = _cutoff(db, order, item, lock=lock)
    if schedule.publish_date >= cutoff:
        raise HTTPException(409, "所选刊期已在退款停发范围内，请核对订阅明细与停发期号")
    delivery_end = min(item.coverage_end_date, cutoff - timedelta(days=1))
    if not applies_to_issue(allocation, data.effective_from_issue):
        raise HTTPException(409, "生效刊期超出当前履约版本，请重新选择")
    if data.scope == "full_period" and schedule.issue_number != first_issue(db, item).issue_number:
        raise HTTPException(422, "全订期中通必须从订期内首个正式刊期开始")
    if target.effective_from_issue is not None and (data.effective_from_issue < target.effective_from_issue
            or (data.effective_from_issue == target.effective_from_issue and data.scope != "full_period")):
        raise HTTPException(409, "更正应从当前安排之后的刊期生效；尚未执行的安排可使用撤回")
    if target.effective_until_issue is not None and data.effective_from_issue > target.effective_until_issue:
        raise HTTPException(409, "生效期超出当前收件目标范围")
    changes = address_histories(db, [item.id], lock=lock)[target.id] if item.id else []
    recipient = postal_recipient_on(target, schedule.publish_date, changes)
    if not recipient[0] or not recipient[2]:
        raise HTTPException(409, "生效期收件信息不完整，请先核对原地址及换址工单")
    _guard_shipping(db, item, target, data.effective_from_issue, lock, recipient=recipient)
    postal = _postal_candidates(db, item, target, schedule.publish_date, lock, recipient=recipient)
    if any(row.slot_status != "normal" for row in postal
           if row.order_id == order.id or row.fulfillment_target_id == target.id):
        raise HTTPException(409, "该订单已有停投或顶替的台账，请在邮局投递明细核对")
    postal = [row for row in postal if row.slot_status == "normal"]
    selected = set(data.postal_delivery_ids)
    required = {row.id for row in postal if target.id is not None and row.fulfillment_target_id == target.id}
    if not selected.issubset({row.id for row in postal}):
        raise HTTPException(409, "邮局记录已变化，请重新预览选择")
    selected |= required
    if data.shipping_channel == "post_office" and postal:
        raise HTTPException(409, "覆盖范围存在疑似邮局投递记录，请先核对台账，避免重复起投")
    for row in postal:
        if row.id in selected and row.coverage_start_date is None:
            raise HTTPException(409, f"邮局记录 #{row.id} 缺少起投日，请先补齐记录，再转投")
    evidence = {"version": source.lock_version, "target": target_version(order, item, target),
                "recipient": recipient, "address_changes": [(change.id, change.updated_at) for change in changes],
                "allocation": [allocation.id, allocation.version_no, allocation.effective_from_issue, allocation.effective_until_issue],
                "link": [link.id, link.target_id, link.delivery_from_issue, link.amount, link.refund_amount],
                "allocations": [(row.target_id, row.amount, row.refund_amount) for row in links],
                "issue": [schedule.id, schedule.issue_number, schedule.publish_date], "delivery_end": delivery_end,
                "postal": [_postal_state(row) for row in postal], "selected": sorted(selected), "channel": data.shipping_channel, "scope": data.scope}
    duration = "补拍数量不代表剩余刊期；新安排沿用原订阅份数与截止日。"
    if delivery_end < item.coverage_end_date:
        duration = f"按退款停发记录，新安排只投递至 {delivery_end.isoformat()}，份数沿用原订阅。"
    return {"expected_state": _digest(evidence), "effective_date": schedule.publish_date, "delivery_end": delivery_end,
            "postal_until_date": schedule.publish_date - timedelta(days=1), "order_id": order.id,
            "target_id": target.id, "recipient_name": recipient[0],
            "recipient_phone": recipient[1], "recipient_address": recipient[2], "recipient_postal_code": recipient[3],
            "from_channel": _channel(db, item, target), "to_channel": data.shipping_channel,
            "postal_records": [{"id": row.id, "delivery_no": f"{row.year}-{row.delivery_no}",
                "recipient_name": row.recipient_name, "recipient_phone": row.recipient_phone,
                "recipient_address": row.recipient_address, "start": row.coverage_start_date,
                "end": row.coverage_end_date, "required": row.id in required, "selected": row.id in selected} for row in postal],
            "warnings": ["请核对邮局实际停投/起投手续。此操作不向邮局发送指令，也不自动生成中通发货行。",
                         duration]}


def apply(db: Session, source_id: int, data: SourceDeliveryIn, operator_id: int | None) -> OrderSource:
    result = preview(db, source_id, data, lock=True)
    if data.expected_state != result["expected_state"]:
        raise HTTPException(409, "转投预览已变化，请重新预览后确认")
    if not data.postal_confirmed:
        raise HTTPException(422, "请先确认邮局停投或起投安排")
    source, link, order, item, target, allocation = _load(db, source_id, data.link_id, data.version, True)
    prior = {"target_until": target.effective_until_issue, "target_replaced_by": target.replaced_by_target_id,
             "link_target_id": link.target_id, "link_delivery_from": link.delivery_from_issue, "postal": []}
    selected = [row["id"] for row in result["postal_records"] if row["selected"]]
    for row in db.query(PostalDelivery).filter(PostalDelivery.id.in_(selected)).all():
        prior["postal"].append({"id": row.id, "end": row.coverage_end_date.isoformat() if row.coverage_end_date else None,
                                "archived": row.is_archived})
        if row.coverage_start_date >= result["effective_date"]:
            row.is_archived = True
        else:
            row.coverage_end_date = result["postal_until_date"]
    prior["target_channel"] = target.shipping_channel.value
    target.shipping_channel = ShippingChannel(result["from_channel"])
    previous_issue = db.query(PublicationSchedule).filter(
        PublicationSchedule.issue_number.isnot(None), PublicationSchedule.is_suspended.is_(False),
        PublicationSchedule.publish_date >= item.coverage_start_date,
        PublicationSchedule.publish_date < result["effective_date"]).order_by(PublicationSchedule.publish_date.desc()).first()
    target.effective_until_issue = previous_issue.issue_number if previous_issue else data.effective_from_issue - 1
    new = FulfillmentTarget(order_item_id=item.id, allocation_id=allocation.id,
        recipient_name=result["recipient_name"], recipient_phone=result["recipient_phone"],
        recipient_address=result["recipient_address"], recipient_postal_code=result["recipient_postal_code"],
        quantity=target.quantity, shipping_channel=ShippingChannel(data.shipping_channel),
        distribution_unit_id=None, effective_from_issue=data.effective_from_issue,
        effective_until_issue=prior["target_until"], status=TargetStatus.active,
        notes=f"来源交易 {source.external_order_no} 转投：{data.reason.strip()}")
    db.add(new)
    db.flush()
    target.replaced_by_target_id = new.id
    link.target_id = new.id
    link.delivery_from_issue = data.effective_from_issue if data.shipping_channel == "zto_outsource" else None
    change = OrderSourceDeliveryChange(source_id=source_id, link_id=link.id, from_target_id=target.id,
        to_target_id=new.id, effective_from_issue=data.effective_from_issue, effective_date=result["effective_date"],
        status="applied", previous_state=json.loads(json.dumps(prior, default=str)), reason=data.reason.strip(), created_by=operator_id)
    db.add(change)
    db.flush()
    if data.shipping_channel == "post_office":
        record = PostalDelivery(year=result["effective_date"].year, delivery_no=f"SRC-{source_id}-{change.id}",
            order_id=order.id, order_item_id=item.id, fulfillment_target_id=new.id,
            external_order_no=order.external_order_no, source_type=PostalDeliverySourceType.order_generated,
            recipient_name=new.recipient_name, recipient_phone=new.recipient_phone,
            recipient_address=new.recipient_address, recipient_postal_code=new.recipient_postal_code,
            copies=new.quantity, coverage_start_date=result["effective_date"], coverage_end_date=result["delivery_end"],
            product="中国经营报", source_channel=canonical_platform(order.source_platform), created_by=operator_id,
            notes=f"来源交易 {source.external_order_no} 转投更正；请确认邮局实际起投")
        db.add(record)
        db.flush()
        prior["created_postal_id"] = record.id
    bump_version(db, source, data.version)
    db.flush()
    prior["after_target"] = target_version(order, item, new)
    prior["after_old_target"] = target_version(order, item, target)
    prior["after_postal"] = [_postal_state(row) for row in db.query(PostalDelivery).filter(
        PostalDelivery.id.in_(selected + ([prior["created_postal_id"]] if prior.get("created_postal_id") else []))).all()]
    change.previous_state = json.loads(json.dumps(prior, default=str))
    payload = {"change_id": change.id, "source_id": source_id, "from_target_id": target.id,
               "to_target_id": new.id, "from_channel": result["from_channel"], "to_channel": result["to_channel"],
               "effective_from_issue": data.effective_from_issue, "scope": data.scope, "reason": data.reason.strip(), "postal_confirmed": True}
    source_event(db, source, "delivery_applied", payload, operator_id)
    log_event(db, order.id, OrderEventType.allocation_updated, payload=payload, operator_id=operator_id)
    db.flush()
    return source


def undo(db: Session, source_id: int, data: SourceDeliveryUndoIn, operator_id: int | None, *, apply: bool = False) -> dict:
    source = get_source(db, source_id, data.version, lock=apply)
    def current(query):
        return (query.with_for_update() if apply else query).populate_existing()
    change = current(db.query(OrderSourceDeliveryChange).filter_by(id=data.change_id, source_id=source_id)).first()
    if change is None or change.status != "applied":
        raise HTTPException(409, "该转投已撤回或不存在")
    if change.previous_state.get("history_through_issue") is not None:
        raise HTTPException(409, "首期中通已按历史依据确认，仅可从后续刊期更正投递")
    link = current(db.query(OrderSourceLink).filter_by(id=change.link_id, active=1)).first()
    if not link or link.target_id != change.to_target_id:
        raise HTTPException(409, "该关联已有后续更正，不能直接撤回旧安排")
    order = current(db.query(Order).filter_by(id=link.order_id)).one()
    item = current(db.query(OrderItem).filter_by(id=link.order_item_id)).one()
    new = current(db.query(FulfillmentTarget).filter_by(id=change.to_target_id)).one()
    old = current(db.query(FulfillmentTarget).filter_by(id=change.from_target_id)).one()
    schedule = _schedule(db, item, change.effective_from_issue, apply)
    cutoff = _cutoff(db, order, item, lock=apply)
    if (order.status != OrderStatus.active or item.status != OrderItemStatus.active
            or order.commercial_status in {OrderCommercialStatus.refunded, OrderCommercialStatus.cancelled}
            or schedule.publish_date >= cutoff):
        raise HTTPException(409, "订阅已停发或失效，不能恢复旧投递范围")
    if cutoff != date.max and any(
        not row["end"] or date.fromisoformat(row["end"]) >= cutoff for row in change.previous_state["postal"]
    ):
        raise HTTPException(409, "撤回会恢复停发范围内的邮局投递，请先核对原邮局台账")
    _guard_shipping(db, item, new, change.effective_from_issue, apply)
    if not data.reason.strip():
        raise HTTPException(422, "请填写撤回原因")
    if (target_version(order, item, new) != change.previous_state["after_target"] or new.replaced_by_target_id
            or target_version(order, item, old) != change.previous_state["after_old_target"]):
        raise HTTPException(409, "转投后的订阅或目标已修改，请从后续刊期更正")
    postal = current(db.query(PostalDelivery).filter(PostalDelivery.id.in_(
        [row["id"] for row in change.previous_state["after_postal"]]))).all()
    if any(row.slot_status != "normal" for row in postal):
        raise HTTPException(409, "邮局台账已停投或顶替，不能恢复旧投递范围")
    current = json.loads(json.dumps([_postal_state(row) for row in postal], default=str))
    if current != change.previous_state["after_postal"]:
        raise HTTPException(409, "邮局记录已更新，请核对后从后续刊期更正")
    digest = _digest([source.lock_version, change.id, target_version(order, item, new), current, cutoff])
    if apply:
        if data.expected_state != digest:
            raise HTTPException(409, "撤回预览已变化，请重新核对")
        bump_version(db, source, data.version)
        old.shipping_channel = ShippingChannel(change.previous_state["target_channel"])
        old.effective_until_issue = change.previous_state["target_until"]
        old.replaced_by_target_id = change.previous_state["target_replaced_by"]
        new.status = TargetStatus.suspended
        link.target_id = change.previous_state["link_target_id"]
        link.delivery_from_issue = change.previous_state["link_delivery_from"]
        for state in change.previous_state["postal"]:
            row = db.get(PostalDelivery, state["id"])
            row.coverage_end_date = date.fromisoformat(state["end"]) if state["end"] else None
            if "archived" in state:
                row.is_archived = state["archived"]
        if change.previous_state.get("created_postal_id"):
            db.get(PostalDelivery, change.previous_state["created_postal_id"]).is_archived = True
        change.status = "reverted"
        payload = {"source_id": source_id, "change_id": change.id, "reason": data.reason.strip(), "operation": "delivery_reverted"}
        source_event(db, source, "delivery_reverted", payload, operator_id)
        log_event(db, order.id, OrderEventType.allocation_updated, payload=payload, operator_id=operator_id)
        db.flush()
    return {"expected_state": digest, "change_id": change.id, "message": "撤回尚未执行的转投，恢复之前目标及邮局截止，历史记录保留"}
