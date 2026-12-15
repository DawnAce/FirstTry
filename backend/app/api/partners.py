"""合作渠道（Partner）CRUD —— 合同管理的上游主数据。

挂在 ``/api/partners``（auth 在 main.py include 时统一注入）。读对所有登录用户开放；
增 / 改 / 删为敏感写操作，要求 ``require_admin``（与订单敏感端点一致）。
"""

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.auth import get_current_user, require_admin
from app.database import get_db
from app.models import (
    ChannelSettlement,
    ChannelReturnReceipt,
    ChannelDemand,
    ChannelDemandProfile,
    Contract,
    FulfillmentTarget,
    Partner,
    PostalComplaint,
    PostalDelivery,
    ZtoBillBatch,
    User,
)
from app.schemas.contract import PartnerCreate, PartnerOut, PartnerUpdate
from app.services.financial_entity_service import partner_entity
from app.services.operation_log_service import record_operation

router = APIRouter(prefix="/api/partners", tags=["partners"])


@router.get("", response_model=List[PartnerOut])
def list_partners(
    active: Optional[bool] = None,
    q: Optional[str] = Query(default=None, description="模糊匹配 名称 / 联系人"),
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    query = db.query(Partner)
    if active is not None:
        query = query.filter(Partner.active.is_(active))
    if q:
        like = f"%{q.strip()}%"
        query = query.filter(
            Partner.name.ilike(like) | Partner.contact_person.ilike(like)
        )
    return query.order_by(Partner.active.desc(), Partner.name).all()


@router.post("", response_model=PartnerOut, status_code=201)
def create_partner(
    data: PartnerCreate,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
):
    if db.query(Partner).filter(Partner.name == data.name).first() is not None:
        raise HTTPException(status_code=409, detail=f"合作渠道「{data.name}」已存在")
    partner = Partner(**data.model_dump())
    partner.entity_code = data.entity_code or partner_entity(data.name)
    db.add(partner)
    db.commit()
    db.refresh(partner)
    return partner


@router.put("/{partner_id}", response_model=PartnerOut)
def update_partner(
    partner_id: int,
    data: PartnerUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    partner = db.query(Partner).filter(Partner.id == partner_id).populate_existing().with_for_update().first()
    if partner is None:
        raise HTTPException(status_code=404, detail=f"合作渠道 {partner_id} 不存在")

    patch = data.model_dump(exclude_unset=True)
    new_name = patch.get("name")
    if new_name is not None and new_name != partner.name:
        if db.query(Partner).filter(Partner.name == new_name).first() is not None:
            raise HTTPException(status_code=409, detail=f"合作渠道「{new_name}」已存在")
    if "entity_code" in patch and patch["entity_code"] != partner.entity_code:
        record_operation(db, user=admin, table_name="partners", record_id=partner.id,
                         action="partner_entity_change", changes={"from": partner.entity_code, "to": patch["entity_code"]})
    if "has_return_business" in patch and patch["has_return_business"] != partner.has_return_business:
        record_operation(db, user=admin, table_name="partners", record_id=partner.id,
                         action="partner_return_business_change", changes={"has_return_business": patch["has_return_business"]})
    for field, value in patch.items():
        setattr(partner, field, value)
    db.commit()
    db.refresh(partner)
    return partner


@router.delete("/{partner_id}", status_code=204)
def delete_partner(
    partner_id: int,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
):
    """删除合作渠道。若仍被合同或渠道结算引用则拒绝（先处理引用 / 或把渠道停用）。"""
    partner = db.query(Partner).filter(Partner.id == partner_id).populate_existing().with_for_update().first()
    if partner is None:
        raise HTTPException(status_code=404, detail=f"合作渠道 {partner_id} 不存在")
    # partners 是上游锚点：合同(contracts) 与 渠道结算(channel_settlements) 硬引用它；
    # 作为邮局投递单位还会被 履约目标(fulfillment_targets) 与 已冻结的投递明细(postal_delivery_rows)
    # 引用。任一存在都拒删，避免生产 MySQL 触发外键 500 / SQLite 留孤儿。
    contract_count = db.query(Contract).filter(Contract.partner_id == partner_id).count()
    settlement_count = (
        db.query(ChannelSettlement)
        .filter(ChannelSettlement.partner_id == partner_id)
        .count()
    )
    target_count = (
        db.query(FulfillmentTarget)
        .filter(FulfillmentTarget.distribution_unit_id == partner_id)
        .count()
    )
    delivery_count = (
        db.query(PostalDelivery)
        .filter(PostalDelivery.distribution_unit_id == partner_id)
        .count()
    )
    complaint_count = (
        db.query(PostalComplaint)
        .filter(PostalComplaint.routed_unit_id == partner_id)
        .count()
    )
    demand_count = db.query(ChannelDemand).filter(ChannelDemand.partner_id == partner_id).count()
    receipt_count = db.query(ChannelReturnReceipt.id).filter(ChannelReturnReceipt.partner_id == partner_id).count()
    if db.query(ZtoBillBatch.id).filter_by(partner_id=partner_id).with_for_update().first():
        raise HTTPException(409, "该渠道已关联中通月度账单，不能删除")
    if contract_count or settlement_count or target_count or delivery_count or complaint_count or demand_count or receipt_count:
        parts = []
        if receipt_count:
            parts.append(f"{receipt_count} 条退报款实收记录")
        if demand_count:
            parts.append(f"{demand_count} 份机构渠道需求")
        if contract_count:
            parts.append(f"{contract_count} 份合同")
        if settlement_count:
            parts.append(f"{settlement_count} 条结算记录")
        if target_count:
            parts.append(f"{target_count} 个投递目标")
        if delivery_count:
            parts.append(f"{delivery_count} 条投递记录")
        if complaint_count:
            parts.append(f"{complaint_count} 条邮局投诉")
        raise HTTPException(
            status_code=409,
            detail=f"该渠道下还有 {' / '.join(parts)}，不能删除（可改为「停用」）",
        )
    db.query(ChannelDemandProfile).filter(ChannelDemandProfile.partner_id == partner_id).delete(synchronize_session=False)
    db.delete(partner)
    db.commit()
