"""Stage 3 business invariants over a disposable SQLite API/database."""

from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.auth import get_current_user
from app.database import Base, get_db
from app.main import app
from app.models import (
    ChannelReturnReceipt, FulfillmentAllocation, FulfillmentTarget, Issue, OperationLog, Order,
    OrderItem, PostalAddressChange, PostalComplaintMakeupTask, PostalDelivery, PublicationSchedule, Refund, ShippingDetail,
    User, UserRole,
)
from app.models.order import OrderEntryMethod, OrderStatus
from app.services import attachment_service, subscription_import_service, subscription_service
from app.services.excel_service import export_shipping_excel, shipping_plan_total
from app.services.order_delivery_policy import refund_delivery_stops
from test_subscription_postal_sync import _source_a


@pytest.fixture
def env(tmp_path, monkeypatch):
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)

    @event.listens_for(engine, "connect")
    def enforce_fks(connection, _):
        connection.execute("PRAGMA foreign_keys = ON")

    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, autoflush=False)
    admin = User(id=1, username="stage3-admin", password_hash="synthetic", role=UserRole.admin)
    operator = User(id=2, username="stage3-operator", password_hash="synthetic", role=UserRole.operator)
    with sessions.begin() as db:
        db.add_all([admin, operator, Issue(issue_number=2613, publish_date=date(2026, 3, 30)),
                    PublicationSchedule(year=2026, issue_number=2613, publish_date=date(2026, 3, 30))])
    state = SimpleNamespace(role=UserRole.admin)

    def isolated_db():
        with sessions() as db:
            yield db

    def acting_user():
        return User(id=1 if state.role == UserRole.admin else 2, role=state.role, username="stage3-test")

    monkeypatch.setattr(attachment_service, "UPLOAD_ROOT", tmp_path / "uploads")
    monkeypatch.setitem(app.dependency_overrides, get_db, isolated_db)
    monkeypatch.setitem(app.dependency_overrides, get_current_user, acting_user)
    # Do not run main-app startup, which warms the production-configured engine.
    client = TestClient(app)
    try:
        yield client, sessions, state
    finally:
        client.close()
        engine.dispose()


def _postal_item(db, order, suffix, start, end):
    item = OrderItem(order_id=order.id, publication="cbj", publication_format="paper", fulfillment_type="subscription",
                     billing_type="paid", delivery_method="post_office", status="active",
                     coverage_start_date=start, coverage_end_date=end, total_quantity=1, unit_price=100, subtotal=100)
    db.add(item)
    db.flush()
    allocation = FulfillmentAllocation(order_item_id=item.id, version_no=1)
    db.add(allocation)
    db.flush()
    target = FulfillmentTarget(order_item_id=item.id, allocation_id=allocation.id,
                               recipient_name=f"合成读者{suffix}", recipient_address="合成地址", quantity=1,
                               shipping_channel="post_office", status="active")
    db.add(target)
    db.flush()
    return item, target


def _order(db, suffix, *, ledger=True, start=date(2026, 1, 1), end=date(2027, 7, 31)):
    order = Order(order_code=f"STAGE3-{suffix}", external_order_no=f"SYNTHETIC-{suffix}", payer_name="合成客户",
                  order_date=date(2026, 1, 1), entry_method=OrderEntryMethod.manual, status=OrderStatus.active,
                  total_amount=100, paid_amount=100, invoice_required=True)
    db.add(order)
    db.flush()
    item, target = _postal_item(db, order, suffix, start, end)
    delivery = None
    if ledger:
        delivery = PostalDelivery(year=2026, delivery_no=str(order.id), order_id=order.id, order_item_id=item.id,
                                  fulfillment_target_id=target.id, external_order_no=order.external_order_no,
                                  recipient_name=target.recipient_name, recipient_address=target.recipient_address,
                                  product="中国经营报", copies=2, coverage_start_date=date(2026, 1, 1),
                                  coverage_end_date=date(2026, 12, 31))
        db.add(delivery)
        db.flush()
    return order, item, target, delivery


@pytest.mark.parametrize("action,payload,issue", [
    ("refund", {"amount": 100}, None),
    ("refund", {"amount": 20, "stop_from_issue": 2613}, 2613),
    ("cancel", {"reason": "合成取消"}, None),
    ("void", {"reason": "合成作废"}, None),
])
def test_exit_keeps_postal_slot_off_next_year_renewal(env, action, payload, issue):
    client, sessions, _ = env
    with sessions.begin() as db:
        order, _, target, delivery = _order(db, action)
        oid, tid, did = order.id, target.id, delivery.id
    assert client.get("/api/postal/renewals", params={"target_month": "2027-01"}).json()["total"] == 1
    stopped = client.post(f"/api/orders/{oid}/{action}", json=payload)
    assert stopped.status_code == 200, stopped.text
    result = client.get(f"/api/postal/deliveries/{did}").json()
    assert result["slot_status"] == "pending_replacement" and result["vacated_from_issue"] == issue
    assert result["vacated_from_date"] == ("2026-03-30" if issue else date.today().isoformat())
    assert result["coverage_end_date"] == "2026-12-31"
    listed = client.get("/api/postal/deliveries", params={"slot_status": "pending_replacement"}).json()
    assert [row["id"] for row in listed["rows"]] == [did]
    assert client.get("/api/postal/renewals", params={"target_month": "2027-01"}).json()["total"] == 0
    forced = client.post("/api/postal/renewals/generate", json={"target_month": "2027-01", "fulfillment_target_ids": [tid]})
    assert forced.status_code == 200 and forced.json()["created_count"] == 0


def test_money_only_and_multi_item_refund_are_scoped(env):
    client, sessions, _ = env
    with sessions.begin() as db:
        order, first, _, _ = _order(db, "first")
        second, _ = _postal_item(db, order, "second", date(2026, 1, 1), date(2027, 7, 31))
        third, _ = _postal_item(db, order, "third", date(2026, 1, 1), date(2027, 7, 31))
        db.add_all([PostalDelivery(year=2026, delivery_no=str(20 + i), order_id=order.id, order_item_id=item.id,
                                  recipient_name="合成读者", recipient_address="合成地址")
                    for i, item in enumerate([second, third])])
        oid, selected, kept = order.id, [first.id, second.id], third.id
    assert client.post(f"/api/orders/{oid}/refund", json={"amount": 5}).status_code == 200
    assert client.get("/api/postal/deliveries", params={"slot_status": "normal"}).json()["total"] == 3
    response = client.post(f"/api/orders/{oid}/refund", json={"amount": 20, "item_ids": selected, "stop_from_issue": 2613})
    assert response.status_code == 200, response.text
    correction = client.post(f"/api/orders/{oid}/cash-adjustments", json={
        "kind": "refund", "entry_id": response.json()["refunds"][-1]["id"], "expected_version": 0,
        "amount": 15, "reason": "按回单核对金额",
    })
    assert correction.status_code == 200 and float(correction.json()["refunded_amount"]) == 20
    with sessions() as db:
        assert db.query(Refund).count() == 2  # one money entry for each submission
        assert set(refund_delivery_stops(db, [oid])[oid]) == {(item_id, 2613) for item_id in selected}
        assert {row.order_item_id: row.slot_status for row in db.query(PostalDelivery)} == {
            **dict.fromkeys(selected, "pending_replacement"), kept: "normal",
        }


def test_gift_and_ordinary_replacement_lock_history(env):
    client, sessions, user = env
    with sessions.begin() as db:
        *_, gift = _order(db, "gift")
        *_, ordinary = _order(db, "ordinary")
        gift.slot_status = "pending_replacement"
        gid, oid = gift.id, ordinary.id
    route = f"/api/postal/deliveries/{gid}/mark-gift-kept"
    user.role = UserRole.operator
    assert client.post(route).status_code == 403
    user.role = UserRole.admin
    gift_response = client.post(route)
    assert gift_response.status_code == 200 and gift_response.json()["slot_status"] == "gift_kept"
    assert client.post(route).status_code == 409
    assert client.delete(f"/api/postal/deliveries/{gid}").status_code == 409
    body = {"recipient_name": "合成替换读者", "recipient_address": "新合成地址", "handover_start_date": "2026-01-01"}
    replaced = client.post(f"/api/postal/deliveries/{oid}/replace", json=body)
    assert replaced.status_code == 200, replaced.text
    orig, new = replaced.json()["original"], replaced.json()["created"][0]
    assert orig["slot_status"] == "replaced" and orig["coverage_end_date"] == orig["coverage_start_date"]
    assert new["replaced_from_delivery_id"] == oid and new["segment_kind"] == "formal" and new["copies"] == 2
    assert new["coverage_end_date"] == "2026-12-31" and new["delivery_no"] != orig["delivery_no"]
    assert client.post(f"/api/postal/deliveries/{oid}/replace", json=body).status_code == 409
    with sessions() as db:
        assert {row.action for row in db.query(OperationLog)} >= {"postal_mark_gift_kept", "postal_replace_delivery"}


def test_midmonth_replacement_and_renewal_require_period_confirmation(env):
    client, sessions, _ = env
    with sessions.begin() as db:
        order, _, _, old = _order(db, "retired")
        new_order, item, target, _ = _order(db, "new", ledger=False, start=date(2026, 4, 6), end=date(2027, 3, 29))
        order_id, oid, nid, iid, tid = order.id, old.id, new_order.id, item.id, target.id
        _, _, other, _ = _order(db, "renewal", ledger=False, start=date(2027, 1, 4), end=date(2027, 11, 22))
        other_id = other.id
    stopped = client.post(f"/api/orders/{order_id}/refund", json={"amount": 20, "stop_from_issue": 2613})
    assert stopped.status_code == 200
    route = f"/api/postal/deliveries/{oid}/replace"
    body = {"recipient_name": "合成新读者", "new_order_id": nid, "new_order_item_id": iid,
            "new_fulfillment_target_id": tid, "handover_start_date": "2026-03-30",
            "formal_start_date": "2026-04-01", "formal_end_date": "2027-03-31"}
    refused = client.post(route, json=body)
    assert refused.status_code == 409 and refused.json()["detail"]["entitlement_start_date"] == "2026-04-06"
    assert client.get("/api/postal/deliveries").json()["total"] == 1
    replaced = client.post(route, json={**body, "confirm_period_mismatch": True})
    assert replaced.status_code == 200, replaced.text
    result = replaced.json()
    assert result["original"]["coverage_end_date"] == "2026-03-29"
    handover, formal = result["created"]
    assert [handover["segment_kind"], formal["segment_kind"]] == ["replacement_handover", "formal"]
    assert handover["coverage_end_date"] == "2026-03-31" and formal["coverage_start_date"] == "2026-04-01"
    assert all(row["replaced_from_delivery_id"] == oid and row["order_id"] == nid for row in (handover, formal))
    with sessions() as db:
        assert db.get(OrderItem, iid).coverage_start_date == date(2026, 4, 6)
        assert db.get(OrderItem, iid).coverage_end_date == date(2027, 3, 29)
    renewal_route = "/api/postal/renewals"
    rows = client.get(renewal_route, params={"target_month": "2027-01"}).json()["rows"]
    assert [(row["fulfillment_target_id"], row["has_period_mismatch"]) for row in rows] == [(other_id, True)]
    generate = {"target_month": "2027-01", "fulfillment_target_ids": [other_id]}
    refused = client.post(renewal_route + "/generate", json=generate)
    assert refused.status_code == 409 and refused.json()["detail"]["rows"][0]["proposed_end_date"] == "2027-11-30"
    accepted = client.post(renewal_route + "/generate", json={**generate, "confirm_period_mismatch": True})
    assert accepted.status_code == 200 and accepted.json()["created_count"] == 1


def test_renewal_does_not_use_future_address_before_its_effective_month(env, monkeypatch):
    from app.services import postal_delivery_service

    class EffectiveDay(date):
        @classmethod
        def today(cls):
            return date(2027, 2, 1)

    client, sessions, _ = env
    with sessions.begin() as db:
        order, _, target, delivery = _order(db, "address-rule")
        old_address, future_address = "旧合成地址", "下月合成地址"
        target.recipient_address = delivery.recipient_address = future_address
        db.add(PostalAddressChange(
            order_id=order.id, postal_delivery_id=delivery.id, year=2027, effective_start_month="0201",
            old_address=old_address, new_address=future_address, applied_to_order=True,
        ))
        tid, original_id = target.id, delivery.id
    route = "/api/postal/renewals"
    january = client.get(route, params={"target_month": "2027-01"}).json()["rows"][0]
    february = client.get(route, params={"target_month": "2027-02"}).json()["rows"][0]
    assert (january["recipient_address"], february["recipient_address"]) == (old_address, future_address)
    generated = client.post(route + "/generate", json={"target_month": "2027-01", "fulfillment_target_ids": [tid],
                                                      "confirm_period_mismatch": True})
    assert generated.status_code == 200 and generated.json()["created"][0]["recipient_address"] == old_address
    renewal_id = generated.json()["created"][0]["id"]
    monkeypatch.setattr(postal_delivery_service, "date", EffectiveDay)
    assert client.get(f"/api/postal/deliveries/{original_id}").json()["recipient_address"] == old_address
    assert client.get(f"/api/postal/deliveries/{renewal_id}").json()["recipient_address"] == future_address


def test_missing_schedule_cannot_activate_a_future_allocation(env):
    from app.services.order_delivery_policy import targets_on_date

    _, sessions, _ = env
    with sessions.begin() as db:
        _, item, target, _ = _order(db, "missing", start=date(2027, 1, 1), ledger=False)
        target.allocation.effective_from_issue = 2701
        target.allocation.effective_until_issue = 2705
        allocation = FulfillmentAllocation(order_item_id=item.id, version_no=2, effective_from_issue=2706)
        db.add(allocation)
        db.flush()
        successor = FulfillmentTarget(order_item_id=item.id, allocation_id=allocation.id,
                                      recipient_name=target.recipient_name, recipient_address="第二版收件地",
                                      shipping_channel="post_office", quantity=1)
        db.add(successor)
        db.flush()
        assert targets_on_date(db, item.id, date(2027, 1, 1)) == [target]
        db.add(PublicationSchedule(year=2027, issue_number=2706, publish_date=date(2027, 2, 8)))
        db.flush()
        assert targets_on_date(db, item.id, date(2027, 1, 1)) == [target]
        assert targets_on_date(db, item.id, date(2027, 2, 8)) == [successor]


def test_postal_version_matches_effective_issue_and_earlier_handover(env):
    from app.services.order_delivery_policy import targets_by_date, targets_on_date

    client, sessions, _ = env
    with sessions.begin() as db:
        _, _, _, old = _order(db, "handover")
        order, item, target, _ = _order(db, "receiving", ledger=False)
        target.allocation.effective_until_issue = 2613
        allocation = FulfillmentAllocation(order_item_id=item.id, version_no=2, effective_from_issue=2614)
        db.add(allocation)
        db.flush()
        successor = FulfillmentTarget(order_item_id=item.id, allocation_id=allocation.id,
                                      recipient_name=target.recipient_name, recipient_address="第二版收件地",
                                      shipping_channel="post_office", quantity=1)
        db.add_all([successor, PublicationSchedule(year=2026, issue_number=2614, publish_date=date(2026, 4, 6))])
        db.flush()
        days = [date(2026, 3, 1), date(2026, 3, 30), date(2026, 4, 5), date(2026, 4, 6)]
        groups = targets_by_date(db, [(item.id, day) for day in days])
        assert [groups[item.id, day] for day in days] == [[target], [target], [target], [successor]]
        assert targets_on_date(db, item.id, days[-1]) == [successor]
        old_id, order_id, target_id, successor_id = old.id, order.id, target.id, successor.id
    response = client.post(f"/api/postal/deliveries/{old_id}/replace", json={
        "recipient_name": "合成读者receiving", "new_order_id": order_id,
        "handover_start_date": "2026-03-30", "formal_start_date": "2026-04-06",
        "formal_end_date": "2026-12-31", "confirm_period_mismatch": True,
    })
    assert response.status_code == 200, response.text
    assert [(row["fulfillment_target_id"], row["recipient_address"]) for row in response.json()["created"]] == [
        (target_id, "合成地址"), (successor_id, "第二版收件地"),
    ]


def test_applied_future_postal_changes_resolve_per_field_and_day(env):
    from app.services.postal_delivery_service import postal_recipient_on

    client, sessions, _ = env
    today = date.today()
    with sessions.begin() as db:
        _, _, target, delivery = _order(db, "version")
        delivery.coverage_end_date = today + timedelta(days=100)
        delivery_id, target_id, no = delivery.id, target.id, delivery.delivery_no
    for days, change in [(15, {"new_address": "新址二"}), (2, {"new_address": "新址一"}),
                         (4, {"new_name": "合成变更读者", "new_phone": "00000000000"})]:
        response = client.post("/api/postal/tickets", json={
            "type": "address", "year": 2026, "delivery_no": no,
            "effective_start_month": (today + timedelta(days=days)).isoformat(), **change,
        })
        assert response.status_code == 201, response.text
        assert client.post(f"/api/postal/tickets/{response.json()['id']}/apply").status_code == 200
    assert client.get(f"/api/postal/deliveries/{delivery_id}").json()["recipient_address"] == "合成地址"
    assert client.get("/api/postal/deliveries").json()["rows"][0]["recipient_name"] == "合成读者version"
    with sessions() as db:
        changes = db.query(PostalAddressChange).all()
        target = db.get(FulfillmentTarget, target_id)
        assert target.recipient_address == "合成地址"
        assert postal_recipient_on(target, today + timedelta(days=2), changes)[:3] == ("合成读者version", None, "新址一")
        assert postal_recipient_on(target, today + timedelta(days=4), changes)[:3] == ("合成变更读者", "00000000000", "新址一")
        assert postal_recipient_on(target, today + timedelta(days=15), changes)[:3] == ("合成变更读者", "00000000000", "新址二")


def test_postal_search_uses_effective_recipient_before_pagination(env, monkeypatch):
    from app.services import postal_delivery_service

    client, sessions, _ = env
    with sessions.begin() as db:
        _, _, target, delivery = _order(db, "search")
        target_id = target.id
        db.add(PostalAddressChange(
            postal_delivery_id=delivery.id, year=2026, applied_to_order=True,
            old_name=delivery.recipient_name, old_address=delivery.recipient_address,
            new_name="预约收件人", new_phone="00000000005", new_address="预约新址",
            effective_start_month="0201",
        ))
        db.add(PostalAddressChange(
            postal_delivery_id=delivery.id, year=2027, applied_to_order=True,
            old_address="预约新址", new_address="续投新址", effective_start_month="0201",
        ))

    class Clock(date):
        day_to_test = date(2026, 1, 31)

        @classmethod
        def today(cls):
            return cls.day_to_test

    def search(value):
        return client.get("/api/postal/deliveries", params={"search": value, "page_size": 1}).json()

    monkeypatch.setattr(postal_delivery_service, "date", Clock)
    assert search("预约新址")["total"] == 0
    Clock.day_to_test = date(2026, 2, 1)
    for value in ("预约收件人", "00000000005", "预约新址"):
        result = search(value)
        assert result["total"] == 1 and result["summary"]["total_copies"] == 2
        assert result["rows"][0]["recipient_address"] == "预约新址"
    assert search("合成地址")["total"] == 0
    renewed = client.post("/api/postal/renewals/generate", json={
        "target_month": "2027-01", "fulfillment_target_ids": [target_id], "confirm_period_mismatch": True,
    }).json()["created"][0]
    Clock.day_to_test = date(2027, 2, 1)
    assert search("续投新址")["rows"][0]["id"] == renewed["id"]
    assert search("预约新址")["total"] == 1  # 上期已截止，以截止当天为准。


def _unlinked_reader(db):
    order, item, target, delivery = _order(db, "review", end=date(2026, 12, 31))
    order.source_platform = "微信小程序"
    item.subscription_term = "half_year"
    item.notes = "促销赠期6个月"
    delivery.order_id = delivery.order_item_id = delivery.fulfillment_target_id = delivery.external_order_no = None
    target.recipient_phone = "00000000001"
    delivery.recipient_phone = "000-00000001"
    delivery.copies = 1
    delivery.source_channel = "CBJ+小程序"
    return order, item, target, delivery


def test_unlinked_postal_ledger_requires_review_before_renewal_and_gift_split(env):
    from app.services.circulation_classification import postal_breakdown

    client, sessions, _ = env
    with sessions.begin() as db:
        order, _, target, delivery = _unlinked_reader(db)
        tid, did, source = target.id, delivery.id, order.external_order_no
    route = "/api/postal/renewals"
    params = {"target_month": "2026-01"}
    report = client.get(route, params=params).json()
    assert report["summary"] == client.get(route + "/summary", params=params).json()
    assert report["summary"]["needs_link_count"] == 1 and report["summary"]["pending_copies"] == 0
    row = report["rows"][0]
    assert row["overlap_delivery_id"] == did and "来源单号" in row["review_reason"]
    forced = client.post(route + "/generate", json={**params, "fulfillment_target_ids": [tid]}).json()
    assert forced["created_count"] == 0 and "来源单号" in forced["skipped"][0]["reason"]
    bonus = Issue(issue_number=2628, publish_date=date(2026, 7, 13))
    with sessions() as db:
        assert db.query(PostalDelivery).one().order_id is None
        assert postal_breakdown(db, db.get(Issue, 1)).scenes == {"postal": 1}
        assert postal_breakdown(db, bonus).scenes == {"pending": 1}
    response = client.put(f"/api/postal/deliveries/{did}", json={"external_order_no": source})
    assert response.status_code == 200
    assert client.get(route, params=params).json()["summary"]["covered_count"] == 1
    with sessions() as db:
        assert postal_breakdown(db, bonus).scenes == {"promotion": 1}


@pytest.mark.parametrize("difference", [
    {"external_order_no": "ANOTHER"}, {"product": "商学院"}, {"source_channel": "淘宝"},
    {"recipient_phone": "00000000002"}, {"coverage_end_date": date(2026, 2, 28)},
    {"recipient_phone": None, "recipient_address": "另一合成地址"},
    {"is_archived": True}, {"slot_status": "gift_kept"},
])
def test_independent_postal_ledger_is_not_used_for_another_order(env, difference):
    client, sessions, _ = env
    with sessions.begin() as db:
        _, _, _, delivery = _unlinked_reader(db)
        for field, value in difference.items():
            setattr(delivery, field, value)
    summary = client.get("/api/postal/renewals/summary", params={"target_month": "2026-03"}).json()
    assert summary["pending_detail_count"] == 1 and summary["needs_link_count"] == 0


def test_refund_stop_preview_warns_about_unlinked_slot_without_reassigning_it(env):
    client, sessions, _ = env
    with sessions.begin() as db:
        order, _, _, delivery = _unlinked_reader(db)
        route = f"/api/orders/{order.id}/refund"
        no = f"{delivery.year}-{delivery.delivery_no}"
    body = {"amount": 20, "stop_from_issue": 2613}
    preview = client.post(route + "/preview", json=body).json()
    assert preview["vacated_postal_delivery_ids"] == []
    assert any(no in warning and "来源单号" in warning for warning in preview["warnings"])
    assert client.post(route + "/preview", json={"amount": 20}).json()["warnings"] == []
    assert client.post(route, json={**body, "preview_token": preview["preview_token"]}).status_code == 200
    with sessions() as db:
        slot = db.query(PostalDelivery).one()
        assert slot.order_id is None and slot.slot_status == "normal"


def test_subscription_reupload_never_revives_protected_slots(env):
    _, sessions, _ = env
    def activate(db, batch, rows):
        version = subscription_import_service.create_version(db, batch, [("A", "synthetic.xlsx", _source_a(rows))], operator_id=1)
        return subscription_service.activate_version(db, version.id, operator_id=1).postal_sync

    def batch(db, month):
        return subscription_service.create_batch(db, {"year": 2026, "start_month": month, "make_date": None,
                                                      "unit_price": None, "notes": None}, operator_id=1)

    with sessions() as db:
        statuses = ["pending_replacement", "gift_kept", "replaced"]
        rows = [(f"合成读者{i}", f"0000000000{i}", "北京市朝阳区合成路1号") for i in range(3)]
        old_batch = batch(db, 8)
        assert activate(db, old_batch, rows)["created"] == 3
        old = db.query(PostalDelivery).filter_by(subscription_batch_id=old_batch.id).order_by(PostalDelivery.id).all()
        for row, status in zip(old, statuses):
            row.slot_status = status
        db.commit()
        changed = [(name, phone, "北京市朝阳区合成路2号") for name, phone, _ in rows]
        resync = activate(db, old_batch, changed)
        assert resync["skipped_protected"] == 3 and resync["warnings"] and resync["created"] == resync["updated"] == 0
        assert [(row.slot_status, row.recipient_address, row.is_archived) for row in old] == [
            (status, "北京市朝阳区合成路1号", False) for status in statuses
        ]
        new_batch = batch(db, 9)
        assert activate(db, new_batch, changed)["created"] == 3
        newest = db.query(PostalDelivery).filter_by(subscription_batch_id=new_batch.id).all()
        assert all(row.slot_status == "normal" for row in newest)
        assert {row.id for row in old}.isdisjoint(row.id for row in newest)


def test_postal_reader_upload_without_a_requires_term_confirmation(env):
    client, sessions, _ = env
    batch = client.post("/api/subscription/batches", json={"year": 2028, "start_month": 1}).json()
    url = f"/api/subscription/batches/{batch['id']}/imports"
    assert client.post(url).status_code == 400
    source = ("姓名,电话,地址,份数,起投日期,终止日期,物流平台\n"
              "合成甲,00000000001,北京市合成路1号,1,2027/5/1,2028/4/30,邮局\n"
              "合成甲,00000000001,北京市合成路1号,2,2028/1/1,-,邮局").encode()
    preview = client.post(url, files={"file_b": ("b.csv", source, "text/csv")}).json()
    assert preview["summary_json"]["copy_months"] == 28
    assert len(preview["summary_json"]["review_notes"]) == 2
    activate = f"/api/subscription/imports/{preview['id']}/activate"
    assert client.post(activate).status_code == 409
    with sessions() as db:
        assert db.query(PostalDelivery).count() == 0
    assert client.post(activate, params={"confirm_terms": True}).json()["postal_sync"]["created"] == 2
    assert client.post(f"/api/subscription/batches/{batch['id']}/generate").status_code == 200


@pytest.mark.parametrize("already_registered,stale", [(True, False), (False, False), (False, True)])
def test_postal_continuous_renewal_reports_once_and_keeps_order_segments(env, already_registered, stale):
    client, sessions, _ = env
    with sessions.begin() as db:
        original, _, first, _ = _order(db, "连续", ledger=False, start=date(2026, 5, 1), end=date(2027, 4, 30))
        _, next_item, next_target, _ = _order(db, "后续", ledger=False, start=date(2027, 5, 1), end=date(2028, 4, 30))
        next_item_id = next_item.id
        for target in [first, next_target]:
            target.recipient_name = "合成甲"
            target.recipient_phone = "00000000001"
            target.recipient_address = "北京市合成路1号"
        if already_registered:
            db.add(PostalDelivery(
                year=2027, delivery_no="1", order_id=original.id, fulfillment_target_id=first.id,
                recipient_name=first.recipient_name, recipient_phone=first.recipient_phone,
                recipient_address=first.recipient_address, copies=1,
                coverage_start_date=date(2027, 1, 1), coverage_end_date=date(2027, 4, 30),
            ))
        targets = [first.id, next_target.id]
    batch = client.post("/api/subscription/batches", json={"year": 2027, "start_month": 1}).json()
    route = f"/api/subscription/batches/{batch['id']}"
    source = ("姓名,电话,地址,份数,起投日期,终止日期,物流平台\n"
              "合成甲,00000000001,北京市合成路1号,1,2027/1/1,2028/4/30,邮局").encode()
    preview = client.post(route + "/imports", files={"file_b": ("b.csv", source, "text/csv")}).json()
    assert preview["status"] == "validation_passed"
    assert len(preview["summary_json"]["renewals"]) == (1 if already_registered else 2)
    assert preview["summary_json"]["copy_months"] == 12
    activate = f"/api/subscription/imports/{preview['id']}/activate"
    assert client.post(activate).status_code == 409
    if stale:
        with sessions.begin() as db:
            db.get(OrderItem, next_item_id).coverage_end_date = date(2028, 5, 31)
        assert client.post(activate, params={"confirm_terms": True}).status_code == 409
        with sessions() as db:
            assert db.query(PostalDelivery).count() == 0
        return
    for _ in range(2):
        assert client.post(activate, params={"confirm_terms": True}).status_code == 200
    with sessions() as db:
        rows = db.query(PostalDelivery).order_by(PostalDelivery.coverage_start_date).all()
        assert [r.fulfillment_target_id for r in rows] == targets
        assert [r.coverage_end_date for r in rows] == [date(2027, 4, 30), date(2027, 12, 31)]
    assert client.post(route + "/generate").status_code == 200
    assert client.get("/api/postal/renewals", params={"target_month": "2027-01"}).json()["total"] == 0


def test_postal_last_issue_reports_month_end_only_after_review(env):
    client, sessions, _ = env
    with sessions.begin() as db:
        order, item, target, _ = _order(db, "末期", ledger=False, start=date(2027, 5, 3), end=date(2028, 4, 24))
        target.recipient_address = "北京市合成路1号"
        target.recipient_phone = "00000000001"
        db.add(PublicationSchedule(year=2028, issue_number=3201, publish_date=date(2028, 4, 24)))
        db.add(PostalDelivery(
            year=2028, delivery_no="1", order_id=order.id, order_item_id=item.id, fulfillment_target_id=target.id,
            recipient_name=target.recipient_name, recipient_phone=target.recipient_phone,
            recipient_address=target.recipient_address, copies=1, source_type="order_generated",
            coverage_start_date=date(2028, 1, 1), coverage_end_date=item.coverage_end_date,
        ))
    batch = client.post("/api/subscription/batches", json={"year": 2028, "start_month": 1}).json()
    route = f"/api/subscription/batches/{batch['id']}"
    source = ("姓名,电话,地址,份数,起投日期,终止日期,物流平台\n"
              "合成读者末期,00000000001,北京市合成路1号,1,2027/5/1,2028/4/30,邮局").encode()
    files = {"file_b": ("b.csv", source, "text/csv")}
    preview = client.post(route + "/imports", files=files).json()
    assert preview["status"] == "validation_passed"
    note = preview["summary_json"]["review_notes"][0]
    assert all(day in note for day in ("2027-05-03", "2028-04-24", "2028-01-01", "2028-04-30"))
    activate = f"/api/subscription/imports/{preview['id']}/activate"
    assert client.post(activate).status_code == 409
    assert client.post(activate, params={"confirm_terms": True}).json()["postal_sync"]["created"] == 0
    assert client.post(route + "/generate").status_code == 200
    with sessions.begin() as db:
        assert db.query(PostalDelivery).one().coverage_end_date == date(2028, 4, 24)
        db.add(PublicationSchedule(year=2028, issue_number=3202, publish_date=date(2028, 4, 28)))
    assert client.post(route + "/generate").status_code == 409
    assert client.post(route + "/imports", files=files).json()["status"] == "validation_failed"


def test_current_subscription_download_checks_for_a_stop_after_generation(env):
    client, sessions, _ = env
    with sessions() as db:
        batch = subscription_service.create_batch(db, {"year": 2026, "start_month": 8}, operator_id=1)
        data = _source_a([("合成订户", "00000000001", "北京市合成路1号")])
        version = subscription_import_service.create_version(db, batch, [("A", "synthetic.xlsx", data)], operator_id=1)
        subscription_service.activate_version(db, version.id, operator_id=1)
        batch_id = batch.id
    route = f"/api/subscription/batches/{batch_id}/generate"
    first = client.post(route).json()["artifacts"][0]
    current = client.post(route).json()["artifacts"][0]
    url = "/api/subscription/artifacts/{}/download"
    download = url.format(current["id"])
    assert client.get(download).status_code == 200
    with sessions.begin() as db:
        row = db.query(PostalDelivery).one()
        row.slot_status = "gift_kept"
    assert client.get(download).status_code == 200
    with sessions.begin() as db:
        row = db.query(PostalDelivery).one()
        row.coverage_end_date = date(2026, 10, 31)
    for response in (client.get(download), client.post(route)):
        assert response.status_code == 409 and "投至年底" in response.json()["detail"]
    assert client.get(url.format(first["id"])).status_code == 200


def test_partial_refund_and_stock_resend_atomic_reconciliation_and_excel(env):
    client, sessions, _ = env
    with sessions.begin() as db:
        order, _, _, _ = _order(db, "stock")
        oid = order.id
    route = f"/api/orders/{oid}/refund"
    makeup = {"issue_numbers": [2613], "copies": 2, "recipient_name": "=1+1", "recipient_address": "+合成地址", "notes": "=2+2"}
    bad = client.post(route, json={"amount": 20, "stop_from_issue": 2613, "makeup": {**makeup, "issue_numbers": [2699]}})
    assert bad.status_code == 400
    with sessions() as db:
        assert db.query(Refund).count() == db.query(PostalComplaintMakeupTask).count() == db.query(ShippingDetail).count() == 0
        assert db.query(PostalDelivery).one().slot_status == "normal" and db.get(Order, oid).refunded_amount == 0
    for amount, responsibility in [(20, "zto"), (80, "non_zto")]:
        response = client.post(route, json={"amount": amount, "stop_from_issue": 2613,
                                            "makeup": {**makeup, "responsibility": responsibility}})
        assert response.status_code == 200, response.text
    tasks = client.get("/api/postal/makeups", params={"order_id": oid}).json()["rows"]
    assert {row["responsibility"]: row["freight_exempt"] for row in tasks} == {"zto": True, "non_zto": False}
    assert all(row["refund_id"] and row["complaint_id"] is None for row in tasks)
    zto_task = next(row for row in tasks if row["responsibility"] == "zto")
    shipped = client.post(f"/api/postal/makeups/{zto_task['id']}/ship",
                          json={"tracking_no": "SYNTHETIC-TRACK", "shipped_at": "2026-04-01T10:00:00"})
    assert shipped.status_code == 200, shipped.text
    reconciliation = "/api/shipping/makeup-freight-reconciliation"
    result = client.get(reconciliation, params={"page_size": 1}).json()
    assert len(result["rows"]) == 1 and result["total"] == 2
    assert result["summary"] == {"total_rows": 2, "total_copies": 4, "freight_exempt_rows": 1,
                                 "freight_exempt_copies": 2, "billable_rows": 1, "billable_copies": 2}
    row = client.get(reconciliation, params={"start_date": "2026-04-01", "end_date": "2026-04-01", "responsibility": "zto"}).json()["rows"][0]
    assert row["tracking_no"] == "SYNTHETIC-TRACK" and row["status"] == "shipped" and row["freight_exempt"]
    assert row["order_no"] == "SYNTHETIC-stock" and row["settlement_label"] == "中通责任免运费 / 应扣减运费"
    with sessions() as db:
        shipment_rows = db.query(ShippingDetail).all()
        assert {r.makeup_responsibility: (r.source_type.value, r.sync_status.value, r.freight_exempt) for r in shipment_rows} == {
            "zto": ("complaint_makeup", "synced", True), "non_zto": ("complaint_makeup", "synced", False),
        }
        assert shipping_plan_total(db, 2613) == 0
        workbook = load_workbook(BytesIO(export_shipping_excel(db.query(Issue.id).scalar(), db).getvalue()))
    assert "责任归属" not in [c.value for c in workbook["ZTO-MF"][1]]
    sheet = workbook["投诉补发"]
    by_header = {cell.value: cell.column for cell in sheet[1]}
    assert {sheet.cell(i, by_header["责任归属"]).value for i in (2, 3)} == {"中通责任", "非中通责任"}
    assert {sheet.cell(i, by_header["运费结算标识"]).value for i in (2, 3)} == {"正常计入中通运费", "中通责任免运费 / 应扣减运费"}
    assert sheet.cell(2, by_header["姓名"]).value == "=1+1" and sheet.cell(2, by_header["姓名"]).data_type == "s"
    assert sheet.cell(2, by_header["备注"]).data_type == "s"


def test_channel_return_receipt_is_not_invoiceable(env):
    client, sessions, user = env
    with sessions.begin() as db:
        order, *_ = _order(db, "finance", ledger=False)
        oid = order.id
    partner = client.post("/api/partners", json={"name": "合成机构"}).json()
    pid = partner["id"]
    assert partner["has_return_business"] is False
    settlement = client.post("/api/settlements", json={"partner_id": pid, "gross_amount": 150,
                                                     "direction": "receivable", "period": "2026-03"})
    assert settlement.status_code == 201, settlement.text
    sid = settlement.json()["id"]
    invoice = client.post("/api/invoices", json={"order_id": oid, "amount": 70})
    assert invoice.status_code == 201, invoice.text
    invoices_before = client.get("/api/invoices/orders").json()
    settlements_before = client.get("/api/settlements").json()
    route = "/api/finance/channel-returns"
    body = {"partner_id": pid, "settlement_id": sid, "period": "2026-03", "amount": "12.34",
            "received_date": "2026-04-02", "reference_no": "SYNTHETIC-RETURN"}
    refused = client.post(route, json=body)
    assert refused.status_code == 400 and refused.json()["detail"] == "该机构未开启退报款业务"
    updated = client.put(f"/api/partners/{pid}", json={"has_return_business": True})
    assert updated.status_code == 200 and updated.json()["has_return_business"] is True
    assert client.post(route, json={**body, "amount": 0}).status_code == 422
    user.role = UserRole.operator
    assert client.post(route, json=body).status_code == 403
    user.role = UserRole.admin
    created = client.post(route, json=body)
    assert created.status_code == 201, created.text
    receipt_id = created.json()["id"]
    assert client.get(route, params={"receipt_id": receipt_id}).json()["rows"] == [created.json()]
    assert client.get(route, params={"receipt_id": receipt_id + 1}).json()["total"] == 0
    assert client.get(route, params={"receipt_id": 0}).status_code == 422
    assert client.get(route, params={"partner_id": pid, "date_from": "2026-04-02", "date_to": "2026-04-02"}).json() == {
        "rows": [created.json()], "total": 1, "total_amount": "12.34",
    }
    assert client.get(route, params={"date_to": "2026-04-01"}).json()["total"] == 0
    assert client.get("/api/invoices/orders").json() == invoices_before
    assert client.get("/api/settlements").json() == settlements_before
    assert client.delete(f"{route}/{receipt_id}").status_code == 204
    with sessions() as db:
        assert db.query(ChannelReturnReceipt).count() == 0
        assert {r.action for r in db.query(OperationLog).filter_by(table_name="channel_return_receipts")} == {
            "channel_return_receipt_create", "channel_return_receipt_delete",
        }
