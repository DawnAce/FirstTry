"""经营成本基于确认时的快照。单期不能按出版月或开票刊别推断包裹归属。"""
import json
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import Select, and_, case, func, literal, or_, select
from sqlalchemy.orm import Session
from sqlalchemy.sql import ColumnElement

from app.models import (
    ChannelBillingBatch, ChannelBillingLine, ChannelSettlement, Issue,
    SettlementDirection, ZtoBillBatch, ZtoBillLine,
)
from app.schemas.financial_entity import EntityFilter
from app.schemas.operating_cost import CostSource, OperatingCost


def _contains_issue(issue_number: int, dialect: str) -> ColumnElement:
    snapshot = ZtoBillLine.snapshot
    if dialect == "sqlite":
        contents = func.json_each(snapshot, "$.contents").table_valued("value")
        return select(1).select_from(contents).where(
            func.json_extract(contents.c.value, "$.publication") == "cbj",
            func.json_extract(contents.c.value, "$.issue_no") == str(issue_number),
        ).correlate(ZtoBillLine).exists()
    target = json.dumps({"publication": "cbj", "issue_no": str(issue_number)})
    return func.json_contains(snapshot, target, "$.contents") == 1


def _freight_lines(
    dialect: str, *, issue_number: int | None = None, start: date | None = None, end: date | None = None,
) -> Select:
    """同号扣款和附加行沿用包裹主行的期次；无运单号的多行绝不互相归并。"""
    line, batch = ZtoBillLine, ZtoBillBatch
    snapshot = line.snapshot
    length = func.json_array_length if dialect == "sqlite" else func.json_length
    size = length(snapshot, "$.contents")
    first = snapshot["contents", 0]
    quantity = first["quantity"].as_integer()
    title = first["publication"].as_string()
    single = and_(
        size == 1, func.trim(first["issue_no"].as_string()) != "", quantity > 0,
        func.substr(snapshot["shipped_date"].as_string(), 1, 7) == batch.month,
    )
    no_tracking = func.coalesce(line.tracking_no, "") == ""
    parcel = (line.batch_id, line.tracking_no, case((no_tracking, line.id), else_=0))
    # 一份包裹内容可能对应多笔收费。同号各行的成本归属须一致，避免只计原费或只计扣款。
    entries = func.sum(func.coalesce(size, 0)).over(partition_by=parcel)
    actual = func.max(case((single, title))).over(partition_by=parcel)
    allocation = func.coalesce(line.cost_publication, "")
    first_title = func.min(allocation).over(partition_by=parcel)
    last_title = func.max(allocation).over(partition_by=parcel)
    fields = [
        line.id.label("line_id"), line.batch_id, line.publication, line.cost_publication,
        line.status, line.final_amount, snapshot["source", "kind"].as_string().label("kind"),
        case((single, quantity), else_=0).label("copies"),
        or_(entries != 1, actual.is_(None), first_title != last_title, actual != allocation).label("shared"),
    ]
    if issue_number is not None:
        applies = case((_contains_issue(issue_number, dialect), 1), else_=0)
        fields.append(func.max(applies).over(partition_by=parcel).label("applies"))
    query = select(*fields).select_from(line).join(
        batch, and_(line.batch_id == batch.id, line.revision == batch.revision),
    )
    if start and end:
        query = query.where(batch.month.between(start.strftime("%Y-%m"), end.strftime("%Y-%m")))
    return query


def zto_issue_lines(issue_number: int, dialect: str) -> Select:
    """返回有该期实物依据的当版行。财务按开票刊物关联整单，成本按实物归属核算。"""
    rows = _freight_lines(dialect, issue_number=issue_number).subquery()
    return select(rows).where(rows.c.applies == 1)


def _freight(
    db: Session, result: OperatingCost, start: date, end: date, issue: Issue | None,
) -> None:
    dialect = db.get_bind().dialect.name
    rows = (zto_issue_lines(issue.issue_number, dialect) if issue else
            _freight_lines(dialect, start=start, end=end)).subquery()
    line, batch = rows.c, ZtoBillBatch
    shared = line.shared if issue else literal(False)
    direct = ~shared
    # 仅计有实物、数量、单刊单期依据的包裹，含同号已扣项。特殊送货和退件另计。
    matched = and_(
        ~line.shared,
        or_(line.kind.is_(None), line.kind.in_(("freight", "deduction"))),
    )
    query = select(
        batch.id, batch.month, batch.status,
        func.max(case((line.publication == "cbj", batch.cbj_settlement_id))).label("cbj_settlement_id"),
        func.max(case((line.publication == "bs", batch.bs_settlement_id))).label("bs_settlement_id"),
        func.count(case((line.status == "pending", 1))).label("pending"),
        func.sum(case((direct, line.final_amount))).label("amount"),
        func.sum(case((shared, line.final_amount))).label("shared_amount"),
        func.count(case((shared, 1))).label("shared_count"),
        func.sum(case((matched, line.copies), else_=0)).label("copies"),
        func.sum(case((matched, line.final_amount))).label("matched_amount"),
        *(func.sum(case((and_(direct, line.cost_publication == code), line.final_amount))).label(code)
          for code in ("cbj", "bs", "mixed")),
    ).select_from(rows).join(batch, batch.id == line.batch_id).group_by(
        batch.id, batch.month, batch.status,
    ).order_by(batch.month)
    for row in db.execute(query):
        source = CostSource(
            kind="zto", period=row.month, status=row.status, pending_lines=row.pending,
            settlement_ids=[sid for sid in (row.cbj_settlement_id, row.bs_settlement_id) if sid],
        )
        result.sources.append(source)
        result.pending_lines += row.pending
        if row.status != "confirmed":
            continue
        source.amount = row.amount
        source.shared_amount = row.shared_amount
        source.shared_count = row.shared_count
        result.cbj_amount = _add(result.cbj_amount, row.cbj)
        result.bs_amount = _add(result.bs_amount, row.bs)
        result.mixed_amount = _add(result.mixed_amount, row.mixed)
        result.zto_amount = _add(result.zto_amount, row.amount)
        if row.copies:
            result.matched_copies += int(row.copies)
            result.matched_amount = _add(result.matched_amount, row.matched_amount)

    if result.matched_copies and result.matched_amount is not None:
        result.freight_per_copy = (result.matched_amount / result.matched_copies).quantize(
            Decimal("0.0001"), rounding=ROUND_HALF_UP,
        )
    if not result.sources:
        result.missing.append("暂无可归属的中通月结明细")
    drafts = [s for s in result.sources if s.status == "draft"]
    if drafts:
        result.missing.append(f"中通有 {len(drafts)} 个账期待确认，草稿费用暂未计入")


def _guangzhou(
    db: Session, result: OperatingCost, start: date, end: date, issue: Issue | None,
) -> None:
    batch, line, fee = ChannelBillingBatch, ChannelBillingLine, ChannelSettlement
    query = select(
        batch.period_end, fee.id, fee.amount_due, func.count(func.distinct(line.issue_id)).label("issues"),
    ).join_from(batch, fee, batch.fee_settlement_id == fee.id).join(
        line, line.batch_id == batch.id,
    ).where(
        batch.category == "guangzhou", fee.entity_code == "media", fee.direction == SettlementDirection.payable,
    ).group_by(batch.id, batch.period_end, fee.id, fee.amount_due).order_by(batch.period_end, fee.id)
    if issue:
        query = query.having(func.max(case((line.issue_id == issue.id, 1), else_=0)) == 1)
    else:
        query = query.where(batch.period_end.between(start, end))
    for row in db.execute(query):
        source = CostSource(kind="guangzhou", period=row.period_end.strftime("%Y-%m"), status="confirmed",
                            settlement_ids=[row.id])
        if issue and row.issues > 1:
            source.shared_amount = row.amount_due
            source.shared_count = 1
        else:
            source.amount = row.amount_due
            result.guangzhou_amount = _add(result.guangzhou_amount, row.amount_due)
        result.sources.append(source)
    if not any(s.kind == "guangzhou" for s in result.sources):
        result.missing.append("暂无已关联的广州上摊服务费，季度结算按截止月归集")


def _add(amount: Decimal | None, value: Decimal | None) -> Decimal | None:
    if value is None:
        return amount
    return (amount or Decimal(0)) + value


def operating_cost(
    db: Session, *, date_from: date, date_to: date, issue: Issue | None = None,
    entity_code: EntityFilter | None = None, channel: str | None = None,
) -> OperatingCost:
    result = OperatingCost()
    if entity_code in (None, "press") and channel in (None, "zto"):
        _freight(db, result, date_from, date_to, issue)
    if entity_code in (None, "media") and channel in (None, "guangzhou"):
        _guangzhou(db, result, date_from, date_to, issue)
    for source in result.sources:
        result.verified_amount = _add(result.verified_amount, source.amount)
        result.shared_amount = _add(result.shared_amount, source.shared_amount)
        result.shared_count += source.shared_count
    result.sources.sort(key=lambda source: source.period, reverse=True)
    if result.shared_count:
        result.missing.append("跨期合寄、混寄、归属不明的费用及多期服务费单列待分摊，未加入本期成本")
    if channel in (None, "postal"):
        result.missing.append("独立邮局投递费用待补充，北京邮发净结算已扣的发行费不再扣减")
    if not channel:
        result.missing.append("印刷费待补充，完整单份发行成本暂缺")
    if not result.sources and channel not in (None, "postal", "guangzhou", "zto"):
        result.missing.append("暂无直接归属此渠道的已核实成本")
    return result
