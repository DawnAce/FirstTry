"""渠道结算 REST API（财务 · 应收/应付对账、结款、开票与凭证归档）。

挂在 ``/api/settlements``（auth 在 main.py include 时统一注入）。读 / 下载对所有登录用户开放；
增 / 改 / 删 / 传 / 删附件要求 ``require_admin``。复用模块二的 ``partners`` / ``contracts`` 与
``attachment_service``（结算单 / 进项发票扫描件落 backend/uploads/settlements/，鉴权下载）。
"""

from contextlib import suppress
import json
from datetime import date
from decimal import Decimal
from typing import List, Literal, Optional
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload, selectinload

from app.auth import get_current_user, require_admin
from app.database import get_db
from app.models import (
    ChannelBillingBatch,
    ZtoBillBatch,
    ChannelReturnReceipt,
    ChannelSettlement,
    Contract,
    OperationLog,
    Partner,
    SalesModePolicy,
    SettlementAttachment,
    SettlementAttachmentCategory,
    SettlementDirection,
    SettlementInvoiceStatus,
    SettlementPartyType,
    SettlementPaymentStatus,
    SettlementStatus,
    SettlementType,
    User,
)
from app.schemas.financial_entity import EntityFilter
from app.schemas.finance import (
    SettlementAttachmentOut,
    SettlementCreate,
    SettlementDetailOut,
    SettlementListOut,
    SettlementExcelPreviewOut,
    SettlementHistoryOut,
    SettlementInvoiceRegister,
    SettlementOut,
    SettlementPaymentRegister,
    SettlementUpdate,
    SettlementVoid,
)
from app.services import attachment_service, settlement_ledger_service as ledger
from app.services.channel_billing_service import billing_batch_id
from app.services.zto_billing_query import settlement_source
from app.services.settlement_ledger_service import (
    log_operation as _log_operation, payment_status as _payment_status,
    sync_legacy_status as _sync_legacy_status,
)
from app.services.settlement_excel_parser import (
    audit_result,
    parse_settlement_excel,
)
from app.upload import read_upload

router = APIRouter(prefix="/api/settlements", tags=["settlements"])

ATTACHMENT_CATEGORY = "settlements"
ALLOWED_SUFFIXES = {".pdf", ".jpg", ".jpeg", ".png", ".xls", ".xlsx"}
NORMALIZED_TEXT_FIELDS = {
    "settlement_no",
    "external_no",
    "period",
    "invoice_no",
    "invoice_title",
    "invoice_tax_no",
    "invoice_item_name",
    "invoice_unit",
}


def _normalize_strings(payload: dict) -> dict:
    for field in NORMALIZED_TEXT_FIELDS:
        value = payload.get(field)
        if isinstance(value, str):
            payload[field] = value.strip() or None
    return payload


def _attachment_out(attachment: SettlementAttachment) -> SettlementAttachmentOut:
    return SettlementAttachmentOut(
        id=attachment.id,
        category=attachment.category,
        filename=attachment.filename,
        content_type=attachment.content_type,
        file_size=attachment.file_size,
        sha256=attachment.sha256,
        is_primary=attachment.is_primary,
        recognized=attachment.recognized,
        recognition_parser_version=attachment.recognition_parser_version,
        recognition_result=attachment.recognition_result,
        created_at=attachment.created_at,
    )


def _to_out(s: ChannelSettlement) -> SettlementOut:
    attachments = [_attachment_out(item) for item in s.attachments]
    return SettlementOut(
        id=s.id,
        partner_id=s.partner_id,
        entity_code=s.entity_code,
        partner_name=s.partner.name if s.partner else "",
        contract_id=s.contract_id,
        direction=s.direction,
        party_type=s.party_type,
        settlement_type=s.settlement_type,
        system_no=s.system_no,
        external_no=s.external_no or s.settlement_no,
        settlement_no=s.settlement_no,
        period=s.period,
        settlement_start_date=s.settlement_start_date,
        settlement_end_date=s.settlement_end_date,
        return_start_date=s.return_start_date,
        return_end_date=s.return_end_date,
        gross_amount=s.gross_amount,
        return_deduction_amount=s.return_deduction_amount,
        amount_due=s.amount_due,
        paid_amount=s.paid_amount,
        paid_date=s.paid_date,
        on_time=s.on_time,
        invoice_received=s.invoice_received,
        invoice_status=s.invoice_status,
        payment_status=s.payment_status,
        invoice_no=s.invoice_no,
        invoice_date=s.invoice_date,
        invoice_title=s.invoice_title,
        invoice_tax_no=s.invoice_tax_no,
        invoice_taxpayer_type=s.invoice_taxpayer_type,
        invoice_type=s.invoice_type,
        invoice_item_name=s.invoice_item_name,
        invoice_unit=s.invoice_unit,
        invoice_quantity=s.invoice_quantity,
        invoice_unit_price=s.invoice_unit_price,
        invoice_tax_rate=s.invoice_tax_rate,
        invoice_amount=s.invoice_amount,
        status=s.status,
        notes=s.notes,
        attachment_filename=(
            attachments[-1].filename if attachments else s.attachment_filename
        ),
        has_attachment=bool(attachments or s.attachment_path),
        attachments=attachments,
        created_at=s.created_at,
        updated_at=s.updated_at,
    )


def _get_or_404(db: Session, settlement_id: int, *, lock: bool = False) -> ChannelSettlement:
    query = (
        db.query(ChannelSettlement)
        .options(
            joinedload(ChannelSettlement.partner),
            selectinload(ChannelSettlement.attachments),
        )
        .filter(ChannelSettlement.id == settlement_id)
    )
    if lock:
        query = query.populate_existing().with_for_update()
    s = query.first()
    if s is None:
        raise HTTPException(status_code=404, detail=f"结算记录 {settlement_id} 不存在")
    return s


def _validate_refs(db: Session, partner_id: int, contract_id: Optional[int]) -> tuple[Partner, str | None]:
    partner = db.query(Partner).filter(Partner.id == partner_id).first()
    if partner is None:
        raise HTTPException(status_code=400, detail=f"合作渠道 {partner_id} 不存在")
    if contract_id is not None:
        contract = db.query(Contract).filter(Contract.id == contract_id).first()
        if contract is None:
            raise HTTPException(status_code=400, detail=f"合同 {contract_id} 不存在")
        if contract.partner_id != partner_id:
            raise HTTPException(status_code=400, detail="所选合同不属于当前合作渠道")
    return partner, (contract.entity_code if contract_id is not None else None) or partner.entity_code


def _has_return_receipt(db: Session, settlement_id: int) -> bool:
    return db.query(ChannelReturnReceipt.id).filter(
        ChannelReturnReceipt.settlement_id == settlement_id,
    ).with_for_update().first() is not None


def _system_no(party_type: SettlementPartyType, settlement_id: int) -> str:
    code = "GR" if party_type == SettlementPartyType.individual else "QD"
    return f"JS-{code}-{date.today():%Y%m}-{settlement_id:06d}"


def _validate_partner_business(partner: Partner, payload: dict) -> None:
    policy = partner.sales_mode_policy or SalesModePolicy.not_applicable
    if policy == SalesModePolicy.required and not payload.get("settlement_type"):
        raise HTTPException(status_code=400, detail="该渠道结算必须选择代销或包销")
    if policy == SalesModePolicy.not_applicable:
        payload["settlement_type"] = None


def _clear_settlement_recognition(settlement: ChannelSettlement) -> None:
    settlement.recognition_source_filename = None
    settlement.recognition_parser_version = None
    settlement.recognition_result = None


def _validate_business(payload: dict, *, allow_legacy_period: bool = True) -> dict:
    start = payload.get("settlement_start_date")
    end = payload.get("settlement_end_date")
    if bool(start) != bool(end):
        raise HTTPException(status_code=400, detail="结算周期必须同时填写开始和结束日期")
    if start and end and start > end:
        raise HTTPException(status_code=400, detail="结算周期开始日期不能晚于结束日期")
    if not start and not end and not (allow_legacy_period and payload.get("period")):
        raise HTTPException(status_code=400, detail="请选择结算周期")

    return_start = payload.get("return_start_date")
    return_end = payload.get("return_end_date")
    if bool(return_start) != bool(return_end):
        raise HTTPException(status_code=400, detail="退报周期必须同时填写开始和结束日期")
    if return_start and return_end and return_start > return_end:
        raise HTTPException(status_code=400, detail="退报周期开始日期不能晚于结束日期")

    deduction = payload.get("return_deduction_amount") or Decimal("0")
    gross = payload.get("gross_amount")
    if deduction > 0 and gross is None:
        raise HTTPException(status_code=400, detail="填写退报扣款时必须填写报款/结算总额")
    if deduction > 0 and not return_start:
        raise HTTPException(status_code=400, detail="填写退报扣款时必须选择退报周期")
    if gross is not None:
        payload["amount_due"] = gross - deduction
    # 兼容旧版单据和手工累计额，先核对数据库分位精度，避免正额落库后变为零。
    for key in ("gross_amount", "return_deduction_amount", "amount_due", "paid_amount"):
        amount = payload.get(key)
        if amount is not None and (
            abs(amount) >= Decimal("10000000000") or amount != amount.quantize(Decimal("0.01"))
        ):
            raise HTTPException(422, "请核对结算金额，整数部分最多十位，精确到分")

    estimate = ledger.invoice_line_amount(payload.get("invoice_quantity"), payload.get("invoice_unit_price"))
    if estimate is not None:
        payload["invoice_amount"] = estimate
    payload["payment_status"] = _payment_status(
        payload.get("amount_due"), payload.get("paid_amount")
    )
    if payload.get("invoice_received"):
        payload["invoice_status"] = SettlementInvoiceStatus.issued
        payload["status"] = SettlementStatus.invoiced
    return payload


def _new_settlement(data: SettlementCreate, db: Session, admin: User) -> ChannelSettlement:
    partner, default_entity = _validate_refs(db, data.partner_id, data.contract_id)
    payload = _normalize_strings(data.model_dump())
    ledger.validate_initial_payment(payload)
    payload["entity_code"] = data.entity_code or default_entity
    if not payload.get("external_no") and payload.get("settlement_no"):
        payload["external_no"] = payload["settlement_no"]
    payload = _validate_business(payload)
    _validate_partner_business(partner, payload)
    defaults = {
        "invoice_title": partner.invoice_title,
        "invoice_tax_no": partner.tax_no,
        "invoice_taxpayer_type": partner.taxpayer_type,
        "invoice_type": partner.default_invoice_type,
        "invoice_item_name": partner.default_invoice_content,
        "invoice_unit": partner.default_invoice_unit,
        "invoice_tax_rate": partner.default_tax_rate,
    }
    # 显式留空可能是多种单价，只有未提供该字段时才取渠道默认值。
    if "invoice_unit_price" not in data.model_fields_set:
        defaults["invoice_unit_price"] = partner.default_invoice_unit_price
    for field, value in defaults.items():
        if payload.get(field) is None:
            payload[field] = value
    _validate_business(payload)
    settlement = ChannelSettlement(
        **payload,
        system_no=f"PENDING-{uuid4().hex}",
        created_by=admin.id,
    )
    db.add(settlement)
    db.flush()
    settlement.system_no = _system_no(settlement.party_type, settlement.id)
    _log_operation(db, settlement, admin, "create", {"system_no": settlement.system_no, "entity_code": settlement.entity_code})
    if settlement.paid_amount:
        ledger.record_legacy_payment(db, settlement, admin)
    return settlement


def _commit_created(db: Session, settlement: ChannelSettlement) -> SettlementOut:
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="系统结算单号生成冲突，请重试")
    db.refresh(settlement)
    return _to_out(settlement)


@router.post("/import/preview", response_model=SettlementExcelPreviewOut)
async def preview_settlement_excel(
    file: UploadFile = File(...),
    _admin: User = Depends(require_admin),
):
    filename = _validate_filename(file)
    content = await read_upload(file, label="结算表格")
    return parse_settlement_excel(content, filename)


def _listed(s: ChannelSettlement, month: str | None, cbj_id: int | None) -> SettlementListOut:
    result = SettlementListOut.model_validate(_to_out(s))
    if month:
        result.zto_month = month
        result.zto_publication = "cbj" if s.id == cbj_id else "bs"
    return result


@router.get("", response_model=List[SettlementListOut])
def list_settlements(
    entity_code: EntityFilter | None = None,
    partner_id: Optional[int] = None,
    direction: Optional[SettlementDirection] = None,
    party_type: Optional[SettlementPartyType] = None,
    settlement_type: Optional[SettlementType] = None,
    invoice_status: Optional[SettlementInvoiceStatus] = None,
    payment_status: Optional[SettlementPaymentStatus] = None,
    status: Optional[SettlementStatus] = None,
    settlement_from: Optional[date] = None,
    settlement_to: Optional[date] = None,
    q: Optional[str] = Query(default=None, description="模糊匹配 结算单号 / 历史周期 / 发票号"),
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    """筛选结算单，关联中通月结的应付单同时返回账期和开票刊别。"""
    query = db.query(ChannelSettlement, ZtoBillBatch.month, ZtoBillBatch.cbj_settlement_id).outerjoin(
        ZtoBillBatch, or_(
            ZtoBillBatch.cbj_settlement_id == ChannelSettlement.id,
            ZtoBillBatch.bs_settlement_id == ChannelSettlement.id,
        ),
    ).options(
        joinedload(ChannelSettlement.partner),
        selectinload(ChannelSettlement.attachments),
    )
    if entity_code:
        query = query.filter(ChannelSettlement.entity_code == (None if entity_code == "pending" else entity_code))
    if partner_id is not None:
        query = query.filter(ChannelSettlement.partner_id == partner_id)
    if direction is not None:
        query = query.filter(ChannelSettlement.direction == direction)
    if party_type is not None:
        query = query.filter(ChannelSettlement.party_type == party_type)
    if settlement_type is not None:
        query = query.filter(ChannelSettlement.settlement_type == settlement_type)
    if invoice_status is not None:
        query = query.filter(ChannelSettlement.invoice_status == invoice_status)
    if payment_status is not None:
        query = query.filter(ChannelSettlement.payment_status == payment_status)
    if status is not None:
        query = query.filter(ChannelSettlement.status == status)
    if settlement_from is not None:
        query = query.filter(ChannelSettlement.settlement_end_date >= settlement_from)
    if settlement_to is not None:
        query = query.filter(ChannelSettlement.settlement_start_date <= settlement_to)
    if q:
        like = f"%{q.strip()}%"
        query = query.filter(or_(
            ChannelSettlement.system_no.ilike(like),
            ChannelSettlement.external_no.ilike(like),
            ChannelSettlement.settlement_no.ilike(like),
            ChannelSettlement.period.ilike(like),
            ChannelSettlement.invoice_no.ilike(like),
        ))
    rows = query.order_by(
        ChannelSettlement.settlement_end_date.desc(),
        ChannelSettlement.period.desc(),
        ChannelSettlement.id.desc(),
    ).all()
    return [_listed(s, month, cbj_id) for s, month, cbj_id in rows]


@router.post("", response_model=SettlementOut, status_code=201)
def create_settlement(
    data: SettlementCreate,
    db: Session = Depends(get_db, use_cache=False),
    admin: User = Depends(require_admin),
):
    settlement = _new_settlement(data, db, admin)
    return _commit_created(db, settlement)


@router.post("/with-attachments", response_model=SettlementOut, status_code=201)
async def create_settlement_with_attachments(
    payload_json: str = Form(...),
    categories_json: str = Form("[]"),
    primary_attachment_index: Optional[int] = Form(default=None),
    files: Optional[List[UploadFile]] = File(default=None),
    db: Session = Depends(get_db, use_cache=False),
    admin: User = Depends(require_admin),
):
    try:
        data = SettlementCreate.model_validate_json(payload_json)
        category_values = json.loads(categories_json)
        categories = [SettlementAttachmentCategory(value) for value in category_values]
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=422, detail=f"结算数据格式错误：{exc}")
    uploads = files or []
    if len(categories) != len(uploads):
        raise HTTPException(status_code=422, detail="附件类型与文件数量不一致")
    if primary_attachment_index is not None and not 0 <= primary_attachment_index < len(uploads):
        raise HTTPException(status_code=422, detail="主结算单序号无效")
    if primary_attachment_index is not None and categories[primary_attachment_index] != SettlementAttachmentCategory.settlement_sheet:
        raise HTTPException(status_code=422, detail="只有结算单附件可设为主结算单")
    if primary_attachment_index is None:
        primary_attachment_index = next(
            (index for index, category in enumerate(categories)
             if category == SettlementAttachmentCategory.settlement_sheet),
            None,
        )

    prepared: list[tuple[SettlementAttachmentCategory, str, str | None, bytes, str]] = []
    seen_hashes: set[str] = set()
    for category, file in zip(categories, uploads):
        filename = _validate_filename(file)
        content = await read_upload(file, label="附件")
        digest = attachment_service.sha256_hex(content)
        if digest in seen_hashes:
            raise HTTPException(status_code=409, detail=f"附件 {filename} 重复")
        seen_hashes.add(digest)
        prepared.append((category, filename, file.content_type, content, digest))

    stored_paths: list[str] = []
    try:
        settlement = _new_settlement(data, db, admin)
        for index, (category, filename, content_type, content, digest) in enumerate(prepared):
            stored_path = attachment_service.store_file(
                ATTACHMENT_CATEGORY, filename, content
            )
            stored_paths.append(stored_path)
            attachment = SettlementAttachment(
                settlement_id=settlement.id,
                category=category,
                filename=filename,
                path=stored_path,
                content_type=content_type,
                file_size=len(content),
                sha256=digest,
                is_primary=index == primary_attachment_index,
                created_by=admin.id,
            )
            db.add(attachment)
            if category == SettlementAttachmentCategory.invoice:
                ledger.guard_invoice_upload(settlement)
                settlement.invoice_received = True
                settlement.invoice_status = SettlementInvoiceStatus.issued
                _sync_legacy_status(settlement)
            if attachment.is_primary and filename.lower().endswith(".xlsx"):
                parsed = parse_settlement_excel(content, filename)
                attachment.recognized = bool(parsed["recognized"])
                attachment.recognition_parser_version = parsed["parser_version"]
                attachment.recognition_result = audit_result(parsed)
                settlement.recognition_source_filename = filename
                settlement.recognition_parser_version = parsed["parser_version"]
                settlement.recognition_result = audit_result(parsed)
            _log_operation(db, settlement, admin, "attachment_upload", {
                "filename": filename,
                "category": category.value,
                "is_primary": attachment.is_primary,
            })
        db.commit()
    except Exception:
        with suppress(Exception):
            db.rollback()
        for stored_path in stored_paths:
            attachment_service.delete_file(stored_path)
        raise
    db.refresh(settlement)
    return _to_out(settlement)


@router.put("/{settlement_id}", response_model=SettlementOut)
def update_settlement(
    settlement_id: int,
    data: SettlementUpdate,
    db: Session = Depends(get_db, use_cache=False),
    admin: User = Depends(require_admin),
):
    s = _get_or_404(db, settlement_id, lock=True)
    patch = _normalize_strings(data.model_dump(exclude_unset=True))
    if "party_type" in patch and patch["party_type"] != s.party_type:
        raise HTTPException(status_code=400, detail="结算对象类型生成编号后不可修改")
    if "settlement_no" in patch and "external_no" not in patch:
        patch["external_no"] = patch["settlement_no"]
    new_partner = patch.get("partner_id", s.partner_id)
    new_contract = patch.get("contract_id", s.contract_id)
    if new_partner != s.partner_id and _has_return_receipt(db, settlement_id):
        raise HTTPException(409, "该结算单已关联退报款实收，不能更换合作机构")
    partner, default_entity = _validate_refs(db, new_partner, new_contract)
    reason = (patch.pop("entity_change_reason", None) or "").strip()
    expected = patch.pop("expected_entity_code", None)
    if "expected_entity_code" in data.model_fields_set and expected != s.entity_code:
        raise HTTPException(409, "主体已更新，请刷新结算记录后重试")
    batch_id = billing_batch_id(db, settlement_id)
    zto_source = settlement_source(db, settlement_id, lock=True)
    if zto_source and patch.get("entity_code", s.entity_code) != "press":
        raise HTTPException(409, "中通两刊运费统一归报社，不能更换主体")
    initial_payment = ledger.guard_update(db, s, patch, linked=batch_id is not None or zto_source is not None)
    # 主体显式选为原值也应优先于新合同和机构的默认值。
    if (new_partner, new_contract) != (s.partner_id, s.contract_id) and not patch.get("entity_code"):
        patch["entity_code"] = default_entity
    patch = {field: value for field, value in patch.items() if value != getattr(s, field)}
    audit = {}
    if s.period and "period" not in patch and not s.settlement_start_date and patch.get("settlement_start_date"):
        audit["period"] = s.period
    if "entity_code" in patch:
        if not patch["entity_code"]:
            raise HTTPException(422, "请指定结算主体")
        if batch_id and patch["entity_code"] != "media":
            batch = db.get(ChannelBillingBatch, batch_id, with_for_update=True)
            if batch.category == "guangzhou":
                raise HTTPException(422, "广州日报报款与上摊服务费均由营报传媒结算")
        if (batch_id or s.paid_amount or s.invoice_received or s.invoice_status == SettlementInvoiceStatus.issued) and not reason:
            raise HTTPException(422, "已收付款或开票的结算单调整主体必须填写原因")
        audit.update(previous_entity_code=s.entity_code, entity_change_reason=reason)
    if "partner_id" in patch or "settlement_type" in patch:
        patch.setdefault("settlement_type", s.settlement_type)
        _validate_partner_business(partner, patch)
    merged = {
        field: patch.get(field, getattr(s, field))
        for field in (
            "period",
            "settlement_start_date",
            "settlement_end_date",
            "return_start_date",
            "return_end_date",
            "gross_amount",
            "return_deduction_amount",
            "amount_due",
            "invoice_quantity",
            "invoice_unit_price",
            "invoice_amount",
            "paid_amount",
        )
    }
    invoice_basis_changed = "invoice_quantity" in patch or "invoice_unit_price" in patch
    if invoice_basis_changed:
        merged["invoice_amount"] = None
    _validate_business(merged)
    patch["payment_status"] = merged["payment_status"]
    if "gross_amount" in patch or "return_deduction_amount" in patch or "amount_due" in patch:
        patch["amount_due"] = (
            merged["gross_amount"] - (merged["return_deduction_amount"] or Decimal("0"))
            if merged["gross_amount"] is not None
            else patch.get("amount_due")
        )
    if invoice_basis_changed:
        patch["invoice_amount"] = merged["invoice_amount"]
    for field, value in patch.items():
        setattr(s, field, value)
    if initial_payment:
        ledger.record_legacy_payment(db, s, admin)
    _sync_legacy_status(s)
    _log_operation(db, s, admin, "update", {**patch, **audit})
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="结算数据冲突，请刷新后重试")
    db.refresh(s)
    return _to_out(s)


@router.delete("/{settlement_id}", status_code=204)
def delete_settlement(
    settlement_id: int,
    db: Session = Depends(get_db, use_cache=False),
    _admin: User = Depends(require_admin),
):
    s = _get_or_404(db, settlement_id, lock=True)
    if settlement_source(db, settlement_id, lock=True):
        raise HTTPException(409, "结算单已关联中通月结，不能删除")
    if billing_batch_id(db, settlement_id) is not None:
        raise HTTPException(409, "该结算单已关联渠道结算批次，不能删除")
    if _has_return_receipt(db, settlement_id):
        raise HTTPException(409, "该结算单已关联退报款实收，不能删除")
    ledger.guard_delete(db, s, _admin)
    stored_paths = {item.path for item in s.attachments}
    if s.attachment_path:
        stored_paths.add(s.attachment_path)
    _log_operation(db, s, _admin, "delete", {"entity_code": s.entity_code, "amount_due": s.amount_due})
    db.delete(s)
    db.commit()
    for stored_path in stored_paths:
        attachment_service.delete_file(stored_path)


# --------------------------------------------------------------------------- #
# 多附件（结算单 / 开票申请 / 发票 / 其他）
# --------------------------------------------------------------------------- #
def _validate_filename(file: UploadFile) -> str:
    filename = (file.filename or "").strip() or "settlement"
    suffix = ("." + filename.rsplit(".", 1)[-1].lower()) if "." in filename else ""
    if suffix not in ALLOWED_SUFFIXES:
        raise HTTPException(status_code=400, detail="仅支持 PDF / JPG / PNG / XLS / XLSX")
    return filename


async def _store_attachment(
    *,
    settlement: ChannelSettlement,
    category: SettlementAttachmentCategory,
    file: UploadFile,
    admin: User,
    db: Session,
    is_primary: bool = False,
) -> None:
    filename = _validate_filename(file)
    if category == SettlementAttachmentCategory.invoice:
        ledger.guard_invoice_upload(settlement)
    content = await read_upload(file, label="附件")
    digest = attachment_service.sha256_hex(content)
    duplicate = db.query(SettlementAttachment).filter(
        SettlementAttachment.settlement_id == settlement.id,
        SettlementAttachment.sha256 == digest,
    ).first()
    if duplicate is not None:
        raise HTTPException(status_code=409, detail=f"附件 {filename} 已上传")
    stored_path = attachment_service.store_file(ATTACHMENT_CATEGORY, filename, content)
    if is_primary and category != SettlementAttachmentCategory.settlement_sheet:
        attachment_service.delete_file(stored_path)
        raise HTTPException(status_code=400, detail="只有结算单附件可设为主结算单")
    try:
        if is_primary:
            db.query(SettlementAttachment).filter(
                SettlementAttachment.settlement_id == settlement.id,
                SettlementAttachment.is_primary.is_(True),
            ).update({"is_primary": False}, synchronize_session=False)
            _clear_settlement_recognition(settlement)
        attachment = SettlementAttachment(
            settlement_id=settlement.id,
            category=category,
            filename=filename,
            path=stored_path,
            content_type=file.content_type,
            file_size=len(content),
            sha256=digest,
            is_primary=is_primary,
            created_by=admin.id,
        )
        db.add(attachment)
        if category == SettlementAttachmentCategory.invoice:
            settlement.invoice_received = True
            settlement.invoice_status = SettlementInvoiceStatus.issued
            _sync_legacy_status(settlement)
        if is_primary and filename.lower().endswith(".xlsx"):
            parsed = parse_settlement_excel(content, filename)
            attachment.recognized = bool(parsed["recognized"])
            attachment.recognition_parser_version = parsed["parser_version"]
            attachment.recognition_result = audit_result(parsed)
            settlement.recognition_source_filename = filename
            settlement.recognition_parser_version = parsed["parser_version"]
            settlement.recognition_result = audit_result(parsed)
        _log_operation(db, settlement, admin, "attachment_upload", {
            "filename": filename,
            "category": category.value,
            "is_primary": is_primary,
        })
        db.commit()
    except Exception:
        with suppress(Exception):
            db.rollback()
        attachment_service.delete_file(stored_path)
        raise
    db.refresh(settlement)


def _get_attachment_or_404(
    db: Session,
    settlement_id: int,
    attachment_id: int,
) -> SettlementAttachment:
    attachment = db.query(SettlementAttachment).filter(
        SettlementAttachment.id == attachment_id,
        SettlementAttachment.settlement_id == settlement_id,
    ).first()
    if attachment is None:
        raise HTTPException(status_code=404, detail="结算附件不存在")
    return attachment


def _reset_invoice_status_if_empty(db: Session, settlement: ChannelSettlement) -> None:
    invoice_count = db.query(SettlementAttachment).filter(
        SettlementAttachment.settlement_id == settlement.id,
        SettlementAttachment.category == SettlementAttachmentCategory.invoice,
    ).count()
    if invoice_count:
        return
    settlement.invoice_received = False
    settlement.invoice_status = SettlementInvoiceStatus.unissued
    _sync_legacy_status(settlement)


@router.post("/{settlement_id}/attachments", response_model=SettlementOut)
async def upload_typed_attachment(
    settlement_id: int,
    category: SettlementAttachmentCategory = SettlementAttachmentCategory.other,
    is_primary: bool = False,
    file: UploadFile = File(...),
    db: Session = Depends(get_db, use_cache=False),
    admin: User = Depends(require_admin),
):
    s = _get_or_404(db, settlement_id, lock=True)
    await _store_attachment(
        settlement=s, category=category, file=file, admin=admin, db=db,
        is_primary=is_primary,
    )
    return _to_out(s)


@router.get("/{settlement_id}/attachments/{attachment_id}")
def download_typed_attachment(
    settlement_id: int,
    attachment_id: int,
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    _get_or_404(db, settlement_id)
    attachment = _get_attachment_or_404(db, settlement_id, attachment_id)
    try:
        path = attachment_service.resolve_path(attachment.path)
    except ValueError:
        raise HTTPException(status_code=404, detail="附件路径无效")
    if not path.exists():
        raise HTTPException(status_code=404, detail="附件文件丢失")
    return FileResponse(path, filename=attachment.filename)


@router.delete("/{settlement_id}/attachments/{attachment_id}", response_model=SettlementOut)
def delete_typed_attachment(
    settlement_id: int,
    attachment_id: int,
    db: Session = Depends(get_db, use_cache=False),
    admin: User = Depends(require_admin),
):
    s = _get_or_404(db, settlement_id, lock=True)
    ledger.guard_attachment(db, settlement_id, attachment_id)
    attachment = _get_attachment_or_404(db, settlement_id, attachment_id)
    old_path = attachment.path
    was_primary = attachment.is_primary
    db.delete(attachment)
    db.flush()
    if attachment.category == SettlementAttachmentCategory.invoice:
        _reset_invoice_status_if_empty(db, s)
    if was_primary:
        _clear_settlement_recognition(s)
    _log_operation(db, s, admin, "attachment_delete", {
        "filename": attachment.filename,
        "category": attachment.category.value,
    })
    db.commit()
    db.refresh(s)
    attachment_service.delete_file(old_path)
    return _to_out(s)


@router.put("/{settlement_id}/attachments/{attachment_id}", response_model=SettlementOut)
def update_typed_attachment(
    settlement_id: int,
    attachment_id: int,
    category: Optional[SettlementAttachmentCategory] = None,
    is_primary: Optional[bool] = None,
    db: Session = Depends(get_db, use_cache=False),
    admin: User = Depends(require_admin),
):
    s = _get_or_404(db, settlement_id, lock=True)
    ledger.guard_attachment(db, settlement_id, attachment_id)
    attachment = _get_attachment_or_404(db, settlement_id, attachment_id)
    old_category = attachment.category
    new_category = category or old_category
    if new_category == SettlementAttachmentCategory.invoice and old_category != new_category:
        ledger.guard_invoice_upload(s)
    if is_primary is True and new_category != SettlementAttachmentCategory.settlement_sheet:
        raise HTTPException(status_code=400, detail="只有结算单附件可设为主结算单")
    attachment.category = new_category
    if new_category != SettlementAttachmentCategory.settlement_sheet:
        attachment.is_primary = False
    if is_primary is not None and new_category == SettlementAttachmentCategory.settlement_sheet:
        if is_primary:
            db.query(SettlementAttachment).filter(
                SettlementAttachment.settlement_id == s.id,
                SettlementAttachment.id != attachment.id,
            ).update({"is_primary": False}, synchronize_session=False)
        attachment.is_primary = is_primary

    if old_category == SettlementAttachmentCategory.settlement_sheet and new_category != old_category:
        attachment.recognized = None
        attachment.recognition_parser_version = None
        attachment.recognition_result = None
        if s.recognition_source_filename == attachment.filename:
            _clear_settlement_recognition(s)

    if new_category == SettlementAttachmentCategory.invoice:
        s.invoice_received = True
        s.invoice_status = SettlementInvoiceStatus.issued
        _sync_legacy_status(s)
    if old_category == SettlementAttachmentCategory.invoice and new_category != old_category:
        db.flush()
        _reset_invoice_status_if_empty(db, s)

    if attachment.is_primary:
        _clear_settlement_recognition(s)
    if attachment.is_primary and attachment.filename.lower().endswith(".xlsx"):
        try:
            path = attachment_service.resolve_path(attachment.path)
            parsed = parse_settlement_excel(path.read_bytes(), attachment.filename)
            attachment.recognized = bool(parsed["recognized"])
            attachment.recognition_parser_version = parsed["parser_version"]
            attachment.recognition_result = audit_result(parsed)
            s.recognition_source_filename = attachment.filename
            s.recognition_parser_version = parsed["parser_version"]
            s.recognition_result = audit_result(parsed)
        except (OSError, ValueError):
            attachment.recognized = False

    _log_operation(db, s, admin, "attachment_update", {
        "filename": attachment.filename,
        "category": new_category.value,
        "is_primary": attachment.is_primary,
    })
    db.commit()
    db.refresh(s)
    return _to_out(s)


@router.post("/{settlement_id}/invoice", response_model=SettlementOut)
def register_settlement_invoice(
    settlement_id: int,
    data: SettlementInvoiceRegister,
    db: Session = Depends(get_db, use_cache=False),
    admin: User = Depends(require_admin),
) -> SettlementOut:
    """兼容已上传发票的旧客户端，复用逐笔登记规则。"""
    settlement = _get_or_404(db, settlement_id, lock=True)
    ledger.register(db, settlement, data, admin)
    return _to_out(settlement)


@router.post("/{settlement_id}/payment", response_model=SettlementOut)
def register_settlement_payment(
    settlement_id: int,
    data: SettlementPaymentRegister,
    db: Session = Depends(get_db, use_cache=False),
    admin: User = Depends(require_admin),
) -> SettlementOut:
    """旧版 JSON 收付款入口，同样生成独立流水。"""
    settlement = _get_or_404(db, settlement_id, lock=True)
    ledger.register(db, settlement, data, admin)
    return _to_out(settlement)


def _detail(db: Session, settlement: ChannelSettlement) -> SettlementDetailOut:
    source = settlement_source(db, settlement.id)
    return SettlementDetailOut(
        **_listed(settlement, *(source or (None, None))).model_dump(),
        ledger=ledger.entries(db, settlement.id),
        billing_batch_id=billing_batch_id(db, settlement.id),
    )


@router.get("/{settlement_id:int}", response_model=SettlementDetailOut)
def get_settlement(
    settlement_id: int, db: Session = Depends(get_db), _user: User = Depends(get_current_user),
) -> SettlementDetailOut:
    """返回原单、附件、来源批次和全部历史流水。"""
    return _detail(db, _get_or_404(db, settlement_id))


@router.post("/{settlement_id}/ledger/{kind}", response_model=SettlementDetailOut)
async def register_ledger_entry(
    settlement_id: int,
    kind: Literal["invoice", "payment"],
    payload_json: str = Form(...),
    file: UploadFile | None = File(None),
    db: Session = Depends(get_db, use_cache=False),
    admin: User = Depends(require_admin),
) -> SettlementDetailOut:
    """原子写入发票或收付款流水与文件；更正同时作废原记录。"""
    model = SettlementPaymentRegister if kind == "payment" else SettlementInvoiceRegister
    try:
        data = model.model_validate_json(payload_json)
    except ValueError as exc:
        raise HTTPException(422, "请核对金额精度、日期、编号及更正原因") from exc
    if not data.request_id:
        raise HTTPException(422, "请提供请求编号")
    voucher = None
    if file:
        filename = _validate_filename(file)
        content = await read_upload(file, label="票款凭证")
        voucher = ledger.Voucher(filename, file.content_type, content, attachment_service.sha256_hex(content))
    settlement = _get_or_404(db, settlement_id, lock=True)
    ledger.register(db, settlement, data, admin, voucher)
    return _detail(db, settlement)


@router.post("/{settlement_id}/ledger/{entry_id}/void", response_model=SettlementDetailOut)
def void_ledger_entry(
    settlement_id: int, entry_id: int, data: SettlementVoid,
    db: Session = Depends(get_db, use_cache=False), admin: User = Depends(require_admin),
) -> SettlementDetailOut:
    """作废指定流水，保留原凭证与原因，重算单据状态。"""
    settlement = _get_or_404(db, settlement_id, lock=True)
    ledger.void_entry(db, settlement, entry_id, data.reason, admin)
    return _detail(db, settlement)


@router.get("/{settlement_id}/history", response_model=List[SettlementHistoryOut])
def settlement_history(
    settlement_id: int,
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    _get_or_404(db, settlement_id)
    return db.query(OperationLog).filter(
        OperationLog.table_name == "channel_settlements",
        OperationLog.record_id == settlement_id,
    ).order_by(OperationLog.created_at.desc(), OperationLog.id.desc()).all()


# 旧单附件接口保留一版，便于历史前端平滑升级。
@router.post("/{settlement_id}/attachment", response_model=SettlementOut)
async def upload_attachment(
    settlement_id: int,
    file: UploadFile = File(...),
    db: Session = Depends(get_db, use_cache=False),
    admin: User = Depends(require_admin),
):
    s = _get_or_404(db, settlement_id, lock=True)
    await _store_attachment(
        settlement=s,
        category=SettlementAttachmentCategory.other,
        file=file,
        admin=admin,
        db=db,
        is_primary=False,
    )
    return _to_out(s)


@router.get("/{settlement_id}/attachment")
def download_attachment(
    settlement_id: int,
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    s = _get_or_404(db, settlement_id)
    if s.attachments:
        attachment = s.attachments[-1]
        path_value, filename = attachment.path, attachment.filename
    elif s.attachment_path:
        path_value = s.attachment_path
        filename = s.attachment_filename or "settlement"
    else:
        raise HTTPException(status_code=404, detail="该结算记录没有附件")
    try:
        path = attachment_service.resolve_path(path_value)
    except ValueError:
        raise HTTPException(status_code=404, detail="附件路径无效")
    if not path.exists():
        raise HTTPException(status_code=404, detail="附件文件丢失")
    return FileResponse(path, filename=filename)


@router.delete("/{settlement_id}/attachment", response_model=SettlementOut)
def delete_attachment(
    settlement_id: int,
    db: Session = Depends(get_db, use_cache=False),
    admin: User = Depends(require_admin),
):
    s = _get_or_404(db, settlement_id, lock=True)
    ledger.guard_attachment(db, settlement_id)
    paths = {item.path for item in s.attachments}
    if s.attachment_path:
        paths.add(s.attachment_path)
    for item in list(s.attachments):
        db.delete(item)
    s.attachment_path = None
    s.attachment_filename = None
    db.flush()
    _reset_invoice_status_if_empty(db, s)
    _log_operation(db, s, admin, "attachment_delete_all", {"count": len(paths)})
    db.commit()
    db.refresh(s)
    for path in paths:
        attachment_service.delete_file(path)
    return _to_out(s)
