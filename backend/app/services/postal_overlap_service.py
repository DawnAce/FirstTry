"""无来源号邮局名册的重叠提示。匹配结果仅供核对，不能充当正式关联或抵扣份数。"""

from collections import defaultdict
from collections.abc import Iterable
from datetime import date

from sqlalchemy import and_, func, or_
from sqlalchemy.orm import Session, load_only

from app.models import PostalDelivery, Publication
from app.services.order_source_identity import canonical_platform
from app.services.order_source_service import normalize
from app.services.subscription_reminders import normalize_reader_phone


def unlinked_deliveries(
    db: Session, names: Iterable[str | None], start: date, end: date, *, lock: bool = False,
) -> dict[str, list[PostalDelivery]]:
    """按待查姓名和时间段批量读取，没有任何正式业务键的正常投递段才需要核对。"""
    wanted = {name.strip() for name in names if name and name.strip()}
    if not wanted or start > end:
        return {}
    query = db.query(PostalDelivery).options(load_only(
        PostalDelivery.year, PostalDelivery.delivery_no, PostalDelivery.coverage_start_date,
        PostalDelivery.coverage_end_date, PostalDelivery.recipient_name, PostalDelivery.recipient_phone,
        PostalDelivery.recipient_address, PostalDelivery.product, PostalDelivery.source_channel,
        PostalDelivery.updated_at,
    )).filter(
        PostalDelivery.is_archived.is_(False), PostalDelivery.slot_status == "normal",
        PostalDelivery.order_id.is_(None), PostalDelivery.order_item_id.is_(None),
        PostalDelivery.fulfillment_target_id.is_(None), PostalDelivery.replaced_from_delivery_id.is_(None),
        func.coalesce(func.trim(PostalDelivery.external_order_no), "") == "",
        func.trim(PostalDelivery.recipient_name).in_(wanted),
        PostalDelivery.coverage_start_date <= end,
        or_(PostalDelivery.coverage_end_date >= start,
            and_(PostalDelivery.coverage_end_date.is_(None), PostalDelivery.year >= start.year)),
    ).order_by(PostalDelivery.id)
    result = defaultdict(list)
    for row in (query.populate_existing().with_for_update() if lock else query):
        result[row.recipient_name.strip()].append(row)
    return result


def possible_overlaps(
    by_name: dict[str, list[PostalDelivery]], *, publication: Publication, platform: str | None,
    name: str, phone: str | None, address: str, start: date, end: date,
) -> list[PostalDelivery]:
    """同名还需电话吻合，缺电话时需完整地址相符。不同渠道或刊物的独立业务分开。"""
    result = []
    digits = normalize_reader_phone(phone)
    for row in by_name.get(name.strip(), []):
        if row.coverage_start_date > end or (row.coverage_end_date or date(row.year, 12, 31)) < start:
            continue
        if row.source_channel and platform and canonical_platform(row.source_channel) != canonical_platform(platform):
            continue
        product = row.product or ""
        if "商学院" in product and publication != Publication.business_school:
            continue
        if "经营报" in product and publication != Publication.cbj:
            continue
        other = normalize_reader_phone(row.recipient_phone)
        if digits and other:
            if digits != other:
                continue
        elif normalize(address) in {"", "未填写", "未知"} or normalize(address) != normalize(row.recipient_address):
            continue
        result.append(row)
    return result
