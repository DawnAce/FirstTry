"""从正本结算单金额与逐期交付凭证建立结算批次。"""
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.auth import get_current_user, require_admin
from app.database import get_db
from app.models import User
from app.schemas.channel_billing import (
    BillingApply, BillingDetail, BillingHistory, BillingPartner, BillingPreview, BillingRequest,
    BillingScope, BillingSources, BillingSummary,
)
from app.services import channel_billing_service as service

router = APIRouter(prefix="/api/channel-billing", tags=["channel-billing"], dependencies=[Depends(get_current_user)])


@router.get("/partners", response_model=list[BillingPartner])
def partners(db: Session = Depends(get_db)) -> list[BillingPartner]:
    """返回具备渠道档案或已确认机构需求的合作方。"""
    return service.billing_partners(db)


@router.get("/sources", response_model=BillingSources)
def sources(scope: Annotated[BillingScope, Query()], db: Session = Depends(get_db)) -> BillingSources:
    """按月、季度或半年度核对逐期交付、退报及已分摊数量。"""
    return service.sources(db, scope)


@router.post("/preview", response_model=BillingPreview, dependencies=[Depends(require_admin)])
def preview(request: BillingRequest, db: Session = Depends(get_db)) -> BillingPreview:
    """校验原单、分摊、单据金额和主体，返回供人工确认的完整预览。"""
    return service.preview(db, request)[0]


@router.post("/apply", response_model=BillingSummary)
def apply(
    body: BillingApply, user: User = Depends(require_admin), db: Session = Depends(get_db, use_cache=False),
) -> BillingSummary:
    """在独立事务锁内重算预览。保存原单关联或新建结算单、来源快照与审计。"""
    return service.apply(db, body, user)


@router.get("", response_model=BillingHistory)
def history(
    skip: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100), db: Session = Depends(get_db),
) -> BillingHistory:
    """分页查询已有核对批次。"""
    return service.history(db, skip, limit)


@router.get("/{batch_id}", response_model=BillingDetail)
def detail(batch_id: int, db: Session = Depends(get_db)) -> BillingDetail:
    """核对结算时快照与当前逐期依据，列出后续数量变化及新增来源。"""
    return service.detail(db, batch_id)
