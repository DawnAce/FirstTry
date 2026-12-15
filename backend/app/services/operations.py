"""按实际业务日和单据来源组合发行、财务及成本统计。"""
from calendar import monthrange
from datetime import date, datetime
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import and_, case, func, select
from sqlalchemy.orm import Session

from app.models import Issue, IssueStatus, ZtoBillBatch, ZtoBillLine
from app.schemas.finance_overview import FinanceSummary
from app.schemas.operations import OperatingFilters, OperatingHome, OperatingReport
from app.services.finance_overview_service import finance_queries
from app.services.operating_circulation import get_operating_circulation
from app.services.operating_cost import operating_cost
from app.services.operating_finance import operating_finance


def _today() -> date:
    return datetime.now(ZoneInfo("Asia/Shanghai")).date()


def _period(db: Session, filters: OperatingFilters) -> tuple[date, date, Issue | None]:
    if filters.issue_id:
        issue = db.get(Issue, filters.issue_id)
        if not issue:
            raise HTTPException(404, "未找到该刊期，请重新选择")
        if issue.status == IssueStatus.draft:
            raise HTTPException(409, "所选刊期仍为草稿，请确认报数后再查看经营分析")
        return issue.publish_date, issue.publish_date, issue
    if filters.year:
        return date(filters.year, 1, 1), date(filters.year, 12, 31), None
    start = date.fromisoformat(filters.month + "-01") if filters.month else _today().replace(day=1)
    return start, start.replace(day=monthrange(start.year, start.month)[1]), None


def report(db: Session, filters: OperatingFilters) -> OperatingReport:
    start, end, issue = _period(db, filters)
    number = issue.issue_number if issue else None
    return OperatingReport(
        date_from=start, date_to=end, issue_id=filters.issue_id, issue_number=number,
        circulation=get_operating_circulation(db, start, end, issue_number=number),
        finance=operating_finance(db, date_from=start, date_to=end, issue=issue,
                                  entity_code=filters.entity_code, channel=filters.channel),
        cost=operating_cost(db, date_from=start, date_to=end, issue=issue,
                            entity_code=filters.entity_code, channel=filters.channel),
    )


def home(db: Session) -> OperatingHome:
    today = _today()
    latest = db.query(Issue).filter(
        Issue.publish_date <= today, Issue.status.in_((IssueStatus.confirmed, IssueStatus.exported)),
    ).order_by(Issue.publish_date.desc(), Issue.issue_number.desc()).first()
    current = None
    if latest:
        data = get_operating_circulation(db, latest.publish_date, latest.publish_date, issue_number=latest.issue_number)
        current = next(iter(data.issues), None)

    # 首页只取全量汇总，避免请求单据详情或在同月多行上重复计数。
    _, totals, _ = finance_queries(
        db, entity_code=None, kind=None, task=None, q="", date_from=None, date_to=None,
        channel=None, issue=None, allocation_pending=False,
    )
    finance = FinanceSummary.model_validate(db.execute(totals).mappings().one())
    batch, line = ZtoBillBatch, ZtoBillLine
    freight = db.execute(select(
        func.count(func.distinct(batch.id)).label("drafts"),
        func.count(line.id).label("pending"),
        func.max(case((line.id.is_not(None), batch.month))).label("pending_month"),
        func.max(batch.month).label("latest"),
    ).select_from(batch).outerjoin(line, and_(
        batch.id == line.batch_id, batch.revision == line.revision, line.status == "pending",
    )).where(batch.status == "draft")).one()
    return OperatingHome(
        as_of=today, issue=current, pending_shipping=current.pending_shipping if current else 0, finance=finance,
        freight_pending=freight.pending, freight_drafts=freight.drafts,
        freight_month=freight.pending_month or freight.latest,
    )
