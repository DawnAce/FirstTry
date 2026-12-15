"""月结工作台。统计使用当前明细版本，发货和资费变动仅在显式复算时采纳。"""
from calendar import monthrange
from datetime import date
from typing import Iterator

from fastapi import HTTPException
from sqlalchemy import and_, case, func, or_, tuple_
from sqlalchemy.orm import Query, Session

from app.models import (
    ChannelSettlement, Partner, PartnerType, SettlementDirection, SettlementPartyType,
    ZtoBillBatch, ZtoBillDocument, ZtoBillLine, ZtoIssueWeight,
)
from app.schemas.zto_billing import (
    Batch, BillingPage, ExistingSettlement, Filters, Line, LogisticsPartner, Weight, WeightKey,
)


def settlement_source(db: Session, settlement_id: int, *, lock: bool = False) -> tuple[str, int | None] | None:
    """返回月结来源及经营报单号，另一张关联单为商学院。"""
    query = db.query(ZtoBillBatch.month, ZtoBillBatch.cbj_settlement_id).filter(or_(
        ZtoBillBatch.cbj_settlement_id == settlement_id, ZtoBillBatch.bs_settlement_id == settlement_id,
    ))
    source = (query.with_for_update() if lock else query).one_or_none()
    return (source.month, source.cbj_settlement_id) if source else None


def period(month: str) -> tuple[date, date]:
    start = date.fromisoformat(f"{month}-01")
    return start, start.replace(day=monthrange(start.year, start.month)[1])


def existing_payables(db: Session, batch: ZtoBillBatch, *, lock: bool = False) -> list[ChannelSettlement]:
    start, end = period(batch.month)
    # 跨月、旧单未补周期时也需先查清归属，不能默认为本月没有账。
    query = db.query(ChannelSettlement).filter(
        ChannelSettlement.partner_id == batch.partner_id,
        ChannelSettlement.direction == SettlementDirection.payable,
        ChannelSettlement.party_type == SettlementPartyType.channel,
        or_(ChannelSettlement.settlement_start_date.is_(None),
            and_(ChannelSettlement.settlement_start_date <= end, ChannelSettlement.settlement_end_date >= start)),
    ).order_by(ChannelSettlement.id)
    return (query.populate_existing().with_for_update() if lock else query).all()


def find_batch(db: Session, month: str, *, lock: bool = False) -> ZtoBillBatch | None:
    query = db.query(ZtoBillBatch).filter_by(month=month)
    return (query.populate_existing().with_for_update() if lock else query).one_or_none()


def require_batch(db: Session, month: str, *, lock: bool = False) -> ZtoBillBatch:
    batch = find_batch(db, month, lock=lock)
    if batch is None:
        raise HTTPException(404, "所选月份尚未上传中通账单")
    return batch


def documents(db: Session, batch: ZtoBillBatch) -> list[ZtoBillDocument]:
    return db.query(ZtoBillDocument).filter_by(
        batch_id=batch.id, file_version=batch.file_version,
    ).order_by(ZtoBillDocument.file_index).all()


def lines(db: Session, batch: ZtoBillBatch, filters: Filters | None = None) -> Query:
    query = db.query(ZtoBillLine).filter_by(batch_id=batch.id, revision=batch.revision)
    if filters:
        if filters.status != "all":
            query = query.filter_by(status=filters.status)
        if filters.publication:
            query = query.filter_by(publication=filters.publication)
        if filters.tracking_no and filters.tracking_no.strip():
            query = query.filter(ZtoBillLine.tracking_no.contains(filters.tracking_no.strip().upper(), autoescape=True))
    return query


def display_rows(query: Query) -> Iterator[Line]:
    for row in query.yield_per(200):
        yield Line(**row.snapshot, id=row.id, status=row.status, review=row.review, final_amount=row.final_amount)


def summary(db: Session, batch: ZtoBillBatch) -> Batch:
    row = ZtoBillLine
    total = lines(db, batch).with_entities(
        func.count().label("total"),
        func.count(case((row.status == "pending", 1))).label("pending"),
        func.count(case((row.status == "reviewed", 1))).label("reviewed"),
        *(func.coalesce(func.sum(getattr(row, key)), 0).label(key) for key in (
            "original_amount", "calculated_amount", "expected_amount", "exempt_amount", "final_amount",
        )),
        *(func.coalesce(func.sum(case((column == code, row.final_amount))), 0).label(f"{code}_{suffix}")
          for column, suffix, codes in (
              (row.publication, "amount", ("cbj", "bs")),
              (row.cost_publication, "cost", ("cbj", "bs", "mixed")),
          ) for code in codes),
    ).one()
    return Batch(
        id=batch.id, month=batch.month, version=batch.version, partner_id=batch.partner_id,
        partner_name=batch.partner_name, status=batch.status, files=[doc.filename for doc in documents(db, batch)],
        warnings=batch.warnings, warning_reason=(batch.confirm_request or {}).get("warning_reason"),
        cbj_settlement_id=batch.cbj_settlement_id, bs_settlement_id=batch.bs_settlement_id,
        confirmed_at=batch.confirmed_at, **total._mapping,
    )


def weight_query(db: Session, key: WeightKey) -> Query:
    return db.query(ZtoIssueWeight).filter_by(publication=key.publication, issue_no=key.issue_no)


def _weights(db: Session, batch: ZtoBillBatch | None) -> list[Weight]:
    model = ZtoIssueWeight
    recent = db.query(model).order_by(model.updated_at.desc(), model.id.desc()).limit(50)
    values = {(row.publication, row.issue_no): Weight.model_validate(row) for row in recent}
    needed = [tuple(key) for key in batch.issue_keys] if batch else []
    missing = [key for key in needed if key not in values]
    if missing:
        for row in db.query(model).filter(tuple_(model.publication, model.issue_no).in_(missing)):
            values[row.publication, row.issue_no] = Weight.model_validate(row)
    result = []
    for key in needed:
        value = values.pop(key, None)
        result.append(value or Weight(publication=key[0], issue_no=key[1], unit_weight_g=None, version=0))
    return [*result, *values.values()]


def logistics_partners(db: Session) -> Query:
    return db.query(Partner).filter(Partner.active.is_(True), Partner.partner_type == PartnerType.logistics)


def page(db: Session, month: str, filters: Filters) -> BillingPage:
    batch = find_batch(db, month)
    partners = [LogisticsPartner(id=p.id, name=p.name) for p in logistics_partners(db).order_by(Partner.id)]
    data = BillingPage(partners=partners, batch=None, rows=[], total=0, weights=_weights(db, batch), existing=[])
    if batch:
        data.batch = summary(db, batch)
        if batch.status == "draft":
            data.existing = [ExistingSettlement.model_validate(s) for s in existing_payables(db, batch)]
        filtered = lines(db, batch, filters)
        data.total = filtered.count()
        data.rows = list(display_rows(filtered.order_by(ZtoBillLine.id).limit(filters.page_size).offset(
            (filters.page - 1) * filters.page_size,
        )))
    return data
