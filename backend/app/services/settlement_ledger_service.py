"""结算流水在单据行锁内追加，已结金额由有效流水重算。"""

import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP

from fastapi import HTTPException
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import (
    ChannelSettlement, OperationLog, SettlementAttachment, SettlementAttachmentCategory,
    SettlementInvoiceStatus, SettlementPaymentStatus, SettlementStatus, User,
)
from app.models.settlement_ledger import SettlementLedgerEntry
from app.schemas.finance import SettlementInvoiceRegister, SettlementPaymentRegister
from app.services import attachment_service

Registration = SettlementPaymentRegister | SettlementInvoiceRegister


@dataclass(frozen=True)
class Voucher:
    filename: str
    content_type: str | None
    content: bytes
    digest: str


def log_operation(
    db: Session, settlement: ChannelSettlement, user: User, action: str, changes: dict | None = None,
) -> None:
    db.add(OperationLog(
        table_name="channel_settlements", record_id=settlement.id, record_name=settlement.system_no,
        action=action, changes=json.loads(json.dumps(changes or {}, default=str)),
        user_id=user.id, username=user.username,
    ))


def payment_status(amount_due: Decimal | None, paid_amount: Decimal | None) -> SettlementPaymentStatus:
    if not paid_amount or paid_amount <= 0:
        return SettlementPaymentStatus.unpaid
    if amount_due is not None and paid_amount >= amount_due:
        return SettlementPaymentStatus.paid
    return SettlementPaymentStatus.partial


def invoice_line_amount(quantity: Decimal | None, unit_price: Decimal | None) -> Decimal | None:
    """申请预估与正式票面按相同精度计算。多种单价等无法复算时留空。"""
    if quantity is None or unit_price is None:
        return None
    amount = (quantity * unit_price).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if amount >= Decimal("10000000000"):
        raise HTTPException(422, "发票金额超出可登记范围，请核对数量及单价")
    return amount


def sync_legacy_status(settlement: ChannelSettlement) -> None:
    """兼容旧状态列；开票与收付款状态始终各自独立。"""
    if settlement.status == SettlementStatus.archived:
        return
    if settlement.payment_status == SettlementPaymentStatus.paid:
        settlement.status = SettlementStatus.paid
    elif settlement.invoice_status == SettlementInvoiceStatus.issued:
        settlement.status = SettlementStatus.invoiced
    else:
        settlement.status = SettlementStatus.pending


def entries(db: Session, settlement_id: int, *, lock: bool = False) -> list[SettlementLedgerEntry]:
    query = db.query(SettlementLedgerEntry).filter(SettlementLedgerEntry.settlement_id == settlement_id)
    if lock:
        query = query.populate_existing().with_for_update()
    return query.order_by(SettlementLedgerEntry.id.desc()).all()


def require_bookable(settlement: ChannelSettlement) -> None:
    if not settlement.entity_code:
        raise HTTPException(409, "请先确认结算单的我方主体")
    if settlement.status == SettlementStatus.archived:
        raise HTTPException(409, "该结算单已归档")
    if settlement.amount_due is None or settlement.amount_due <= 0:
        raise HTTPException(409, "请先核对应结金额，零额或负数结转单不能登记票款")


def guard_attachment(db: Session, settlement_id: int, attachment_id: int | None = None) -> None:
    query = db.query(SettlementLedgerEntry.id).filter(SettlementLedgerEntry.settlement_id == settlement_id)
    if attachment_id is not None:
        query = query.filter(SettlementLedgerEntry.attachment_id == attachment_id)
    else:
        # 旧接口清空所有附件时还会重置发票状态，已迁移的发票可能没有分类附件。
        query = query.filter(or_(
            SettlementLedgerEntry.attachment_id.isnot(None), SettlementLedgerEntry.invoice_for == settlement_id,
        ))
    if query.with_for_update().first():
        raise HTTPException(409, "该附件已有票款流水引用，请保留原始凭证")


def guard_invoice_upload(settlement: ChannelSettlement) -> None:
    require_bookable(settlement)
    if settlement.invoice_received or settlement.invoice_status == SettlementInvoiceStatus.issued:
        raise HTTPException(409, "本单已有发票，请核对原附件或更正已登记发票")


def validate_initial_payment(data: dict) -> None:
    if (data["invoice_date"] or data["invoice_no"] or data["invoice_received"]
            or data["invoice_status"] != SettlementInvoiceStatus.unissued
            or data["payment_status"] != SettlementPaymentStatus.unpaid
            or data["status"] != SettlementStatus.pending):
        raise HTTPException(409, "请在结算详情逐笔登记票款")
    if data["paid_amount"] or data["paid_date"] or data["on_time"] is not None:
        if not data["period"] or data["settlement_start_date"] or not data["paid_amount"]:
            raise HTTPException(409, "请在结算详情逐笔登记收付款")


def guard_update(db: Session, settlement: ChannelSettlement, patch: dict, *, linked: bool) -> bool:
    """兼容旧版首次登记和补齐周期，不允许改写已登记的票款或结算依据。"""
    changes = {key for key, value in patch.items() if value != getattr(settlement, key)}
    basis = {
        "partner_id", "contract_id", "direction", "settlement_type", "settlement_start_date",
        "settlement_end_date", "period", "return_start_date", "return_end_date", "gross_amount",
        "return_deduction_amount", "amount_due",
    }
    if linked and (basis | {"external_no", "settlement_no"}) & changes:
        raise HTTPException(409, "已有渠道结算批次，不能改写来源和金额")
    booked = (
        settlement.paid_amount or settlement.invoice_received
        or settlement.invoice_status == SettlementInvoiceStatus.issued
    )
    basis_changes = changes & basis
    backfill = (
        settlement.period and not settlement.settlement_start_date and not settlement.settlement_end_date
        and basis_changes == {"settlement_start_date", "settlement_end_date"}
    )
    if booked and basis_changes and not backfill:
        raise HTTPException(409, "已有票款，请先核对或作废对应流水")
    if settlement.invoice_date and any(key.startswith("invoice_") for key in changes):
        raise HTTPException(409, "请通过发票更正操作处理已登记发票")
    if changes & {"invoice_status", "invoice_received", "invoice_no", "invoice_date", "payment_status"}:
        raise HTTPException(409, "发票和收付款状态由登记流水决定")
    if not changes & {"paid_amount", "paid_date", "on_time", "status"}:
        return False
    if (
        settlement.period and settlement.settlement_start_date is None and not linked
        and not booked
        and patch.get("paid_amount") and patch.get("status") == SettlementStatus.paid
        and not changes & basis and not entries(db, settlement.id, lock=True)
    ):
        return True
    raise HTTPException(409, "请在结算详情逐笔登记收付款或作废更正")


def guard_delete(db: Session, settlement: ChannelSettlement, admin: User) -> None:
    """旧版自由周期首次登记后仍支持撤销整单，留存原编号和作废流水。"""
    rows = entries(db, settlement.id, lock=True)
    if not rows and not settlement.paid_amount and not settlement.invoice_received:
        return
    if (
        len(rows) == 1 and rows[0].legacy and rows[0].created_by is not None
        and rows[0].kind == "payment" and not rows[0].voided_at
        and not settlement.settlement_start_date and not settlement.attachments and not settlement.attachment_path
    ):
        _void(db, settlement, rows[0], "撤销旧版自由周期结算单", admin)
        rows[0].settlement_id = None
        db.flush()
        return
    raise HTTPException(409, "该结算单已有票款或历史流水，不能删除")


def record_legacy_payment(db: Session, settlement: ChannelSettlement, admin: User) -> None:
    """旧版自由周期首次报送累计金额，转成唯一的有凭据流水。"""
    require_bookable(settlement)
    if settlement.paid_amount > settlement.amount_due:
        raise HTTPException(400, "已结金额不能超过应结金额")
    entry = SettlementLedgerEntry(
        settlement_id=settlement.id, system_no=settlement.system_no, entity_code=settlement.entity_code,
        direction=settlement.direction.value, kind="payment", legacy=True, created_by=admin.id,
        amount=settlement.paid_amount, event_date=settlement.paid_date, on_time=settlement.on_time,
        notes="旧版自由周期结算首次登记已结金额",
    )
    db.add(entry)
    db.flush()
    sync_legacy_status(settlement)
    log_operation(db, settlement, admin, "payment_register", {
        "id": entry.id, "amount": entry.amount, "paid_date": entry.event_date, "legacy": True,
    })


def _recalculate_paid(settlement: ChannelSettlement, rows: list[SettlementLedgerEntry]) -> None:
    valid = [row for row in rows if row.kind == "payment" and not row.voided_at]
    total = sum((row.amount for row in valid), Decimal("0"))
    last = max(valid, key=lambda row: (row.event_date or date.min, row.id), default=None)
    settlement.paid_amount = total
    settlement.paid_date = last.event_date if last else None
    settlement.on_time = last.on_time if last else None
    settlement.payment_status = payment_status(settlement.amount_due, total)
    sync_legacy_status(settlement)


def _void(
    db: Session, settlement: ChannelSettlement, entry: SettlementLedgerEntry, reason: str, admin: User,
    *, correcting: bool = False,
) -> None:
    if not reason.strip():
        raise HTTPException(422, "请填写作废原因")
    entry.voided_at = datetime.now()
    entry.voided_by = admin.id
    entry.void_reason = reason.strip()
    entry.active_reference = None
    entry.invoice_for = None
    if entry.kind == "invoice":
        for item in settlement.attachments:
            if item.category == SettlementAttachmentCategory.invoice:
                item.category = SettlementAttachmentCategory.other
        settlement.invoice_status = SettlementInvoiceStatus.unissued
        settlement.invoice_received = False
        settlement.invoice_no = settlement.invoice_date = settlement.invoice_amount = None
        if not correcting:
            settlement.invoice_quantity = None
    log_operation(db, settlement, admin, f"{entry.kind}_void", {
        "id": entry.id, "reason": entry.void_reason, "amount": entry.amount,
        "reference": entry.reference, "attachment_id": entry.attachment_id,
    })
    db.flush()


def void_entry(db: Session, settlement: ChannelSettlement, entry_id: int, reason: str, admin: User) -> None:
    rows = entries(db, settlement.id, lock=True)
    entry = next((row for row in rows if row.id == entry_id), None)
    if entry is None:
        raise HTTPException(404, "本单找不到指定流水")
    if entry.voided_at:
        if entry.voided_by == admin.id and entry.void_reason == reason.strip():
            return
        raise HTTPException(409, "该流水已作废或更正，请刷新核对")
    if settlement.status == SettlementStatus.archived:
        raise HTTPException(409, "该结算单已归档")
    _void(db, settlement, entry, reason, admin)
    _recalculate_paid(settlement, rows)
    db.commit()


def _set_invoice(
    settlement: ChannelSettlement, data: SettlementInvoiceRegister, entry: SettlementLedgerEntry,
) -> None:
    if not (data.invoice_no or "").strip():
        raise HTTPException(422, "请填写发票号")
    due = settlement.amount_due
    if data.invoice_amount is not None and data.invoice_amount != due:
        raise HTTPException(400, "每张结算单对应一张发票，票面金额须与应结金额一致")
    fields = data.model_dump(exclude_unset=True)
    computed = invoice_line_amount(
        fields.get("invoice_quantity", settlement.invoice_quantity),
        fields.get("invoice_unit_price", settlement.invoice_unit_price),
    )
    if computed is not None and computed != due:
        raise HTTPException(400, "发票数量与单价乘积和应结金额不一致，请核对")
    for field, value in fields.items():
        if field.startswith("invoice_"):
            setattr(settlement, field, value)
    settlement.invoice_no = data.invoice_no.strip()
    settlement.invoice_amount = due
    settlement.invoice_received = True
    settlement.invoice_status = SettlementInvoiceStatus.issued
    entry.amount = due
    entry.invoice_for = settlement.id
    entry.event_date = data.invoice_date
    entry.reference = settlement.invoice_no


def _prepare_entry(
    db: Session, settlement: ChannelSettlement, data: Registration, admin: User,
    rows: list[SettlementLedgerEntry], voucher: Voucher | None,
) -> SettlementLedgerEntry | None:
    invoice = isinstance(data, SettlementInvoiceRegister)
    kind = "invoice" if invoice else "payment"
    # 发票字段省略表示沿用，显式 null 表示清空，重试时也要区分两种操作。
    payload = data.model_dump(mode="json", exclude={"request_id"}, exclude_unset=invoice)
    fingerprint = hashlib.sha256(json.dumps([kind, payload, voucher.digest if voucher else None]).encode()).hexdigest()
    # 旧版 JSON 客户端没有请求号。同一单据的相同提交只执行一次。
    key = data.request_id.strip() if data.request_id else fingerprint
    existing = next((row for row in rows if row.request_id == key), None)
    if existing:
        if existing.request_hash != fingerprint or existing.voided_at:
            raise HTTPException(409, "请求编号已使用或原流水已作废，请刷新核对")
        return None

    expected = {
        "expected_entity_code": settlement.entity_code, "expected_direction": settlement.direction,
        "expected_paid_amount": settlement.paid_amount or Decimal("0"), "expected_amount_due": settlement.amount_due,
    }
    if any(getattr(data, field) != value for field, value in expected.items() if field in data.model_fields_set):
        raise HTTPException(409, "结算主体、方向或金额已更新，请刷新结算详情后重新核对")
    require_bookable(settlement)
    retained = None
    if data.replaces_id is not None:
        old = next((row for row in rows if row.id == data.replaces_id and row.kind == kind), None)
        if not old or old.voided_at:
            raise HTTPException(409, "原流水不存在或已作废，请刷新后重新选择")
        original = next((item for item in settlement.attachments if item.id == old.attachment_id), None)
        if original and (not voucher or voucher.digest == original.sha256):
            retained = original
        _void(db, settlement, old, data.reason, admin, correcting=True)
    entry = SettlementLedgerEntry(
        settlement_id=settlement.id, system_no=settlement.system_no, entity_code=settlement.entity_code,
        direction=settlement.direction.value, kind=kind, request_id=key, request_hash=fingerprint,
        created_by=admin.id, replaces_id=data.replaces_id, notes=data.notes,
    )
    if retained:
        entry.attachment_id = retained.id
        if invoice:
            retained.category = SettlementAttachmentCategory.invoice
    if invoice:
        if any(row.kind == "invoice" and not row.voided_at for row in rows):
            raise HTTPException(409, "本单已有有效发票，请通过更正或作废处理")
        old_files = [a for a in settlement.attachments if a.category == SettlementAttachmentCategory.invoice]
        if not voucher or retained:
            if not old_files:
                raise HTTPException(400, "登记开票前必须先上传发票文件")
            if len(old_files) > 1:
                raise HTTPException(409, "本单存在多个历史发票附件，请先核对并保留对应的发票")
            entry.attachment_id = old_files[0].id
        elif old_files:
            raise HTTPException(409, "本单已有发票文件，请直接使用已上传的发票或先核对原附件")
        _set_invoice(settlement, data, entry)
    else:
        entry.amount = data.amount
        entry.event_date = data.paid_date
        entry.on_time = data.on_time
        entry.reference = (data.reference or "").strip() or None
        _recalculate_paid(settlement, rows)
        if settlement.paid_amount + data.amount > settlement.amount_due:
            raise HTTPException(400, "本次金额加累计已结金额不能超过应结金额")
    if entry.reference:
        # 发票号跨单防重；同一银行凭据可以按单分摊，每单只能登一次。
        scope = "invoice" if invoice else f"payment:{settlement.id}"
        entry.active_reference = hashlib.sha256(f"{scope}:{entry.reference.casefold()}".encode()).hexdigest()
        if invoice and db.query(SettlementLedgerEntry.id).filter(
            SettlementLedgerEntry.kind == "invoice", SettlementLedgerEntry.legacy.is_(True),
            SettlementLedgerEntry.reference == entry.reference, SettlementLedgerEntry.voided_at.is_(None),
        ).first():
            raise HTTPException(409, "该发票号已在历史结算单登记")
    db.add(entry)
    db.flush()
    _recalculate_paid(settlement, [entry, *rows])
    return entry


def register(
    db: Session, settlement: ChannelSettlement, data: Registration, admin: User, voucher: Voucher | None = None,
) -> None:
    """行锁由路由获取。凭证、流水、结算汇总和审计同事务提交，失败清理新文件。"""
    path = None
    try:
        rows = entries(db, settlement.id, lock=True)
        entry = _prepare_entry(db, settlement, data, admin, rows, voucher)
        if entry is None:
            return
        if voucher and not entry.attachment_id:
            if any(a.sha256 == voucher.digest for a in settlement.attachments):
                raise HTTPException(409, "本单已有相同文件，请核对附件")
            path = attachment_service.store_file("settlements", voucher.filename, voucher.content)
            category = SettlementAttachmentCategory.invoice if entry.kind == "invoice" else SettlementAttachmentCategory.other
            attachment = SettlementAttachment(
                settlement_id=settlement.id, category=category, created_by=admin.id, path=path,
                filename=voucher.filename, content_type=voucher.content_type,
                file_size=len(voucher.content), sha256=voucher.digest,
            )
            db.add(attachment)
            db.flush()
            entry.attachment_id = attachment.id
        details = data.model_dump(exclude={"request_id"})
        if entry.kind == "invoice":
            details.update(invoice_quantity=settlement.invoice_quantity, invoice_unit_price=settlement.invoice_unit_price,
                           invoice_amount=settlement.invoice_amount)
        log_operation(db, settlement, admin, f"{entry.kind}_register", {
            **details, "id": entry.id, "amount": entry.amount,
            "attachment_id": entry.attachment_id, "paid_amount": settlement.paid_amount,
            "entity_code": entry.entity_code, "direction": entry.direction,
        })
        db.commit()
    except Exception as exc:
        db.rollback()
        if path:
            attachment_service.delete_file(path)
        if isinstance(exc, IntegrityError):
            raise HTTPException(409, "发票号、凭据编号或请求重复，请刷新核对流水") from exc
        raise
