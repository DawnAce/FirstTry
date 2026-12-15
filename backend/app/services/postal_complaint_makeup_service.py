"""Complaint makeup workflow shared by postal tickets, orders and ZTO-MF."""

from datetime import date, datetime, time, timedelta
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import case, func
from sqlalchemy.orm import Session, raiseload, selectinload

from app.models import (
    Issue,
    Order,
    PostalComplaint,
    PostalComplaintHandlingRecord,
    PostalComplaintMakeupItem,
    PostalComplaintMakeupStatus,
    PostalComplaintMakeupTask,
    PostalComplaintStatus,
    PostalDelivery,
    PostalTicketEventType,
    Refund,
    ShippingDetail,
    ShippingDetailSourceType,
    ShippingDetailSyncStatus,
)


from app.schemas.order import RefundMakeupIn
from app.services.operation_log_service import record_operation


def _get_task(db: Session, task_id: int, *, lock: bool = False) -> PostalComplaintMakeupTask:
    query = (
        db.query(PostalComplaintMakeupTask)
        .options(
            selectinload(PostalComplaintMakeupTask.items)
            .selectinload(PostalComplaintMakeupItem.shipping_detail)
        )
        .filter(PostalComplaintMakeupTask.id == task_id)
    )
    task = (query.populate_existing().with_for_update() if lock else query).first()
    if task is None:
        raise HTTPException(status_code=404, detail=f"补发任务 {task_id} 不存在")
    return task


def _event(
    db: Session,
    task: PostalComplaintMakeupTask,
    event_type: PostalTicketEventType,
    action: str,
    operator_id: Optional[int],
) -> None:
    if task.complaint_id is None:
        record_operation(db, user_id=operator_id, table_name="postal_complaint_makeup_tasks",
                         record_id=task.id, action=event_type.value,
                         changes={"order_id": task.order_id, "refund_id": task.refund_id, "summary": action})
        return
    db.add(PostalComplaintHandlingRecord(
        complaint_id=task.complaint_id,
        event_type=event_type,
        handled_by=operator_id,
        action=action,
        result_status=PostalComplaintStatus.in_progress.value,
    ))


def _task_out(task: PostalComplaintMakeupTask) -> dict:
    return {
        "id": task.id,
        "complaint_id": task.complaint_id,
        "refund_id": task.refund_id,
        "responsibility": task.responsibility,
        "freight_exempt": task.freight_exempt,
        "order_id": task.order_id,
        "postal_delivery_id": task.postal_delivery_id,
        "recipient_name": task.recipient_name,
        "recipient_phone": task.recipient_phone,
        "recipient_address": task.recipient_address,
        "status": task.status,
        "tracking_no": task.tracking_no,
        "shipped_at": task.shipped_at,
        "notes": task.notes,
        "created_by": task.created_by,
        "created_at": task.created_at,
        "updated_at": task.updated_at,
        "items": [
            {
                "id": item.id,
                "issue_number": item.issue_number,
                "quantity": item.quantity,
                "shipping_detail_id": item.shipping_detail.id if item.shipping_detail else None,
                "shipped_at": item.shipping_detail.shipped_at if item.shipping_detail else None,
                "shipped_quantity": item.shipping_detail.shipped_quantity if item.shipping_detail else None,
                "tracking_no": item.shipping_detail.tracking_no if item.shipping_detail else None,
            }
            for item in task.items
        ],
    }


def list_makeups(
    db: Session,
    *,
    complaint_id: Optional[int] = None,
    order_id: Optional[int] = None,
) -> list[dict]:
    q = db.query(PostalComplaintMakeupTask).options(
        selectinload(PostalComplaintMakeupTask.items)
        .selectinload(PostalComplaintMakeupItem.shipping_detail)
    )
    if complaint_id is not None:
        q = q.filter(PostalComplaintMakeupTask.complaint_id == complaint_id)
    if order_id is not None:
        q = q.filter(PostalComplaintMakeupTask.order_id == order_id)
    return [_task_out(task) for task in q.order_by(PostalComplaintMakeupTask.id.desc()).all()]


def create_makeup(
    db: Session,
    complaint_id: int,
    payload: dict,
    *,
    operator_id: Optional[int] = None,
) -> dict:
    complaint = db.query(PostalComplaint).filter(PostalComplaint.id == complaint_id).first()
    if complaint is None:
        raise HTTPException(status_code=404, detail=f"投诉工单 {complaint_id} 不存在")

    delivery = None
    if complaint.postal_delivery_id:
        delivery = db.query(PostalDelivery).filter(PostalDelivery.id == complaint.postal_delivery_id).first()
    name = (payload.get("recipient_name") or complaint.snap_name or (delivery.recipient_name if delivery else None) or "").strip()
    phone = payload.get("recipient_phone") or complaint.snap_phone or (delivery.recipient_phone if delivery else None)
    address = (payload.get("recipient_address") or complaint.snap_address or (delivery.recipient_address if delivery else None) or "").strip()
    raw_items = payload["items"]
    delivery_no = complaint.external_order_no or "未关联投递编号"
    task = _create_makeup_task(
        db, raw_items, name=name, phone=phone, address=address, operator_id=operator_id,
        complaint_id=complaint.id, order_id=complaint.order_id, postal_delivery_id=complaint.postal_delivery_id,
        responsibility=payload.get("responsibility", "non_zto"), notes=payload.get("notes"),
        extra_info=f"邮局投诉工单 #{complaint.id} · 投递编号 {delivery_no}",
    )

    complaint.status = PostalComplaintStatus.in_progress
    issue_text = "、".join(f"第 {item['issue_number']} 期×{item['quantity']}份" for item in raw_items)
    _event(db, task, PostalTicketEventType.makeup_created, f"创建中通补发任务 #{task.id}：{issue_text}", operator_id)
    db.commit()
    return _task_out(_get_task(db, task.id))


def validate_makeup_issues(db: Session, issue_numbers: list[int], *, lock: bool = False) -> None:
    """正式登记与退款预览都只接受存在且未重复的库存期次。"""
    if len(issue_numbers) != len(set(issue_numbers)):
        raise HTTPException(400, "同一补发任务不能重复选择期次")
    query = db.query(Issue.issue_number).filter(Issue.issue_number.in_(issue_numbers)).order_by(Issue.issue_number)
    existing = {n for (n,) in (query.with_for_update() if lock else query).all()}
    missing = sorted(set(issue_numbers) - existing)
    if missing:
        raise HTTPException(400, f"刊期不存在：{', '.join(map(str, missing))}")


def _create_makeup_task(
    db: Session,
    raw_items: list[dict[str, int]],
    *,
    name: str,
    phone: str | None,
    address: str,
    responsibility: str,
    notes: str | None,
    extra_info: str,
    operator_id: int | None,
    order_id: int | None,
    complaint_id: int | None = None,
    postal_delivery_id: int | None = None,
    refund_id: int | None = None,
) -> PostalComplaintMakeupTask:
    if not name or not address:
        raise HTTPException(400, "补发前请补全收件人姓名和地址")
    if len(name) > 100 or (phone and len(phone) > 50):
        raise HTTPException(400, "补发收件人姓名或电话超出长度限制，请核对后重试")
    issue_numbers = [item["issue_number"] for item in raw_items]
    if not raw_items or any(item["quantity"] <= 0 for item in raw_items):
        raise HTTPException(400, "请选择补发期次并填写正整数份数")
    if responsibility not in {"zto", "non_zto"}:
        raise HTTPException(400, "补发责任必须是中通责任或非中通责任")
    validate_makeup_issues(db, issue_numbers, lock=True)

    exempt = responsibility == "zto"
    task = PostalComplaintMakeupTask(
        complaint_id=complaint_id, order_id=order_id, postal_delivery_id=postal_delivery_id, refund_id=refund_id,
        recipient_name=name, recipient_phone=phone, recipient_address=address, notes=notes, created_by=operator_id,
        responsibility=responsibility, freight_exempt=exempt,
    )
    db.add(task)
    for raw in raw_items:
        item = PostalComplaintMakeupItem(issue_number=raw["issue_number"], quantity=raw["quantity"])
        task.items.append(item)
        item.shipping_detail = ShippingDetail(
            issue_number=item.issue_number, quantity=item.quantity, sheet_name="投诉补发", channel="个人订阅",
            sub_channel="投诉补发", transport="中通物流", frequency="补发", status="正常",
            name=name, address=address, phone=phone, notes=notes, extra_info=extra_info, order_id=order_id,
            source_type=ShippingDetailSourceType.complaint_makeup, sync_status=ShippingDetailSyncStatus.synced,
            makeup_responsibility=responsibility, freight_exempt=exempt,
        )
    db.flush()
    return task


def create_makeup_for_refund(
    db: Session, order: Order, refund: Refund, payload: RefundMakeupIn, operator_id: int | None,
) -> PostalComplaintMakeupTask:
    """Register a stock resend in the caller's refund transaction, without committing."""
    task = _create_makeup_task(
        db, [{"issue_number": number, "quantity": payload.copies} for number in payload.issue_numbers],
        name=payload.recipient_name, phone=payload.recipient_phone, address=payload.recipient_address,
        responsibility=payload.responsibility, notes=payload.notes, order_id=order.id,
        refund_id=refund.id, operator_id=operator_id, extra_info=f"订单退款 #{refund.id} · 中通库存补发",
    )
    _event(db, task, PostalTicketEventType.makeup_created, f"创建退款关联中通补发任务 #{task.id}", operator_id)
    return task


def ship_makeup(
    db: Session,
    task_id: int,
    *,
    tracking_no: str,
    shipped_at: Optional[datetime] = None,
    operator_id: Optional[int] = None,
) -> dict:
    task = _get_task(db, task_id, lock=True)
    if task.status != PostalComplaintMakeupStatus.ready:
        raise HTTPException(status_code=409, detail="只有待发出的补发任务可以登记发出")
    shipped_time = shipped_at or datetime.now()
    task.status = PostalComplaintMakeupStatus.shipped
    task.tracking_no = tracking_no.strip()
    task.shipped_at = shipped_time
    for item in task.items:
        if item.shipping_detail:
            item.shipping_detail.shipped_at = shipped_time
            item.shipping_detail.shipped_quantity = item.quantity
            item.shipping_detail.tracking_no = task.tracking_no
    _event(db, task, PostalTicketEventType.makeup_shipped, f"中通补发已发出，运单号 {task.tracking_no}", operator_id)
    db.commit()
    return _task_out(_get_task(db, task.id))


def complete_makeup(db: Session, task_id: int, *, operator_id: Optional[int] = None) -> dict:
    task = _get_task(db, task_id, lock=True)
    if task.status != PostalComplaintMakeupStatus.shipped:
        raise HTTPException(status_code=409, detail="只有已发出的补发任务可以完成")
    task.status = PostalComplaintMakeupStatus.completed
    _event(db, task, PostalTicketEventType.makeup_completed, f"中通补发任务 #{task.id} 已完成", operator_id)
    db.commit()
    return _task_out(_get_task(db, task.id))


def cancel_makeup(db: Session, task_id: int, *, operator_id: Optional[int] = None) -> dict:
    task = _get_task(db, task_id, lock=True)
    if task.status != PostalComplaintMakeupStatus.ready:
        raise HTTPException(status_code=409, detail="已发出的补发任务不能取消")
    for item in task.items:
        if item.shipping_detail:
            db.delete(item.shipping_detail)
    task.status = PostalComplaintMakeupStatus.cancelled
    _event(db, task, PostalTicketEventType.makeup_cancelled, f"取消中通补发任务 #{task.id}", operator_id)
    db.commit()
    return _task_out(_get_task(db, task.id))


def sync_task_from_shipping_detail(
    db: Session,
    detail: ShippingDetail,
    *,
    operator_id: Optional[int] = None,
) -> None:
    """Keep the work-order task in sync when ZTO-MF marks a makeup row shipped."""
    if detail.source_type != ShippingDetailSourceType.complaint_makeup or not detail.complaint_makeup_item_id:
        return
    item = db.query(PostalComplaintMakeupItem).filter(PostalComplaintMakeupItem.id == detail.complaint_makeup_item_id).first()
    if item is None:
        return
    task = _get_task(db, item.task_id)
    if task.status in (PostalComplaintMakeupStatus.completed, PostalComplaintMakeupStatus.cancelled):
        return
    linked = [i.shipping_detail for i in task.items if i.shipping_detail]
    all_shipped = bool(linked) and all(row.shipped_at is not None for row in linked)
    if all_shipped and task.status == PostalComplaintMakeupStatus.ready:
        task.status = PostalComplaintMakeupStatus.shipped
        task.shipped_at = max(row.shipped_at for row in linked if row.shipped_at)
        task.tracking_no = next((row.tracking_no for row in linked if row.tracking_no), None)
        _event(
            db,
            task,
            PostalTicketEventType.makeup_shipped,
            f"ZTO-MF 已登记补发发出{f'，运单号 {task.tracking_no}' if task.tracking_no else ''}",
            operator_id,
        )
    elif not all_shipped and task.status == PostalComplaintMakeupStatus.shipped:
        task.status = PostalComplaintMakeupStatus.ready
        task.shipped_at = None
        task.tracking_no = None



def makeup_freight_reconciliation(
    db: Session, *, start_date: date | None, end_date: date | None,
    responsibility: str | None, page: int, page_size: int,
) -> dict:
    if start_date and end_date and end_date < start_date:
        raise HTTPException(422, "结束日期不能早于开始日期")
    basis = func.coalesce(ShippingDetail.shipped_at, ShippingDetail.created_at)
    responsibility_value = func.coalesce(ShippingDetail.makeup_responsibility, "non_zto")
    filters = [ShippingDetail.source_type == ShippingDetailSourceType.complaint_makeup]
    if start_date:
        filters.append(basis >= datetime.combine(start_date, time.min))
    if end_date:
        if end_date == date.max:
            filters.append(basis <= datetime.combine(end_date, time.max))
        else:
            filters.append(basis < datetime.combine(end_date + timedelta(days=1), time.min))
    if responsibility:
        filters.append(responsibility_value == responsibility)
    row_count, copies, exempt_rows, exempt_copies = db.query(
        func.count(ShippingDetail.id), func.coalesce(func.sum(ShippingDetail.quantity), 0),
        func.coalesce(func.sum(case((ShippingDetail.freight_exempt.is_(True), 1), else_=0)), 0),
        func.coalesce(func.sum(case((ShippingDetail.freight_exempt.is_(True), ShippingDetail.quantity), else_=0)), 0),
    ).filter(*filters).one()
    rows = (db.query(ShippingDetail, Order.order_code, Order.external_order_no, PostalComplaintMakeupTask.status)
            .options(raiseload("*"))
            .outerjoin(Order, Order.id == ShippingDetail.order_id)
            .outerjoin(PostalComplaintMakeupItem, PostalComplaintMakeupItem.id == ShippingDetail.complaint_makeup_item_id)
            .outerjoin(PostalComplaintMakeupTask, PostalComplaintMakeupTask.id == PostalComplaintMakeupItem.task_id)
            .filter(*filters).order_by(basis.desc(), ShippingDetail.id.desc())
            .offset((page - 1) * page_size).limit(page_size).all())
    return {
        "rows": [{
            "id": row.id, "issue_number": row.issue_number, "order_id": row.order_id,
            "order_no": external_no or order_code, "order_code": order_code, "external_order_no": external_no,
            "recipient_name": row.actual_name or row.name, "recipient_phone": row.actual_phone or row.phone,
            "recipient_address": row.actual_address or row.address, "copies": row.quantity,
            "shipped_quantity": row.shipped_quantity, "tracking_no": row.tracking_no,
            "status": (("shipped" if row.shipped_at is not None else "ready")
                       if task_status in (None, PostalComplaintMakeupStatus.ready) else task_status.value),
            "responsibility": row.makeup_responsibility or "non_zto", "freight_exempt": row.freight_exempt,
            "settlement_label": row.makeup_freight_settlement_label,
            "shipped_at": row.shipped_at, "created_at": row.created_at,
        } for row, order_code, external_no, task_status in rows],
        "total": row_count,
        "summary": {
            "total_rows": row_count, "total_copies": copies,
            "freight_exempt_rows": exempt_rows, "freight_exempt_copies": exempt_copies,
            "billable_rows": row_count - exempt_rows, "billable_copies": copies - exempt_copies,
        },
    }
