"""Channel return receipts are cash records, not settlement or invoice entries."""

from datetime import date
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models import ChannelReturnReceipt, ChannelSettlement, Partner, User
from app.schemas.financial_entity import EntityFilter
from app.schemas.finance import ChannelReturnReceiptIn
from app.services.operation_log_service import record_operation


def list_receipts(
    db: Session, *, partner_id: int | None, date_from: date | None, date_to: date | None,
    page: int, page_size: int, entity_code: EntityFilter | None = None,
    receipt_id: int | None = None,
) -> dict:
    if date_from and date_to and date_to < date_from:
        raise HTTPException(422, "到账截止日期不能早于起始日期")
    query = db.query(ChannelReturnReceipt)
    if receipt_id is not None:
        query = query.filter(ChannelReturnReceipt.id == receipt_id)
    if entity_code:
        query = query.filter(ChannelReturnReceipt.entity_code == (None if entity_code == "pending" else entity_code))
    if partner_id is not None:
        query = query.filter(ChannelReturnReceipt.partner_id == partner_id)
    if date_from is not None:
        query = query.filter(ChannelReturnReceipt.received_date >= date_from)
    if date_to is not None:
        query = query.filter(ChannelReturnReceipt.received_date <= date_to)
    total, amount = query.with_entities(
        func.count(ChannelReturnReceipt.id), func.sum(ChannelReturnReceipt.amount),
    ).one()
    rows = (query.order_by(ChannelReturnReceipt.received_date.desc(), ChannelReturnReceipt.id.desc())
            .offset((page - 1) * page_size).limit(page_size).all())
    return {"rows": rows, "total": total, "total_amount": amount if amount is not None else Decimal("0.00")}


def create_receipt(db: Session, body: ChannelReturnReceiptIn, user: User) -> ChannelReturnReceipt:
    partner = db.query(Partner).filter(Partner.id == body.partner_id).populate_existing().with_for_update().first()
    if partner is None:
        raise HTTPException(404, "机构不存在")
    if not partner.has_return_business:
        raise HTTPException(400, "该机构未开启退报款业务")
    entity = partner.entity_code
    if body.settlement_id is not None:
        settlement = (db.query(ChannelSettlement.id, ChannelSettlement.partner_id, ChannelSettlement.entity_code)
                      .filter(ChannelSettlement.id == body.settlement_id).with_for_update().first())
        if settlement is None or settlement.partner_id != partner.id:
            raise HTTPException(400, "关联结算记录不存在或不属于该机构")
        entity = settlement.entity_code or partner.entity_code
    receipt = ChannelReturnReceipt(**body.model_dump(), created_by=user.id, entity_code=entity)
    db.add(receipt)
    db.flush()
    _log_receipt(db, receipt, "channel_return_receipt_create", user)
    db.commit()
    return receipt


def delete_receipt(db: Session, receipt_id: int, user: User) -> None:
    receipt = (db.query(ChannelReturnReceipt).filter(ChannelReturnReceipt.id == receipt_id)
               .populate_existing().with_for_update().first())
    if receipt is None:
        raise HTTPException(404, "退报款实收记录不存在")
    _log_receipt(db, receipt, "channel_return_receipt_delete", user)
    db.delete(receipt)
    db.commit()


def _log_receipt(db: Session, receipt: ChannelReturnReceipt, action: str, user: User) -> None:
    record_operation(db, user=user, table_name="channel_return_receipts", record_id=receipt.id,
                     action=action, changes={
                         "partner_id": receipt.partner_id, "settlement_id": receipt.settlement_id,
                         "entity_code": receipt.entity_code,
                         "amount": str(receipt.amount), "received_date": receipt.received_date,
                     })
