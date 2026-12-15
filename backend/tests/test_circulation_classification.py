"""按期发行分类。合成数据与 SQLite，不读取实际发货单。"""

from datetime import date
from collections.abc import Iterator

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from app.database import Base
from app.models import (
    FulfillmentAllocation, FulfillmentTarget, Issue, Order, OrderItem, PostalDelivery, ShippingDetail,
)
from app.services.circulation_classification import classify_report, classify_shipping, postal_breakdown


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def issue(month: int, day: int = 1) -> Issue:
    return Issue(issue_number=2600 + month, publish_date=date(2026, month, day))


def line(db: Session, *, method=None, campaign=None, commercial=None, **fields) -> OrderItem:
    order = Order(
        payer_name="合成付款方", order_date=date(2025, 1, 1), status="active",
        commercial_status=commercial, entry_method="excel_import", source_platform="淘宝",
        payment_method=method, paid_amount=0, campaign=campaign,
    )
    fields.setdefault("fulfillment_type", "subscription")
    item = OrderItem(order=order, **fields)
    db.add(item)
    db.flush()
    return item


def detail(db: Session, channel: str, item: OrderItem | None = None, **fields) -> ShippingDetail:
    row = ShippingDetail(
        issue_number=2602, sheet_name="ZTO-MF", channel=channel, name="合成收报人", quantity=1,
        order_item_id=item.id if item else None, order_id=item.order_id if item else None, **fields,
    )
    db.add(row)
    db.flush()
    return row


@pytest.mark.parametrize("category, sub, scene", [
    ("postal", "本市", "postal"), ("retail", "东部", "retail"),
    ("guangzhou", "零售", "retail"), ("guangzhou", "订阅", "subscription"),
    ("guangzhou", "总数", "pending"), ("chengdu", "成都杂志铺", "chengdu"),
    ("other", "杂志铺", "chengdu"), ("social_use", "营报传媒_上犹", "government"),
    ("social_use", "上海站用", "station"), ("social_use", "出版中心", "department"),
    ("social_use", "库房", "inventory"), ("social_use", "临时加印", "pending"),
    ("social_use", "高铁展示", "institution"), ("other", "其他", "pending"),
    ("social_use", "营报传媒_读者", "pending"), ("social_use", "营报传媒_备用报", "pending"),
    ("other", "国图贸", "institution"), ("social_use", "广东站", "station"),
])
def test_report_classification(category: str, sub: str, scene: str) -> None:
    result = classify_report(category, sub)
    assert result.scene == scene and result.basis


def test_independent_plans_require_specific_evidence(db: Session) -> None:
    cases = [
        (detail(db, "赠阅", sub_channel="监管"), "regulatory"),
        (detail(db, "赠阅", sub_channel="政府"), "government"),
        (detail(db, "赠阅", sub_channel="客情维护"), "relationship"),
        (detail(db, "赠阅", notes="历史说明：营销赠阅"), "marketing"),
        (detail(db, "赠阅", sub_channel="会议"), "event"),
        (detail(db, "赠阅", notes="历史说明：会议"), "event"),
        (detail(db, "赠阅", notes="论坛活动赠阅"), "event"),
        (detail(db, "自用", sub_channel="会议"), "department"),
        (detail(db, "自用", sub_channel="业务"), "department"),
        (detail(db, "自用", notes="历史说明：会议"), "department"),
        (detail(db, "记者站"), "station"),
        (detail(db, "个人订阅"), "subscription"),
        (detail(db, "个人订阅", notes="营销"), "subscription"),
        (detail(db, "对公订阅"), "institution"),
        (detail(db, "库房留存"), "inventory"),
        (detail(db, "报社留存"), "inventory"),
        (detail(db, "个人订阅", source_type="complaint_makeup"), "makeup"),
        (detail(db, "赠阅", notes="没有参加营销赠阅"), "pending"),
        (detail(db, "赠阅", sub_channel="政府", notes="监管缴送"), "pending"),
        (detail(db, "渠道订阅"), "pending"),
        (detail(db, "渠道订阅", company="广州日报"), "pending"),
        (detail(db, "渠道订阅", company="成都杂志铺"), "chengdu"),
        (detail(db, "渠道订阅", company="国图贸"), "institution"),
        (detail(db, "备用报"), "pending"),
    ]
    results = classify_shipping(db, [row for row, _ in cases])
    assert [results[row.id].scene for row, _ in cases] == [scene for _, scene in cases]
    assert all(result.basis and not result.excluded for result in results.values())


def test_order_evidence_and_exclusions_read_in_bulk(db: Session) -> None:
    rows = [
        detail(db, "个人订阅", line(db, method="corporate_transfer")),
        detail(db, "个人订阅", line(db, commercial="pending_payment")),
        detail(db, "赠阅", line(db, billing_type="bundle_gift")),
        detail(db, "赠阅", line(db, campaign="合成活动", fulfillment_type="gift", billing_type="free_gift")),
        detail(db, "赠阅", line(db, fulfillment_type="gift", notes="客情赠阅")),
        detail(db, "赠阅", line(db, fulfillment_type="gift")),
        detail(db, "个人订阅", line(db, commercial="refunded"), shipped_quantity=1),
        detail(db, "个人订阅", line(db, status="cancelled"), shipped_quantity=1),
        detail(db, "个人订阅", line(db, publication="business_school")),
        detail(db, "个人订阅", line(db, publication_format="digital")),
    ]
    queries = []
    event.listen(db.bind, "before_cursor_execute", lambda *args: queries.append(args[2]))
    results = classify_shipping(db, rows, issue=issue(2))
    assert len(queries) <= 2
    assert [results[row.id].scene for row in rows[:7]] == [
        "institution", "subscription", "marketing", "marketing", "relationship", "pending", "pending",
    ]
    assert [results[row.id].excluded for row in rows] == [False] * 7 + [True] * 3
    assert rows[7].shipped_quantity == 1


def test_cancelled_item_identified_even_when_only_target_link_remains(db: Session) -> None:
    item = line(db, status="cancelled")
    target = FulfillmentTarget(
        order_item=item, allocation=FulfillmentAllocation(order_item=item, version_no=1),
        recipient_name="合成读者", recipient_address="合成地址", quantity=1,
    )
    db.add(target)
    db.flush()
    row = detail(db, "个人订阅", fulfillment_target_id=target.id, shipped_quantity=1)
    postal(db, 1, fulfillment_target_id=target.id)
    assert classify_shipping(db, [row], issue=issue(2))[row.id].excluded
    assert postal_breakdown(db, issue(2)).excluded == 1


def test_only_explicit_promotions_split_off_the_gift_period(db: Session) -> None:
    coverage = dict(
        subscription_term="one_year", coverage_start_date=date(2025, 2, 1), coverage_end_date=date(2026, 3, 31),
    )
    marked = line(db, notes="促销赠期2个月", **coverage)
    extended = line(db, **coverage)
    jan, feb = issue(1), issue(2)
    db.add_all([jan, feb])
    first = detail(db, "个人订阅", marked)
    first.issue_number = jan.issue_number
    bonus = detail(db, "个人订阅", marked)
    unknown = detail(db, "个人订阅", extended)
    results = classify_shipping(db, [first, bonus, unknown])
    assert results[first.id].scene == "subscription"
    assert results[bonus.id].scene == "promotion"
    assert results[unknown.id].scene == "pending"


def test_rolling_term_and_partial_month_never_assumed_to_be_promotional(db: Session) -> None:
    item = line(db, subscription_term="one_year", coverage_start_date=date(2025, 2, 20),
                coverage_end_date=date(2026, 2, 19))
    row = detail(db, "个人订阅", item)
    assert classify_shipping(db, [row], issue=issue(2))[row.id].scene == "subscription"
    item.coverage_end_date = date(2026, 3, 10)
    item.notes = "促销赠期1个月"
    assert classify_shipping(db, [row], issue=issue(2, 21))[row.id].scene == "pending"


def test_half_year_promotion_in_postal_ledger_requires_matching_duration(db: Session) -> None:
    coverage = dict(subscription_term="half_year", coverage_start_date=date(2025, 8, 1),
                    coverage_end_date=date(2026, 2, 28))
    postal(db, 1, line(db, notes="活动备注；促销赠期1个月", **coverage))
    postal(db, 2, line(db, notes="促销赠期2个月", **coverage))
    postal(db, 3, line(db, notes="促销赠期", **coverage))
    assert postal_breakdown(db, issue(1)).scenes == {"postal": 3}
    assert postal_breakdown(db, issue(2)).scenes == {"promotion": 1, "pending": 2}


def postal(db: Session, number: int, item: OrderItem | None = None, **fields) -> PostalDelivery:
    fields.setdefault("coverage_start_date", date(2026, 1, 1))
    fields.setdefault("coverage_end_date", date(2026, 12, 31))
    row = PostalDelivery(
        year=2026, delivery_no=str(number), recipient_name="合成读者", recipient_address="合成地址",
        order_id=item.order_id if item else None, order_item_id=item.id if item else None, **fields,
    )
    db.add(row)
    db.flush()
    return row


def test_postal_use_stopped_slot_only_after_cutoff_and_before_handover(db: Session) -> None:
    old = postal(
        db, 1, slot_status="replaced", vacated_from_issue=2602, vacated_from_date=date(2026, 2, 1),
        coverage_end_date=date(2026, 2, 14),
    )
    postal(db, 2, segment_kind="replacement_handover", replaced_from_delivery_id=old.id,
           coverage_start_date=date(2026, 2, 15), coverage_end_date=date(2026, 2, 28))
    postal(db, 3, replaced_from_delivery_id=old.id, coverage_start_date=date(2026, 3, 1))
    postal(db, 4, copies=2, slot_status="pending_replacement", vacated_from_issue=2602)
    postal(db, 5, slot_status="gift_kept", vacated_from_date=date(2026, 3, 1))
    postal(db, 6, copies=10, is_archived=True)
    postal(db, 7, copies=5, product="商学院")
    assert postal_breakdown(db, issue(1)).scenes == {"postal": 4}
    assert postal_breakdown(db, issue(2)).scenes == {"postal_gift": 3, "postal": 1}
    assert postal_breakdown(db, issue(2, 15)).scenes == {"pending": 1, "postal_gift": 2, "postal": 1}
    assert postal_breakdown(db, issue(3)).scenes == {"postal": 1, "postal_gift": 3}


def test_postal_same_day_replacement_and_order_evidence(db: Session) -> None:
    old = postal(db, 1, slot_status="replaced", coverage_end_date=date(2026, 1, 1))
    postal(db, 2, replaced_from_delivery_id=old.id)
    postal(db, 3, line(db, status="cancelled"), copies=4)
    postal(db, 4, line(db, fulfillment_type="gift", notes="营销赠阅"), copies=2)
    postal(db, 5, line(db, billing_type="bundle_gift"), copies=3)
    postal(db, 6, notes="备注:监管缴送")
    postal(db, 7, line(db, publication="business_school"))
    postal(db, 8, coverage_start_date=None)
    result = postal_breakdown(db, issue(1))
    assert result.expected == 11 and result.excluded == 4
    assert result.scenes == {"postal": 1, "marketing": 5, "regulatory": 1}
    assert sum(result.scenes.values()) + result.excluded == result.expected
