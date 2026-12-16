"""中通计划的唯一筛选口径。实际寄出记录和库存补发各自保留。"""

from fastapi import HTTPException
from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.orm import Session, raiseload
from sqlalchemy.sql import ColumnElement

from app.models import (
    FulfillmentAllocation, FulfillmentTarget, Order, OrderItem, OrderItemStatus, OrderStatus,
    ShippingDetail, ShippingDetailSourceType, ShippingDetailSyncStatus, ShippingPackage,
)
from app.models.order_item import Publication, PublicationFormat
from app.services.order_delivery_policy import NON_SHIPPABLE_COMMERCIAL_STATUSES
from app.models.channel_delivery import ChannelDeliveryEvent


def require_unlinked_shipping(db: Session, ids: list[int], *, lock: bool = True) -> None:
    """与渠道关联共用明细锁，保护已采用的原计划，实寄与运单仍可登记。"""
    if not ids:
        return
    query = db.query(ChannelDeliveryEvent.id).filter(ChannelDeliveryEvent.shipping_detail_id.in_(ids))
    if lock:
        db.query(ShippingDetail.id).filter(ShippingDetail.id.in_(ids)).order_by(
            ShippingDetail.id
        ).with_for_update().all()
        query = query.with_for_update()
    if query.first():
        raise HTTPException(409, "发货计划已关联渠道交付，请先在本期发行工作台核对并撤销关联")


def shipped_detail_row() -> ColumnElement[bool]:
    """与 ShippingDetail.physical_shipped_quantity 的实寄来源保持一致。"""
    return or_(
        ShippingDetail.shipped_at.isnot(None),
        func.coalesce(ShippingDetail.shipped_quantity, 0) > 0,
        ShippingDetail.shipping_requirement == "no_tracking_required",
        ShippingDetail.packages.any(~ShippingPackage.allocations.any()),
        ShippingDetail.package_allocations.any(),
    )


def shipping_item_id() -> ColumnElement[int]:
    """兼容只保留履约目标引用的早期发货计划。"""
    target_item = select(FulfillmentTarget.order_item_id).where(
        FulfillmentTarget.id == ShippingDetail.fulfillment_target_id,
    ).correlate(ShippingDetail).scalar_subquery()
    return func.coalesce(ShippingDetail.order_item_id, target_item)


def eligible_shipping_item() -> ColumnElement[bool]:
    """已移除明细只保留原履约方案截止期以前的计划，独立手工行按原口径。"""
    before_removal = exists().where(
        FulfillmentAllocation.order_item_id == OrderItem.id,
        FulfillmentAllocation.effective_until_issue >= ShippingDetail.issue_number,
        or_(FulfillmentAllocation.effective_from_issue.is_(None),
            FulfillmentAllocation.effective_from_issue <= ShippingDetail.issue_number),
    ).correlate(ShippingDetail, OrderItem)
    return or_(
        and_(ShippingDetail.order_item_id.is_(None), ShippingDetail.fulfillment_target_id.is_(None)),
        exists().where(
            OrderItem.id == shipping_item_id(),
            OrderItem.order_id == ShippingDetail.order_id,
            OrderItem.publication == Publication.cbj,
            OrderItem.publication_format == PublicationFormat.paper,
            or_(OrderItem.status == OrderItemStatus.active, before_removal),
        ).correlate(ShippingDetail),
    )


def valid_shipping_plan_row() -> ColumnElement[bool]:
    """含本期库房留存。取消、全退只停未寄，已寄历史可继续对账。"""
    effective_order = exists().where(
        Order.id == ShippingDetail.order_id,
        Order.status != OrderStatus.void,
        or_(
            shipped_detail_row(),
            and_(
                or_(Order.commercial_status.is_(None),
                    Order.commercial_status.notin_(NON_SHIPPABLE_COMMERCIAL_STATUSES)),
                eligible_shipping_item(),
            ),
        ),
    ).correlate(ShippingDetail)
    return and_(
        ShippingDetail.source_type.is_distinct_from(ShippingDetailSourceType.complaint_makeup),
        ShippingDetail.sync_status.is_distinct_from(ShippingDetailSyncStatus.orphaned),
        or_(ShippingDetail.order_id.is_(None), effective_order),
    )


def shipping_plan_total(db: Session, issue_number: int, *, lock: bool = False) -> int:
    query = db.query(ShippingDetail.quantity).filter(
        ShippingDetail.issue_number == issue_number, valid_shipping_plan_row(),
    )
    if lock:
        # 确认时使用 MySQL 当前读，避免读取鉴权时已建立的旧快照。
        return sum(quantity for (quantity,) in query.with_for_update().all())
    return int(query.with_entities(func.coalesce(func.sum(ShippingDetail.quantity), 0)).scalar())


def shipping_plan_rows(db: Session, issue_number: int) -> list[ShippingDetail]:
    return (
        db.query(ShippingDetail).options(raiseload("*"))
        .filter(ShippingDetail.issue_number == issue_number, valid_shipping_plan_row())
        .order_by(ShippingDetail.id).all()
    )
