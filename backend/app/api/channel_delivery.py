"""发行核对工作台的单期渠道交付操作。"""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.auth import get_current_user, require_admin
from app.database import get_db
from app.models import User, UserRole
from app.schemas.channel_delivery import (
    ChannelDeliveryOut, DeliveryApply, DeliveryPreview, DeliveryRequest, DeliveryResult,
)
from app.services import channel_delivery_service as service

router = APIRouter(prefix="/issues/{issue_id}/channel-delivery", tags=["channel-delivery"])


@router.get("", response_model=ChannelDeliveryOut)
def list_delivery(
    issue_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user),
) -> ChannelDeliveryOut:
    """按实际采用版本及历史报数分项列出交付实绩，管理员可查看备选发货行。"""
    return service.get_channel_delivery(db, issue_id, include_candidates=user.role == UserRole.admin)


@router.post("/preview", response_model=DeliveryPreview)
def preview(
    issue_id: int, body: DeliveryRequest, db: Session = Depends(get_db), _: User = Depends(require_admin),
) -> DeliveryPreview:
    """预览中通排发、渠道凭证、退报、成都调整、补发执行或撤销的实物影响。"""
    return service.preview_delivery(db, issue_id, body)


@router.post("/apply", response_model=DeliveryResult)
def apply(
    issue_id: int, body: DeliveryApply, user: User = Depends(require_admin),
    db: Session = Depends(get_db, use_cache=False),
) -> DeliveryResult:
    """独立事务在刊期锁内复核实寄与来源，避免鉴权预读旧快照。"""
    return service.apply_delivery(db, issue_id, body, user)
