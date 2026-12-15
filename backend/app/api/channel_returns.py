"""Independent settlement cash-receipt endpoints for channel returns."""

from datetime import date

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.auth import get_current_user, require_admin
from app.database import get_db
from app.models import ChannelReturnReceipt, User
from app.schemas.financial_entity import EntityFilter
from app.schemas.finance import ChannelReturnReceiptIn, ChannelReturnReceiptListOut, ChannelReturnReceiptOut
from app.services import channel_return_service as service

router = APIRouter(prefix="/api/finance/channel-returns", tags=["finance"])


@router.get("", response_model=ChannelReturnReceiptListOut)
def list_receipts(
    entity_code: EntityFilter | None = None,
    receipt_id: int | None = Query(None, gt=0),
    partner_id: int | None = Query(None, gt=0),
    date_from: date | None = None,
    date_to: date | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=500),
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
) -> dict:
    """按实收流水、主体、机构和到账日期筛选，汇总范围与分页前一致。"""
    return service.list_receipts(
        db, receipt_id=receipt_id, entity_code=entity_code, partner_id=partner_id,
        date_from=date_from, date_to=date_to, page=page, page_size=page_size,
    )


@router.post("", response_model=ChannelReturnReceiptOut, status_code=201)
def create_receipt(
    body: ChannelReturnReceiptIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
) -> ChannelReturnReceipt:
    """Register a cash receipt without changing settlement or invoicing state."""
    return service.create_receipt(db, body, user)


@router.delete("/{receipt_id}", status_code=204)
def delete_receipt(
    receipt_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
) -> None:
    """Delete an erroneous entry while preserving its operation log."""
    service.delete_receipt(db, receipt_id, user)
