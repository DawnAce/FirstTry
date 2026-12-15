from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.auth import get_current_user
from app.database import get_db
from app.models.issue import Issue
from app.schemas.finance_overview import FinanceKind, FinanceOverviewOut, FinanceTask
from app.schemas.financial_entity import EntityFilter
from app.schemas.operating_finance import OperatingChannel
from app.services.finance_overview_service import finance_overview

router = APIRouter(prefix="/api/finance-overview", tags=["finance"], dependencies=[Depends(get_current_user)])


@router.get("", response_model=FinanceOverviewOut)
def read_finance_overview(
    entity_code: EntityFilter | None = None,
    kind: FinanceKind | None = None,
    task: FinanceTask | None = None,
    q: str | None = Query(None, max_length=128),
    date_from: date | None = None,
    date_to: date | None = None,
    channel: OperatingChannel | None = None,
    issue_id: int | None = Query(None, gt=0),
    allocation_pending: bool = False,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    db: Session = Depends(get_db),
) -> FinanceOverviewOut:
    """按业务日汇总单据当前累计额。经营下钻可按渠道及来源期号筛选，待分摊单独列示整单金额。"""
    if date_from and date_to and date_from > date_to:
        raise HTTPException(422, "业务起始日期不能晚于截止日期")
    if allocation_pending and issue_id is None:
        raise HTTPException(422, "请指定查看待分摊单据的期数")
    issue = db.get(Issue, issue_id) if issue_id else None
    if issue_id and issue is None:
        raise HTTPException(404, "未找到指定期数")
    return finance_overview(
        db, entity_code=entity_code, kind=kind, task=task, q=(q or "").strip(),
        date_from=date_from, date_to=date_to, page=page, page_size=page_size,
        channel=channel, issue=issue, allocation_pending=allocation_pending,
    )
