"""订单发票 REST API（财务 · 发票登记 / 退款冲红）。

挂在 ``/api/invoices``（auth 在 main.py include 时统一注入）。读对所有登录用户开放；
增 / 改 / 删为敏感写操作，要求 ``require_admin``。工作台聚合逻辑在 ``finance_service``。

* ``GET  /api/invoices/orders`` —— 以订单为中心的发票工作台（待开票 / 已开票 / 需冲红）
* ``POST /api/invoices``        —— 登记一条发票（正票 / 红冲）
* ``PUT  /api/invoices/{id}``   —— 修改发票登记
* ``DELETE /api/invoices/{id}`` —— 删除发票登记
* ``POST /api/invoices/{id}/attachment`` —— 上传 / 替换电子发票（选填）
* ``GET  /api/invoices/{id}/attachment`` —— 预览 / 下载电子发票
* ``DELETE /api/invoices/{id}/attachment`` —— 删除电子发票附件
"""

import mimetypes
from contextlib import suppress
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.auth import get_current_user, require_admin
from app.database import get_db
from app.models import Invoice, InvoiceType, Order, User
from app.schemas.financial_entity import EntityFilter
from app.schemas.finance import (
    InvoiceCreate,
    InvoiceOrdersOut,
    InvoiceOut,
    InvoiceUpdate,
)
from app.services import finance_service
from app.services import attachment_service
from app.services.operation_log_service import record_operation
from app.upload import read_upload

router = APIRouter(prefix="/api/invoices", tags=["invoices"])

ATTACHMENT_CATEGORY = "invoices"
ALLOWED_SUFFIXES = {".pdf", ".jpg", ".jpeg", ".png"}


def _get_or_404(db: Session, invoice_id: int) -> Invoice:
    invoice = db.query(Invoice).filter(Invoice.id == invoice_id).first()
    if invoice is None:
        raise HTTPException(status_code=404, detail=f"发票 {invoice_id} 不存在")
    return invoice


def _locked_invoice(db: Session, invoice_id: int) -> tuple[Order, Invoice]:
    """按订单、发票顺序加锁。普通读只定位订单号，校验和更新均用锁内当前值。"""
    order_id = db.query(Invoice.order_id).filter(Invoice.id == invoice_id).scalar()
    order = db.query(Order).filter(Order.id == order_id).populate_existing().with_for_update().first()
    invoice = db.query(Invoice).filter(
        Invoice.id == invoice_id, Invoice.order_id == order_id,
    ).populate_existing().with_for_update().first()
    if order is None or invoice is None:
        raise HTTPException(404, f"发票 {invoice_id} 不存在")
    return order, invoice


def _snapshot(invoice: Invoice) -> dict:
    return {
        "invoice_type": invoice.invoice_type.value, "invoice_no": invoice.invoice_no,
        "amount": str(invoice.amount) if invoice.amount is not None else None,
        "issued_date": invoice.issued_date, "has_attachment": invoice.has_attachment,
    }


def _audit(
    db: Session, admin: User, order: Order, invoice: Invoice, action: str,
    *, before: dict | None = None, **changes: object,
) -> None:
    record_operation(
        db, table_name="invoices", record_id=invoice.id, record_name=order.order_code,
        user=admin, action=f"order_invoice_{action}",
        changes={
            "order_id": order.id, "entity_code": order.entity_code, "before": before,
            "after": None if action == "delete" else _snapshot(invoice), **changes,
        },
    )


def _validate_normal_amount(
    db: Session,
    order: Order,
    amount: Optional[Decimal],
    *,
    exclude_invoice_id: Optional[int] = None,
) -> None:
    """正票可分次登记，但累计金额不能超过扣减退款后的有效上限。"""
    if not order.entity_code:
        raise HTTPException(422, "开票前请管理员在订单详情确认我方主体")
    if amount is None or amount <= 0:
        raise HTTPException(status_code=400, detail="开票金额必须大于 0")

    invoiceable = finance_service.invoiceable_amount(order)
    if invoiceable == 0:
        raise HTTPException(status_code=400, detail="该订单的可开正票额度为零，不能登记正票")

    query = db.query(Invoice).filter(
        Invoice.order_id == order.id,
        Invoice.invoice_type == InvoiceType.normal,
    )
    if exclude_invoice_id is not None:
        query = query.filter(Invoice.id != exclude_invoice_id)
    # MySQL REPEATABLE READ 中，先前的普通查询可能已固定旧快照。
    existing = query.populate_existing().with_for_update().all()
    if any(invoice.amount is None for invoice in existing):
        raise HTTPException(
            status_code=400,
            detail="该订单已有未填写金额的正票，请先删除或补全原记录",
        )

    already_invoiced = sum((invoice.amount or Decimal("0") for invoice in existing), Decimal("0"))
    remaining = max(invoiceable - already_invoiced, Decimal("0.00"))
    if remaining == 0:
        raise HTTPException(status_code=400, detail="该订单已足额开票，不能继续登记正票")
    if amount > remaining:
        raise HTTPException(
            status_code=400,
            detail=f"开票金额超过待开金额 ¥{remaining:.2f}",
        )


@router.get("/orders", response_model=InvoiceOrdersOut)
def invoice_orders(
    entity_code: EntityFilter | None = None,
    status: Optional[str] = None,
    q: Optional[str] = None,
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    """发票工作台：需开票 / 已登记发票的订单 + 每单发票 + 派生状态。

    ``status`` ∈ {pending, issued, needs_red_reversal} 过滤；``q`` 模糊匹配 订单号 / 付款方。
    """
    return finance_service.list_invoice_orders(db, status=status, q=q, entity_code=entity_code)


@router.post("", response_model=InvoiceOut, status_code=201)
def create_invoice(
    data: InvoiceCreate,
    db: Session = Depends(get_db, use_cache=False),
    admin: User = Depends(require_admin),
) -> Invoice:
    """当前读复核可开额度，登记正票或红冲，并保存操作审计。"""
    # 锁订单行，避免两个并发请求同时按相同的待开金额通过校验。
    order = db.query(Order).filter(Order.id == data.order_id).populate_existing().with_for_update().first()
    if order is None:
        raise HTTPException(status_code=400, detail=f"订单 {data.order_id} 不存在")
    if data.invoice_type == InvoiceType.normal:
        _validate_normal_amount(db, order, data.amount)
    invoice = Invoice(**data.model_dump(), created_by=admin.id)
    db.add(invoice)
    db.flush()
    _audit(db, admin, order, invoice, "create")
    db.commit()
    db.refresh(invoice)
    return invoice


@router.put("/{invoice_id}", response_model=InvoiceOut)
def update_invoice(
    invoice_id: int,
    data: InvoiceUpdate,
    db: Session = Depends(get_db, use_cache=False),
    _admin: User = Depends(require_admin),
) -> Invoice:
    """在订单锁内复核本次修改并保留原发票信息。"""
    order, invoice = _locked_invoice(db, invoice_id)
    before = _snapshot(invoice)
    updates = data.model_dump(exclude_unset=True)
    next_type = updates.get("invoice_type", invoice.invoice_type)
    if next_type is None:
        raise HTTPException(422, "发票类型不能为空")
    next_amount = updates.get("amount", invoice.amount)
    if next_type == InvoiceType.normal:
        _validate_normal_amount(db, order, next_amount, exclude_invoice_id=invoice.id)
    for field, value in updates.items():
        setattr(invoice, field, value)
    _audit(db, _admin, order, invoice, "update", before=before, fields=sorted(updates))
    db.commit()
    db.refresh(invoice)
    return invoice


@router.delete("/{invoice_id}", status_code=204)
def delete_invoice(
    invoice_id: int,
    db: Session = Depends(get_db, use_cache=False),
    _admin: User = Depends(require_admin),
) -> None:
    """删除发票登记，审计与删除同时提交。"""
    order, invoice = _locked_invoice(db, invoice_id)
    stored_path = invoice.attachment_path
    _audit(db, _admin, order, invoice, "delete", before=_snapshot(invoice))
    db.delete(invoice)
    db.commit()
    attachment_service.delete_file(stored_path)


# --------------------------------------------------------------------------- #
# 电子发票附件（选填）
# --------------------------------------------------------------------------- #
@router.post("/{invoice_id}/attachment", response_model=InvoiceOut)
async def upload_attachment(
    invoice_id: int,
    file: UploadFile = File(...),
    db: Session = Depends(get_db, use_cache=False),
    _admin: User = Depends(require_admin),
) -> Invoice:
    """上传或替换电子发票，记录文件摘要；提交失败清理本次文件。"""
    filename = (file.filename or "").strip() or "invoice"
    suffix = ("." + filename.rsplit(".", 1)[-1].lower()) if "." in filename else ""
    if suffix not in ALLOWED_SUFFIXES:
        raise HTTPException(status_code=400, detail="仅支持 PDF / JPG / PNG")

    content = await read_upload(file, label="电子发票")
    order, invoice = _locked_invoice(db, invoice_id)
    before = _snapshot(invoice)
    old_path = invoice.attachment_path
    stored_path = attachment_service.store_file(ATTACHMENT_CATEGORY, filename, content)
    invoice.attachment_path = stored_path
    invoice.attachment_filename = filename
    try:
        _audit(db, _admin, order, invoice, "attachment_upload", before=before,
               sha256=attachment_service.sha256_hex(content))
        db.commit()
    except Exception:
        with suppress(Exception):
            db.rollback()
        attachment_service.delete_file(stored_path)
        raise
    db.refresh(invoice)
    if old_path and old_path != stored_path:
        attachment_service.delete_file(old_path)
    return invoice


@router.get("/{invoice_id}/attachment")
def download_attachment(
    invoice_id: int,
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    invoice = _get_or_404(db, invoice_id)
    if not invoice.attachment_path:
        raise HTTPException(status_code=404, detail="该发票记录没有电子发票附件")
    try:
        path = attachment_service.resolve_path(invoice.attachment_path)
    except ValueError:
        raise HTTPException(status_code=404, detail="附件路径无效")
    if not path.exists():
        raise HTTPException(status_code=404, detail="电子发票文件丢失")
    filename = invoice.attachment_filename or path.name
    media_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    return FileResponse(
        path,
        filename=filename,
        media_type=media_type,
        content_disposition_type="inline",
    )


@router.delete("/{invoice_id}/attachment", response_model=InvoiceOut)
def delete_attachment(
    invoice_id: int,
    db: Session = Depends(get_db, use_cache=False),
    _admin: User = Depends(require_admin),
) -> Invoice:
    """移除电子附件，凭证变更与操作日志原子保存。"""
    order, invoice = _locked_invoice(db, invoice_id)
    before = _snapshot(invoice)
    old_path = invoice.attachment_path
    invoice.attachment_path = None
    invoice.attachment_filename = None
    _audit(db, _admin, order, invoice, "attachment_delete", before=before)
    db.commit()
    db.refresh(invoice)
    attachment_service.delete_file(old_path)
    return invoice
