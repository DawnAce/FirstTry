"""Preview and atomically replace one issue's imported ZTO shipping plan."""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException
from sqlalchemy import or_
from sqlalchemy.orm import Session, raiseload

from app.history_import_cache import (
    get_history_import_session,
    pop_history_import_session,
    save_history_import_session,
)
from app.models import (
    Issue,
    IssueAuditSnapshot,
    ShippingDetail,
    ShippingDetailSourceType,
)
from app.models.user import User
from app.schemas.history_import import ShippingImportAdjustment, ShippingImportRow
from app.schemas.shipping_detail import (
    ShippingPlanImportCommitOut,
    ShippingPlanImportPreviewOut,
)
from app.services.history_import_service import (
    _is_template_shipping_workbook,
    _parse_issue_number,
    _read_basic_info,
    _read_shipping_rows,
)
from app.services.issue_service import compute_zt_report_totals
from app.services.operation_log_service import record_operation
from app.services.original_zto_shipping_import_service import (
    exclude_zero_quantity_shipping_rows,
    is_original_zto_shipping_workbook,
    normalize_shipping_sub_channels_with_adjustments,
    read_original_zto_shipping_basic_info,
    read_original_zto_shipping_rows_raw,
)
from app.services.recurring_shipping_detail_service import (
    exclude_recurring_shipping_import_rows,
    recurring_shipping_detail_signature,
    recurring_shipping_details_for_issue,
    recurring_shipping_invariant_errors,
)
from app.services.shipping_plan import require_unlinked_shipping, valid_shipping_plan_row
from app.services.shipping_suspension_service import (
    PLAN_STATUS_ADJUSTMENT_SOURCE,
    delete_plan_status_adjustments,
    sync_plan_status_adjustment,
)
from app.services.workbook_loader import load_uploaded_workbook


_REPLACEABLE_SOURCE_TYPES = (
    ShippingDetailSourceType.manual,
    ShippingDetailSourceType.historical_import,
)

def _replaceable_filter(issue_number: int):
    return (
        ShippingDetail.issue_number == issue_number,
        valid_shipping_plan_row(),
        or_(
            ShippingDetail.source_type.is_(None),
            ShippingDetail.source_type.in_(_REPLACEABLE_SOURCE_TYPES),
        ),
    )


def _preserved_plan(db: Session, issue_number: int, *, lock: bool = False) -> list[ShippingDetail]:
    query = db.query(ShippingDetail).options(raiseload("*")).filter(
        ShippingDetail.issue_number == issue_number,
        valid_shipping_plan_row(),
        ShippingDetail.source_type.notin_(_REPLACEABLE_SOURCE_TYPES),
    ).order_by(ShippingDetail.id)
    return (query.populate_existing().with_for_update() if lock else query).all()


def _detail_signature(details: list[ShippingDetail]) -> list[dict[str, Any]]:
    return [
        {
            "id": detail.id,
            "updated_at": detail.updated_at.isoformat() if detail.updated_at else None,
            "quantity": detail.quantity or 0,
        }
        for detail in details
    ]


def _parse_shipping_file(
    content: bytes,
    *,
    recurring_year: int | None = None,
) -> tuple[int | None, list[ShippingImportRow], list[str], list[ShippingImportAdjustment]]:
    workbook = load_uploaded_workbook(content, file_label="中通发货文件")
    if _is_template_shipping_workbook(workbook):
        issue_number = _parse_issue_number(_read_basic_info(workbook).get("期号"))
        rows, zero_quantity_warnings = exclude_zero_quantity_shipping_rows(
            _read_shipping_rows(workbook)
        )
        rows, recurring_warnings = exclude_recurring_shipping_import_rows(
            rows, year=recurring_year
        )
        rows, warnings, adjustments = normalize_shipping_sub_channels_with_adjustments(
            rows
        )
        warnings[:0] = zero_quantity_warnings
        warnings.extend(recurring_warnings)
        return issue_number, rows, warnings, adjustments
    if is_original_zto_shipping_workbook(workbook):
        issue_number = _parse_issue_number(read_original_zto_shipping_basic_info(workbook).get("期号"))
        rows, zero_quantity_warnings = exclude_zero_quantity_shipping_rows(
            read_original_zto_shipping_rows_raw(workbook)
        )
        rows, recurring_warnings = exclude_recurring_shipping_import_rows(
            rows, year=recurring_year
        )
        rows, warnings, adjustments = normalize_shipping_sub_channels_with_adjustments(rows)
        warnings[:0] = zero_quantity_warnings
        warnings.extend(recurring_warnings)
        return issue_number, rows, warnings, adjustments
    raise HTTPException(
        status_code=400,
        detail="中通发货文件格式不支持，请上传系统发货明细模板或原始中通多工作表文件",
    )


def _confirmed_shipping_total(db: Session, issue_id: int) -> int | None:
    snapshot = (
        db.query(IssueAuditSnapshot)
        .filter(
            IssueAuditSnapshot.issue_id == issue_id,
            IssueAuditSnapshot.snapshot_type == "confirm",
        )
        .order_by(IssueAuditSnapshot.created_at.desc(), IssueAuditSnapshot.id.desc())
        .first()
    )
    return snapshot.shipping_total if snapshot else None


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


def preview_shipping_plan_import(
    db: Session,
    *,
    issue_id: int,
    filename: str,
    content: bytes,
) -> ShippingPlanImportPreviewOut:
    issue = db.query(Issue).filter(Issue.id == issue_id).first()
    if not issue:
        raise HTTPException(status_code=404, detail="刊期不存在")

    file_issue_number, rows, warnings, adjustments = _parse_shipping_file(
        content,
        recurring_year=issue.publish_date.year,
    )
    errors: list[str] = []
    if file_issue_number is None:
        errors.append("无法从中通文件识别期号，请检查基本信息或原表标题")
    elif file_issue_number != issue.issue_number:
        errors.append(f"文件期号为 {file_issue_number}，当前页面为 {issue.issue_number} 期，不能导入")
    if not rows:
        errors.append("文件中没有可导入的发货明细")
    negative_rows = [index + 1 for index, row in enumerate(rows) if row.quantity < 0]
    if negative_rows:
        errors.append(f"发现 {len(negative_rows)} 条负数份数，不能导入")

    replaceable = (
        db.query(ShippingDetail)
        .filter(*_replaceable_filter(issue.issue_number))
        .order_by(ShippingDetail.id)
        .all()
    )
    protected_rows = [detail for detail in replaceable if _has_fulfillment_history(detail)]
    try:
        require_unlinked_shipping(db, [detail.id for detail in replaceable], lock=False)
    except HTTPException as exc:
        errors.append(exc.detail)
    if protected_rows:
        errors.append(
            f"现有明细中有 {len(protected_rows)} 条已经关联运单、实发或核销记录，"
            "为保护发货历史不能整批替换，请先人工核对这些记录"
        )

    preserved = _preserved_plan(db, issue.issue_number)
    recurring_rows = recurring_shipping_details_for_issue(
        db,
        issue_number=issue.issue_number,
        year=issue.publish_date.year,
    )
    imported_quantity = sum(row.quantity or 0 for row in rows)
    replaced_quantity = sum(detail.quantity or 0 for detail in replaceable)
    preserved_quantity = sum(detail.quantity or 0 for detail in preserved)
    resulting_quantity = imported_quantity + preserved_quantity
    report_total = compute_zt_report_totals(db, [issue.id]).get(issue.id, 0)
    confirmed_total = _confirmed_shipping_total(db, issue.id)
    if report_total != resulting_quantity:
        warnings.append(
            f"导入后的当前计划为 {resulting_quantity} 份，与报数中的中通合计 {report_total} 份相差 "
            f"{abs(report_total - resulting_quantity)} 份；导入不会修改已确认印数"
        )

    session_id = ""
    if not errors:
        session_id = save_history_import_session({
            "kind": "shipping_plan_replace",
            "issue_id": issue.id,
            "issue_number": issue.issue_number,
            "filename": filename,
            "rows": [row.model_dump() for row in rows],
            "adjustment_count": len(adjustments),
            "replaceable_signature": _detail_signature(replaceable),
            "preserved_signature": _detail_signature(preserved),
            "recurring_shipping_signature": recurring_shipping_detail_signature(recurring_rows),
        })

    return ShippingPlanImportPreviewOut(
        issue_id=issue.id,
        issue_number=issue.issue_number,
        filename=filename,
        import_session_id=session_id,
        can_commit=not errors,
        errors=errors,
        warnings=warnings,
        imported_row_count=len(rows),
        imported_quantity=imported_quantity,
        replaced_row_count=len(replaceable),
        replaced_quantity=replaced_quantity,
        preserved_row_count=len(preserved),
        preserved_quantity=preserved_quantity,
        resulting_row_count=len(rows) + len(preserved),
        resulting_quantity=resulting_quantity,
        report_zto_total=report_total,
        confirmed_shipping_total=confirmed_total,
        sample_rows=rows[:8],
        adjustments=adjustments,
    )


def _detail_from_row(issue_number: int, row: ShippingImportRow) -> ShippingDetail:
    return ShippingDetail(
        issue_number=issue_number,
        sheet_name=row.sheet_name,
        channel=row.channel,
        sub_channel=row.sub_channel or None,
        transport=row.transport,
        frequency=row.frequency,
        status=row.status,
        name=row.name,
        address=row.address,
        phone=row.phone,
        quantity=row.quantity,
        deadline=row.deadline,
        notes=row.notes,
        extra_info=row.extra_info,
        station_name=row.station_name,
        station_hall=row.station_hall,
        contact_person=row.contact_person,
        seq_number=row.seq_number,
        period_count=row.period_count,
        confirmation=row.confirmation,
        company=row.company,
        source_type=ShippingDetailSourceType.historical_import,
    )


def commit_shipping_plan_import(
    db: Session,
    *,
    issue_id: int,
    import_session_id: str,
    reason: str,
    user: User,
    adjustments_confirmed: bool = False,
) -> ShippingPlanImportCommitOut:
    payload = get_history_import_session(import_session_id)
    if payload is None or payload.get("kind") != "shipping_plan_replace":
        raise HTTPException(status_code=400, detail="导入预览已过期，请重新上传并预览")
    if payload.get("issue_id") != issue_id:
        raise HTTPException(status_code=400, detail="导入预览不属于当前刊期")
    if payload.get("adjustment_count", 0) > 0 and not adjustments_confirmed:
        raise HTTPException(status_code=400, detail="请先逐条核对并确认自动调整明细")

    issue = db.query(Issue).filter(Issue.id == issue_id).with_for_update().first()
    if not issue or issue.issue_number != payload.get("issue_number"):
        raise HTTPException(status_code=404, detail="刊期不存在或已发生变化")
    replaceable = (
        db.query(ShippingDetail)
        .filter(*_replaceable_filter(issue.issue_number))
        .order_by(ShippingDetail.id)
        .populate_existing()
        .with_for_update()
        .all()
    )
    if _detail_signature(replaceable) != payload.get("replaceable_signature"):
        raise HTTPException(status_code=409, detail="预览后本期发货明细已发生变化，请重新预览")
    if any(_has_fulfillment_history(detail) for detail in replaceable):
        raise HTTPException(status_code=409, detail="本期明细已关联新的运单或核销记录，请重新预览")

    recurring_rows = recurring_shipping_details_for_issue(
        db,
        issue_number=issue.issue_number,
        year=issue.publish_date.year,
        for_update=True,
    )
    if recurring_shipping_detail_signature(recurring_rows) != payload.get(
        "recurring_shipping_signature", []
    ):
        raise HTTPException(status_code=409, detail="本期系统固定明细已发生变化，请重新预览")

    preserved = _preserved_plan(db, issue.issue_number, lock=True)
    if _detail_signature(preserved) != payload.get("preserved_signature"):
        errors = recurring_shipping_invariant_errors(
            db, issue_number=issue.issue_number, year=issue.publish_date.year, for_update=True,
        )
        if errors:
            raise HTTPException(status_code=409, detail=errors[0])
        raise HTTPException(status_code=409, detail="预览后保留的有效计划已变化，请重新预览")

    rows = [ShippingImportRow(**row) for row in payload.get("rows", [])]
    if any(row.quantity <= 0 for row in rows):
        raise HTTPException(status_code=409, detail="导入会话中仍包含0份或负数明细，请重新预览")
    filtered_rows, _warnings = exclude_recurring_shipping_import_rows(
        rows,
        year=issue.publish_date.year,
    )
    if len(filtered_rows) != len(rows):
        raise HTTPException(status_code=409, detail="导入会话中仍包含系统固定明细，请重新预览")
    old_quantity = sum(detail.quantity or 0 for detail in replaceable)
    old_ids = [detail.id for detail in replaceable]
    require_unlinked_shipping(db, old_ids)
    for detail in replaceable:
        delete_plan_status_adjustments(db, detail=detail, user=user)
        db.delete(detail)
    db.flush()
    imported_details: list[ShippingDetail] = []
    for row in rows:
        detail = _detail_from_row(issue.issue_number, row)
        db.add(detail)
        imported_details.append(detail)
    db.flush()
    recurring_errors = recurring_shipping_invariant_errors(
        db,
        issue_number=issue.issue_number,
        year=issue.publish_date.year,
        for_update=True,
    )
    if recurring_errors:
        raise HTTPException(status_code=409, detail=recurring_errors[0])

    # A legacy clear could leave confirmed import rows without their deleted
    # package/detail links. Reconnect those preserved rows to the newly imported
    # plan before publishing the replacement result.
    from app.services.shipping_waybill_service import restore_orphaned_confirmed_waybills

    restore_result = restore_orphaned_confirmed_waybills(db, issue=issue)
    for detail in imported_details:
        sync_plan_status_adjustment(db, detail=detail, user=user)

    preserved_count = len(preserved)
    new_quantity = sum(row.quantity or 0 for row in rows)
    preserved_quantity = sum(detail.quantity for detail in preserved)
    record_operation(
        db,
        user=user,
        table_name="shipping_details",
        record_id=0,
        record_name=f"重新上传{issue.issue_number}期中通明细",
        action="replace_shipping",
        issue_number=issue.issue_number,
        changes={
            "filename": payload.get("filename"),
            "reason": reason.strip(),
            "automatic_adjustment_count": payload.get("adjustment_count", 0),
            "deleted_count": len(replaceable),
            "deleted_ids": old_ids,
            "old_quantity": old_quantity,
            "created_count": len(rows),
            "new_quantity": new_quantity,
            "preserved_count": preserved_count,
            "preserved_quantity": preserved_quantity,
            "restored_waybill_rows": restore_result.restored_rows,
            "restored_waybill_quantity": restore_result.restored_quantity,
            "unresolved_waybill_rows": restore_result.unresolved_rows,
            "restored_adjustment_count": restore_result.restored_adjustments,
            "restored_deferral_count": restore_result.restored_deferrals,
        },
    )
    db.commit()
    pop_history_import_session(import_session_id)
    return ShippingPlanImportCommitOut(
        issue_id=issue.id,
        issue_number=issue.issue_number,
        deleted_count=len(replaceable),
        created_count=len(rows),
        preserved_count=preserved_count,
        resulting_quantity=new_quantity + preserved_quantity,
        restored_waybill_rows=restore_result.restored_rows,
        restored_waybill_quantity=restore_result.restored_quantity,
        unresolved_waybill_rows=restore_result.unresolved_rows,
        restored_adjustment_count=restore_result.restored_adjustments,
        restored_deferral_count=restore_result.restored_deferrals,
    )
