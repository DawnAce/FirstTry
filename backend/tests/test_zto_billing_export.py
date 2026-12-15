"""验证月账核对表只含筛选后的结构化信息。"""
from datetime import date, datetime
from io import BytesIO

from openpyxl import load_workbook

from app.schemas.zto_billing import Batch, Line, Review
from app.services.zto_bill_parser import BillRow
from app.services.zto_billing_export import export_billing


def _batch() -> Batch:
    return Batch(
        id=77, month="2026-11", version=3, partner_id=8, partner_name="不导出机构", status="draft",
        files=["不导出原件.xlsx"], warnings=["不导出警告文本"], warning_reason="不导出说明",
        total=3, pending=1, reviewed=1, original_amount="29.50", calculated_amount="23.00",
        expected_amount="17.50", exempt_amount="5.00", final_amount="20.50",
        cbj_amount="5", bs_amount="15.5", mixed_cost="15.50", cbj_cost="5", bs_cost="0",
        cbj_settlement_id=None, bs_settlement_id=None, confirmed_at=None,
    )


def test_reviewed_filtered_export_is_anonymous_and_keeps_numeric_evidence() -> None:
    source = BillRow(
        sheet="经营报", row=7, publication="cbj", tracking_no="12345678901234",
        shipped_date=None, quantity=3, weight_g="1300", amount="19.5", kind="freight",
        province="不导出地址", billing_warning="不导出提示",
    )
    reviewed = Line(
        id=88, tracking_no=source.tracking_no, source=source, shipped_date=date(2026, 11, 11),
        status="reviewed", cost_publication="cbj", responsibility="mixed", flags=["不导出异常原文"],
        expected_weight_g=1450, calculated_amount="8.5", expected_amount="8.5", difference=11,
        final_amount="15.50", review=Review(
            decision="adjust", amount="15.5", publication="bs", cost_publication="mixed",
            reason="不导出备注", reviewer="不导出姓名", reviewed_at=datetime(2026, 11, 11),
        ),
    )
    pending = Line(id=89, tracking_no="=不导出表达式()", status="pending", final_amount=None, review=None)
    book = load_workbook(BytesIO(export_billing(_batch(), iter([reviewed, pending]))))
    assert book.sheetnames == ["对账汇总", "核对明细"]
    for sheet in book:
        for row in sheet:
            for cell in row:
                assert cell.data_type != "f"
                assert "不导出" not in str(cell.value) and source.tracking_no not in str(cell.value)
    summary = {label: (month, selected) for label, month, selected in book["对账汇总"].values}
    assert summary["核对条数"] == (3, 2)
    assert summary["原账金额"] == (29.5, 19.5)
    assert summary["确认金额"] == (20.5, 15.5)
    assert summary["商学院开票金额"] == (15.5, 15.5)
    assert summary["混寄成本"] == (15.5, 15.5)
    sheet = book["核对明细"]
    headers, first, second = list(sheet.values)
    row = dict(zip(headers, first, strict=True))
    assert row["原表行号"] == 7 and row["运单号（脱敏）"] == "123****1234"
    assert row["核实处理"] == "调整金额" and row["成本归属"] == "混寄"
    assert row["原账金额"] == 19.5 and row["复算金额"] == 8.5 and row["差额"] == 11
    assert row["确认金额"] == 15.5 and row["实发日期"].date() == reviewed.shipped_date
    assert second[headers.index("确认金额")] is None and second[headers.index("原表行号")] is None


def test_empty_filter_keeps_month_total_and_empty_details() -> None:
    book = load_workbook(BytesIO(export_billing(_batch(), [])))
    assert book["核对明细"].max_row == 1
    summary = {label: (month, selected) for label, month, selected in book["对账汇总"].values}
    assert summary["核对条数"] == (3, 0)
    assert summary["确认金额"] == (20.5, 0)
