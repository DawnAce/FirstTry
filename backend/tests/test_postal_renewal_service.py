"""邮局跨年续投：宋女士同构场景与防重复。"""

from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.database import get_db
from app.auth import get_current_user, require_admin
from app.main import app
from app.models import (
    FulfillmentAllocation,
    FulfillmentTarget,
    Order,
    OrderItem,
    PostalAddressChange,
    PostalComplaint,
    PostalComplaintHandlingRecord,
    PostalDelivery,
    PostalTicketEventType,
)
from app.models.fulfillment_target import ShippingChannel, TargetStatus
from app.models.order import OrderEntryMethod, OrderStatus
from app.models.order_item import (
    BillingType,
    DeliveryMethod,
    FulfillmentType,
    OrderItemStatus,
    Publication,
    PublicationFormat,
)
from app.models.postal_delivery import PostalDeliverySourceType
from app.services.postal_renewal_service import (
    generate_renewals,
    link_exact_deliveries,
    list_renewals,
)
from app.services.postal_delivery_service import create_delivery, update_delivery
from app.services.order_timeline_service import list_order_timeline
from app.services.postal_ticket_service import list_tickets
from app.schemas.order import OrderEventOut


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine, autoflush=False)()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def api_client():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    testing_session = sessionmaker(bind=engine, autoflush=False)

    def override_get_db():
        session = testing_session()
        try:
            yield session
        finally:
            session.close()

    fake_user = SimpleNamespace(id=1, role="admin", username="admin")
    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = lambda: fake_user
    app.dependency_overrides[require_admin] = lambda: fake_user
    client = TestClient(app)
    try:
        yield client, testing_session
    finally:
        app.dependency_overrides.clear()


def _seed_cross_year_order(db):
    order = Order(
        order_code="ORD-2026-000001",
        external_order_no="2026071622202732603212",
        order_date=date(2026, 7, 20),
        entry_method=OrderEntryMethod.manual,
        source_platform="微信小程序",
        source_store="CBJ+",
        payer_name="宋女士",
        total_amount=Decimal("240"),
        paid_amount=Decimal("240"),
        status=OrderStatus.active,
    )
    db.add(order)
    db.flush()
    item = OrderItem(
        order_id=order.id,
        publication=Publication.cbj,
        publication_format=PublicationFormat.paper,
        fulfillment_type=FulfillmentType.subscription,
        billing_type=BillingType.paid,
        delivery_method=DeliveryMethod.post_office,
        coverage_start_date=date(2026, 8, 3),
        coverage_end_date=date(2027, 7, 26),
        total_quantity=1,
        unit_price=Decimal("240"),
        subtotal=Decimal("240"),
        status=OrderItemStatus.active,
    )
    db.add(item)
    db.flush()
    allocation = FulfillmentAllocation(order_item_id=item.id, version_no=1)
    db.add(allocation)
    db.flush()
    # 保留历史数据中的默认快递渠道，证明续投以订单明细的邮局投递方式为准。
    target = FulfillmentTarget(
        order_item_id=item.id,
        allocation_id=allocation.id,
        recipient_name="宋女士",
        recipient_phone="13256785090",
        recipient_address="山东省济南市历下区姚家街道华润置地广场南区6区3号楼29层",
        recipient_postal_code="250014",
        quantity=1,
        shipping_channel=ShippingChannel.zto_outsource,
        status=TargetStatus.active,
    )
    db.add(target)
    db.flush()
    delivery = PostalDelivery(
        year=2026,
        delivery_no="6352",
        external_order_no=order.external_order_no,
        source_type=PostalDeliverySourceType.historical_import,
        recipient_name="宋女士",
        recipient_phone="13256785090",
        recipient_address=target.recipient_address,
        recipient_postal_code="250014",
        product="中国经营报",
        copies=1,
        amount=Decimal("100"),
        coverage_start_date=date(2026, 8, 1),
        coverage_end_date=date(2026, 12, 31),
        source_channel="CBJ+小程序",
    )
    db.add(delivery)
    db.commit()
    return order, item, target, delivery


def test_cross_year_gap_links_and_generates_remaining_segment(db):
    order, item, target, old_delivery = _seed_cross_year_order(db)

    # Real import order: the work ticket exists before the source order is
    # linked to its delivery.
    complaint = PostalComplaint(
        postal_delivery_id=old_delivery.id,
        order_id=None,
        external_order_no="2026-6352",
        year=2026,
        complaint_date=date(2026, 7, 28),
        snap_name="宋女士",
        missing_issues="第 30 期未收到",
    )
    db.add(complaint)
    db.commit()

    pending = list_renewals(db, "2027-01")
    assert pending["summary"] == {
        "candidate_count": 1,
        "pending_order_count": 1,
        "pending_detail_count": 1,
        "pending_copies": 1,
        "covered_count": 0,
        "needs_link_count": 0,
    }
    row = pending["rows"][0]
    assert row["previous_delivery_no"] == "2026-6352"
    assert row["proposed_start_date"] == date(2027, 1, 1)
    assert row["proposed_end_date"] == date(2027, 7, 31)
    assert row["proposed_amount"] == Decimal("140.00")

    linked = link_exact_deliveries(db)
    db.refresh(old_delivery)
    assert linked == {"linked": 1, "unresolved": 0, "examined": 1}
    assert (old_delivery.order_id, old_delivery.order_item_id, old_delivery.fulfillment_target_id) == (
        order.id,
        item.id,
        target.id,
    )
    db.refresh(complaint)
    assert complaint.order_id == order.id
    ticket_rows, ticket_total, _ = list_tickets(db, order_id=order.id)
    assert ticket_total == 1
    assert ticket_rows[0]["id"] == complaint.id

    result = generate_renewals(
        db,
        target_month="2027-01",
        fulfillment_target_ids=[target.id],
        confirm_period_mismatch=True,
        operator_id=None,
    )
    assert result["created_count"] == 1
    new_delivery = result["created"][0]
    assert new_delivery.source_type == PostalDeliverySourceType.order_generated
    assert new_delivery.coverage_start_date == date(2027, 1, 1)
    assert new_delivery.coverage_end_date == date(2027, 7, 31)
    assert new_delivery.amount == Decimal("140.00")
    assert new_delivery.fulfillment_target_id == target.id

    after = list_renewals(db, "2027-01")
    assert after["rows"] == []
    assert after["summary"]["covered_count"] == 1
    assert after["summary"]["pending_detail_count"] == 0

    duplicate = generate_renewals(
        db,
        target_month="2027-01",
        fulfillment_target_ids=[target.id],
    )
    assert duplicate["created_count"] == 0
    assert duplicate["skipped_count"] == 1


def test_order_timeline_merges_postal_ticket_history_via_delivery(db):
    order, _, _, delivery = _seed_cross_year_order(db)
    complaint = PostalComplaint(
        postal_delivery_id=delivery.id,
        order_id=None,
        external_order_no="2026-6352",
        year=2026,
        complaint_date=date(2026, 7, 28),
        snap_name="宋女士",
        missing_issues="第 30 期未收到",
    )
    address = PostalAddressChange(
        postal_delivery_id=delivery.id,
        order_id=None,
        external_order_no="2026-6352",
        year=2026,
        change_date=datetime(2026, 7, 29, 9, 0),
        old_name="宋女士",
        old_address="旧地址",
        new_address="新地址",
        applied_to_order=True,
    )
    db.add_all([complaint, address])
    db.flush()
    db.add(PostalComplaintHandlingRecord(
        ticket_id=complaint.id,
        event_type=PostalTicketEventType.handling,
        action="联系投递局核查",
        result_status="in_progress",
    ))
    db.add(PostalComplaintHandlingRecord(
        ticket_id=address.id,
        event_type=PostalTicketEventType.address_applied,
        action="应用新地址",
        follow_result="已同步履约订单",
    ))
    # Simulate historic drift deliberately: the delivery is linked but ticket
    # order_id remains empty. Read-time membership must still recover it.
    delivery.order_id = order.id
    db.commit()

    rows, total, summary = list_tickets(db, order_id=order.id)
    assert total == 2
    assert summary["complaint"] == 1
    assert summary["address"] == 1
    assert {row["id"] for row in rows} == {complaint.id, address.id}

    timeline = list_order_timeline(db, order.id)
    assert all(OrderEventOut.model_validate(row) for row in timeline)
    types = {row["event_type"] for row in timeline}
    assert {
        "postal_complaint_created",
        "postal_complaint_handled",
        "postal_address_change_created",
        "postal_address_change_applied",
    } <= types
    assert len({row["stream_id"] for row in timeline}) == len(timeline)


def test_link_exact_syncs_previously_applied_address_to_order_target(db):
    order, _, target, delivery = _seed_cross_year_order(db)
    old_address = target.recipient_address
    delivery.recipient_address = "山东省济南市历下区新地址 88 号"
    db.add(PostalAddressChange(
        postal_delivery_id=delivery.id,
        order_id=None,
        external_order_no="2026-6352",
        year=2026,
        change_date=datetime(2026, 7, 29, 9, 0),
        old_name=delivery.recipient_name,
        old_address=old_address,
        new_address=delivery.recipient_address,
        applied_to_order=True,
    ))
    db.commit()

    assert delivery.order_id is None
    result = link_exact_deliveries(db)
    db.refresh(target)

    assert result["linked"] == 1
    assert delivery.order_id == order.id
    assert target.recipient_address == delivery.recipient_address

def test_non_post_office_item_is_not_a_renewal_candidate(db):
    _, item, _, _ = _seed_cross_year_order(db)
    item.delivery_method = DeliveryMethod.zto_mf
    db.commit()

    result = list_renewals(db, "2027-01")

    assert result["summary"]["candidate_count"] == 0
    assert result["rows"] == []


def test_delivery_save_automatically_links_exact_order(db):
    order, item, target, old_delivery = _seed_cross_year_order(db)
    db.delete(old_delivery)
    db.commit()

    delivery = create_delivery(db, {
        "year": 2026,
        "delivery_no": "6352",
        "external_order_no": order.external_order_no,
        "recipient_name": "宋女士",
        "recipient_phone": "13256785090",
        "recipient_address": target.recipient_address,
        "copies": 1,
    })

    assert (delivery.order_id, delivery.order_item_id, delivery.fulfillment_target_id) == (
        order.id,
        item.id,
        target.id,
    )


def test_editing_source_number_replaces_stale_link(db):
    order, item, target, delivery = _seed_cross_year_order(db)
    delivery.order_id = 999
    delivery.order_item_id = 999
    delivery.fulfillment_target_id = 999
    db.commit()

    updated = update_delivery(db, delivery.id, {
        "external_order_no": order.external_order_no,
    })

    assert (updated.order_id, updated.order_item_id, updated.fulfillment_target_id) == (
        order.id,
        item.id,
        target.id,
    )


def test_renewal_http_flow(api_client):
    client, testing_session = api_client
    session = testing_session()
    _, _, target, _ = _seed_cross_year_order(session)
    target_id = target.id
    session.close()

    pending = client.get("/api/postal/renewals", params={"target_month": "2027-01"})
    assert pending.status_code == 200, pending.text
    assert pending.json()["rows"][0]["proposed_amount"] == "140.00"

    linked = client.post("/api/postal/deliveries/link-exact")
    assert linked.status_code == 200, linked.text
    assert linked.json()["linked"] == 1

    generated = client.post("/api/postal/renewals/generate", json={
        "target_month": "2027-01",
        "fulfillment_target_ids": [target_id],
        "confirm_period_mismatch": True,
    })
    assert generated.status_code == 200, generated.text
    body = generated.json()
    assert body["created_count"] == 1
    assert body["created"][0]["order_code"] == "ORD-2026-000001"
    assert body["created"][0]["coverage_end_date"] == "2027-07-31"

    after = client.get("/api/postal/renewals", params={"target_month": "2027-01"}).json()
    assert after["summary"]["pending_detail_count"] == 0
    assert after["summary"]["covered_count"] == 1


def test_order_created_after_delivery_backfills_link(api_client):
    client, _ = api_client
    external = "LATE-ORDER-001"
    delivery_response = client.post("/api/postal/deliveries", json={
        "year": 2026,
        "delivery_no": "7001",
        "external_order_no": external,
        "recipient_name": "后建订单读者",
        "recipient_phone": "13800000001",
        "recipient_address": "北京市朝阳区测试地址",
    })
    assert delivery_response.status_code == 201, delivery_response.text
    delivery = delivery_response.json()
    assert delivery["order_id"] is None
    assert delivery["link_status"] == "order_not_found"
    retry = client.post(f"/api/postal/deliveries/{delivery['id']}/link-exact")
    assert retry.status_code == 200, retry.text
    assert retry.json()["link_status"] == "order_not_found"

    order_response = client.post("/api/orders", json={
        "order_date": "2026-08-01",
        "entry_method": "manual",
        "source_platform": "CBJ+小程序",
        "external_order_no": external,
        "payer_name": "后建订单读者",
        "total_amount": "240",
        "paid_amount": "240",
        "items": [{
            "publication": "cbj",
            "publication_format": "paper",
            "fulfillment_type": "subscription",
            "billing_type": "paid",
            "delivery_method": "post_office",
            "coverage_start_date": "2026-08-01",
            "coverage_end_date": "2027-07-31",
            "total_quantity": 1,
            "unit_price": "240",
            "subtotal": "240",
            "targets": [{
                "recipient_name": "后建订单读者",
                "recipient_phone": "13800000001",
                "recipient_address": "北京市朝阳区测试地址",
                "quantity": 1,
                "shipping_channel": "post_office",
            }],
        }],
    })
    assert order_response.status_code == 201, order_response.text
    order = order_response.json()

    linked = client.get(f"/api/postal/deliveries/{delivery['id']}")
    assert linked.status_code == 200, linked.text
    assert linked.json()["order_id"] == order["id"]
    assert linked.json()["link_status"] == "linked"


def test_timeline_tracks_postal_invoice_and_actual_shipment_per_package(db):
    from app.models import Invoice, ShippingDetail
    from app.models.shipping_waybill import ShippingPackage
    from app.models.shipping_deferral import ShippingPackageAllocation

    order, item, target, delivery = _seed_cross_year_order(db)
    delivery.order_id = order.id
    delivery.fulfillment_target_id = target.id
    db.add(Invoice(order_id=order.id, invoice_no="TEST-001", amount=Decimal("20.40")))
    db.add(Invoice(order_id=order.id, invoice_type="red_reversal", amount=Decimal("5.00")))
    first, second, pending = [
        ShippingDetail(order_id=order.id, order_item_id=item.id, fulfillment_target_id=target.id,
                       issue_number=number, sheet_name="test", channel="test", name="测试收件人",
                       actual_name="实际收件人", actual_address="实际地址", quantity=1)
        for number in (101, 102, 103)
    ]
    db.add_all([first, second, pending])
    db.flush()
    package = ShippingPackage(shipping_detail_id=second.id, quantity=2, carrier="测试",
                              tracking_no="SHIP-TEST", shipped_at=datetime(2026, 10, 14))
    db.add(package)
    db.flush()
    db.add_all([ShippingPackageAllocation(shipping_package_id=package.id, shipping_detail_id=row.id,
                                         quantity=1) for row in (first, second)])
    db.commit()
    rows = list_order_timeline(db, order.id)
    assert len(rows) == len({row["stream_id"] for row in rows}) == 5
    assert all(OrderEventOut.model_validate(row) for row in rows)
    events = {row["event_type"]: row["payload_json"] for row in rows}
    assert events["invoice_registered"]["amount"] == "20.40"
    assert events["invoice_reversed"]["amount"] == "5.00"
    assert events["postal_delivery_registered"]["delivery_no"] == f"{delivery.year}-{delivery.delivery_no}"
    parcels = [row["payload_json"] for row in rows if row["source"] == "shipment"]
    assert {row["issue_number"] for row in parcels} == {101, 102}
    assert all(row["tracking_no"] == "SHIP-TEST" and row["shipped_quantity"] == 1 for row in parcels)
    assert all(row["recipient_name"] == "实际收件人" and row["shipped_address"] == "实际地址" for row in parcels)


def test_postal_extension_summary_is_independent_from_reader_expiry(api_client):
    client, testing_session = api_client
    with testing_session() as session:
        _, item, _, _ = _seed_cross_year_order(session)
        item.fulfillment_type = FulfillmentType.extension
        session.commit()

    params = {"target_month": "2027-01"}
    summary = client.get("/api/postal/renewals/summary", params=params)
    assert summary.status_code == 200
    assert summary.json()["pending_copies"] == 1
    assert summary.json() == client.get("/api/postal/renewals", params=params).json()["summary"]
    assert client.get("/api/postal/renewals/summary", params={"target_month": "2027-13"}).status_code == 400


def test_postal_gap_limits_generated_period_and_flags_partial_copies(db):
    order, item, target, delivery = _seed_cross_year_order(db)
    delivery.order_id = order.id
    delivery.order_item_id = item.id
    delivery.fulfillment_target_id = target.id
    delivery.coverage_start_date = date(2027, 3, 1)
    delivery.coverage_end_date = date(2027, 7, 31)
    target.quantity = item.total_quantity = 2
    delivery.copies = 1
    db.commit()

    january = list_renewals(db, "2027-01")
    assert january["rows"][0]["proposed_end_date"] == date(2027, 2, 28)
    assert january["summary"] == list_renewals(db, "2027-01", summary_only=True)["summary"]
    result = generate_renewals(db, target_month="2027-01", fulfillment_target_ids=[target.id],
                               confirm_period_mismatch=True)
    assert result["created_count"] == 1
    assert result["created"][0].coverage_end_date == date(2027, 2, 28)
    assert list_renewals(db, "2027-03")["summary"]["needs_link_count"] == 1
    assert generate_renewals(db, target_month="2027-03", fulfillment_target_ids=[target.id],
                             confirm_period_mismatch=True)["created_count"] == 0


def test_renewal_selects_allocation_in_force_and_respects_next_change(db):
    from app.models import PublicationSchedule

    _, item, old, _ = _seed_cross_year_order(db)
    old.allocation.effective_until_issue = 110
    future = FulfillmentAllocation(order_item_id=item.id, version_no=2, effective_from_issue=111)
    db.add_all([future,
                PublicationSchedule(year=2027, issue_number=110, publish_date=date(2027, 1, 25)),
                PublicationSchedule(year=2027, issue_number=111, publish_date=date(2027, 2, 1))])
    db.flush()
    new = FulfillmentTarget(order_item_id=item.id, allocation_id=future.id, recipient_name="次月读者",
                            recipient_address="次月新址", quantity=1, shipping_channel="post_office")
    db.add(new)
    db.commit()
    january = list_renewals(db, "2027-01")["rows"]
    assert len(january) == 1 and january[0]["fulfillment_target_id"] == old.id
    assert january[0]["proposed_end_date"] == date(2027, 1, 31)
    february = list_renewals(db, "2027-02")["rows"]
    assert len(february) == 1 and february[0]["recipient_address"] == "次月新址"


def test_refund_stops_same_year_new_postal_slots_even_without_current_ledger(db):
    from app.models import PublicationSchedule
    from app.schemas.order import RefundIn
    from app.services.order_action_service import preview_order_action
    from app.services.order_service import refund_order

    order, _, target, _ = _seed_cross_year_order(db)
    db.add_all([
        PublicationSchedule(year=2027, issue_number=100, publish_date=date(2027, 1, 4)),
        PublicationSchedule(year=2027, issue_number=101, publish_date=date(2027, 1, 11)),
    ])
    db.commit()
    body = RefundIn(amount=Decimal("10.00"), stop_from_issue=101)
    preview = preview_order_action(db, order.id, body)
    assert preview.vacated_postal_delivery_ids == []
    refund_order(db, order.id, amount=body.amount, stop_from_issue=101, preview_token=preview.preview_token)

    assert list_renewals(db, "2027-02")["total"] == 0
    assert list_renewals(db, "2027-02", summary_only=True)["summary"]["pending_copies"] == 0
    forced = generate_renewals(db, target_month="2027-02", fulfillment_target_ids=[target.id],
                              confirm_period_mismatch=True)
    assert forced["created_count"] == 0
    assert db.query(PostalDelivery).filter_by(year=2027).count() == 0
    # 停发期之前仍有 1 月 4 日的有效刊期。
    assert list_renewals(db, "2027-01")["summary"]["pending_detail_count"] == 1


def test_postal_old_allocation_ledger_blocks_overlapping_new_target(db):
    from app.models import PublicationSchedule
    from app.schemas.order import OrderItemsUpdate
    from app.services.order_service import update_order_items

    order, item, old, _ = _seed_cross_year_order(db)
    db.add_all([
        PublicationSchedule(year=2027, issue_number=100, publish_date=date(2027, 1, 4)),
        PublicationSchedule(year=2027, issue_number=101, publish_date=date(2027, 1, 11)),
    ])
    db.commit()
    original = generate_renewals(db, target_month="2027-01", fulfillment_target_ids=[old.id],
                                 confirm_period_mismatch=True)["created"][0]
    update_order_items(db, order.id, OrderItemsUpdate(
        effective_from_issue=101, change_reason="合成换址", items=[dict(
            id=item.id, fulfillment_type="subscription", delivery_method="post_office",
            coverage_start_date=item.coverage_start_date, coverage_end_date=item.coverage_end_date,
            subtotal=item.subtotal, unit_price=item.unit_price, total_quantity=1,
            targets=[dict(recipient_name=old.recipient_name, recipient_phone=old.recipient_phone,
                          recipient_address="合成新址", quantity=1, shipping_channel="post_office")],
        )],
    ))
    new = db.query(FulfillmentTarget).filter(FulfillmentTarget.id != old.id).one()
    result = list_renewals(db, "2027-02")
    assert [(row["fulfillment_target_id"], row["status"]) for row in result["rows"]] == [(new.id, "needs_link")]
    assert result["summary"]["needs_link_count"] == 1
    assert result["summary"] == list_renewals(db, "2027-02", summary_only=True)["summary"]
    forced = generate_renewals(db, target_month="2027-02", fulfillment_target_ids=[new.id],
                              confirm_period_mismatch=True)
    assert forced["created_count"] == 0
    assert db.query(PostalDelivery).filter_by(year=2027).one().id == original.id


def test_midmonth_version_change_requires_review_for_both_segments(db):
    from app.models import PublicationSchedule

    _, item, old, _ = _seed_cross_year_order(db)
    item.coverage_start_date = date(2027, 1, 1)
    item.coverage_end_date = date(2027, 12, 31)
    item.subtotal = item.unit_price = Decimal("120.00")
    old.allocation.effective_until_issue = 100
    new_allocation = FulfillmentAllocation(order_item_id=item.id, version_no=2, effective_from_issue=101)
    db.add_all([
        new_allocation,
        PublicationSchedule(year=2027, issue_number=100, publish_date=date(2027, 1, 4)),
        PublicationSchedule(year=2027, issue_number=101, publish_date=date(2027, 1, 11)),
    ])
    db.flush()
    new = FulfillmentTarget(order_item_id=item.id, allocation_id=new_allocation.id,
                            recipient_name=old.recipient_name, recipient_phone=old.recipient_phone,
                            recipient_address="合成新址", quantity=1, shipping_channel="post_office")
    db.add(new)
    db.commit()

    result = list_renewals(db, "2027-01")
    assert {row["fulfillment_target_id"]: row["status"] for row in result["rows"]} == {
        old.id: "needs_link", new.id: "needs_link",
    }
    assert result["summary"]["needs_link_count"] == 2
    assert result["summary"]["pending_copies"] == 0
    assert result["summary"] == list_renewals(db, "2027-01", summary_only=True)["summary"]
    # 月中拆分不能把 1 月金额计入两段，单独勾选任一段同样须核对。
    for selected in ([old.id, new.id], [old.id], [new.id]):
        forced = generate_renewals(db, target_month="2027-01", fulfillment_target_ids=selected,
                                  confirm_period_mismatch=True)
        assert forced["created_count"] == 0
    assert db.query(PostalDelivery).filter_by(year=2027).count() == 0
