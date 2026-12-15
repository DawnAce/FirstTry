import io
from datetime import date, datetime

import pytest
from fastapi import HTTPException
from openpyxl import Workbook, load_workbook
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.models import (
    Issue,
    IssueAuditSnapshot,
    IssueStatus,
    OperationLog,
    ReportEntry,
    ShippingDetail,
    ShippingFulfillmentAdjustment,
    ShippingDetailSourceType,
    ShippingDetailSyncStatus,
    ShippingPackage,
    ShippingWaybillImportBatch,
    ShippingWaybillImportRow,
    User,
    UserRole,
    WaybillImportStatus,
    WaybillMatchStatus,
)
from app.services.shipping_plan_import_service import (
    commit_shipping_plan_import,
    preview_shipping_plan_import,
)
from app.services.recurring_shipping_detail_service import SHANGYOU_GOVERNMENT_RECIPIENTS
from app.services.shipping_waybill_service import fulfillment_summary


HEADERS = [
    "工作表名称", "渠道", "子渠道", "运输方式", "频次", "状态",
    "姓名", "地址", "电话", "数量", "截止日期", "备注", "附加信息",
    "网点名称", "网点大厅", "联系人", "序号", "期数", "公司",
]


def shipping_file(issue_number: int, quantities: tuple[int, ...] = (6, 4)) -> bytes:
    workbook = Workbook()
    basic = workbook.active
    basic.title = "基本信息"
    basic.append(["字段", "值"])
    basic.append(["期号", issue_number])
    basic.append(["出版日期", "2026-01-26"])
    sheet = workbook.create_sheet("发货明细")
    sheet.append(HEADERS)
    for index, quantity in enumerate(quantities, start=1):
        sheet.append([
            "每周（读者）", "个人订阅", "", "中通物流", "周", "正常",
            f"测试{index}", f"北京市测试路{index}号", f"1380000000{index}", quantity,
            "长期", "", "", "", "", "", index, issue_number, "",
        ])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def shipping_file_with_adjustment(issue_number: int) -> bytes:
    workbook = load_workbook(io.BytesIO(shipping_file(issue_number)))
    sheet = workbook["发货明细"]
    sheet["C2"] = "20260122新增"
    sheet["L2"] = "送前联系"
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def shipping_file_with_stopped_row(issue_number: int) -> bytes:
    workbook = load_workbook(io.BytesIO(shipping_file(issue_number, quantities=(1, 10))))
    workbook["发货明细"]["F2"] = "停发"
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def shipping_file_with_fixed_rows(issue_number: int) -> bytes:
    workbook = load_workbook(io.BytesIO(shipping_file(issue_number)))
    sheet = workbook["发货明细"]
    for recipient in SHANGYOU_GOVERNMENT_RECIPIENTS:
        sheet.append([
            "上犹", "赠阅", "政府", "邮政物流", "周", "正常",
            recipient["name"], recipient["address"], recipient["phone"], recipient["quantity"],
            "", "政府赠报，邮政", "", "", "", "", None, None, "上犹县政府",
        ])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def add_recurring_rows(db, issue_number: int) -> None:
    for recipient in SHANGYOU_GOVERNMENT_RECIPIENTS:
        db.add(ShippingDetail(
            issue_number=issue_number,
            sheet_name="上犹",
            channel="赠阅",
            sub_channel="政府",
            transport="邮政物流",
            frequency="周",
            status="正常",
            name=recipient["name"],
            address=recipient["address"],
            phone=recipient["phone"],
            quantity=recipient["quantity"],
            source_type=ShippingDetailSourceType.recurring_generated,
        ))
    db.commit()


@pytest.fixture()
def db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(autocommit=False, autoflush=False, bind=engine)()
    yield session
    session.close()


def add_issue(db, issue_number: int = 2638) -> Issue:
    issue = Issue(
        issue_number=issue_number,
        publish_date=date(2026, 1, 26),
        status=IssueStatus.confirmed,
    )
    db.add(issue)
    db.flush()
    db.add(ReportEntry(
        issue_id=issue.id,
        category="zto",
        sub_category="中通物流公司",
        destination="中通物流公司",
        value=11,
        is_variable=False,
    ))
    db.add(IssueAuditSnapshot(
        issue_id=issue.id,
        snapshot_type="confirm",
        report_total=11,
        shipping_total=11,
        delta=0,
        is_match=True,
    ))
    db.commit()
    return issue


def admin() -> User:
    return User(id=1, username="admin", role=UserRole.admin, password_hash="x")


def test_preview_allows_refill_after_issue_was_cleared(db):
    issue = add_issue(db)

    preview = preview_shipping_plan_import(
        db,
        issue_id=issue.id,
        filename="2638中通明细.xlsx",
        content=shipping_file(2638),
    )

    assert preview.can_commit is True
    assert preview.imported_row_count == 2
    assert preview.imported_quantity == 10
    assert preview.replaced_row_count == 0
    assert preview.resulting_quantity == 10
    assert preview.confirmed_shipping_total == 11
    assert any("不会修改已确认印数" in warning for warning in preview.warnings)


def test_preview_discards_every_zero_quantity_shipping_row(db):
    issue = add_issue(db)

    preview = preview_shipping_plan_import(
        db,
        issue_id=issue.id,
        filename="2638中通明细.xlsx",
        content=shipping_file(2638, quantities=(6, 0, 4)),
    )

    assert preview.can_commit is True
    assert preview.imported_row_count == 2
    assert preview.imported_quantity == 10
    assert all(row.quantity > 0 for row in preview.sample_rows)
    assert any("已忽略 1 条0份发货明细" in warning for warning in preview.warnings)


def test_commit_links_stopped_row_and_allows_safe_reupload(db):
    issue = add_issue(db)
    content = shipping_file_with_stopped_row(issue.issue_number)

    first_preview = preview_shipping_plan_import(
        db,
        issue_id=issue.id,
        filename="2638中通明细.xlsx",
        content=content,
    )
    first_result = commit_shipping_plan_import(
        db,
        issue_id=issue.id,
        import_session_id=first_preview.import_session_id,
        reason="首次导入停发计划",
        user=admin(),
    )

    assert first_result.created_count == 2
    adjustment = db.query(ShippingFulfillmentAdjustment).one()
    assert adjustment.source == "plan_status"
    assert adjustment.quantity == 1
    assert adjustment.shipping_detail.status == "停发"

    second_preview = preview_shipping_plan_import(
        db,
        issue_id=issue.id,
        filename="2638中通明细.xlsx",
        content=content,
    )
    assert second_preview.can_commit is True
    commit_shipping_plan_import(
        db,
        issue_id=issue.id,
        import_session_id=second_preview.import_session_id,
        reason="复核后重新上传停发计划",
        user=admin(),
    )

    assert db.query(ShippingFulfillmentAdjustment).count() == 1
    replacement = db.query(ShippingFulfillmentAdjustment).one()
    assert replacement.shipping_detail is not None
    assert replacement.shipping_detail.status == "停发"


def test_preview_returns_each_automatic_adjustment_for_confirmation(db):
    issue = add_issue(db)

    preview = preview_shipping_plan_import(
        db,
        issue_id=issue.id,
        filename="2638中通明细.xlsx",
        content=shipping_file_with_adjustment(2638),
    )

    assert preview.can_commit is True
    assert len(preview.adjustments) == 1
    adjustment = preview.adjustments[0]
    assert adjustment.sheet_name == "每周（读者）"
    assert adjustment.name == "测试1"
    assert adjustment.quantity == 6
    assert adjustment.original_value == "20260122新增"
    assert adjustment.resulting_value == ""
    assert adjustment.original_notes == "送前联系"
    assert adjustment.resulting_notes == "送前联系；历史说明：20260122新增"
    assert adjustment.operation == "将非标准子渠道移入备注，并清空子渠道"

    with pytest.raises(HTTPException) as exc:
        commit_shipping_plan_import(
            db,
            issue_id=issue.id,
            import_session_id=preview.import_session_id,
            reason="核对自动调整",
            user=admin(),
        )
    assert exc.value.status_code == 400
    assert "确认自动调整明细" in exc.value.detail

    result = commit_shipping_plan_import(
        db,
        issue_id=issue.id,
        import_session_id=preview.import_session_id,
        reason="核对自动调整",
        user=admin(),
        adjustments_confirmed=True,
    )
    assert result.created_count == 2


def test_template_reupload_ignores_fixed_rows_and_preserves_generated_plan(db):
    issue = add_issue(db)
    add_recurring_rows(db, issue.issue_number)

    preview = preview_shipping_plan_import(
        db,
        issue_id=issue.id,
        filename="2638中通明细.xlsx",
        content=shipping_file_with_fixed_rows(issue.issue_number),
    )

    assert preview.can_commit is True
    assert preview.imported_row_count == 2
    assert preview.imported_quantity == 10
    assert preview.preserved_row_count == 3
    assert preview.preserved_quantity == 30
    assert preview.resulting_row_count == 5
    assert preview.resulting_quantity == 40
    assert any("会忽略该30份明细" in warning for warning in preview.warnings)

    result = commit_shipping_plan_import(
        db,
        issue_id=issue.id,
        import_session_id=preview.import_session_id,
        reason="核对固定明细去重",
        user=admin(),
    )
    rows = db.query(ShippingDetail).filter(
        ShippingDetail.issue_number == issue.issue_number
    ).all()
    assert result.created_count == 2
    assert result.preserved_count == 3
    assert len(rows) == 5
    assert sum(row.quantity or 0 for row in rows) == 40


def test_commit_rejects_new_nonreplaceable_fixed_duplicate_after_preview(db):
    issue = add_issue(db)
    add_recurring_rows(db, issue.issue_number)
    preview = preview_shipping_plan_import(
        db,
        issue_id=issue.id,
        filename="2638中通明细.xlsx",
        content=shipping_file(issue.issue_number),
    )
    recipient = SHANGYOU_GOVERNMENT_RECIPIENTS[0]
    db.add(ShippingDetail(
        issue_number=issue.issue_number,
        sheet_name="订单生成",
        channel="赠阅",
        name=recipient["name"],
        address=recipient["address"],
        phone=recipient["phone"],
        quantity=recipient["quantity"],
        source_type=ShippingDetailSourceType.order_generated,
    ))
    db.commit()

    with pytest.raises(HTTPException) as exc:
        commit_shipping_plan_import(
            db,
            issue_id=issue.id,
            import_session_id=preview.import_session_id,
            reason="并发冲突测试",
            user=admin(),
        )

    assert exc.value.status_code == 409
    assert "固定收件人" in exc.value.detail


def test_commit_replaces_manual_rows_and_preserves_generated_rows(db):
    issue = add_issue(db)
    old = ShippingDetail(
        issue_number=2638,
        sheet_name="旧文件",
        channel="个人订阅",
        name="旧记录",
        quantity=3,
        source_type=ShippingDetailSourceType.manual,
    )
    generated = ShippingDetail(
        issue_number=2638,
        sheet_name="订单生成",
        channel="个人订阅",
        name="订单记录",
        quantity=1,
        source_type=ShippingDetailSourceType.order_generated,
    )
    db.add_all([old, generated])
    db.commit()
    old_id = old.id
    generated_id = generated.id

    preview = preview_shipping_plan_import(
        db,
        issue_id=issue.id,
        filename="2638中通明细.xlsx",
        content=shipping_file(2638),
    )
    result = commit_shipping_plan_import(
        db,
        issue_id=issue.id,
        import_session_id=preview.import_session_id,
        reason="修正测试文件",
        user=admin(),
    )

    assert result.deleted_count == 1
    assert result.created_count == 2
    assert result.preserved_count == 1
    assert result.resulting_quantity == 11
    assert db.get(ShippingDetail, old_id) is None
    assert db.get(ShippingDetail, generated_id) is not None
    imported = db.query(ShippingDetail).filter(
        ShippingDetail.source_type == ShippingDetailSourceType.historical_import
    ).all()
    assert len(imported) == 2
    log = db.query(OperationLog).filter(OperationLog.action == "replace_shipping").one()
    assert log.changes["reason"] == "修正测试文件"
    assert log.changes["old_quantity"] == 3
    assert log.changes["new_quantity"] == 10


def test_preview_rejects_another_issue_file(db):
    issue = add_issue(db)

    preview = preview_shipping_plan_import(
        db,
        issue_id=issue.id,
        filename="错误期号.xlsx",
        content=shipping_file(2639),
    )

    assert preview.can_commit is False
    assert any("文件期号为 2639" in error for error in preview.errors)


def test_reimport_does_not_count_makeups_or_orphans_in_preserved_plan(db):
    issue = add_issue(db)
    db.add_all([
        ShippingDetail(issue_number=2638, sheet_name="合成", channel="合成", name="孤立", quantity=8,
                       source_type=ShippingDetailSourceType.order_generated, sync_status=ShippingDetailSyncStatus.orphaned),
        ShippingDetail(issue_number=2638, sheet_name="合成", channel="合成", name="补发", quantity=6,
                       source_type=ShippingDetailSourceType.complaint_makeup),
    ])
    db.commit()
    preview = preview_shipping_plan_import(db, issue_id=issue.id, filename="合成.xlsx", content=shipping_file(2638))
    assert preview.preserved_quantity == 0
    assert preview.resulting_quantity == 10
    result = commit_shipping_plan_import(db, issue_id=issue.id, import_session_id=preview.import_session_id,
                                         reason="合成计划", user=admin())
    assert result.resulting_quantity == fulfillment_summary(db, issue.id).planned_quantity == 10
    assert db.query(ShippingDetail).count() == 4


def test_preview_blocks_replacement_of_shipped_history(db):
    issue = add_issue(db)
    db.add(ShippingDetail(
        issue_number=2638,
        sheet_name="旧文件",
        channel="个人订阅",
        name="已经发货",
        quantity=3,
        shipped_quantity=3,
        source_type=ShippingDetailSourceType.manual,
    ))
    db.commit()

    preview = preview_shipping_plan_import(
        db,
        issue_id=issue.id,
        filename="2638中通明细.xlsx",
        content=shipping_file(2638),
    )

    assert preview.can_commit is False
    assert any("已经关联运单、实发或核销记录" in error for error in preview.errors)


def test_commit_rejects_stale_preview(db):
    issue = add_issue(db)
    detail = ShippingDetail(
        issue_number=2638,
        sheet_name="旧文件",
        channel="个人订阅",
        name="旧记录",
        quantity=3,
        source_type=ShippingDetailSourceType.manual,
    )
    db.add(detail)
    db.commit()
    preview = preview_shipping_plan_import(
        db,
        issue_id=issue.id,
        filename="2638中通明细.xlsx",
        content=shipping_file(2638),
    )
    detail.quantity = 4
    db.commit()

    with pytest.raises(HTTPException) as exc:
        commit_shipping_plan_import(
            db,
            issue_id=issue.id,
            import_session_id=preview.import_session_id,
            reason="修正测试文件",
            user=admin(),
        )

    assert exc.value.status_code == 409
    assert "重新预览" in exc.value.detail


def test_commit_restores_orphaned_confirmed_waybills(db):
    issue = add_issue(db)
    batch = ShippingWaybillImportBatch(
        issue_id=issue.id,
        issue_number=issue.issue_number,
        filename="历史运单.xlsx",
        file_hash="orphaned-confirmed-waybills",
        status=WaybillImportStatus.confirmed.value,
        expected_quantity=11,
        parsed_quantity=10,
        matched_quantity=10,
        pending_quantity=1,
        matched_rows=3,
        unmatched_rows=0,
        warning_count=0,
        confirmed_at=datetime(2026, 1, 26, 12, 0, 0),
    )
    db.add(batch)
    db.flush()
    db.add_all([
        ShippingWaybillImportRow(
            batch_id=batch.id,
            source_sheet="中通",
            source_row=2,
            carrier="中通",
            tracking_no="7359281752001",
            recipient_name="测试1",
            phone="13800000001",
            address="北京市测试路1号",
            quantity=6,
            no_tracking_required=False,
            match_status=WaybillMatchStatus.matched.value,
        ),
        ShippingWaybillImportRow(
            batch_id=batch.id,
            source_sheet="中通",
            source_row=3,
            carrier="中通",
            tracking_no="7359281752002",
            recipient_name="测试2",
            phone="13800000002",
            address="拆分包裹地址A",
            quantity=2,
            no_tracking_required=False,
            match_status=WaybillMatchStatus.matched.value,
        ),
        ShippingWaybillImportRow(
            batch_id=batch.id,
            source_sheet="中通",
            source_row=4,
            carrier="中通",
            tracking_no="7359281752003",
            recipient_name="测试2",
            phone="13800000002",
            address="拆分包裹地址B",
            quantity=2,
            no_tracking_required=False,
            match_status=WaybillMatchStatus.matched.value,
        ),
    ])
    db.commit()

    preview = preview_shipping_plan_import(
        db,
        issue_id=issue.id,
        filename="2638中通明细.xlsx",
        content=shipping_file(2638, quantities=(6, 4)),
    )
    result = commit_shipping_plan_import(
        db,
        issue_id=issue.id,
        import_session_id=preview.import_session_id,
        reason="恢复计划和历史运单关联",
        user=admin(),
    )

    assert result.restored_waybill_rows == 3
    assert result.restored_waybill_quantity == 10
    assert result.unresolved_waybill_rows == 0
    assert db.query(ShippingPackage).count() == 3
    assert sum(package.quantity for package in db.query(ShippingPackage).all()) == 10
    restored_batch = db.get(ShippingWaybillImportBatch, batch.id)
    assert all(row.shipping_detail_id is not None for row in restored_batch.rows)
    assert all(row.package is not None for row in restored_batch.rows)
    detail_quantities = {
        detail.name: detail.physical_shipped_quantity
        for detail in db.query(ShippingDetail).filter(ShippingDetail.issue_number == issue.issue_number)
    }
    assert detail_quantities == {"测试1": 6, "测试2": 4}
    summary = fulfillment_summary(db, issue.id)
    assert summary.actual_shipped_quantity == 10
    assert summary.unexplained_pending_quantity == 1
