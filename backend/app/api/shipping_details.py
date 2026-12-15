from datetime import date, datetime, time

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from sqlalchemy.orm import Session, with_expression
from typing import List, Optional
from app.database import get_db
from app.models import Issue
from app.models.shipping_detail import (
    ShippingDetail,
    ShippingDetailSourceType,
    ShippingDetailSyncStatus,
)
from app.models.user import User
from app.auth import get_current_user, require_admin
from app.services.operation_log_service import record_operation
from app.schemas.shipping_detail import (
    MakeupFreightReconciliationOut,
    MakeupResponsibility,
    ShipDetailIn,
    ShippingDetailBatchDelete,
    ShippingDetailBatchResult,
    ShippingDetailBatchUpdate,
    ShippingDetailCreate,
    ShippingActualRecipientUpdate,
    ShippingPlanImportCommitIn,
    ShippingPlanImportCommitOut,
    ShippingPlanImportPreviewOut,
    ShippingDetailUpdate,
    ShippingDetailOut,
    ShippingDetailListOut,
)
from app.services.address_service import normalize_address
from app.services import postal_complaint_makeup_service as makeup_svc
from app.services.shipping_plan import require_unlinked_shipping, valid_shipping_plan_row
from app.services.shipping_plan_import_service import (
    commit_shipping_plan_import,
    preview_shipping_plan_import,
)
from app.services.shipping_suspension_service import (
    PLAN_STATUS_ADJUSTMENT_SOURCE,
    delete_plan_status_adjustments,
    require_dispatchable,
    sync_plan_status_adjustment,
)
from app.upload import read_upload

router = APIRouter(prefix="/api/shipping-details", tags=["shipping-details"])
makeup_freight_router = APIRouter(prefix="/api/shipping", tags=["shipping-details"])


@makeup_freight_router.get("/makeup-freight-reconciliation", response_model=MakeupFreightReconciliationOut)
def list_makeup_freight_reconciliation(
    start_date: date | None = None,
    end_date: date | None = None,
    responsibility: MakeupResponsibility | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=500),
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    """对账日按实际出库日期，未发明细按登记日期；统计不受分页限制。"""
    return makeup_svc.makeup_freight_reconciliation(
        db, start_date=start_date, end_date=end_date, responsibility=responsibility,
        page=page, page_size=page_size,
    )

# Fields to track in operation logs
_TRACKED_FIELDS = [
    "issue_number", "sheet_name", "channel", "sub_channel", "transport", "frequency",
    "status", "name", "address", "phone", "quantity", "deadline",
    "actual_name", "actual_address", "actual_phone", "actual_adjustment_reason", "actual_adjusted_at",
    "notes", "extra_info", "station_name", "station_hall",
    "contact_person", "seq_number", "period_count", "confirmation",
    "company", "shipped_at", "shipped_quantity", "tracking_no",
    "order_id", "order_item_id",
    "fulfillment_target_id", "source_type", "sync_status",
]

_COPY_FIELDS = [
    field
    for field in _TRACKED_FIELDS
    if field not in {
        "issue_number",
        "confirmation",
        "shipped_at",
        "shipped_quantity",
        "tracking_no",
        "actual_name",
        "actual_address",
        "actual_phone",
        "actual_adjustment_reason",
        "actual_adjusted_at",
        "order_id",
        "order_item_id",
        "fulfillment_target_id",
        "source_type",
        "sync_status",
    }
]


def _snapshot(detail: ShippingDetail) -> dict:
    """Return a dict snapshot of tracked fields."""
    result = {}
    for f in _TRACKED_FIELDS:
        val = getattr(detail, f, None)
        # Convert non-serialisable types to string
        if hasattr(val, "isoformat"):
            val = val.isoformat()
        result[f] = val
    return result


def _diff(old: dict, new: dict) -> dict:
    """Return only changed fields as {field: {old, new}}."""
    changes = {}
    for key in old:
        if old[key] != new.get(key):
            changes[key] = {"old": old[key], "new": new.get(key)}
    return changes


def _copy_shipping_details_from_previous(
    db: Session,
    issue_number: int,
    previous_issue_number: int,
    user: User,
) -> tuple[int, bool]:
    target_issue = (
        db.query(Issue.id)
        .filter(Issue.issue_number == issue_number)
        .with_for_update()
        .first()
    )
    if not target_issue:
        raise HTTPException(status_code=404, detail=f"刊期 {issue_number} 不存在")

    previous_issue = (
        db.query(Issue.id)
        .filter(Issue.issue_number == previous_issue_number)
        .first()
    )
    if not previous_issue:
        raise HTTPException(status_code=404, detail=f"刊期 {previous_issue_number} 不存在")

    locked_existing_ids = (
        db.query(ShippingDetail.id)
        .filter(
            ShippingDetail.issue_number == issue_number,
            valid_shipping_plan_row(),
            ShippingDetail.source_type.is_distinct_from(ShippingDetailSourceType.recurring_generated),
        )
        .with_for_update()
        .all()
    )
    if locked_existing_ids:
        return 0, True

    previous_details = (
        db.query(ShippingDetail)
        .filter(
            ShippingDetail.issue_number == previous_issue_number,
            valid_shipping_plan_row(),
            ShippingDetail.order_id.is_(None),
            ShippingDetail.source_type.is_distinct_from(ShippingDetailSourceType.order_generated),
            ShippingDetail.source_type.is_distinct_from(ShippingDetailSourceType.recurring_generated),
        )
        .order_by(ShippingDetail.id)
        .all()
    )
    for detail in previous_details:
        data = {field: getattr(detail, field) for field in _COPY_FIELDS}
        copied_detail = ShippingDetail(
            **data,
            issue_number=issue_number,
            confirmation=None,
            shipped_at=None,
        )
        db.add(copied_detail)
        db.flush()
        sync_plan_status_adjustment(db, detail=copied_detail, user=user)

    copied = len(previous_details)
    record_operation(
        db,
        user=user,
        table_name="shipping_details",
        record_id=0,
        record_name=f"批量复制到{issue_number}期",
        action="batch_copy",
        issue_number=issue_number,
        changes={
            "from_issue": previous_issue_number,
            "to_issue": issue_number,
            "count": copied,
        },
    )
    return copied, False


def _ensure_all_ids_found(requested_ids: list[int], details: list[ShippingDetail]) -> None:
    found_ids = {detail.id for detail in details}
    missing_ids = [detail_id for detail_id in requested_ids if detail_id not in found_ids]
    if missing_ids:
        raise HTTPException(
            status_code=404,
            detail=f"未找到发货明细 ID：{', '.join(map(str, missing_ids))}",
        )


def _has_fulfillment_history(detail: ShippingDetail) -> bool:
    return bool(
        detail.shipped_at
        or detail.actual_name
        or detail.shipped_quantity is not None
        or detail.tracking_no
        or detail.packages
        or any(
            adjustment.source != PLAN_STATUS_ADJUSTMENT_SOURCE
            for adjustment in detail.fulfillment_adjustments
        )
        or detail.deferrals
        or detail.package_allocations
    )


def _ensure_no_fulfillment_history(details: list[ShippingDetail], *, bulk: bool = False) -> None:
    protected = [detail for detail in details if _has_fulfillment_history(detail)]
    if protected:
        action = "清空本期明细" if bulk else "删除明细"
        raise HTTPException(
            status_code=409,
            detail=(
                f"有 {len(protected)} 条明细已经关联运单、实发或核销记录，不能{action}；"
                "请使用“重新上传明细”并核对历史发货关联"
            ),
        )


@router.get("", response_model=List[ShippingDetailListOut])
def list_shipping_details(
    issue_number: Optional[int] = None,
    channel: Optional[str] = None,
    sub_channel: Optional[str] = None,
    transport: Optional[str] = None,
    frequency: Optional[str] = None,
    status: Optional[str] = None,
    search: Optional[str] = None,
    company: Optional[str] = None,
    skip: int = 0,
    limit: int = 200,
    db: Session = Depends(get_db),
):
    """保留补发和失效历史；in_shipping_plan 标识计入当期计划的明细。"""
    query = db.query(ShippingDetail).options(
        with_expression(ShippingDetail.in_shipping_plan, valid_shipping_plan_row()),
    ).populate_existing()
    if issue_number is not None:
        query = query.filter(ShippingDetail.issue_number == issue_number)
    if channel:
        query = query.filter(ShippingDetail.channel == channel)
    if sub_channel:
        query = query.filter(ShippingDetail.sub_channel == sub_channel)
    if transport:
        query = query.filter(ShippingDetail.transport == transport)
    if frequency:
        query = query.filter(ShippingDetail.frequency == frequency)
    if status:
        query = query.filter(ShippingDetail.status == status)
    if search:
        query = query.filter(ShippingDetail.name.contains(search))
    if company:
        # Support comma-separated multi-select: "广州日报,成都杂志铺"
        companies = [c.strip() for c in company.split(",") if c.strip()]
        if companies:
            query = query.filter(ShippingDetail.company.in_(companies))
    return query.order_by(ShippingDetail.id).offset(skip).limit(limit).all()


@router.get("/companies", response_model=List[str])
def list_companies(
    issue_number: Optional[int] = None,
    db: Session = Depends(get_db),
):
    """Return distinct non-null company values for the dropdown filter."""
    query = db.query(ShippingDetail.company).filter(
        ShippingDetail.company.isnot(None),
        ShippingDetail.company != "",
    ).distinct()
    if issue_number is not None:
        query = query.filter(ShippingDetail.issue_number == issue_number)
    return sorted([row[0] for row in query.all()])


@router.post("/copy-from-previous")
def copy_shipping_details_from_previous(
    issue_number: int = Query(...),
    previous_issue_number: int = Query(...),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    copied, skipped_existing = _copy_shipping_details_from_previous(
        db=db,
        issue_number=issue_number,
        previous_issue_number=previous_issue_number,
        user=user,
    )
    db.commit()
    if skipped_existing:
        return {"message": "当期已有发货明细，跳过复制", "copied": 0}

    return {
        "message": f"已从{previous_issue_number}期复制{copied}条发货明细",
        "copied": copied,
    }


@router.post("", response_model=ShippingDetailOut, status_code=201)
def create_shipping_detail(
    data: ShippingDetailCreate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    dump = data.model_dump()
    if dump.get("address"):
        parsed = normalize_address(dump["address"])
        dump["address"] = parsed["address"]
    detail = ShippingDetail(**dump)
    db.add(detail)
    db.flush()  # get the id before commit
    sync_plan_status_adjustment(db, detail=detail, user=user)
    record_operation(
        db,
        user=user,
        table_name="shipping_details",
        record_id=detail.id,
        record_name=detail.name,
        action="create",
        issue_number=detail.issue_number,
        channel=detail.channel,
        changes=_snapshot(detail),
    )
    db.commit()
    db.refresh(detail)
    return detail


@router.post(
    "/issues/{issue_id}/import-preview",
    response_model=ShippingPlanImportPreviewOut,
)
async def preview_issue_shipping_plan_import(
    issue_id: int,
    shipping_file: UploadFile = File(...),
    db: Session = Depends(get_db),
    _user: User = Depends(require_admin),
):
    content = await read_upload(shipping_file, label="中通发货文件")
    return preview_shipping_plan_import(
        db,
        issue_id=issue_id,
        filename=shipping_file.filename or "中通发货明细.xlsx",
        content=content,
    )


@router.post(
    "/issues/{issue_id}/import-commit",
    response_model=ShippingPlanImportCommitOut,
)
def commit_issue_shipping_plan_import(
    issue_id: int,
    body: ShippingPlanImportCommitIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    return commit_shipping_plan_import(
        db,
        issue_id=issue_id,
        import_session_id=body.import_session_id,
        reason=body.reason,
        user=user,
        adjustments_confirmed=body.adjustments_confirmed,
    )


@router.post("/batch-update", response_model=ShippingDetailBatchResult)
def batch_update_shipping_details(
    data: ShippingDetailBatchUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    details = db.query(ShippingDetail).filter(ShippingDetail.id.in_(data.ids)).all()
    _ensure_all_ids_found(data.ids, details)

    update_data = data.updates.model_dump(exclude_unset=True)
    require_unlinked_shipping(db, data.ids)
    if "status" in update_data:
        require_dispatchable(db, data.ids, editing_plan=True)
    affected_count = 0
    for detail in details:
        old_snapshot = _snapshot(detail)
        for key, value in update_data.items():
            setattr(detail, key, value)
        new_snapshot = _snapshot(detail)
        changes = _diff(old_snapshot, new_snapshot)
        if (
            changes
            and old_snapshot.get("source_type") == ShippingDetailSourceType.order_generated
            and detail.sync_status == ShippingDetailSyncStatus.synced
        ):
            detail.sync_status = ShippingDetailSyncStatus.manually_modified
            new_snapshot = _snapshot(detail)
            changes = _diff(old_snapshot, new_snapshot)
        if changes:
            sync_plan_status_adjustment(db, detail=detail, user=user)
            affected_count += 1
            record_operation(
                db,
                user=user,
                table_name="shipping_details",
                record_id=detail.id,
                record_name=detail.name,
                action="update",
                issue_number=detail.issue_number,
                channel=detail.channel,
                changes=changes,
            )

    db.commit()
    return ShippingDetailBatchResult(affected_count=affected_count)


@router.put("/{detail_id}", response_model=ShippingDetailOut)
def update_shipping_detail(
    detail_id: int,
    data: ShippingDetailUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    detail = db.query(ShippingDetail).filter(ShippingDetail.id == detail_id).first()
    if not detail:
        raise HTTPException(status_code=404, detail="发货明细不存在")
    old_snapshot = _snapshot(detail)
    update_data = data.model_dump(exclude_unset=True)
    plan_fields = update_data.keys() - {"shipped_at", "shipped_quantity", "tracking_no"}
    if any(getattr(detail, key) != update_data[key] for key in plan_fields):
        require_unlinked_shipping(db, [detail_id])
    if {"status", "quantity", "shipped_at", "shipped_quantity", "tracking_no"} & update_data.keys():
        writes_shipment = bool({"shipped_at", "shipped_quantity", "tracking_no"} & update_data.keys())
        require_dispatchable(db, [detail_id], editing_plan=not writes_shipment)
    if update_data.get("address"):
        parsed = normalize_address(update_data["address"])
        update_data["address"] = parsed["address"]
    for key, value in update_data.items():
        setattr(detail, key, value)
    if detail.source_type == ShippingDetailSourceType.complaint_makeup and detail.complaint_makeup_item:
        item = detail.complaint_makeup_item
        if "quantity" in update_data:
            item.quantity = detail.quantity
        task = item.task
        if "name" in update_data:
            task.recipient_name = detail.name
        if "phone" in update_data:
            task.recipient_phone = detail.phone
        if "address" in update_data:
            task.recipient_address = detail.address
    new_snapshot = _snapshot(detail)
    changes = _diff(old_snapshot, new_snapshot)
    if (
        changes
        and old_snapshot.get("source_type") == ShippingDetailSourceType.order_generated
        and detail.sync_status == ShippingDetailSyncStatus.synced
    ):
        detail.sync_status = ShippingDetailSyncStatus.manually_modified
        new_snapshot = _snapshot(detail)
        changes = _diff(old_snapshot, new_snapshot)
    if changes:
        sync_plan_status_adjustment(db, detail=detail, user=user)
        record_operation(
            db,
            user=user,
            table_name="shipping_details",
            record_id=detail.id,
            record_name=detail.name,
            action="update",
            issue_number=detail.issue_number,
            channel=detail.channel,
            changes=changes,
        )
    makeup_svc.sync_task_from_shipping_detail(db, detail, operator_id=getattr(user, "id", None))
    db.commit()
    db.refresh(detail)
    return detail


@router.put("/{detail_id}/actual-recipient", response_model=ShippingDetailOut)
def update_actual_shipping_recipient(
    detail_id: int,
    data: ShippingActualRecipientUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """调整实际收件信息；计划字段保持不变，并记录调整原因。"""
    detail = db.query(ShippingDetail).filter(ShippingDetail.id == detail_id).first()
    if not detail:
        raise HTTPException(status_code=404, detail="发货明细不存在")
    old_snapshot = _snapshot(detail)
    normalized_address = normalize_address(data.address)["address"] if data.address else data.address
    detail.actual_name = data.name.strip()
    detail.actual_address = normalized_address
    detail.actual_phone = data.phone.strip() if data.phone else None
    detail.actual_adjustment_reason = data.reason.strip()
    detail.actual_adjusted_at = datetime.now()
    changes = _diff(old_snapshot, _snapshot(detail))
    if changes:
        record_operation(
            db,
            user=user,
            table_name="shipping_details",
            record_id=detail.id,
            record_name=detail.name,
            action="update_actual_recipient",
            issue_number=detail.issue_number,
            channel=detail.channel,
            changes=changes,
        )
    db.commit()
    db.refresh(detail)
    return detail


@router.delete("/{detail_id}/actual-recipient", response_model=ShippingDetailOut)
def reset_actual_shipping_recipient(
    detail_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """恢复沿用计划收件信息，历史调整仍保留在操作日志中。"""
    detail = db.query(ShippingDetail).filter(ShippingDetail.id == detail_id).first()
    if not detail:
        raise HTTPException(status_code=404, detail="发货明细不存在")
    old_snapshot = _snapshot(detail)
    detail.actual_name = None
    detail.actual_address = None
    detail.actual_phone = None
    detail.actual_adjustment_reason = None
    detail.actual_adjusted_at = None
    changes = _diff(old_snapshot, _snapshot(detail))
    if changes:
        record_operation(
            db,
            user=user,
            table_name="shipping_details",
            record_id=detail.id,
            record_name=detail.name,
            action="reset_actual_recipient",
            issue_number=detail.issue_number,
            channel=detail.channel,
            changes=changes,
        )
    db.commit()
    db.refresh(detail)
    return detail


@router.post("/{detail_id}/ship", response_model=ShippingDetailOut)
def ship_shipping_detail(
    detail_id: int,
    data: ShipDetailIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """标记一行已发货：写 shipped_at（默认今天）、实发份数（默认=计划 quantity）、运单号。

    shipped_at 非 SYNC_FIELD，标已发不会把 order_generated 行置 manually_modified。
    """
    detail = db.query(ShippingDetail).filter(ShippingDetail.id == detail_id).first()
    if not detail:
        raise HTTPException(status_code=404, detail="发货明细不存在")
    if detail.is_mafei_warehouse_retention:
        raise HTTPException(
            status_code=400,
            detail="马飞—库房留存不能标记已发货，只能按“转库留存/库存入库”核销",
        )
    require_dispatchable(db, [detail.id])
    old_snapshot = _snapshot(detail)
    ship_date = data.shipped_at or date.today()
    detail.shipped_at = datetime.combine(ship_date, time())
    detail.shipped_quantity = (
        data.shipped_quantity if data.shipped_quantity is not None else detail.quantity
    )
    if data.tracking_no is not None:
        detail.tracking_no = data.tracking_no
    changes = _diff(old_snapshot, _snapshot(detail))
    if changes:
        record_operation(
            db,
            user=user,
            table_name="shipping_details",
            record_id=detail.id,
            record_name=detail.name,
            action="ship",
            issue_number=detail.issue_number,
            channel=detail.channel,
            changes=changes,
        )
    makeup_svc.sync_task_from_shipping_detail(db, detail, operator_id=getattr(user, "id", None))
    db.commit()
    db.refresh(detail)
    return detail


@router.post("/{detail_id}/unship", response_model=ShippingDetailOut)
def unship_shipping_detail(
    detail_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """撤销已发：清空 shipped_at / 实发份数 / 运单号。"""
    detail = db.query(ShippingDetail).filter(ShippingDetail.id == detail_id).first()
    if not detail:
        raise HTTPException(status_code=404, detail="发货明细不存在")
    require_dispatchable(db, [detail.id])
    old_snapshot = _snapshot(detail)
    detail.shipped_at = None
    detail.shipped_quantity = None
    detail.tracking_no = None
    changes = _diff(old_snapshot, _snapshot(detail))
    if changes:
        record_operation(
            db,
            user=user,
            table_name="shipping_details",
            record_id=detail.id,
            record_name=detail.name,
            action="unship",
            issue_number=detail.issue_number,
            channel=detail.channel,
            changes=changes,
        )
    makeup_svc.sync_task_from_shipping_detail(db, detail, operator_id=getattr(user, "id", None))
    db.commit()
    db.refresh(detail)
    return detail


@router.post("/batch-delete", response_model=ShippingDetailBatchResult)
def batch_delete_shipping_details(
    data: ShippingDetailBatchDelete,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    details = db.query(ShippingDetail).filter(ShippingDetail.id.in_(data.ids)).all()
    _ensure_all_ids_found(data.ids, details)
    if any(d.source_type == ShippingDetailSourceType.complaint_makeup for d in details):
        raise HTTPException(status_code=409, detail="投诉补发记录请从邮局工单取消")
    if any(d.source_type == ShippingDetailSourceType.recurring_generated for d in details):
        raise HTTPException(status_code=409, detail="系统固定生成的发货明细不能手工删除")
    _ensure_no_fulfillment_history(details)
    require_unlinked_shipping(db, data.ids)

    for detail in details:
        record_operation(
            db,
            user=user,
            table_name="shipping_details",
            record_id=detail.id,
            record_name=detail.name,
            action="delete",
            issue_number=detail.issue_number,
            channel=detail.channel,
            changes=_snapshot(detail),
        )
        delete_plan_status_adjustments(db, detail=detail, user=user)
        db.delete(detail)

    db.commit()
    return ShippingDetailBatchResult(affected_count=len(details))


@router.delete("/by-issue/{issue_number}", response_model=ShippingDetailBatchResult)
def clear_shipping_details_by_issue(
    issue_number: int,
    db: Session = Depends(get_db),
    _user: User = Depends(require_admin),
):
    issue = db.query(Issue.id).filter(Issue.issue_number == issue_number).first()
    if not issue:
        raise HTTPException(status_code=404, detail=f"刊期 {issue_number} 不存在")

    details = (
        db.query(ShippingDetail)
        .filter(
            ShippingDetail.issue_number == issue_number,
            ShippingDetail.source_type.notin_([
                ShippingDetailSourceType.complaint_makeup,
                ShippingDetailSourceType.recurring_generated,
            ]),
        )
        .all()
    )
    affected_count = len(details)
    _ensure_no_fulfillment_history(details, bulk=True)
    require_unlinked_shipping(db, [detail.id for detail in details])
    record_operation(
        db,
        user=_user,
        table_name="shipping_details",
        record_id=0,
        record_name=f"清空{issue_number}期发货明细",
        action="batch_delete_issue",
        issue_number=issue_number,
        changes={
            "issue_number": issue_number,
            "count": affected_count,
        },
    )
    for detail in details:
        delete_plan_status_adjustments(db, detail=detail, user=_user)
        db.delete(detail)

    db.commit()
    return ShippingDetailBatchResult(affected_count=affected_count)


@router.delete("/{detail_id}")
def delete_shipping_detail(
    detail_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    detail = db.query(ShippingDetail).filter(ShippingDetail.id == detail_id).first()
    if not detail:
        raise HTTPException(status_code=404, detail="发货明细不存在")
    if detail.source_type == ShippingDetailSourceType.complaint_makeup:
        raise HTTPException(status_code=409, detail="投诉补发记录请从邮局工单取消")
    if detail.source_type == ShippingDetailSourceType.recurring_generated:
        raise HTTPException(status_code=409, detail="系统固定生成的发货明细不能手工删除")
    _ensure_no_fulfillment_history([detail])
    require_unlinked_shipping(db, [detail.id])
    record_operation(
        db,
        user=user,
        table_name="shipping_details",
        record_id=detail.id,
        record_name=detail.name,
        action="delete",
        issue_number=detail.issue_number,
        channel=detail.channel,
        changes=_snapshot(detail),
    )
    delete_plan_status_adjustments(db, detail=detail, user=user)
    db.delete(detail)
    db.commit()
    return {"message": "Deleted"}


@router.post("/normalize-addresses")
def normalize_all_addresses(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Batch normalize all shipping detail addresses using cpca."""
    details = db.query(ShippingDetail).filter(
        ShippingDetail.address.isnot(None),
        ShippingDetail.address != "",
    ).all()

    updated = 0
    for detail in details:
        parsed = normalize_address(detail.address)
        changed = False
        if parsed["address"] != detail.address:
            detail.address = parsed["address"]
            changed = True
        if changed:
            updated += 1

    db.commit()
    return {"message": f"Normalized {updated} addresses out of {len(details)} total"}
