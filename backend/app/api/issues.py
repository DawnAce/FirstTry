from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from typing import List, Optional
from app.database import get_db
from app.cache import invalidate_dashboard_cache
from app.auth import require_admin, get_current_user
from app.models import Issue, ShippingDetail, ShippingDetailSourceType, User
from app.models import ChannelBillingLine, ChannelDeliveryEvent, CirculationRecord, IssueInventoryMovement, ShippingFulfillmentAdjustment
from app.models.report_revision import ReportRevision
from app.schemas.issue import IssueCreate, IssueOut, IssueUpdate, NextIssueInfo
from app.services.issue_service import (
    IssueAlreadyExistsError, build_issue_out, create_issue_with_data,
    get_available_issues, get_issue_out, get_next_issue_info, list_issue_outs,
)
from app.services.operation_log_service import record_operation

router = APIRouter(prefix="/api/issues", tags=["issues"])


@router.get("", response_model=List[IssueOut])
def list_issues(skip: int = 0, limit: int = 20, db: Session = Depends(get_db), issue_number: int | None = None):
    """按期号倒序返回已建刊期，支持按正式期号精确定位。"""
    return list_issue_outs(db, skip=skip, limit=limit, issue_number=issue_number)


@router.get("/next", response_model=Optional[NextIssueInfo])
def next_issue(db: Session = Depends(get_db)):
    info = get_next_issue_info(db)
    if not info:
        raise HTTPException(status_code=404, detail="排期表中暂无即将发布的刊期")
    return info


@router.get("/available", response_model=List[NextIssueInfo])
def available_issues(db: Session = Depends(get_db)):
    """List all uncreated issues from the schedule for user to pick from."""
    return get_available_issues(db)


@router.post("", response_model=IssueOut, status_code=201)
def create_issue(
    data: IssueCreate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """按正式刊期表建期，草稿与审计一次提交。"""
    try:
        try:
            result = create_issue_with_data(db, data.issue_number, data.publish_date, data.notes)
        except IssueAlreadyExistsError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        record_operation(
            db,
            user=user,
            table_name="issues",
            record_id=result.id,
            record_name=f"第{data.issue_number}期",
            action="create_issue",
            issue_number=data.issue_number,
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    invalidate_dashboard_cache()
    return build_issue_out(db, result)


@router.get("/{issue_id}", response_model=IssueOut)
def get_issue(issue_id: int, db: Session = Depends(get_db)):
    issue = get_issue_out(db, issue_id)
    if issue is None:
        raise HTTPException(status_code=404, detail="刊期不存在")
    return issue


@router.patch("/{issue_id}", response_model=IssueOut)
def update_issue(issue_id: int, data: IssueUpdate, db: Session = Depends(get_db)):
    issue = db.query(Issue).filter(Issue.id == issue_id).first()
    if not issue:
        raise HTTPException(status_code=404, detail="刊期不存在")
    if data.page_count is not None:
        issue.page_count = data.page_count
    if data.notes is not None:
        issue.notes = data.notes
    db.commit()
    db.refresh(issue)
    return build_issue_out(db, issue)


@router.delete("/{issue_id}")
def delete_issue(issue_id: int, db: Session = Depends(get_db), _user: User = Depends(require_admin)):
    issue = db.query(Issue).filter(Issue.id == issue_id).with_for_update().first()
    if not issue:
        raise HTTPException(status_code=404, detail="刊期不存在")

    issue_number = issue.issue_number
    issue_pk = issue.id
    for model in (ChannelBillingLine, ChannelDeliveryEvent, IssueInventoryMovement, CirculationRecord):
        if db.query(model.id).filter(model.issue_id == issue_id).with_for_update().first():
            raise HTTPException(409, "该刊期已有渠道交付、结算、库存或发行核对凭证，不能删除")
    if db.query(ShippingFulfillmentAdjustment.id).filter(
        ShippingFulfillmentAdjustment.issue_id == issue_id,
        ShippingFulfillmentAdjustment.adjustment_type == "warehouse_stock_in",
    ).with_for_update().first():
        raise HTTPException(409, "该刊期已有转库入库凭证，不能删除")
    if db.query(ShippingDetail.id).filter(
        ShippingDetail.issue_number == issue_number,
        ShippingDetail.source_type == ShippingDetailSourceType.complaint_makeup,
    ).first():
        raise HTTPException(status_code=409, detail="该刊期存在投诉补发记录，不能删除")
    db.query(ShippingDetail).filter(ShippingDetail.issue_number == issue_number).delete()
    db.query(ReportRevision).filter(ReportRevision.issue_id == issue.id).delete()
    db.delete(issue)
    record_operation(
        db,
        user=_user,
        table_name="issues",
        record_id=issue_pk,
        record_name=f"第{issue_number}期",
        action="delete_issue",
        issue_number=issue_number,
    )
    db.commit()
    invalidate_dashboard_cache()
    return {"message": "Issue deleted"}
