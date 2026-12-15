"""经营统计按出版日汇总，核对同一批合成凭证的单期和跨期结果。"""
from collections.abc import Iterator
from datetime import date, datetime

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from app.database import Base
from app.models import (
    ChannelDeliveryEvent, ChannelDemand, ChannelDemandAdoption, ChannelDemandLine,
    Issue, IssueInventoryMovement, Order, OrderItem, PostalDelivery, ReportEntry,
    ShippingDeferral, ShippingDetail, ShippingFulfillmentAdjustment, ShippingPackage, ShippingPackageAllocation, User,
)
from app.schemas.circulation import CirculationInput
from app.services.circulation_service import get_circulation, record_circulation
from app.services.operating_circulation import get_operating_circulation


START = date(2026, 1, 1)
END = date(2026, 12, 31)


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add_all([
            User(id=1, username="合成管理员", role="admin", password_hash="unused"),
            Issue(id=1, issue_number=2801, publish_date=date(2026, 1, 26), status="confirmed"),
            Issue(id=2, issue_number=2802, publish_date=date(2026, 2, 2), status="exported"),
            Issue(id=3, issue_number=2803, publish_date=date(2026, 2, 9), status="draft"),
            Issue(id=4, issue_number=2804, publish_date=date(2027, 1, 4), status="confirmed"),
        ])
        session.commit()
        yield session
    engine.dispose()


def delivery(
    index: int, issue: int, category: str, sub: str, action: str, quantity: int, **kwargs,
) -> ChannelDeliveryEvent:
    return ChannelDeliveryEvent(
        id=index, issue_id=issue, category=category, sub_category=sub, action=action, quantity=quantity,
        event_date=date(2026, 2, 13), reference=str(index), reason="合成凭证", created_by=1,
        token=str(index), request_hash=str(index), **kwargs,
    )


def plan(index: int, number: int, channel: str, quantity: int, **kwargs) -> ShippingDetail:
    return ShippingDetail(
        id=index, issue_number=number, channel=channel, name="合成", sheet_name="合成",
        quantity=quantity, **kwargs,
    )


def test_monthly_and_annual_totals_match_issue_evidence(db: Session) -> None:
    cancelled = OrderItem(
        id=1, fulfillment_type="subscription", status="cancelled",
        order=Order(id=1, payer_name="合成", order_date=START, status="active", entry_method="manual"),
    )
    db.add_all([
        cancelled,
        ReportEntry(issue_id=1, category="guangzhou", sub_category="订阅", value=5),
        ReportEntry(issue_id=1, category="guangzhou", sub_category="零售", value=30),
        ReportEntry(issue_id=1, category="postal", sub_category="本市", value=10),
        ReportEntry(issue_id=1, category="social_use", sub_category="临时加印_自留", value=100),
        plan(1, 2801, "渠道订阅", 35, shipped_quantity=35, company="广州日报"),
        delivery(1, 1, "guangzhou", "订阅", "link", 5, shipping_detail_id=1),
        delivery(2, 1, "guangzhou", "零售", "link", 30, related_id=1),
        delivery(3, 1, "guangzhou", "零售", "return", 40),
        delivery(4, 1, "postal", "本市", "deliver", 10),
        PostalDelivery(id=1, year=2026, delivery_no="A", recipient_name="合成", recipient_address="合成",
                       copies=2, slot_status="replaced", vacated_from_issue=2801, coverage_start_date=START),
        PostalDelivery(year=2026, delivery_no="B", recipient_name="合成", recipient_address="合成",
                       replaced_from_delivery_id=1, coverage_start_date=date(2026, 2, 2)),
        plan(2, 2801, "个人订阅", 2, shipped_quantity=2, order_id=1, order_item_id=1),
        plan(3, 2801, "库房留存", 3),
        ShippingFulfillmentAdjustment(issue_id=1, issue_number=2801, shipping_detail_id=3,
                                      adjustment_type="warehouse_stock_in", quantity=3, reason="合成转库"),
        plan(4, 2801, "补寄", 1, source_type="complaint_makeup", shipped_at=datetime(2026, 2, 2)),
        IssueInventoryMovement(issue_id=1, warehouse="office", version=1, kind="opening",
                               quantity=5, balance_before=0, delta=5, reason="期初", created_by=1),
        IssueInventoryMovement(issue_id=1, warehouse="office", version=2, kind="loss",
                               quantity=1, balance_before=5, delta=-1, reason="损耗", created_by=1),
        ReportEntry(issue_id=2, category="retail", sub_category="东部", value=70),
        ReportEntry(issue_id=2, category="binding", sub_category="合订本", value=1),
        delivery(5, 2, "retail", "东部", "deliver", 70),
        plan(5, 2802, "其他", 3, shipped_quantity=3),
        plan(6, 2802, "其他", 4, shipped_quantity=4),
        plan(7, 2803, "记者站", 100, shipped_quantity=100),
        plan(8, 2804, "记者站", 100, shipped_quantity=100),
    ])
    db.commit()
    first = get_circulation(db, 1)
    record_circulation(db, 1, CirculationInput(
        key="print", token=first.printing.token, reason="合成印厂凭证", quantity=50,
    ), db.get(User, 1))
    split = next(row for row in get_circulation(db, 2).rows if row.key == "shipping:5")
    record_circulation(db, 2, CirculationInput(
        key=split.key, token=split.token, reason="合成核对", allocations={"department": 1, "government": 2},
    ), db.get(User, 1))

    year = get_operating_circulation(db, START, END)
    assert year.draft_count == 1
    assert [row.issue_number for row in year.issues] == [2801, 2802]
    for row in year.issues:
        single = get_circulation(db, row.issue_id)
        assert row.scenes == single.totals
        assert row.printed == single.printing.quantity
        for field in ("demand", "reported", "planned", "delivered", "settlement", "unaccounted",
                      "zto_planned", "zto_shipped", "postal_expected", "postal_delivered",
                      "retail_delivered", "retail_returns", "retail_sales", "return_rate"):
            assert getattr(row, field) == getattr(single, field), field
    jan = get_operating_circulation(db, START, date(2026, 1, 26)).totals
    assert jan.paid == 43 and jan.free == 2 and jan.excluded == 2
    assert jan.delivered == 47 and jan.printed == 50 and jan.unaccounted == 0
    assert jan.retail_sales == -10 and jan.return_rate == 133.33
    assert jan.inventory == 3 and jan.makeup == 1 and jan.inventory_used == 2
    assert jan.office_balance == 4 and jan.zto_balance == 2
    feb = get_operating_circulation(db, START, END, issue_number=2802)
    assert feb.issues == [year.issues[1]] and feb.draft_count == 0
    assert feb.totals.retail_sales == 70 and feb.totals.postal_expected == 1
    total = year.totals
    assert total.printed is None and total.unaccounted is None and total.missing_prints == 1
    assert total.missing_deliveries == 1 and total.missing_openings == 3
    assert total.paid == 113 and total.free == 4 and total.pending == 4 and total.internal == 1
    assert total.retail_sales == 60 and total.return_rate == 40
    assert {s.scene: s.quantity for s in year.scenes} == {
        scene.scene: sum(item.quantity for row in year.issues for item in row.scenes if item.scene == scene.scene)
        for scene in year.scenes
    }


def test_draft_only_missing_demand_and_adoption_snapshot(db: Session) -> None:
    draft = get_operating_circulation(db, START, END, issue_number=2803)
    assert draft.draft_count == 1 and not draft.issues
    assert draft.totals.delivered == 0 and draft.totals.return_rate is None and draft.totals.printed is None
    db.add_all([
        ChannelDemand(id=1, category="postal", partner_id=1, display_name="合成", document_type="report",
                      cycle="month", received_date=START, status="confirmed", created_by=1),
        *[ChannelDemandLine(demand_id=1, issue_number=number, publish_date=START, sub_category="本市",
                            quantity=None, review_status="pending") for number in (2801, 2802)],
        ChannelDemandAdoption(issue_number=2801, category="postal", sub_category="本市", quantity=6,
                              fingerprint="abc", apply_token="abc", adopted_by=1,
                              source_snapshot=[{"demand_id": 1, "line_id": 1, "quantity": 6}]),
        ReportEntry(issue_id=1, category="postal", sub_category="本市", value=6),
        ReportEntry(issue_id=2, category="postal", sub_category="本市", value=7),
    ])
    db.commit()
    report = get_operating_circulation(db, START, END)
    assert [row.demand for row in report.issues] == [6, None]
    assert report.totals.demand is None and report.totals.reported == 13
    assert report.totals.missing_deliveries == 2 and report.totals.postal_delivered is None


def test_pending_shipping_uses_open_copies_per_valid_plan(db: Session) -> None:
    db.add_all([
        plan(1, 2801, "个人订阅", 6, shipped_quantity=2),
        plan(2, 2801, "其他", 1, shipped_quantity=2),
        plan(3, 2801, "自用", 2, shipping_requirement="no_tracking_required"),
        plan(4, 2801, "个人订阅", 10, sync_status="orphaned"),
        plan(5, 2801, "补发", 10, source_type="complaint_makeup"),
        ShippingDeferral(issue_id=1, issue_number=2801, shipping_detail_id=1, quantity=3, reason="合寄"),
        ShippingFulfillmentAdjustment(issue_id=1, issue_number=2801, shipping_detail_id=1,
                                      adjustment_type="no_shipment_required", quantity=1, reason="停发"),
    ])
    db.commit()
    report = get_operating_circulation(db, START, END)
    assert report.totals.zto_planned == 9 and report.totals.zto_shipped == 6
    assert report.totals.stopped == 1 and report.totals.deferred == 3
    assert report.totals.pending_shipping == report.issues[0].pending_shipping == 3


def test_batch_queries_do_not_grow_per_issue_or_detail(db: Session) -> None:
    db.add_all([
        plan(1, 2801, "个人订阅", 2), plan(2, 2802, "个人订阅", 1),
        ShippingPackage(id=1, shipping_detail_id=2, carrier="合成", tracking_no="合成",
                        quantity=3, shipped_at=datetime(2026, 2, 2)),
        ShippingPackageAllocation(shipping_package_id=1, shipping_detail_id=1, quantity=2),
        ShippingPackageAllocation(shipping_package_id=1, shipping_detail_id=2, quantity=1),
    ])
    for number in range(2810, 2822):
        db.add(Issue(issue_number=number, publish_date=date(2026, 3, number - 2809), status="confirmed"))
        db.add_all(plan(100 * number + i, number, "记者站", 1, shipped_quantity=1) for i in range(45))
    db.commit()
    queries = []
    event.listen(db.bind, "before_cursor_execute", lambda *args: queries.append(args[2]))
    assert get_operating_circulation(db, START, END, issue_number=2801).totals.paid == 2
    count = len(queries)
    queries.clear()
    db.expunge_all()
    year = get_operating_circulation(db, START, END)
    assert year.totals.paid == 3 and year.totals.internal == 540
    assert len(queries) == count <= 20
