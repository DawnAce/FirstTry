"""经营报单期发行归类。只解释来源，不把订单或邮局应投另加到实际交付。"""

import calendar
import re
from collections import Counter
from dataclasses import dataclass
from datetime import date

from sqlalchemy import and_, func, or_
from sqlalchemy.orm import Load, Session, aliased, joinedload, load_only

from app.models import (
    BillingType, FulfillmentTarget, FulfillmentType, Issue, Order, OrderItem, OrderItemStatus,
    OrderStatus, PostalDelivery, Publication, PublicationFormat, ShippingDetail,
    ShippingDetailSourceType, SubscriptionTerm,
)
from app.models.order_item import DeliveryMethod
from app.services.financial_entity_service import is_corporate
from app.services.order_delivery_policy import DECEMBER_POSTAL_TERM, NON_SHIPPABLE_COMMERCIAL_STATUSES, targets_by_date
from app.services.postal_overlap_service import possible_overlaps, unlinked_deliveries


@dataclass(frozen=True)
class Classification:
    scene: str
    basis: str
    excluded: bool = False


@dataclass(frozen=True)
class PostalBreakdown:
    expected: int
    scenes: dict[str, int]
    excluded: int


_CHANNEL_REPORTS = {
    "postal": "postal", "retail": "retail", "chengdu": "chengdu", "guotumao": "institution",
}
_GUANGZHOU = {"订阅": "subscription", "订户": "subscription", "零售": "retail"}
_REPORT_ITEMS = {
    "杂志铺": "chengdu", "成都杂志铺": "chengdu", "国图贸": "institution",
    "上犹": "government", "营报传媒_上犹": "government", "高铁展示": "institution",
    "营报传媒_收发室": "department",
    "库房": "inventory", "库房留存": "inventory", "报社留存": "inventory",
}
_DEPARTMENTS = {
    "中经传媒智库", "新闻中心", "行政", "财经中心", "产经中心", "出版中心", "品牌中心",
    "经营网", "法务", "社科院、工经所", "财务", "各部门自用", "自用",
}
_GIFT_REASONS = {
    "监管缴送": "regulatory", "政府赠阅": "government", "单位赠阅": "government",
    "客情赠阅": "relationship", "营销赠阅": "marketing",
    "会议赠阅": "event", "论坛赠阅": "event", "活动赠阅": "event", "论坛活动赠阅": "event",
}
_GIFT_SUBCHANNELS = {
    "监管": "regulatory", "政府": "government", "客情维护": "relationship", "营销": "marketing",
    "促销赠期": "promotion", "会议": "event", "论坛": "event", "活动": "event",
}
_SHIPPING_CHANNELS = {
    "个人订阅": "subscription", "对公订阅": "institution", "机构订阅": "institution",
    "记者站": "station", "自用": "department", "库房留存": "inventory", "报社留存": "inventory",
}


def classify_report(category: str, sub_category: str) -> Classification:
    """兼容旧模板的 other 和当前逐渠道模板。混合项目需核对具体用途。"""
    sub = sub_category.strip()
    scene = _CHANNEL_REPORTS.get(category)
    if category == "guangzhou":
        scene = _GUANGZHOU.get(sub)
    elif category in {"other", "social_use"}:
        scene = _REPORT_ITEMS.get(sub) or _GIFT_REASONS.get(sub)
        if sub in _DEPARTMENTS:
            scene = "department"
        elif sub.endswith(("站用", "站用报")) or sub in {"记者站", "上海站", "广东站", "成都站", "西安站"}:
            scene = "station"
    if scene:
        return Classification(scene, f"报数分项「{sub}」")
    return Classification("pending", "报数项目未明确单一用途，请核对实际去向")


def _notes(*values: str | None) -> set[str]:
    # 历史模板曾将非标准子渠道移入备注。仅采信独立标注，避免把描述或否定句当作分类。
    result = set()
    for value in values:
        for part in re.split(r"[；;\n]", value or ""):
            if part.strip().startswith(("赠阅原因：", "赠阅原因:")):
                result.add("赠阅")
            tag = re.sub(r"^(历史说明|备注|赠阅原因|目标备注)[:：]\s*", "", part.strip())
            if tag:
                result.add(tag)
    return result


def _extension(item: OrderItem, published: date | None) -> Classification | None:
    """付费订期结束后，仅在实际延长月数与导入时保留的赠期一致时拆分。"""
    term = {SubscriptionTerm.half_year: 6, SubscriptionTerm.one_year: 12}.get(item.subscription_term)
    start, end = item.coverage_start_date, item.coverage_end_date
    if item.subscription_term == SubscriptionTerm.custom and start and start.month == 1:
        for months in (5, 11):
            if f"{DECEMBER_POSTAL_TERM}{months}个月" in _notes(item.notes):
                term = months
    if not term or not start or not end or not published or not start <= published <= end:
        return None
    offset = (published.year - start.year) * 12 + published.month - start.month
    # 按期、按日订阅可能跨入第 13 个自然月，周年日以前仍是正式订期。
    last_day = calendar.monthrange(published.year, published.month)[1]
    if offset < term or (offset == term and published.day < min(start.day, last_day)):
        return None
    extra = (end.year - start.year) * 12 + end.month - start.month + 1 - term
    markers = {tag for tag in _notes(item.notes) if re.fullmatch(r"促销赠期\d+个月", tag)}
    if (start.day == 1 and end.day == calendar.monthrange(end.year, end.month)[1]
            and markers == {f"促销赠期{extra}个月"}):
        return Classification("promotion", f"本期在{term}个月正式订期后的{extra}个月促销赠期内")
    return Classification("pending", "覆盖期超出标准订期，请核对延长月份的赠期依据")


def _gift(item: OrderItem | None, tags: set[str]) -> Classification | None:
    reasons = {_GIFT_REASONS[tag] for tag in tags if tag in _GIFT_REASONS}
    gift_item = item is not None and (
        item.fulfillment_type == FulfillmentType.gift or item.billing_type in {BillingType.free_gift, BillingType.bundle_gift}
    )
    # “会议”等短标签还可能来自自用业务，只有明确赠阅时才按赠阅子渠道解读。
    if gift_item or "赠阅" in tags:
        reasons.update(_GIFT_SUBCHANNELS[tag] for tag in tags if tag in _GIFT_SUBCHANNELS)
    if len(reasons) > 1:
        return Classification("pending", "存在多种赠阅用途，请核对赠阅原因")
    if reasons:
        return Classification(reasons.pop(), "赠阅子渠道或明确标注的赠阅原因")
    if item and item.billing_type == BillingType.bundle_gift:
        return Classification("marketing", "订单明细为搭赠刊物")
    if item and gift_item:
        if item.order.campaign:
            return Classification("marketing", "营销活动订单的赠品明细")
        return Classification("pending", "赠阅明细缺少明确的赠阅用途")
    if "赠阅" in tags:
        return Classification("pending", "请核对赠阅用途")
    return None


def _is_cbj_paper(item: OrderItem) -> bool:
    return item.publication == Publication.cbj and item.publication_format == PublicationFormat.paper


def _classify_detail(
    row: ShippingDetail, item: OrderItem | None, published: date | None,
) -> Classification:
    if row.source_type == ShippingDetailSourceType.complaint_makeup:
        return Classification("makeup", "投诉或退款产生的库存补发")
    if item:
        if item.status == OrderItemStatus.cancelled:
            return Classification("pending", "明细已取消，实寄仅供追溯", excluded=True)
        if not _is_cbj_paper(item):
            return Classification("pending", "非《中国经营报》纸质明细", excluded=True)
        if row.order_id and item.order_id != row.order_id:
            return Classification("pending", "发货关联的订单与明细不一致")
        if item.order.status != OrderStatus.active:
            return Classification("pending", "非生效订单，实寄仅供追溯", excluded=True)
        if item.order.commercial_status in NON_SHIPPABLE_COMMERCIAL_STATUSES:
            return Classification("pending", "订单已取消或全退，实寄请核对赠阅或已耗")
        if item.fulfillment_type == FulfillmentType.makeup:
            return Classification("makeup", "订单补寄明细")
        extension = _extension(item, published)
        if extension:
            return extension
    elif row.order_item_id or row.fulfillment_target_id or row.order_id:
        return Classification("pending", "缺少对应订单明细，请核对关联")

    channel, sub = (row.channel or "").strip(), (row.sub_channel or "").strip()
    tags = _notes(row.notes, item.notes if item else None)
    if channel == "赠阅":
        tags.update({"赠阅", sub})
    gift = _gift(item, tags)
    if gift:
        return gift
    if item and is_corporate(item.order.payment_method):
        return Classification("institution", "对公订单，按订阅属性归类")
    if channel in _SHIPPING_CHANNELS:
        return Classification(_SHIPPING_CHANNELS[channel], f"发货渠道「{channel}」")
    if channel == "渠道订阅":
        company = (row.company or "").strip()
        if company in {"成都杂志铺", "杂志铺"}:
            return Classification("chengdu", "渠道订阅，签约公司为成都杂志铺")
        if company == "国图贸":
            return Classification("institution", "渠道订阅，签约公司为国图贸")
        return Classification("pending", "渠道订阅须核对机构、分项和交付关联")
    if item and item.billing_type == BillingType.paid:
        return Classification("subscription", "生效订单的付费明细")
    return Classification("pending", "发货来源不足以确定发行用途")


def _order_fields() -> Load:
    return joinedload(OrderItem.order).load_only(
        Order.status, Order.commercial_status, Order.payment_method, Order.campaign,
    )


def classify_shipping(
    db: Session, details: list[ShippingDetail], *, issue: Issue | None = None, issues: list[Issue] | None = None,
) -> dict[int, Classification]:
    """按详情 ID 返回分类依据。调用方负责选取有效计划并剔除已计入渠道的明细。"""
    linked = {row.id: row.order_item_id for row in details if row.order_item_id}
    legacy = [row for row in details if row.fulfillment_target_id and not row.order_item_id]
    if legacy:
        target_items = dict(db.query(FulfillmentTarget.id, FulfillmentTarget.order_item_id).filter(
            FulfillmentTarget.id.in_({row.fulfillment_target_id for row in legacy}),
        ).all())
        linked.update({row.id: target_items[row.fulfillment_target_id] for row in legacy
                       if row.fulfillment_target_id in target_items})
    items: dict[int, OrderItem] = {}
    if linked:
        query = db.query(OrderItem).options(_order_fields()).filter(OrderItem.id.in_(set(linked.values())))
        items = {item.id: item for item in query}
    dates = {row.issue_number: row.publish_date for row in issues or []}
    if issue:
        dates[issue.issue_number] = issue.publish_date
    missing = {row.issue_number for row in details if row.id in linked} - dates.keys()
    if missing:
        dates.update(db.query(Issue.issue_number, Issue.publish_date).filter(Issue.issue_number.in_(missing)).all())
    return {
        row.id: _classify_detail(row, items.get(linked.get(row.id)), dates.get(row.issue_number))
        for row in details
    }


def _postal_scene(row: PostalDelivery, item: OrderItem | None, issue: Issue) -> str:
    if row.slot_status in {"pending_replacement", "gift_kept", "replaced"}:
        if row.vacated_from_date:
            if issue.publish_date >= row.vacated_from_date:
                return "postal_gift"
        elif row.vacated_from_issue:
            if issue.issue_number >= row.vacated_from_issue:
                return "postal_gift"
        elif row.slot_status != "replaced":
            return "pending"
    if row.segment_kind == "replacement_handover":
        return "pending"
    if item:
        extension = _extension(item, issue.publish_date)
        if extension:
            return extension.scene
    gift = _gift(item, _notes(row.notes, item.notes if item else None))
    return gift.scene if gift else "postal"


def postal_breakdown(db: Session, issue: Issue) -> PostalBreakdown:
    return postal_breakdowns(db, [issue])[issue.issue_number]


def _unlinked_extension_days(db: Session, days: set[date]) -> set[tuple[int, date]]:
    """可疑赠期进入待核对。仅正式关联后才能依订单中的赠期依据归入免费发行。"""
    terms = db.query(OrderItem, Order.source_platform).join(OrderItem.order).options(load_only(
        OrderItem.subscription_term, OrderItem.coverage_start_date, OrderItem.coverage_end_date, OrderItem.notes,
    )).filter(
        Order.status == OrderStatus.active,
        OrderItem.status == OrderItemStatus.active, OrderItem.delivery_method == DeliveryMethod.post_office,
        OrderItem.publication == Publication.cbj, OrderItem.publication_format == PublicationFormat.paper,
        or_(OrderItem.subscription_term.in_([SubscriptionTerm.half_year, SubscriptionTerm.one_year]),
            and_(OrderItem.subscription_term == SubscriptionTerm.custom,
                 OrderItem.notes.contains(DECEMBER_POSTAL_TERM))),
        OrderItem.coverage_start_date <= max(days), OrderItem.coverage_end_date >= min(days),
    )
    extended = {
        (item.id, day): platform for item, platform in terms for day in days if _extension(item, day)
    }
    if not extended:
        return set()
    targets = targets_by_date(db, extended)
    names = {target.recipient_name for group in targets.values() for target in group}
    rows = unlinked_deliveries(db, names, min(days), max(days))
    review = set()
    for (item_id, day), group in targets.items():
        for target in group:
            for row in possible_overlaps(
                rows, publication=Publication.cbj, platform=extended[item_id, day],
                name=target.recipient_name, phone=target.recipient_phone, address=target.recipient_address,
                start=day, end=day,
            ):
                review.add((row.id, day))
    return review


def postal_breakdowns(db: Session, issues: list[Issue]) -> dict[int, PostalBreakdown]:
    """同一投递段只读取一次，按各出版日拆分邮发凭证，不能额外累计。"""
    if not issues:
        return {}
    days = [issue.publish_date for issue in issues]
    review = _unlinked_extension_days(db, set(days))
    # 起投当日即换人时，旧段保留了一条起止同日的历史记录。当日只计交接后的新段。
    successor = aliased(PostalDelivery)
    handover = db.query(func.min(successor.coverage_start_date)).filter(
        successor.replaced_from_delivery_id == PostalDelivery.id,
        successor.is_archived.is_(False),
    ).correlate(PostalDelivery).scalar_subquery()
    deliveries = db.query(PostalDelivery, OrderItem, handover).outerjoin(
        FulfillmentTarget, FulfillmentTarget.id == PostalDelivery.fulfillment_target_id,
    ).outerjoin(
        OrderItem, OrderItem.id == func.coalesce(PostalDelivery.order_item_id, FulfillmentTarget.order_item_id),
    ).options(
        load_only(PostalDelivery.copies, PostalDelivery.product, PostalDelivery.notes, PostalDelivery.slot_status,
                  PostalDelivery.year, PostalDelivery.coverage_start_date, PostalDelivery.coverage_end_date,
                  PostalDelivery.segment_kind, PostalDelivery.vacated_from_issue, PostalDelivery.vacated_from_date),
        _order_fields(),
    ).filter(
        PostalDelivery.is_archived.is_(False), PostalDelivery.coverage_start_date <= max(days),
        or_(PostalDelivery.coverage_end_date >= min(days),
            and_(PostalDelivery.coverage_end_date.is_(None), PostalDelivery.year.in_({day.year for day in days}))),
    )
    scenes: dict[int, Counter[str]] = {issue.issue_number: Counter() for issue in issues}
    excluded: Counter[int] = Counter()
    for row, item, replaced_on in deliveries.yield_per(500):
        if item and not _is_cbj_paper(item):
            continue
        if not item and "商学院" in (row.product or ""):
            continue
        for issue in issues:
            day = issue.publish_date
            if day < row.coverage_start_date or (replaced_on and day >= replaced_on):
                continue
            if row.coverage_end_date is None:
                if row.year != day.year:
                    continue
            elif day > row.coverage_end_date:
                continue
            if item and item.status == OrderItemStatus.cancelled:
                excluded[issue.issue_number] += row.copies
            else:
                scene = _postal_scene(row, item, issue)
                if scene == "postal" and (row.id, day) in review:
                    scene = "pending"
                scenes[issue.issue_number][scene] += row.copies
    return {
        number: PostalBreakdown(expected=sum(counts.values()) + excluded[number], scenes=dict(counts),
                                excluded=excluded[number])
        for number, counts in scenes.items()
    }
