"""从首期周寄的历史事实与实际发货分开核对，全部使用合成订阅。"""
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from app.auth import get_current_user
from app.database import get_db
from app.main import app
from app.models import Issue, OrderEvent, PublicationSchedule, ShippingDetail, User, UserRole
from app.models.order_source import OrderSource, OrderSourceDeliveryChange, OrderSourceEvent, OrderSourceLink
from app.models.postal_delivery import PostalDelivery
from app.services import order_shipping_batch_service as batch
from app.services.order_delivery_policy import targets_on_date
from app.services.order_delivery_progress import mixed_progresses
from app.services.order_shipping_sync_service import preview_order_shipping_sync
from app.services.postal_renewal_service import list_renewals
from app.services.shipping_plan import shipping_plan_total
from test_order_source_finance_delivery import prepared
from test_order_sources import db


@pytest.fixture
def history(db):
    source, order, item, target, link, postal = prepared(db)
    db.delete(postal)
    target.shipping_channel = "zto_outsource"  # 旧默认值，未确认前仍为邮局。
    for offset in range(1, 7):
        day = date.today() - timedelta(weeks=offset + 1)
        db.add(PublicationSchedule(year=day.year, publish_date=day, issue_number=9000 - offset))
    day = date.today() - timedelta(days=55)
    db.add(PublicationSchedule(year=day.year, publish_date=day, is_suspended=True))
    db.query(Issue).filter_by(issue_number=9000).one().status = "confirmed"
    user = User(username="synthetic-history", password_hash="unused", role=UserRole.admin)
    db.add(user)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: user
    try:
        body = dict(version=source.lock_version, link_id=link.id, reason="已逐期核对合成周寄清单")
        yield TestClient(app), f"/api/order-sources/{source.id}", body, order, item, target, user
    finally:
        app.dependency_overrides.pop(get_db)
        app.dependency_overrides.pop(get_current_user)


def shipping_row(target, number, **fields):
    return ShippingDetail(issue_number=number, sheet_name="ZTO-MF", channel="个人订阅",
                          name=target.recipient_name, address=target.recipient_address,
                          quantity=1, **fields)


@pytest.mark.parametrize("stored_channel", ["post_office", "zto_outsource"])
def test_history_preserves_real_shipments_and_only_schedules_future(db, history, stored_channel):
    client, url, body, order, item, target, user = history
    target.shipping_channel = stored_channel
    actual = shipping_row(target, 9000, order_id=order.id, order_item_id=item.id,
                          fulfillment_target_id=target.id, shipped_quantity=1, notes="合成实寄")
    manual = shipping_row(target, 8996, shipped_quantity=1)
    db.add_all([actual, manual])
    db.commit()
    options = client.get(url + "/delivery-options", params={"link_id": body["link_id"]}).json()
    assert options["shipping_channel"] == "post_office"
    assert options["full_period_available"] is False
    assert options["history_start_date"] == (date.today() - timedelta(weeks=7)).isoformat()
    assert [row["issue_number"] for row in options["issues"]] == [9001, 9002]
    assert client.post(url + "/delivery-preview", json={
        **body, "effective_from_issue": 8994, "scope": "full_period",
    }).status_code == 409
    review = client.post(url + "/delivery-history-preview", json=body).json()
    assert review["effective_from_issue"] == 8994
    assert review["history_through_issue"] == 9000
    assert review["history_count"] == 7 and review["recorded_shipped_count"] == 1
    assert review["next_issue"] == 9001 and review["quantity"] == 1
    assert db.query(OrderSourceDeliveryChange).count() == 0
    body.update(expected_state=review["expected_state"], history_confirmed=True)
    saved = client.post(url + "/delivery-history", json=body)
    assert saved.status_code == 200, saved.text
    assert saved.json()["links"][0]["delivery_from_issue"] == 8994
    assert saved.json()["delivery_changes"][0]["history_through_issue"] == 9000
    assert saved.json()["events"][0]["action"] == "delivery_history_confirmed"
    assert client.post(url + "/delivery-history", json=body).status_code == 409
    change = db.query(OrderSourceDeliveryChange).one()
    assert change.created_by == user.id and change.from_target_id == change.to_target_id == target.id
    assert change.previous_state["target_channel"] == stored_channel
    assert db.query(OrderEvent).filter_by(order_id=order.id, event_type="allocation_updated").one().payload_json[
        "scope"] == "historical_full_period"
    assert client.post(url + "/delivery-undo-preview", json={
        "version": saved.json()["version"], "reason": "合成撤回", "change_id": change.id,
    }).status_code == 409
    detail = client.get(f"/api/orders/{order.id}").json()["items"][0]
    assert detail["delivery_method"] == "post_office"
    assert [(s["shipping_channel"], s["from_issue"], s["until_issue"])
            for s in detail["delivery_segments"]] == [("zto_outsource", 8994, 9002)]
    assert mixed_progresses(db, [item], date.today())[item.id] == (1, 1)
    assert not targets_on_date(db, item.id, date.today())
    assert not list_renewals(db, (date.today() + timedelta(days=45)).strftime("%Y-%m"))["rows"]
    assert order.paid_amount == 240 and db.query(PostalDelivery).count() == 0
    assert db.query(ShippingDetail).count() == 2 and manual.order_id is None
    assert db.query(Issue).filter_by(issue_number=9000).one().status == "confirmed"
    assert shipping_plan_total(db, 9000) == 1
    # 补录时尚未建期的历史期，事后建期也不能被单笔或批量排发补造。
    db.add(Issue(issue_number=8994, publish_date=date.today() - timedelta(weeks=7)))
    db.commit()
    assert "历史" in preview_order_shipping_sync(db, order.id, 8994).items[0].reason
    assert not batch.gap_report(db, 8994).missing
    assert batch.apply_all_issues_for_order(db, order.id, user.id).rows_created == 2
    assert batch.apply_all_issues_for_order(db, order.id, user.id).rows_created == 0
    assert actual.notes == "合成实寄" and actual.shipped_quantity == 1
    assert shipping_plan_total(db, 9000) == 1 and shipping_plan_total(db, 8994) == 0
    assert db.query(ShippingDetail).filter_by(issue_number=9001).one().frequency == "周"


def test_history_requires_admin_evidence_and_current_preview(db, history):
    client, url, body, order, item, target, user = history
    user.role = UserRole.viewer
    db.commit()
    for route in ("/delivery-history-preview", "/delivery-history"):
        assert client.post(url + route, json=body).status_code == 403
    user.role = UserRole.admin
    db.commit()
    for invalid in ({"reason": " "}, {"effective_from_issue": 9000}, {"shipping_channel": "post_office"}):
        assert client.post(url + "/delivery-history-preview", json={**body, **invalid}).status_code == 422
    body["expected_state"] = client.post(url + "/delivery-history-preview", json=body).json()["expected_state"]
    assert client.post(url + "/delivery-history", json=body).status_code == 422
    body["history_confirmed"] = True
    assert client.post(url + "/delivery-history", json={**body, "reason": "更改合成依据"}).status_code == 409
    target.recipient_address = "合成新址"
    db.commit()
    assert client.post(url + "/delivery-history", json=body).status_code == 409
    assert db.query(OrderSourceDeliveryChange).count() == 0


def test_history_can_be_corrected_only_for_future_issues(db, history):
    client, url, body, order, item, target, user = history
    review = client.post(url + "/delivery-history-preview", json=body).json()
    saved = client.post(url + "/delivery-history", json={
        **body, "expected_state": review["expected_state"], "history_confirmed": True,
    }).json()
    correction = {**body, "version": saved["version"], "effective_from_issue": 9002,
                  "shipping_channel": "post_office", "postal_confirmed": True}
    correction["expected_state"] = client.post(url + "/delivery-preview", json=correction).json()["expected_state"]
    corrected = client.post(url + "/delivery", json=correction).json()
    assert client.post(url + "/delivery-history-preview", json={
        **body, "version": corrected["version"],
    }).status_code == 409
    assert not preview_order_shipping_sync(db, order.id, 9000).summary.to_create
    assert preview_order_shipping_sync(db, order.id, 9001).summary.to_create == 1
    assert not preview_order_shipping_sync(db, order.id, 9002).summary.to_create
    assert db.query(PostalDelivery).one().coverage_start_date == date.today() + timedelta(weeks=2)


def test_history_audit_failure_rolls_back_target_fee_and_version(db, history, monkeypatch):
    from app.services import order_delivery_history

    client, url, body, order, item, target, user = history
    target.shipping_channel = "post_office"
    db.commit()
    review = client.post(url + "/delivery-history-preview", json=body).json()

    def fail_audit(*args, **kwargs):
        raise RuntimeError("合成审计异常")

    monkeypatch.setattr(order_delivery_history, "log_event", fail_audit)
    with pytest.raises(RuntimeError, match="合成审计异常"):
        client.post(url + "/delivery-history", json={
            **body, "expected_state": review["expected_state"], "history_confirmed": True,
        })
    assert target.shipping_channel == "post_office"
    assert db.get(OrderSourceLink, body["link_id"]).delivery_from_issue is None
    assert db.query(OrderSource).one().lock_version == body["version"]
    assert db.query(OrderSourceDeliveryChange).count() == 0
    assert not db.query(OrderSourceEvent).filter_by(action="delivery_history_confirmed").count()


@pytest.mark.parametrize("conflict", ["postal", "archived", "future_plan", "finalized", "wrong_date",
                                      "duplicate", "version", "refund", "fee_review", "future_only"])
def test_history_rechecks_conflicts_before_writing(db, history, conflict):
    client, url, body, order, item, target, user = history
    review = client.post(url + "/delivery-history-preview", json=body).json()
    body.update(expected_state=review["expected_state"], history_confirmed=True)
    if conflict in {"postal", "archived"}:
        db.add(PostalDelivery(year=date.today().year, delivery_no="SYNTHETIC", copies=1,
            recipient_name=target.recipient_name, recipient_address=target.recipient_address,
            is_archived=conflict == "archived", coverage_end_date=item.coverage_end_date))
    elif conflict == "future_plan":
        db.add(shipping_row(target, 9001))
    elif conflict == "finalized":
        db.query(Issue).filter_by(issue_number=9001).one().status = "exported"
    elif conflict == "wrong_date":
        db.query(Issue).filter_by(issue_number=9000).one().publish_date = date.today()
    elif conflict == "duplicate":
        day = date.today() - timedelta(days=5)
        db.add(PublicationSchedule(year=day.year, publish_date=day, issue_number=8994))
    elif conflict == "version":
        target.allocation.effective_from_issue = 9000
    elif conflict == "fee_review":
        db.query(OrderSource).one().finance_review_required = True
    elif conflict == "refund":
        from app.services.order_service import refund_order
        refund_order(db, order.id, amount=10, stop_from_issue=9002)
    else:
        item.coverage_start_date = date.today() + timedelta(days=1)
    db.commit()
    for route in ("/delivery-history-preview", "/delivery-history"):
        assert client.post(url + route, json=body).status_code == 409
    assert db.query(OrderSourceDeliveryChange).count() == 0
