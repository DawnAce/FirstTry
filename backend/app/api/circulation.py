from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.auth import require_admin
from app.database import get_db
from app.models import User
from app.schemas.circulation import CirculationInput, CirculationOut
from app.services import circulation_service

router = APIRouter(prefix="/api/issues/{issue_id}/circulation", tags=["circulation"])


@router.get("", response_model=CirculationOut)
def read_circulation(issue_id: int, db: Session = Depends(get_db)) -> CirculationOut:
    """读取本期需求、实印、交付、渠道结算数、库存与发行分类。"""
    return circulation_service.get_circulation(db, issue_id)


@router.post("", response_model=dict[str, int])
def save_circulation(
    issue_id: int, body: CirculationInput, user: User = Depends(require_admin),
    db: Session = Depends(get_db, use_cache=False),
) -> dict[str, int]:
    """在独立于鉴权查询的事务内锁定刊期并追加本次核对及审计。"""
    return {"record_id": circulation_service.record_circulation(db, issue_id, body, user)}
