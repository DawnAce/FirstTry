from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.auth import get_current_user, require_admin
from app.database import get_db
from app.models import User
from app.schemas.issue_inventory import InventoryMovementIn, InventorySaved, IssueInventoryOut
from app.services import issue_inventory_service as service

router = APIRouter(prefix="/issues/{issue_id}/inventory", tags=["inventory"])


@router.get("", response_model=IssueInventoryOut)
def get_inventory(
    issue_id: int, db: Session = Depends(get_db), _user: User = Depends(get_current_user),
) -> IssueInventoryOut:
    """逐库查看当期台账，转库与售后实寄按原始凭证实时计入。"""
    return service.get_inventory(db, issue_id)


@router.post("", response_model=InventorySaved)
def record_movement(
    issue_id: int, body: InventoryMovementIn, db: Session = Depends(get_db), user: User = Depends(require_admin),
) -> InventorySaved:
    """按核对时的库房余额和版本登记一笔变动；盘点填写实存份数。"""
    return service.record_movement(db, issue_id, body, user)
