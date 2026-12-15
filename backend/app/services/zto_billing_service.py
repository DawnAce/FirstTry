"""中通账单草稿、复算和逐条核实。所有写入在同一月份锁下执行。"""
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import insert
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.models import Partner, User, ZtoBillBatch, ZtoBillDocument, ZtoBillLine, ZtoIssueWeight
from app.schemas.zto_billing import Batch, Review, ReviewRequest, Weight, WeightUpdate
from app.services import attachment_service as attachments
from app.services import zto_billing_query as query
from app.services.operation_log_service import record_operation
from app.services.zto_bill_parser import BillRow, parse_bill
from app.services.zto_freight_service import FreightLine, reconcile


@dataclass(frozen=True)
class Workbook:
    filename: str
    content: bytes
    digest: str


@contextmanager
def transaction(db: Session) -> Iterator[list[str]]:
    """文件和数据库一同成功；并发首次创建由唯一约束兜底。"""
    paths: list[str] = []
    try:
        yield paths
        db.commit()
    except Exception as exc:
        db.rollback()
        for path in paths:
            attachments.delete_file(path)
        if isinstance(exc, IntegrityError) or (
            isinstance(exc, OperationalError) and exc.orig.args[0] in (1205, 1213)
        ):
            raise HTTPException(409, "中通对账数据冲突，请刷新并检查是否重复上传、收费或结算") from None
        if isinstance(exc, OSError):
            raise HTTPException(500, "账单附件保存失败，请重试") from None
        raise


def set_weight(db: Session, user: User, data: WeightUpdate) -> Weight:
    with transaction(db):
        row = query.weight_query(db, data).populate_existing().with_for_update().one_or_none()
        if row and row.unit_weight_g == data.unit_weight_g:
            return Weight.model_validate(row)
        if data.version != (row.version if row else 0):
            raise HTTPException(409, "该期克重已更新，请查询最新克重后重试")
        previous = str(row.unit_weight_g) if row else None
        if not row:
            row = ZtoIssueWeight(publication=data.publication, issue_no=data.issue_no)
            db.add(row)
        row.version = data.version + 1
        row.unit_weight_g = data.unit_weight_g
        db.flush()
        result = Weight.model_validate(row)
        record_operation(db, table_name=row.__tablename__, record_id=row.id, user=user, action="zto_weight",
                         changes={"previous": previous, **result.model_dump(mode="json")})
        return result


def audit(db: Session, user: User, batch: ZtoBillBatch, action: str, **changes: object) -> None:
    record_operation(
        db, table_name=batch.__tablename__, record_id=batch.id, record_name=f"中通 {batch.month}",
        user=user, action=action, changes={"version": batch.version, "revision": batch.revision,
            "file_version": batch.file_version, "partner_id": batch.partner_id, **changes},
    )


def check_version(batch: ZtoBillBatch, version: int) -> None:
    if batch.status != "draft":
        raise HTTPException(409, "该月已确认结算，原始凭证和核实结果已锁定")
    if version != batch.version:
        raise HTTPException(409, "对账单已更新，请刷新后核实最新版本")


def partner_for_update(db: Session, partner_id: int) -> Partner:
    partner = query.logistics_partners(db).filter_by(id=partner_id).populate_existing().with_for_update().one_or_none()
    if not partner:
        raise HTTPException(422, "请在合作渠道中维护并选择启用的中通物流机构")
    return partner


def calculate(db: Session, month: str, rows: list[BillRow], *, lock: bool = False) -> list[FreightLine]:
    result = reconcile(db, month, rows, lock=lock)
    numbers = {r.tracking_no for r in result if r.tracking_no}
    if numbers:
        prior = db.query(ZtoBillLine.charged_tracking).filter(ZtoBillLine.charged_tracking.in_(numbers))
        charged = {number for number, in (prior.with_for_update() if lock else prior)}
        for row in result:
            if row.tracking_no in charged and (not row.source or row.source.kind == "freight"):
                row.flags.append("该运单已在其他月份结算，请核实并将本次运费调整为零")
    return result


def _line_values(batch: ZtoBillBatch, row: FreightLine, review: dict | None) -> dict:
    source = row.source
    original = source.amount if source else None
    normal = not row.flags and source is not None and row.cost_publication is not None
    return dict(
        batch_id=batch.id, revision=batch.revision, file_version=batch.file_version,
        tracking_no=row.tracking_no, snapshot=row.model_dump(mode="json"), review=review,
        original_amount=original, calculated_amount=row.calculated_amount, expected_amount=row.expected_amount,
        exempt_amount=row.exempt_amount,
        publication=review["publication"] if review else (source.publication if source else None),
        cost_publication=review["cost_publication"] if review else row.cost_publication,
        status="reviewed" if review else ("normal" if normal else "pending"),
        final_amount=Decimal(review["amount"]) if review else (original if normal else None),
    )


def _identity(row: FreightLine) -> tuple:
    if row.source:
        return ("bill", row.source.file_index, row.source.sheet, row.source.row)
    return ("parcel", row.package_id, tuple(row.detail_ids))


def _store_lines(
    db: Session, batch: ZtoBillBatch, rows: list[FreightLine], previous: list[ZtoBillLine],
) -> None:
    # 只沿用同一份原件、同一行且核对依据逐项一致的处理结果。
    reviewed = {}
    for item in previous:
        if item.review:
            snapshot = FreightLine.model_validate(item.snapshot)
            reviewed[_identity(snapshot)] = (snapshot, item.review)
    batch.version += 1
    batch.revision = batch.version
    batch.issue_keys = sorted({(i.publication, i.issue_no) for row in rows for i in row.contents if i.issue_no})
    batch.warnings = sorted({row.source.billing_warning for row in rows if row.source and row.source.billing_warning})
    db.flush()
    values = []
    for row in rows:
        original, review = reviewed.get(_identity(row), (None, None))
        values.append(_line_values(batch, row, review if original == row else None))
    db.execute(insert(ZtoBillLine.__table__), values)


def read_document(doc: ZtoBillDocument) -> bytes:
    try:
        content = attachments.resolve_path(doc.path).read_bytes()
    except (ValueError, OSError):
        raise HTTPException(409, "原件缺失或无法读取，请核对账单归档") from None
    if attachments.sha256_hex(content) != doc.digest:
        raise HTTPException(409, "原件摘要不符，请核对归档文件")
    return content


def upload(
    db: Session, user: User, month: str, partner_id: int, version: int, files: list[Workbook], reason: str,
) -> Batch:
    digests = [file.digest for file in files]
    if len(set(digests)) != len(files):
        raise HTTPException(422, "同一份账单只需上传一次")
    rows = []
    for index, file in enumerate(files):
        for row in parse_bill(file.content, month):
            row.file_index = index
            rows.append(row)
    with transaction(db) as paths:
        partner = partner_for_update(db, partner_id)
        batch = query.find_batch(db, month, lock=True)
        if batch:
            docs = query.documents(db, batch)
            same_partner = batch.partner_id == partner_id and batch.partner_name == partner.name
            if same_partner and sorted(doc.digest for doc in docs) == sorted(digests):
                # 摘要相同的重试复用原稿。存档损坏时允许持当前版本和原因重新归档。
                try:
                    for doc in docs:
                        read_document(doc)
                except HTTPException:
                    if not reason.strip() or batch.status != "draft":
                        raise
                else:
                    return query.summary(db, batch)
            check_version(batch, version)
            if not reason.strip():
                raise HTTPException(422, "替换账单须填写原因，原版的逐行核实将存档")
        elif version:
            raise HTTPException(409, "未找到本月草稿，请刷新后重新上传")
        else:
            batch = ZtoBillBatch(month=month, status="draft", version=0)
            db.add(batch)
        if db.query(ZtoBillDocument.id).filter(ZtoBillDocument.confirmed_digest.in_(digests)).first():
            raise HTTPException(409, "所选原件已用于其他月份的月结，请核实账期")
        batch.partner_id = partner.id
        batch.partner_name = partner.name
        batch.file_version = batch.version + 1
        checked = calculate(db, month, rows)
        _store_lines(db, batch, checked, [])
        for index, file in enumerate(files):
            path = attachments.store_file("zto-billing", file.filename, file.content)
            paths.append(path)
            db.add(ZtoBillDocument(
                batch_id=batch.id, file_version=batch.file_version, file_index=index,
                filename=file.filename, path=path, digest=file.digest,
            ))
        audit(db, user, batch, "zto_upload", partner_name=partner.name, files=len(files), rows=len(rows), reason=reason.strip())
        db.flush()
        return query.summary(db, batch)


def recompute(db: Session, batch: ZtoBillBatch, *, lock: bool) -> tuple[list[ZtoBillLine], list[FreightLine]]:
    old = query.lines(db, batch).order_by(ZtoBillLine.id).all()
    rows = [BillRow.model_validate(item.snapshot["source"]) for item in old if item.snapshot["source"]]
    return old, calculate(db, batch.month, rows, lock=lock)


def refresh(db: Session, user: User, month: str, version: int) -> Batch:
    with transaction(db):
        batch = query.require_batch(db, month, lock=True)
        check_version(batch, version)
        old, current = recompute(db, batch, lock=False)
        if [FreightLine.model_validate(item.snapshot) for item in old] != current:
            _store_lines(db, batch, current, old)
            audit(db, user, batch, "zto_refresh", previous_version=version)
        return query.summary(db, batch)


def _validate_resolution(month: str, row: FreightLine, data: ReviewRequest) -> None:
    source = row.source
    original = source.amount if source else Decimal(0)
    if source and data.publication != source.publication:
        raise HTTPException(422, "开票刊别须按中通原账单保留，请在内部成本中核实实际归属")
    if row.cost_publication == "mixed" and data.cost_publication != "mixed":
        raise HTTPException(422, "两刊混寄的费用须单列为混寄成本")
    if data.decision == "accept" and (not source or data.amount != original):
        raise HTTPException(422, "认可原收费须保留账单原金额")
    if data.decision == "deduct" and not 0 <= data.amount < original:
        raise HTTPException(422, "请填写扣减后的金额，须低于原收费且不小于零")
    if original < 0:
        if not original <= data.amount <= 0:
            raise HTTPException(422, "已扣项只能在原扣减额与零之间核实，不能重复扣减")
    elif data.amount < 0:
        raise HTTPException(422, "确认金额不能为负，请核对账单扣减行")
    if (not source or source.kind == "freight") and data.amount > 0 and (
        row.shipped_date and row.shipped_date.strftime("%Y-%m") != month
    ):
        raise HTTPException(422, "请按实际发货月份结算运费，本月应核实为零")


def review(db: Session, user: User, month: str, line_id: int, data: ReviewRequest) -> Batch:
    with transaction(db):
        batch = query.require_batch(db, month, lock=True)
        check_version(batch, data.version)
        item = query.lines(db, batch).filter_by(id=line_id).one_or_none()
        if not item:
            raise HTTPException(404, "该明细不在本月当前版本中，请刷新")
        row = FreightLine.model_validate(item.snapshot)
        _validate_resolution(month, row, data)
        previous = item.review
        item.review = Review(
            **data.model_dump(exclude={"version"}), reviewer=user.username, reviewed_at=datetime.now(),
        ).model_dump(mode="json")
        item.final_amount = data.amount
        item.publication = data.publication
        item.cost_publication = data.cost_publication
        item.status = "reviewed"
        batch.version += 1
        audit(db, user, batch, "zto_review", line_id=item.id, previous=previous, resolution=item.review)
        db.flush()
        return query.summary(db, batch)
