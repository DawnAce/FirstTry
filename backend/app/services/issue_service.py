from bisect import bisect_right
from collections import defaultdict
from datetime import date
from sqlalchemy.orm import Session, aliased
from sqlalchemy import case, desc, extract, func, select
from app.models import PublicationSchedule, Issue, ReportEntry, ReportItemTemplate
from app.schemas.issue import IssueOut
from app.services.report_destination_service import DESTINATION_ZTO, resolve_report_destination
from app.services.report_source_service import apply_confirmed_source_bases_to_issue


# Sub-categories excluded from an issue's headline print total.
# Single source of truth shared by /api/issues and the /api/dashboard aggregation.
PRINT_TOTAL_EXCLUDED_SUBS = {
    '临时加印_自留', '营报传媒加印', '财经中心加印',
    '中经未来', '产经中心加印',
}


def compute_print_totals(db: Session, issue_ids: list[int]) -> dict[int, int]:
    """Sum ReportEntry.value per issue (excluding non-print sub-categories).

    Batched into a single query to avoid N+1 when listing many issues.
    """
    if not issue_ids:
        return {}
    rows = (
        db.query(ReportEntry.issue_id, ReportEntry.sub_category, ReportEntry.value)
        .filter(ReportEntry.issue_id.in_(issue_ids))
        .all()
    )
    totals: dict[int, int] = {}
    for issue_id, sub_category, value in rows:
        if sub_category not in PRINT_TOTAL_EXCLUDED_SUBS:
            totals[issue_id] = totals.get(issue_id, 0) + (value or 0)
    return totals


def list_issue_outs(
    db: Session, *, skip: int, limit: int, issue_id: int | None = None, issue_number: int | None = None
) -> list[IssueOut]:
    """Return the history-page projection in one database round-trip.

    Public-network latency makes even three small sequential queries visible
    to users.  Correlated schedule projections and a grouped report-total
    subquery keep the work server-side while preserving ``IssueOut`` semantics.
    """
    schedule_count = aliased(PublicationSchedule)
    schedule_plan = aliased(PublicationSchedule)
    year_issue_index = (
        select(func.count(schedule_count.id))
        .where(
            schedule_count.year == extract("year", Issue.publish_date),
            schedule_count.is_suspended.is_(False),
            schedule_count.publish_date <= Issue.publish_date,
        )
        .correlate(Issue)
        .scalar_subquery()
    )
    planned_page_count = (
        select(schedule_plan.page_count)
        .where(
            schedule_plan.issue_number == Issue.issue_number,
            schedule_plan.is_suspended.is_(False),
        )
        .limit(1)
        .correlate(Issue)
        .scalar_subquery()
    )
    report_totals = (
        db.query(
            ReportEntry.issue_id.label("issue_id"),
            func.sum(
                case(
                    (
                        ReportEntry.sub_category.notin_(PRINT_TOTAL_EXCLUDED_SUBS),
                        ReportEntry.value,
                    ),
                    else_=0,
                )
            ).label("print_total"),
        )
        .group_by(ReportEntry.issue_id)
        .subquery()
    )
    query = (
        db.query(
            Issue,
            year_issue_index.label("year_issue_index"),
            planned_page_count.label("planned_page_count"),
            func.coalesce(report_totals.c.print_total, 0).label("print_total"),
        )
        .outerjoin(report_totals, report_totals.c.issue_id == Issue.id)
    )
    if issue_id is not None:
        query = query.filter(Issue.id == issue_id)
    if issue_number is not None:
        query = query.filter(Issue.issue_number == issue_number)
    rows = (
        query.order_by(desc(Issue.issue_number))
        .offset(skip)
        .limit(limit)
        .all()
    )
    return [
        IssueOut(
            id=issue.id,
            issue_number=issue.issue_number,
            year_issue_index=int(year_index) if year_index else None,
            year_issue_label=format_chinese_issue_number(
                int(year_index) if year_index else None
            ),
            publish_date=issue.publish_date,
            page_count=issue.page_count,
            planned_page_count=planned_pages,
            status=issue.status,
            notes=issue.notes,
            created_at=issue.created_at,
            updated_at=issue.updated_at,
            print_total=int(print_total or 0),
        )
        for issue, year_index, planned_pages, print_total in rows
    ]


def get_issue_out(db: Session, issue_id: int) -> IssueOut | None:
    rows = list_issue_outs(db, skip=0, limit=1, issue_id=issue_id)
    return rows[0] if rows else None


def compute_zt_report_totals(db: Session, issue_ids: list[int]) -> dict[int, int]:
    """Sum ReportEntry.value per issue for the 中通 (ZTO) destination bucket only.

    Mirrors :func:`compute_print_totals` batching but keeps only entries that
    resolve to ``DESTINATION_ZTO`` (excluding the non-print 加印 sub-categories),
    so the per-issue result equals ``reports.get_report``'s ``report_zt_total``.
    """
    if not issue_ids:
        return {}
    rows = (
        db.query(
            ReportEntry.issue_id,
            ReportEntry.category,
            ReportEntry.sub_category,
            ReportEntry.destination,
            ReportEntry.value,
        )
        .filter(ReportEntry.issue_id.in_(issue_ids))
        .all()
    )
    totals: dict[int, int] = {}
    for issue_id, category, sub_category, destination, value in rows:
        if sub_category in PRINT_TOTAL_EXCLUDED_SUBS:
            continue
        if resolve_report_destination(category, sub_category, destination) == DESTINATION_ZTO:
            totals[issue_id] = totals.get(issue_id, 0) + (value or 0)
    return totals


_CHINESE_DIGITS = "零一二三四五六七八九"


def format_chinese_issue_number(value: int | None) -> str | None:
    """Format 1..99 as common Chinese numerals for annual issue labels."""
    if value is None or value <= 0:
        return None
    if value < 10:
        return _CHINESE_DIGITS[value]
    if value == 10:
        return "十"
    if value < 20:
        return f"十{_CHINESE_DIGITS[value % 10]}"
    tens, ones = divmod(value, 10)
    result = f"{_CHINESE_DIGITS[tens]}十"
    if ones:
        result += _CHINESE_DIGITS[ones]
    return result


def get_year_issue_index(db: Session, issue: Issue) -> int | None:
    """Return the non-suspended publication count for issue.publish_date within its year."""
    count = (
        db.query(func.count(PublicationSchedule.id))
        .filter(
            PublicationSchedule.year == issue.publish_date.year,
            PublicationSchedule.is_suspended == False,
            PublicationSchedule.publish_date <= issue.publish_date,
        )
        .scalar()
    )
    return int(count) if count else None


def _get_planned_page_count(db: Session, issue_number: int) -> int | None:
    """Look up planned page_count from PublicationSchedule by issue_number."""
    entry = (
        db.query(PublicationSchedule.page_count)
        .filter(
            PublicationSchedule.issue_number == issue_number,
            PublicationSchedule.is_suspended == False,
        )
        .first()
    )
    return entry[0] if entry else None


def build_issue_out(db: Session, issue: Issue) -> IssueOut:
    year_issue_index = get_year_issue_index(db, issue)
    planned_page_count = _get_planned_page_count(db, issue.issue_number)
    return IssueOut(
        id=issue.id,
        issue_number=issue.issue_number,
        year_issue_index=year_issue_index,
        year_issue_label=format_chinese_issue_number(year_issue_index),
        publish_date=issue.publish_date,
        page_count=issue.page_count,
        planned_page_count=planned_page_count,
        status=issue.status,
        notes=issue.notes,
        created_at=issue.created_at,
        updated_at=issue.updated_at,
    )


def build_issue_outs(
    db: Session,
    issues: list[Issue],
    *,
    schedule_rows: list[PublicationSchedule] | None = None,
) -> list[IssueOut]:
    """Serialize a collection of issues with one schedule query.

    ``build_issue_out`` historically performs two schedule lookups per issue.
    That is acceptable for one detail request but turns list/dashboard reads
    into a classic N+1.  This helper materialises the small publication
    calendar once and derives the same annual index and planned page count in
    memory.  Callers that already loaded the calendar can pass it in and avoid
    even that query.
    """
    if not issues:
        return []

    if schedule_rows is None:
        years = {issue.publish_date.year for issue in issues}
        schedule_rows = (
            db.query(PublicationSchedule)
            .filter(
                PublicationSchedule.year.in_(years),
                PublicationSchedule.is_suspended == False,
            )
            .all()
        )

    dates_by_year: dict[int, list[date]] = defaultdict(list)
    page_count_by_issue: dict[int, int | None] = {}
    for row in schedule_rows:
        if row.is_suspended:
            continue
        dates_by_year[row.year].append(row.publish_date)
        if row.issue_number is not None:
            page_count_by_issue[row.issue_number] = row.page_count
    for dates in dates_by_year.values():
        dates.sort()

    outs: list[IssueOut] = []
    for issue in issues:
        year_issue_index = bisect_right(
            dates_by_year.get(issue.publish_date.year, []), issue.publish_date
        ) or None
        outs.append(
            IssueOut(
                id=issue.id,
                issue_number=issue.issue_number,
                year_issue_index=year_issue_index,
                year_issue_label=format_chinese_issue_number(year_issue_index),
                publish_date=issue.publish_date,
                page_count=issue.page_count,
                planned_page_count=page_count_by_issue.get(issue.issue_number),
                status=issue.status,
                notes=issue.notes,
                created_at=issue.created_at,
                updated_at=issue.updated_at,
            )
        )
    return outs


def get_next_issue_info(db: Session) -> dict:
    """Suggest the next upcoming uncreated issue based on current date."""
    today = date.today()
    existing_numbers = {
        row[0] for row in db.query(Issue.issue_number).all()
    }

    # Next upcoming uncreated issue (publish_date >= today)
    next_entry = (
        db.query(PublicationSchedule)
        .filter(
            PublicationSchedule.is_suspended == False,
            PublicationSchedule.issue_number.notin_(existing_numbers) if existing_numbers else True,
            PublicationSchedule.publish_date >= today,
        )
        .order_by(PublicationSchedule.publish_date.asc())
        .first()
    )
    if not next_entry:
        return None

    prev_issue = db.query(Issue).order_by(desc(Issue.issue_number)).first()

    return {
        "issue_number": next_entry.issue_number,
        "publish_date": next_entry.publish_date,
        "page_count": next_entry.page_count,
        "previous_issue_id": prev_issue.id if prev_issue else None,
    }


def get_available_issues(db: Session) -> list[dict]:
    """Return all uncreated issues from the schedule, for user to pick from."""
    existing_numbers = {
        row[0] for row in db.query(Issue.issue_number).all()
    }

    entries = (
        db.query(PublicationSchedule)
        .filter(
            PublicationSchedule.is_suspended == False,
            PublicationSchedule.issue_number.notin_(existing_numbers) if existing_numbers else True,
        )
        .order_by(PublicationSchedule.publish_date.asc())
        .all()
    )

    return [
        {"issue_number": e.issue_number, "publish_date": e.publish_date, "page_count": e.page_count}
        for e in entries
    ]


class IssueAlreadyExistsError(ValueError):
    """The official period has already been created."""


def create_issue_with_data(db: Session, issue_number: int, publish_date: date, notes: str | None = None) -> Issue:
    """Initialize an official issue; the caller commits it along with its audit log."""
    scheduled = (
        db.query(PublicationSchedule)
        .filter(PublicationSchedule.issue_number == issue_number, PublicationSchedule.is_suspended.is_(False))
        .with_for_update().populate_existing().limit(2).all()
    )
    if len(scheduled) != 1:
        raise ValueError(f"第{issue_number}期不在正式刊期表中、为休刊或期号重复，请核对正式刊期表")
    schedule = scheduled[0]
    if publish_date != schedule.publish_date:
        raise ValueError(f"第{issue_number}期出版日期必须与正式刊期表一致（{schedule.publish_date.isoformat()}）")
    if db.query(Issue.id).filter(Issue.issue_number == issue_number).with_for_update().first():
        raise IssueAlreadyExistsError(f"刊期 {issue_number} 已存在")

    issue = Issue(issue_number=issue_number, publish_date=schedule.publish_date, page_count=schedule.page_count or 24, notes=notes)
    db.add(issue)
    db.flush()  # get issue.id

    # Find previous issue
    prev_issue = (
        db.query(Issue)
        .filter(Issue.issue_number < issue_number)
        .order_by(desc(Issue.issue_number))
        .first()
    )

    if prev_issue:
        # Copy entries from previous issue
        prev_entries = db.query(ReportEntry).filter(ReportEntry.issue_id == prev_issue.id).all()
        for entry in prev_entries:
            new_entry = ReportEntry(
                issue_id=issue.id,
                category=entry.category,
                sub_category=entry.sub_category,
                destination=resolve_report_destination(entry.category, entry.sub_category, entry.destination),
                value=entry.value,
                is_variable=entry.is_variable,
            )
            db.add(new_entry)
    else:
        # First issue: populate from templates
        templates = db.query(ReportItemTemplate).order_by(ReportItemTemplate.sort_order).all()
        for tmpl in templates:
            new_entry = ReportEntry(
                issue_id=issue.id,
                category=tmpl.category,
                sub_category=tmpl.sub_category,
                destination=resolve_report_destination(tmpl.category, tmpl.sub_category, tmpl.destination),
                value=tmpl.default_value,
                is_variable=tmpl.is_variable,
            )
            db.add(new_entry)

    # Entries must exist before confirmed source values can be overlaid.  This
    # is especially important for a Chengdu monthly image reviewed before later
    # issues in that month are created.
    db.flush()
    apply_confirmed_source_bases_to_issue(db, issue)
    return issue
