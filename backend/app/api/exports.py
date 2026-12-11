import io
import zipfile
from urllib.parse import quote
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session
from app.database import get_db
from app.models import Issue, IssueAuditSnapshot, IssueStatus, ShippingDetail, User, UserRole
from app.auth import get_current_user
from app.services.issue_service import compute_zt_report_totals
from app.services.operation_log_service import record_operation
from app.services.excel_service import (
    export_report_excel, export_shipping_excel,
    get_report_filename, get_shipping_filename, shipping_plan_rows, shipping_plan_total,
)

router = APIRouter(prefix="/api/issues/{issue_id}/export", tags=["export"])

def _get_export_ready_issue(
    db: Session, issue_id: int, *, include_shipping: bool = False,
) -> tuple[Issue, int, int, list[ShippingDetail] | None]:
    issue = db.query(Issue).filter(Issue.id == issue_id).first()
    if not issue:
        raise HTTPException(status_code=404, detail="刊期不存在")
    if issue.status not in {IssueStatus.confirmed, IssueStatus.exported}:
        raise HTTPException(status_code=409, detail="报数尚未确认，不能正式导出")
    report_total = compute_zt_report_totals(db, [issue_id]).get(issue_id, 0)
    # The workbook receives these exact rows so it cannot diverge from the gate.
    plan_rows = shipping_plan_rows(db, issue.issue_number) if include_shipping else None
    shipping_total = (
        sum(row.quantity for row in plan_rows) if plan_rows is not None
        else shipping_plan_total(db, issue.issue_number)
    )
    if report_total != shipping_total:
        raise HTTPException(
            status_code=409,
            detail=f"中通份数不一致：报数 {report_total} 份，发货明细 {shipping_total} 份",
        )
    return issue, report_total, shipping_total, plan_rows


def _require_shipping_export_permission(user: User) -> None:
    if user.role == UserRole.viewer:
        raise HTTPException(status_code=403, detail="只读账号不能导出包含收件信息的发货原件")


def _persist_export_snapshot(
    issue: Issue,
    snapshot_type: str,
    report_total: int,
    shipping_total: int,
    db: Session,
) -> None:
    db.add(
        IssueAuditSnapshot(
            issue_id=issue.id,
            snapshot_type=snapshot_type,
            report_total=report_total,
            shipping_total=shipping_total,
            delta=report_total - shipping_total,
            is_match=True,
        )
    )


def _should_audit_export(user: User) -> bool:
    """Viewer downloads must not change logs or audit snapshots."""
    return user.role.value != "viewer"


@router.get("/report")
def export_report(issue_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    issue, report_total, shipping_total, _ = _get_export_ready_issue(db, issue_id)

    output = export_report_excel(issue_id, db)
    if _should_audit_export(user):
        record_operation(
            db,
            user=user,
            table_name="exports",
            record_id=issue.id,
            record_name=f"第{issue.issue_number}期",
            action="export_report",
            issue_number=issue.issue_number,
        )
        _persist_export_snapshot(issue, "report_export", report_total, shipping_total, db)
        db.commit()
    filename = get_report_filename(issue)
    return StreamingResponse(
        output,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


@router.get("/shipping")
def export_shipping(issue_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """下载经对账的中通发货原件，只允许非只读账号。"""
    _require_shipping_export_permission(user)
    issue, report_total, shipping_total, plan_rows = _get_export_ready_issue(db, issue_id, include_shipping=True)

    output = export_shipping_excel(issue_id, db, plan_rows=plan_rows)
    if _should_audit_export(user):
        record_operation(
            db,
            user=user,
            table_name="exports",
            record_id=issue.id,
            record_name=f"第{issue.issue_number}期",
            action="export_shipping",
            issue_number=issue.issue_number,
        )
        _persist_export_snapshot(issue, "shipping_export", report_total, shipping_total, db)
        db.commit()
    filename = get_shipping_filename(issue)
    return StreamingResponse(
        output,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


@router.get("/all")
def export_all(issue_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """下载报数和发货原件，沿用同一发货门禁和权限。"""
    _require_shipping_export_permission(user)
    issue, report_total, shipping_total, plan_rows = _get_export_ready_issue(db, issue_id, include_shipping=True)

    report_bytes = export_report_excel(issue_id, db)
    shipping_bytes = export_shipping_excel(issue_id, db, plan_rows=plan_rows)
    if _should_audit_export(user):
        record_operation(
            db,
            user=user,
            table_name="exports",
            record_id=issue.id,
            record_name=f"第{issue.issue_number}期",
            action="export_all",
            issue_number=issue.issue_number,
        )
        _persist_export_snapshot(issue, "report_export", report_total, shipping_total, db)
        _persist_export_snapshot(issue, "shipping_export", report_total, shipping_total, db)
        db.commit()

    zip_buffer = io.BytesIO()
    with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(get_report_filename(issue), report_bytes.read())
        zf.writestr(get_shipping_filename(issue), shipping_bytes.read())

    zip_buffer.seek(0)
    return StreamingResponse(
        zip_buffer,
        media_type="application/zip",
        headers={"Content-Disposition": f"attachment; filename=issue_{issue.issue_number}.zip"},
    )
