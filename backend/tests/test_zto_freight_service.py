"""实际发货、合寄与中通月度账单复算。所有明细均为内存库合成数据。"""
from datetime import date, datetime
from decimal import Decimal

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, event, update
from sqlalchemy.orm import Session

from app.database import Base
from app.models import (
    Issue, Order, OrderItem, ShippingDetail, ShippingFulfillmentAdjustment,
    ShippingPackage, ShippingPackageAllocation,
)
from app.models.zto_billing import ZtoIssueWeight
from app.services import zto_freight_service as freight
from app.services.zto_bill_parser import BillRow
from app.services.zto_freight_service import reconcile

MONTH = "2026-09"
DAY = datetime(2026, 9, 1)
OLD = datetime(2026, 8, 31, 23, 59, 59)
WEIGHTS = {("cbj", "3001"): Decimal("500"), ("cbj", "3002"): Decimal("250")}


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as session:
        session.add_all([
            Issue(id=41, issue_number=3001, publish_date=date(2026, 7, 2)),
            Issue(id=42, issue_number=3002, publish_date=date(2026, 7, 9)),
            Order(id=10, status="void", commercial_status="cancelled", payer_name="合成订单",
                  order_date=date(2026, 1, 1), entry_method="manual"),
            OrderItem(id=20, order_id=10, fulfillment_type="subscription", status="cancelled", publication="cbj"),
            OrderItem(id=21, order_id=10, fulfillment_type="single_issue", publication="business_school",
                      issue_label="2026-02~03"),
        ])
        session.commit()
        yield session
    engine.dispose()


def detail(db: Session, number: str | None = None, **values: object) -> ShippingDetail:
    row = ShippingDetail(**{
        "sheet_name": "合成明细", "channel": "合成订阅", "name": "合成读者", "address": "北京市测试区",
        "issue_number": 3001, "quantity": 1, "tracking_no": number, "shipped_at": DAY if number else None, **values,
    })
    db.add(row)
    db.flush()
    return row


def package(db: Session, item: ShippingDetail, number: str, **values: object) -> ShippingPackage:
    parcel = ShippingPackage(**{
        "shipping_detail_id": item.id, "carrier": "中通", "tracking_no": number, "shipped_at": DAY,
        "quantity": item.quantity, **values,
    })
    db.add(parcel)
    db.flush()
    return parcel


def bill(number: str | None, **values: object) -> BillRow:
    return BillRow(**{
        "sheet": "经营报", "row": 3, "publication": "cbj", "kind": "freight", "tracking_no": number,
        "quantity": 1, "weight_g": "500", "province": "北京市", "amount": "5.00", "shipped_date": DAY.date(),
        **values,
    })


@pytest.mark.parametrize("province,grams,amount", [
    ("北京", "0.01", "5"), ("北京", "1000", "5"), ("北京", "1000.01", "7"),
    ("上海市", "2000", "8.50"), ("江苏省", "2000.01", "12"),
    ("新疆", "1000", "20"), ("西藏", "1000.01", "30"), ("青海省", "3000", "40"),
])
def test_decimal_kilograms_and_tariffs_follow_the_actual_address(db, province, grams, amount):
    d = detail(db, actual_address=province + "合成区", address="其他旧址")
    p = package(db, d, "TEST-RATE")
    row = bill(p.tracking_no, weight_g=grams, amount=amount, province=province)
    line, = reconcile(db, MONTH, [row], {("cbj", "3001"): Decimal(grams)})
    assert not line.flags
    assert line.calculated_amount == line.expected_amount == Decimal(amount)
    assert line.difference == 0 and "ZTO-v1" in line.tariff
    assert "旧址" not in line.model_dump_json() and "合成读者" not in line.model_dump_json()


def test_tariff_is_selected_by_actual_dispatch_date_not_billing_or_heading(db, monkeypatch):
    from dataclasses import replace

    newer = replace(freight.TARIFFS[0], effective_from=DAY.date(), version="TEST-V2", beijing=(Decimal(6), Decimal(3)))
    monkeypatch.setattr(freight, "TARIFFS", (*freight.TARIFFS, newer))
    detail(db, "OLD", shipped_at=OLD)
    detail(db, "NEW")
    old, new = reconcile(db, MONTH, [
        bill("OLD"), bill("NEW", amount=6, date_from_heading=True, shipped_date=OLD.date()),
    ], WEIGHTS)
    assert old.calculated_amount == 5 and "ZTO-v1" in old.tariff and old.flags
    assert new.calculated_amount == 6 and "TEST-V2" in new.tariff and not new.flags


def test_package_allocations_and_split_packages_do_not_double_count_even_after_cancellation(db):
    old = detail(db, "JOIN", quantity=4, shipped_quantity=2, status="停发", order_id=10, order_item_id=20)
    other = detail(db, "JOIN", issue_number=3002, quantity=10, shipped_quantity=3)
    combined = package(db, other, "JOIN", quantity=5)
    db.add_all([
        ShippingPackageAllocation(shipping_package_id=combined.id, shipping_detail_id=d.id, quantity=quantity)
        for d, quantity in [(old, 2), (other, 3)]
    ])
    package(db, old, "SPLIT", quantity=1)
    db.commit()
    rows = [bill("JOIN", weight_g="1750", quantity=5, amount=7, shipped_date=date(2026, 7, 9), date_from_heading=True),
            bill("SPLIT")]
    first, second = reconcile(db, MONTH, rows, WEIGHTS, lock=True)
    assert first.package_id == combined.id and first.detail_ids == [old.id, other.id] and first.order_ids == [10]
    assert first.detail_issues == {old.id: 41, other.id: 42}
    assert [(item.issue_no, item.quantity) for item in first.contents] == [("3001", 2), ("3002", 3)]
    assert first.expected_amount == 7 and second.expected_amount == 5
    assert not first.flags and not second.flags
    assert reconcile(db, "2026-07", [], WEIGHTS) == []
    db.execute(update(ShippingPackage).where(ShippingPackage.id == combined.id).values(quantity=6))
    first, _ = reconcile(db, MONTH, rows, WEIGHTS, lock=True)
    assert "分摊" in "".join(first.flags) and first.expected_weight_g is None


def test_month_uses_actual_dates_not_publication_and_excludes_non_parcels(db):
    old = package(db, detail(db), "OLD", shipped_at=OLD)
    package(db, detail(db), "OMIT", shipped_at=OLD)
    package(db, detail(db), "NEXT", shipped_at=datetime(2026, 10, 1))
    package(db, detail(db), "MISSING", shipped_at=datetime(2026, 9, 30, 23, 59, 59))
    package(db, detail(db), "SF", carrier="顺丰")
    detail(db, "LEGACY", channel="", transport="", shipped_at=OLD)
    detail(db, "NO-TRACK", shipping_requirement="no_tracking_required")
    detail(db, "STOCK", channel="库房留存")
    detail(db, "POST", transport="邮政物流")
    detail(db, shipped_at=DAY, shipped_quantity=1)
    detail(db)
    adjusted = detail(db, "WAREHOUSE")
    db.add(ShippingFulfillmentAdjustment(issue_id=41, issue_number=3001, shipping_detail_id=adjusted.id,
        adjustment_type="warehouse_stock_in", quantity=1, reason="合成入库"))
    db.commit()
    lines = reconcile(db, MONTH, [bill("OLD"), bill("UNMATCHED"), bill("LEGACY")], WEIGHTS)
    assert [line.tracking_no for line in lines] == ["OLD", "UNMATCHED", "LEGACY", "MISSING", None]
    assert lines[0].package_id == old.id and lines[0].shipped_date == OLD.date()
    assert all("跨月" in "".join(lines[i].flags) for i in (0, 2))
    assert lines[1].cost_publication is lines[1].expected_weight_g is None
    assert lines[3].source is None and lines[3].expected_amount == 5 and lines[3].calculated_amount is None
    assert all(line.flags for line in lines)


def test_mixed_publications_and_missing_magazine_issue_do_not_infer_month(db):
    paper = detail(db)
    journal = detail(db, order_id=10, order_item_id=21)
    parcel = package(db, paper, "MIX", quantity=2)
    for d in [paper, journal]:
        db.add(ShippingPackageAllocation(shipping_package_id=parcel.id, shipping_detail_id=d.id, quantity=1))
    package(db, journal, "BOOK")
    db.commit()
    weights = {**WEIGHTS, ("bs", "2026-02~03"): Decimal("550")}
    mixed, book = reconcile(db, MONTH, [
        bill("MIX", quantity=2, weight_g="1050", amount=7, publication_hint="mixed"), bill("BOOK"),
    ], weights)
    assert mixed.cost_publication == "mixed" and mixed.expected_weight_g == Decimal("1050")
    assert mixed.expected_amount == 7 and "混寄" in "".join(mixed.flags)
    assert book.cost_publication == "bs" and book.contents[0].issue_no == "2026-02~03"
    assert "刊物" in "".join(book.flags)
    db.execute(update(OrderItem).where(OrderItem.id == 21).values(issue_label=None))
    line, _ = reconcile(db, MONTH, [bill("BOOK", publication="bs", issue_no=MONTH)], {("bs", MONTH): Decimal("500")})
    assert not line.contents[0].issue_no and line.expected_weight_g is None and line.flags


@pytest.mark.parametrize("deduction,remaining", [("-2.00", "3.00"), ("-5.00", "0.00")])
def test_legacy_multiple_issue_makeup_consolidates_by_waybill_and_nets_deduction_once(db, deduction, remaining):
    for issue in [3001, 3002]:
        detail(db, "MAKEUP", issue_number=issue, source_type="complaint_makeup",
               makeup_responsibility="zto", freight_exempt=True)
    rows = [bill("MAKEUP", kind="deduction", amount=deduction), bill("MAKEUP", quantity=2, weight_g="750")]
    credit, cost = reconcile(db, MONTH, rows, WEIGHTS)
    assert credit.exempt_amount is None and credit.responsibility == cost.responsibility == "zto"
    assert cost.expected_amount == 5 and credit.expected_weight_g is None
    assert cost.exempt_amount == Decimal(remaining) and "扣减" in "".join(cost.flags)
    assert "重复收费" not in "".join(cost.flags)


def test_duplicate_bills_do_not_duplicate_parcels_and_non_zto_makeup_is_chargeable(db):
    detail(db, "A", source_type="complaint_makeup", makeup_responsibility="non_zto")
    detail(db, "B", source_type="complaint_makeup", makeup_responsibility="zto", freight_exempt=True)
    rows = [bill("A"), bill("B"), bill("B", row=9, publication="bs"), bill("B", kind="deduction", amount="-5")]
    a, first, duplicate, credit = reconcile(db, MONTH, rows, WEIGHTS)
    assert not a.flags and a.responsibility == "non_zto" and a.expected_amount == 5
    assert first.exempt_amount == 5 and duplicate.exempt_amount is credit.exempt_amount is None
    assert all("重复收费" in "".join(row.flags) for row in (first, duplicate))
    assert all(row.responsibility == "zto" and row.shipped_date == DAY.date() for row in (duplicate, credit))
    assert not duplicate.contents and not credit.contents
    assert duplicate.expected_amount is credit.expected_amount is None


def test_mixed_liability_and_free_bill_are_reviewed_without_an_extra_deduction(db):
    for number in ["FREE", "MIX"]:
        detail(db, number, source_type="complaint_makeup", makeup_responsibility="zto", freight_exempt=True)
    detail(db, "MIX", issue_number=3002)
    zero, mixed = reconcile(db, MONTH, [bill("FREE", amount=0), bill("MIX", weight_g=750, quantity=2)], WEIGHTS)
    assert zero.exempt_amount == 0 and "已免" in "".join(zero.flags)
    assert mixed.responsibility == "mixed" and mixed.exempt_amount is None and mixed.flags
    assert mixed.expected_amount == 5 and mixed.calculated_amount == 5


def test_free_text_carriers_and_missing_tracking_do_not_guess_the_outbound_parcel(db):
    detail(db, "LEGACY", channel="", transport="")
    detail(db, "SF001", channel="", transport="顺丰")
    package(db, detail(db), "EXTERNAL", carrier="邮政挂号")
    package(db, detail(db), "DUPE", carrier="中通快递")
    package(db, detail(db), "DUPE", carrier="中通物流")
    lines = reconcile(db, MONTH, [bill("DUPE"), bill("EXTERNAL")], WEIGHTS)
    assert [line.tracking_no for line in lines] == ["DUPE", "EXTERNAL", "DUPE", "DUPE", "LEGACY"]
    assert all(line.flags for line in lines)
    assert "不唯一" in "".join(lines[0].flags) and not lines[0].package_id
    assert "承运商" in "".join(lines[1].flags) and "承运商" in "".join(lines[-1].flags)


@pytest.mark.parametrize("kind", ["return", "special", "other"])
def test_special_delivery_charge_does_not_hide_a_missing_outbound_shipment(db, kind):
    detail(db, "A", source_type="complaint_makeup", makeup_responsibility="zto", freight_exempt=True)
    auxiliary, missing = reconcile(db, MONTH, [bill("A", kind=kind)], WEIGHTS)
    assert auxiliary.flags and auxiliary.calculated_amount is None and auxiliary.exempt_amount is None
    assert missing.source is None and missing.expected_amount == 5 and missing.responsibility == "zto"
    assert "漏账" in "".join(missing.flags) and "免运费" in "".join(missing.flags)


def test_missing_data_and_conflicts_never_silently_use_inland_rate(db):
    detail(db, "MISSING", address=None)
    detail(db, "DISAGREE", actual_address="青海省合成区")
    missing, mismatch, unknown = reconcile(db, MONTH, [
        bill("MISSING", province=None, weight_g=None, flags=["原件标记"]),
        bill("DISAGREE", weight_g="2100.1", quantity=2, issue_no="3002", shipped_date=date(2026, 9, 2)),
        bill(None, kind="other"),
    ], WEIGHTS)
    assert missing.province is missing.calculated_amount is missing.expected_amount is None
    assert "原件标记" in missing.flags
    assert mismatch.calculated_amount == 40 and mismatch.difference == -35 and mismatch.expected_amount == 20
    assert all(key in "".join(mismatch.flags) for key in ["重量", "运费", "份数", "期次", "日期", "省份"])
    assert unknown.flags and not unknown.detail_ids


def test_weight_snapshot_loaded_in_one_query_and_current_read_detects_changes(db):
    db.add(ZtoIssueWeight(publication="cbj", issue_no="3001", unit_weight_g=500, version=1))
    for i in range(30):
        detail(db, f"REF-{i}")
    db.commit()
    statements = []
    event.listen(db.bind, "before_cursor_execute", lambda *args: statements.append(args[2]))
    rows = [bill(f"REF-{i}", row=i + 4) for i in range(30)]
    lines = reconcile(db, MONTH, rows)
    assert len(statements) == 3 and all(not row.flags for row in lines)
    assert lines == reconcile(db, MONTH, rows, lock=True)
    db.execute(update(ZtoIssueWeight).values(unit_weight_g=501, version=2))
    assert all("重量" in "".join(row.flags) for row in reconcile(db, MONTH, rows, lock=True))
    assert all(row.expected_weight_g is None and row.flags for row in reconcile(db, MONTH, rows, {}))
    with pytest.raises(HTTPException) as exc:
        reconcile(db, "2026-13", [], WEIGHTS)
    assert exc.value.status_code == 422
