"""我方开票与收付款资料，只向管理员提供完整档案。"""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.auth import require_admin
from app.database import get_db
from app.models import FinancialEntity, User
from app.models.financial_entity import EntityCode
from app.schemas.financial_entity import EntityOut, EntityProfile
from app.services.operation_log_service import record_operation

router = APIRouter(prefix="/api/finance/entities", tags=["finance"])


@router.get("", response_model=list[EntityOut])
def list_entities(
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
) -> list[FinancialEntity]:
    """两家主体的开票与银行资料。"""
    return db.query(FinancialEntity).order_by(FinancialEntity.id).all()


@router.put("/{code}", response_model=EntityOut)
def update_entity(
    code: EntityCode,
    body: EntityProfile,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> FinancialEntity:
    """锁内校验档案版本，审计仅记录变更字段名。"""
    entity = db.query(FinancialEntity).filter_by(code=code).with_for_update().first()
    if entity is None:
        raise HTTPException(404, "主体档案不存在")
    if body.version != entity.version:
        raise HTTPException(409, "主体资料已更新，请刷新后重新核对")
    changed = []
    for field, value in body.model_dump(exclude_unset=True, exclude={"version"}).items():
        if getattr(entity, field) != (value or None):
            setattr(entity, field, value or None)
            changed.append(field)
    if changed:
        entity.version += 1
        record_operation(
            db, table_name="financial_entities", record_id=entity.id, user=admin,
            action="financial_entity_update", record_name=entity.name,
            changes={"fields": changed, "version": entity.version},
        )
        db.commit()
        db.refresh(entity)
    return entity
