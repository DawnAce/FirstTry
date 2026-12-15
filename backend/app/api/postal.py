"""邮局投递 REST API（导入 + 投递明细 + 工单）。

挂 ``/api/postal``（auth 在 main.py include 时统一注入）。读对所有登录用户开放；
写（导入提交 / 新增 / 编辑 / 删除）要求 ``require_admin``。
"""

from typing import List, Optional

from app.services.order_source_identity import canonical_platform

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from sqlalchemy.orm import Session

from app.auth import get_current_user, require_admin
from app.database import get_db
from app.models import Order, Partner, PostalComplaintStatus, PostalDelivery, User
from app.upload import read_upload
from app.schemas.postal import (
    AddressChangeCreateIn,
    AddressAllocationResolveIn,
    AddressAllocationStartDateIn,
    AddressChangeListOut,
    AddressChangeOut,
    AddressChangeUpdateIn,
    ComplaintCreateIn,
    ComplaintDetailOut,
    ComplaintListOut,
    ComplaintMakeupCreateIn,
    ComplaintMakeupListOut,
    ComplaintMakeupShipIn,
    ComplaintMakeupTaskOut,
    ComplaintOut,
    ComplaintUpdateIn,
    DeliveryCreateIn,
    DeliveryListOut,
    DeliveryOut,
    DeliveryUpdateIn,
    FollowUpCreateIn,
    FollowUpListOut,
    FollowUpOut,
    FollowUpUpdateIn,
    HandlingCreateIn,
    HandlingRecordOut,
    PostalCommitIn,
    PostalDeliveryReplaceIn,
    PostalDeliveryReplaceOut,
    PostalExactLinkOut,
    PostalRenewalGenerateIn,
    PostalRenewalGenerateOut,
    PostalRenewalListOut,
    PostalRenewalSummary,
    PostalSlotStatus,
    TicketListOut,
    TicketOut,
    TicketDetailOut,
    TicketRecordOut,
    TicketWriteIn,
)
from app.services import postal_address_change_import_service as addr_import_svc
from app.services import postal_change_service as change_svc
from app.services import postal_complaint_import_service as complaint_import_svc
from app.services import postal_complaint_service as complaint_svc
from app.services import postal_complaint_makeup_service as makeup_svc
from app.services import postal_delivery_import_service as import_svc
from app.services import postal_delivery_service as delivery_svc
from app.services import postal_follow_up_import_service as follow_import_svc
from app.services import postal_renewal_service as renewal_svc
from app.services import postal_ticket_service as ticket_svc

router = APIRouter(prefix="/api/postal", tags=["postal"])


# --- 邮局工单（投诉 / 改地址 / 回访 统一列表） --------------------------------

@router.get("/tickets", response_model=TicketListOut)
def list_tickets(
    type: Optional[str] = None,
    year: Optional[int] = None,
    status: Optional[str] = None,
    applied: Optional[bool] = None,
    recipient_pending: Optional[bool] = None,
    postal_delivery_id: Optional[int] = None,
    order_id: Optional[int] = None,
    search: Optional[str] = None,
    page: int = 1,
    page_size: int = 50,
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    if type is not None and type not in ticket_svc.TICKET_TYPES:
        raise HTTPException(status_code=400, detail=f"未知工单类型：{type}")
    rows, total, summary = ticket_svc.list_tickets(
        db, type=type, year=year, status=status, applied=applied,
        recipient_pending=recipient_pending,
        postal_delivery_id=postal_delivery_id, order_id=order_id,
        search=search, page=page, page_size=page_size,
    )
    return TicketListOut(rows=[TicketOut(**r) for r in rows], total=total, summary=summary)


def _partner_name(db: Session, partner_id) -> Optional[str]:
    if not partner_id:
        return None
    return db.query(Partner.name).filter(Partner.id == partner_id).scalar()


def _delivery_out(db: Session, rec) -> DeliveryOut:
    out = DeliveryOut.model_validate(rec)
    out.recipient_name, out.recipient_phone, out.recipient_address, out.recipient_postal_code = (
        delivery_svc.delivery_recipients(db, [rec])[rec.id]
    )
    out.distribution_unit_name = _partner_name(db, rec.distribution_unit_id)
    out.order_code = db.query(Order.order_code).filter(Order.id == rec.order_id).scalar() if rec.order_id else None
    out.link_status, out.link_message, _, _, _ = renewal_svc.diagnose_exact_delivery_link(db, rec)
    return out


def _complaint_out(db: Session, rec) -> ComplaintOut:
    out = ComplaintOut.model_validate(rec)
    out.routed_unit_name = _partner_name(db, rec.routed_unit_id)
    platform = (
        db.query(Order.source_platform).filter(Order.id == rec.order_id).scalar()
        if rec.order_id else None
    )
    if not platform and rec.postal_delivery_id:
        platform = db.query(PostalDelivery.source_channel).filter(
            PostalDelivery.id == rec.postal_delivery_id
        ).scalar()
    out.source_platform = canonical_platform(platform)
    return out


def _handling_out(db: Session, handlings) -> List[HandlingRecordOut]:
    uids = {h.handled_by for h in handlings if h.handled_by}
    names = (
        {uid: n for uid, n in db.query(User.id, User.username).filter(User.id.in_(uids)).all()}
        if uids else {}
    )
    out = []
    for h in handlings:
        o = HandlingRecordOut.model_validate(h)
        o.handled_by_name = names.get(h.handled_by)
        out.append(o)
    return out


def _complaint_detail(db: Session, complaint_id: int) -> ComplaintDetailOut:
    rec, handlings = complaint_svc.get_complaint_detail(db, complaint_id)
    return ComplaintDetailOut(
        complaint=_complaint_out(db, rec),
        handlings=_handling_out(db, handlings),
    )


def _ticket_record_out(db: Session, rec):
    type_value = rec.type.value if hasattr(rec.type, "value") else str(rec.type)
    if type_value == "complaint":
        out = _complaint_out(db, rec)
    elif type_value == "address":
        out = AddressChangeOut.model_validate(rec)
    else:
        out = FollowUpOut.model_validate(rec)
    return {"type": type_value, **out.model_dump()}


# --- 邮局工单统一导入 / 详情 / 写入 ----------------------------------------

@router.post("/tickets/import/{ticket_type}/preview")
async def ticket_import_preview(
    ticket_type: str,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    if ticket_type not in ticket_svc.TICKET_TYPES:
        raise HTTPException(status_code=400, detail=f"未知工单类型：{ticket_type}")
    content = await read_upload(file)
    services = {
        "complaint": complaint_import_svc,
        "address": addr_import_svc,
        "follow": follow_import_svc,
    }
    out, _ = services[ticket_type].preview_import(db, content)
    return out


@router.post("/tickets/import/{ticket_type}/commit")
def ticket_import_commit(
    ticket_type: str,
    body: PostalCommitIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    if ticket_type not in ticket_svc.TICKET_TYPES:
        raise HTTPException(status_code=400, detail=f"未知工单类型：{ticket_type}")
    services = {
        "complaint": complaint_import_svc,
        "address": addr_import_svc,
        "follow": follow_import_svc,
    }
    return services[ticket_type].commit_import(
        db, body.session_id, operator_id=getattr(user, "id", None)
    )


@router.post("/tickets", response_model=TicketRecordOut, status_code=201)
def create_ticket(
    body: TicketWriteIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    ticket_type = body.type
    payload = body.model_dump(exclude={"type"})
    if ticket_type == "complaint":
        rec = complaint_svc.create_complaint(
            db, payload, operator_id=getattr(user, "id", None)
        )
    elif ticket_type == "address":
        rec = change_svc.create_address_change(
            db, payload, operator_id=getattr(user, "id", None)
        )
    else:
        rec = change_svc.create_follow_up(
            db, payload, operator_id=getattr(user, "id", None)
        )
    return _ticket_record_out(db, rec)


@router.get("/tickets/{ticket_id}", response_model=TicketDetailOut)
def get_ticket_detail(
    ticket_id: int,
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    rec = ticket_svc.get_ticket(db, ticket_id)
    type_value = rec.type.value if hasattr(rec.type, "value") else str(rec.type)
    if type_value == "complaint":
        detail = _complaint_detail(db, ticket_id)
        return {"type": "complaint", **detail.model_dump()}
    return _ticket_record_out(db, rec)


@router.put("/tickets/{ticket_id}", response_model=TicketRecordOut)
def update_ticket(
    ticket_id: int,
    body: TicketWriteIn,
    db: Session = Depends(get_db),
    _user: User = Depends(require_admin),
):
    rec = ticket_svc.get_ticket(db, ticket_id)
    type_value = rec.type.value if hasattr(rec.type, "value") else str(rec.type)
    if body.type != type_value:
        raise HTTPException(status_code=409, detail="不能修改工单类型")
    patch = body.model_dump(exclude={"type"}, exclude_unset=True)
    if type_value == "complaint":
        rec = complaint_svc.update_complaint(db, ticket_id, patch)
    elif type_value == "address":
        rec = change_svc.update_address_change(db, ticket_id, patch)
    else:
        rec = change_svc.update_follow_up(db, ticket_id, patch)
    return _ticket_record_out(db, rec)


@router.delete("/tickets/{ticket_id}", status_code=204)
def delete_ticket(
    ticket_id: int,
    db: Session = Depends(get_db),
    _user: User = Depends(require_admin),
):
    rec = ticket_svc.get_ticket(db, ticket_id)
    type_value = rec.type.value if hasattr(rec.type, "value") else str(rec.type)
    if type_value == "complaint":
        complaint_svc.delete_complaint(db, ticket_id)
    elif type_value == "address":
        change_svc.delete_address_change(db, ticket_id)
    else:
        change_svc.delete_follow_up(db, ticket_id)


@router.post("/tickets/{ticket_id}/apply", response_model=AddressChangeOut)
def apply_ticket_address(
    ticket_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    rec = ticket_svc.get_ticket(db, ticket_id)
    type_value = rec.type.value if hasattr(rec.type, "value") else str(rec.type)
    if type_value != "address":
        raise HTTPException(status_code=409, detail="只有信息变更工单可以应用变更")
    return change_svc.apply_address_change(
        db, ticket_id, operator_id=getattr(user, "id", None)
    )


@router.post(
    "/tickets/{ticket_id}/handlings",
    response_model=ComplaintDetailOut,
    status_code=201,
)
def add_ticket_handling(
    ticket_id: int,
    body: HandlingCreateIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    rec = ticket_svc.get_ticket(db, ticket_id)
    type_value = rec.type.value if hasattr(rec.type, "value") else str(rec.type)
    if type_value != "complaint":
        raise HTTPException(status_code=409, detail="只有投诉工单可以登记处理")
    complaint_svc.add_handling(
        db,
        ticket_id,
        action=body.action,
        follow_result=body.follow_result,
        result_status=body.result_status,
        operator_id=getattr(user, "id", None),
    )
    return _complaint_detail(db, ticket_id)


@router.delete(
    "/tickets/{ticket_id}/handlings/{handling_id}",
    response_model=ComplaintDetailOut,
)
def delete_ticket_handling(
    ticket_id: int,
    handling_id: int,
    db: Session = Depends(get_db),
    _user: User = Depends(require_admin),
):
    complaint_svc.delete_handling(db, ticket_id, handling_id)
    return _complaint_detail(db, ticket_id)


# --- 投诉补发任务：同一任务同步显示于邮局工单、订单和 ZTO-MF -----------------

@router.get("/makeups", response_model=ComplaintMakeupListOut)
def list_makeups(
    order_id: Optional[int] = None,
    complaint_id: Optional[int] = None,
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    rows = makeup_svc.list_makeups(db, order_id=order_id, complaint_id=complaint_id)
    return ComplaintMakeupListOut(rows=rows, total=len(rows))


@router.get("/tickets/{ticket_id}/makeups", response_model=ComplaintMakeupListOut)
def list_ticket_makeups(
    ticket_id: int,
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    rec = ticket_svc.get_ticket(db, ticket_id)
    type_value = rec.type.value if hasattr(rec.type, "value") else str(rec.type)
    if type_value != "complaint":
        raise HTTPException(status_code=409, detail="只有投诉工单可以查询补发任务")
    rows = makeup_svc.list_makeups(db, complaint_id=ticket_id)
    return ComplaintMakeupListOut(rows=rows, total=len(rows))


@router.post("/tickets/{ticket_id}/makeups", response_model=ComplaintMakeupTaskOut, status_code=201)
def create_ticket_makeup(
    ticket_id: int,
    body: ComplaintMakeupCreateIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    return makeup_svc.create_makeup(
        db,
        ticket_id,
        body.model_dump(),
        operator_id=getattr(user, "id", None),
    )


@router.post("/makeups/{task_id}/ship", response_model=ComplaintMakeupTaskOut)
def ship_makeup(
    task_id: int,
    body: ComplaintMakeupShipIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    return makeup_svc.ship_makeup(
        db,
        task_id,
        tracking_no=body.tracking_no,
        shipped_at=body.shipped_at,
        operator_id=getattr(user, "id", None),
    )


@router.post("/makeups/{task_id}/complete", response_model=ComplaintMakeupTaskOut)
def complete_makeup(
    task_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    return makeup_svc.complete_makeup(db, task_id, operator_id=getattr(user, "id", None))


@router.post("/makeups/{task_id}/cancel", response_model=ComplaintMakeupTaskOut)
def cancel_makeup(
    task_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    return makeup_svc.cancel_makeup(db, task_id, operator_id=getattr(user, "id", None))


# --- 导入 -------------------------------------------------------------------

@router.post("/import/preview")
async def import_preview(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    content = await read_upload(file)
    out, _ = import_svc.preview_import(db, content)
    return out


@router.post("/import/commit")
def import_commit(
    body: PostalCommitIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    return import_svc.commit_import(db, body.session_id, operator_id=getattr(user, "id", None))


# --- 投递明细（全部投递记录） -------------------------------------------------

@router.get("/deliveries", response_model=DeliveryListOut)
def list_deliveries(
    order_id: Optional[int] = None,
    year: Optional[int] = None,
    channel: Optional[str] = None,
    distribution_unit_id: Optional[int] = None,
    month: Optional[int] = None,
    status: Optional[str] = None,
    slot_status: Optional[PostalSlotStatus] = None,
    search: Optional[str] = None,
    page: int = 1,
    page_size: int = 50,
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    """List the postal ledger, optionally filtering by the fixed-slot state."""
    row_data, total, summary = delivery_svc.list_deliveries_with_summary(
        db, order_id=order_id, year=year, channel=channel, distribution_unit_id=distribution_unit_id,
        month=month, status=status, slot_status=slot_status, search=search, page=page, page_size=page_size,
    )
    rows = [row for row, _unit_name, _order_code in row_data]
    link_diagnostics = renewal_svc.diagnose_exact_delivery_links(db, rows)
    recipients = delivery_svc.delivery_recipients(db, rows)
    out = []
    for r, unit_name, order_code in row_data:
        o = DeliveryOut.model_validate(r)
        o.recipient_name, o.recipient_phone, o.recipient_address, o.recipient_postal_code = recipients[r.id]
        o.distribution_unit_name = unit_name
        o.order_code = order_code
        o.link_status, o.link_message = link_diagnostics[r.id]
        out.append(o)
    return DeliveryListOut(rows=out, total=total, summary=summary)


@router.get("/deliveries/{delivery_id}", response_model=DeliveryOut)
def get_delivery(
    delivery_id: int,
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    rec = db.query(PostalDelivery).filter(
        PostalDelivery.id == delivery_id,
        PostalDelivery.is_archived.is_(False),
    ).first()
    if rec is None:
        raise HTTPException(status_code=404, detail=f"投递记录 {delivery_id} 不存在")
    return _delivery_out(db, rec)


@router.post("/deliveries/link-exact", response_model=PostalExactLinkOut)
def link_exact_deliveries(
    db: Session = Depends(get_db),
    _user: User = Depends(require_admin),
):
    return renewal_svc.link_exact_deliveries(db)


@router.post("/deliveries/{delivery_id}/link-exact", response_model=DeliveryOut)
def link_exact_delivery(
    delivery_id: int,
    db: Session = Depends(get_db),
    _user: User = Depends(require_admin),
):
    rec = db.query(PostalDelivery).filter(
        PostalDelivery.id == delivery_id,
        PostalDelivery.is_archived.is_(False),
    ).first()
    if rec is None:
        raise HTTPException(status_code=404, detail=f"投递记录 {delivery_id} 不存在")
    renewal_svc.try_link_delivery_exact(db, rec)
    db.commit()
    db.refresh(rec)
    return _delivery_out(db, rec)


@router.post("/deliveries/{delivery_id}/mark-gift-kept", response_model=DeliveryOut)
def mark_gift_kept(
    delivery_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    """Let the original reader receive the remaining fixed postal slot as a gift."""
    return _delivery_out(db, delivery_svc.mark_gift_kept(db, delivery_id, user))


@router.post("/deliveries/{delivery_id}/replace", response_model=PostalDeliveryReplaceOut)
def replace_delivery(
    delivery_id: int,
    body: PostalDeliveryReplaceIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    """Transfer the slot and optionally register a separate formal subscription."""
    original, created = delivery_svc.replace_delivery(db, delivery_id, body, user)
    return {"original": _delivery_out(db, original), "created": [_delivery_out(db, row) for row in created]}


@router.get("/renewals", response_model=PostalRenewalListOut)
def list_renewals(
    target_month: str,
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    return renewal_svc.list_renewals(db, target_month)


@router.get("/renewals/summary", response_model=PostalRenewalSummary)
def renewal_summary(target_month: str, db: Session = Depends(get_db)):
    """订单工作台只需要应投缺口数量，沿用待续投的判定逻辑。"""
    return renewal_svc.list_renewals(db, target_month, summary_only=True)["summary"]


@router.post("/renewals/generate", response_model=PostalRenewalGenerateOut)
def generate_renewals(
    body: PostalRenewalGenerateIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    result = renewal_svc.generate_renewals(
        db,
        target_month=body.target_month,
        fulfillment_target_ids=body.fulfillment_target_ids,
        confirm_period_mismatch=body.confirm_period_mismatch,
        operator_id=getattr(user, "id", None),
    )
    result["created"] = [_delivery_out(db, delivery) for delivery in result["created"]]
    return result


@router.post("/deliveries", response_model=DeliveryOut, status_code=201)
def create_delivery(
    body: DeliveryCreateIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    rec = delivery_svc.create_delivery(db, body.model_dump(), operator_id=getattr(user, "id", None))
    return _delivery_out(db, rec)


@router.put("/deliveries/{delivery_id}", response_model=DeliveryOut)
def update_delivery(
    delivery_id: int,
    body: DeliveryUpdateIn,
    db: Session = Depends(get_db),
    _user: User = Depends(require_admin),
):
    rec = delivery_svc.update_delivery(db, delivery_id, body.model_dump(exclude_unset=True))
    return _delivery_out(db, rec)


@router.delete("/deliveries/{delivery_id}", status_code=204)
def delete_delivery(
    delivery_id: int,
    db: Session = Depends(get_db),
    _user: User = Depends(require_admin),
):
    delivery_svc.delete_delivery(db, delivery_id)


# --- 投诉工单 (P2) -----------------------------------------------------------

@router.get("/complaints", response_model=ComplaintListOut)
def list_complaints(
    year: Optional[int] = None,
    status: Optional[PostalComplaintStatus] = None,
    distribution_unit_id: Optional[int] = None,
    min_handling_count: Optional[int] = None,
    search: Optional[str] = None,
    page: int = 1,
    page_size: int = 50,
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    rows, total = complaint_svc.list_complaints(
        db, year=year, status=status.value if status else None,
        distribution_unit_id=distribution_unit_id,
        min_handling_count=min_handling_count, search=search, page=page, page_size=page_size,
    )
    ids = {r.routed_unit_id for r in rows if r.routed_unit_id}
    names = (
        {pid: n for pid, n in db.query(Partner.id, Partner.name).filter(Partner.id.in_(ids)).all()}
        if ids else {}
    )
    out = []
    for r in rows:
        o = ComplaintOut.model_validate(r)
        o.routed_unit_name = names.get(r.routed_unit_id)
        out.append(o)
    summary = complaint_svc.summarize_complaints(
        db, year=year, distribution_unit_id=distribution_unit_id,
        min_handling_count=min_handling_count, search=search,
    )
    return ComplaintListOut(rows=out, total=total, summary=summary)


@router.post("/complaints/import/preview")
async def complaint_import_preview(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    content = await read_upload(file)
    out, _ = complaint_import_svc.preview_import(db, content)
    return out


@router.post("/complaints/import/commit")
def complaint_import_commit(
    body: PostalCommitIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    return complaint_import_svc.commit_import(db, body.session_id, operator_id=getattr(user, "id", None))


@router.post("/complaints", response_model=ComplaintOut, status_code=201)
def create_complaint(
    body: ComplaintCreateIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    rec = complaint_svc.create_complaint(db, body.model_dump(), operator_id=getattr(user, "id", None))
    return _complaint_out(db, rec)


@router.get("/complaints/{complaint_id}", response_model=ComplaintDetailOut)
def get_complaint_detail(
    complaint_id: int,
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    return _complaint_detail(db, complaint_id)


@router.put("/complaints/{complaint_id}", response_model=ComplaintOut)
def update_complaint(
    complaint_id: int,
    body: ComplaintUpdateIn,
    db: Session = Depends(get_db),
    _user: User = Depends(require_admin),
):
    rec = complaint_svc.update_complaint(db, complaint_id, body.model_dump(exclude_unset=True))
    return _complaint_out(db, rec)


@router.delete("/complaints/{complaint_id}", status_code=204)
def delete_complaint(
    complaint_id: int,
    db: Session = Depends(get_db),
    _user: User = Depends(require_admin),
):
    complaint_svc.delete_complaint(db, complaint_id)


@router.post("/complaints/{complaint_id}/handlings", response_model=ComplaintDetailOut, status_code=201)
def add_complaint_handling(
    complaint_id: int,
    body: HandlingCreateIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    complaint_svc.add_handling(
        db, complaint_id,
        action=body.action,
        follow_result=body.follow_result,
        result_status=body.result_status,
        operator_id=getattr(user, "id", None),
    )
    return _complaint_detail(db, complaint_id)


@router.delete("/complaints/{complaint_id}/handlings/{handling_id}", response_model=ComplaintDetailOut)
def delete_complaint_handling(
    complaint_id: int,
    handling_id: int,
    db: Session = Depends(get_db),
    _user: User = Depends(require_admin),
):
    complaint_svc.delete_handling(db, complaint_id, handling_id)
    return _complaint_detail(db, complaint_id)


# --- 改地址工单 (P3) ---------------------------------------------------------

@router.get("/address-changes", response_model=AddressChangeListOut)
def list_address_changes(
    year: Optional[int] = None,
    applied: Optional[bool] = None,
    search: Optional[str] = None,
    page: int = 1,
    page_size: int = 50,
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    rows, total = change_svc.list_address_changes(
        db, year=year, applied=applied, search=search, page=page, page_size=page_size,
    )
    summary = change_svc.summarize_address_changes(db, year=year, search=search)
    return AddressChangeListOut(rows=[AddressChangeOut.model_validate(r) for r in rows], total=total, summary=summary)


@router.post("/address-changes/{change_id}/apply", response_model=AddressChangeOut)
def apply_address_change(change_id: int, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    return change_svc.apply_address_change(db, change_id, operator_id=getattr(user, "id", None))


@router.post("/address-changes/{change_id}/resolve-pending", response_model=AddressChangeOut)
def resolve_address_change_pending(
    change_id: int,
    body: AddressAllocationResolveIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    return change_svc.resolve_address_allocation(
        db,
        change_id,
        body.model_dump(),
        operator_id=getattr(user, "id", None),
    )


@router.post("/address-changes/{change_id}/allocations/{allocation_index}/start-date", response_model=AddressChangeOut)
def supplement_address_allocation_start_date(
    change_id: int,
    allocation_index: int,
    body: AddressAllocationStartDateIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    """管理员补齐已应用工单指定去向的起投日期；保留收件信息并记录审计，冲突返回 409。"""
    return change_svc.supplement_allocation_start_date(
        db, change_id, allocation_index, body.start_date,
        body.expected_allocation.model_dump(mode="json"),
        operator_id=getattr(user, "id", None),
    )


@router.get("/address-changes/{change_id}", response_model=AddressChangeOut)
def get_address_change(change_id: int, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    return AddressChangeOut.model_validate(change_svc.get_address_change(db, change_id))


@router.post("/address-changes/import/preview")
async def address_change_import_preview(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    content = await read_upload(file)
    out, _ = addr_import_svc.preview_import(db, content)
    return out


@router.post("/address-changes/import/commit")
def address_change_import_commit(body: PostalCommitIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    return addr_import_svc.commit_import(db, body.session_id, operator_id=getattr(user, "id", None))


@router.post("/address-changes", response_model=AddressChangeOut, status_code=201)
def create_address_change(
    body: AddressChangeCreateIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    rec = change_svc.create_address_change(db, body.model_dump(), operator_id=getattr(user, "id", None))
    return AddressChangeOut.model_validate(rec)


@router.put("/address-changes/{change_id}", response_model=AddressChangeOut)
def update_address_change(
    change_id: int,
    body: AddressChangeUpdateIn,
    db: Session = Depends(get_db),
    _user: User = Depends(require_admin),
):
    rec = change_svc.update_address_change(db, change_id, body.model_dump(exclude_unset=True))
    return AddressChangeOut.model_validate(rec)


@router.delete("/address-changes/{change_id}", status_code=204)
def delete_address_change(
    change_id: int,
    db: Session = Depends(get_db),
    _user: User = Depends(require_admin),
):
    change_svc.delete_address_change(db, change_id)


# --- 回访 (P3) ---------------------------------------------------------------

@router.get("/follow-ups", response_model=FollowUpListOut)
def list_follow_ups(
    year: Optional[int] = None,
    search: Optional[str] = None,
    page: int = 1,
    page_size: int = 50,
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    rows, total = change_svc.list_follow_ups(db, year=year, search=search, page=page, page_size=page_size)
    return FollowUpListOut(rows=rows, total=total)


@router.get("/follow-ups/{follow_id}", response_model=FollowUpOut)
def get_follow_up(follow_id: int, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    return FollowUpOut.model_validate(change_svc.get_follow_up(db, follow_id))


@router.post("/follow-ups/import/preview")
async def follow_up_import_preview(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    content = await read_upload(file)
    out, _ = follow_import_svc.preview_import(db, content)
    return out


@router.post("/follow-ups/import/commit")
def follow_up_import_commit(body: PostalCommitIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    return follow_import_svc.commit_import(db, body.session_id, operator_id=getattr(user, "id", None))


@router.post("/follow-ups", response_model=FollowUpOut, status_code=201)
def create_follow_up(
    body: FollowUpCreateIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    rec = change_svc.create_follow_up(db, body.model_dump(), operator_id=getattr(user, "id", None))
    return FollowUpOut.model_validate(rec)


@router.put("/follow-ups/{follow_id}", response_model=FollowUpOut)
def update_follow_up(
    follow_id: int,
    body: FollowUpUpdateIn,
    db: Session = Depends(get_db),
    _user: User = Depends(require_admin),
):
    rec = change_svc.update_follow_up(db, follow_id, body.model_dump(exclude_unset=True))
    return FollowUpOut.model_validate(rec)


@router.delete("/follow-ups/{follow_id}", status_code=204)
def delete_follow_up(
    follow_id: int,
    db: Session = Depends(get_db),
    _user: User = Depends(require_admin),
):
    change_svc.delete_follow_up(db, follow_id)
