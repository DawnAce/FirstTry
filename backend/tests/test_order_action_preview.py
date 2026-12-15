"""订单停发与退款影响预览，使用带外键约束的合成订单。"""

from datetime import date, datetime

import pytest
from fastapi import HTTPException

from app.models import (
    Invoice,
    Order,
    OrderEvent,
    PostalComplaintMakeupTask,
    PostalDelivery,
    Refund,
    ShippingDeferral,
    ShippingDetail,
    ShippingDetailSourceType,
    ShippingFulfillmentAdjustment,
    ShippingPackage,
    User,
    UserRole,
)
from app.services import order_service
from app.services.shipping_waybill_service import confirm_import, preview_import
from test_shipping_waybill_reconciliation import _supplement_workbook_bytes
from test_stage3_business_rules import _order, env


def _shipping(order, item, quantity=3, shipped=0, issue=2613):
    return ShippingDetail(
        order_id=order.id, order_item_id=item.id, issue_number=issue, quantity=quantity,
        source_type=ShippingDetailSourceType.order_generated, sheet_name="合成", channel="订阅",
        name="合成收件人", shipped_at=datetime(2026, 3, 30) if shipped else None,
        shipped_quantity=shipped or None,
    )


def test_refund_preview_read_only_then_applies_same_postal_shipping_invoice_and_makeup(env):
    client, sessions, _ = env
    with sessions.begin() as db:
        order, item, _, delivery = _order(db, "mixed")
        oid, iid, did = order.id, item.id, delivery.id
        pending = _shipping(order, item)
        sent = _shipping(order, item, quantity=2, shipped=2)
        db.add_all([pending, sent, Invoice(order_id=oid, amount=95)])
        db.flush()
        db.add(ShippingDeferral(issue_id=1, issue_number=2613, shipping_detail_id=pending.id,
                                quantity=3, reason="合成合寄"))
    route = f"/api/orders/{oid}/refund"
    body = {
        "amount": "25", "reason": "合成退款", "item_ids": [iid], "stop_from_issue": 2613,
        "makeup": {"issue_numbers": [2613], "copies": 2, "recipient_name": "合成读者",
                   "recipient_address": "合成地址", "responsibility": "zto"},
    }
    response = client.post(f"{route}/preview", json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["action"] == "refund" and result["order_id"] == oid
    assert result["stop_scope"] == "selected" and result["item_ids"] == [iid]
    assert result["stop_from_issue"] == 2613
    assert result["stopped_shipping_details"] == 1 and result["stopped_quantity"] == 3
    assert result["retained_shipped_quantity"] == 2 and result["cancelled_deferrals"] == 1
    assert result["vacated_postal_delivery_ids"] == [did]
    assert result["makeup_quantity"] == 2 and result["freight_exempt"] is True
    assert result["makeup_responsibility"] == "zto"
    assert result["refund_amount"] == result["refunded_amount_after"] == "25.00"
    assert result["net_paid_after"] == result["effective_invoicable_amount"] == "75.00"
    assert result["invoice_state"] == "needs_red_reversal"
    assert result["required_red_reversal_amount"] == "20.00"
    with sessions() as db:
        assert db.get(Order, oid).refunded_amount == 0
        assert db.query(Refund).count() == db.query(OrderEvent).count() == 0
        assert db.query(PostalComplaintMakeupTask).count() == 0
        assert db.get(PostalDelivery, did).slot_status == "normal"
        assert db.query(ShippingDeferral).one().status == "pending"
    confirmed = client.post(route, json={**body, "preview_token": result["preview_token"]})
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["invoice_state"] == result["invoice_state"]
    assert confirmed.json()["effective_invoicable_amount"] == result["effective_invoicable_amount"]
    assert confirmed.json()["required_red_reversal_amount"] == result["required_red_reversal_amount"]
    assert client.post(route, json={**body, "preview_token": result["preview_token"]}).status_code == 409
    with sessions() as db:
        assert db.query(Refund).count() == 1
        assert db.get(PostalDelivery, did).vacated_from_date == date(2026, 3, 30)
        assert db.query(ShippingDeferral).one().status == "cancelled"
        task = db.query(PostalComplaintMakeupTask).one()
        assert task.freight_exempt and task.refund_id == db.query(Refund.id).scalar()
        event = db.query(OrderEvent).one().payload_json
        assert event["makeup_task_id"] == task.id
        assert event["stopped_quantity"] == 3 and event["retained_shipped_quantity"] == 2
        assert event["required_red_reversal_amount"] == "20.00"


@pytest.mark.parametrize("change", ["shipping", "invoice", "postal", "body", "payment"])
def test_stale_preview_rejects_before_any_refund_or_stop(env, change):
    client, sessions, _ = env
    with sessions.begin() as db:
        order, item, _, delivery = _order(db, "stale")
        oid, did = order.id, delivery.id
        db.add(_shipping(order, item))
    route = f"/api/orders/{oid}/refund"
    body = {"amount": 15, "stop_from_issue": 2613}
    token = client.post(f"{route}/preview", json=body).json()["preview_token"]
    with sessions.begin() as db:
        if change == "shipping":
            db.query(ShippingDetail).one().shipped_quantity = 1
        elif change == "invoice":
            db.add(Invoice(order_id=oid, amount=60))
        elif change == "postal":
            db.get(PostalDelivery, did).slot_status = "gift_kept"
        elif change == "payment":
            db.get(Order, oid).paid_amount = 10
        else:
            body["amount"] = 16
    rejected = client.post(route, json={**body, "preview_token": token})
    assert rejected.status_code == 409
    assert "预览" in rejected.json()["detail"]
    with sessions() as db:
        assert db.get(Order, oid).refunded_amount == 0
        assert db.query(OrderEvent).count() == db.query(Refund).count() == 0
        assert db.query(ShippingDetail).one().sync_status == "synced"


def test_money_only_and_full_refund_scopes_and_makeup_validation(env):
    client, sessions, user = env
    with sessions.begin() as db:
        order, item, _, delivery = _order(db, "scope")
        oid, iid, did = order.id, item.id, delivery.id
        db.add(_shipping(order, item))
    route = f"/api/orders/{oid}/refund"
    user.role = UserRole.operator
    assert client.post(f"{route}/preview", json={"amount": 20}).status_code == 403
    user.role = UserRole.admin
    money_only = client.post(f"{route}/preview", json={"amount": 20}).json()
    assert money_only["stop_scope"] == "none"
    assert money_only["vacated_postal_delivery_ids"] == []
    assert money_only["stopped_quantity"] == money_only["cancelled_deferrals"] == 0
    for body in ({"amount": 101}, {"amount": "0.001"}, {"amount": 20, "item_ids": [iid + 1]}):
        assert client.post(f"{route}/preview", json=body).status_code == 422
    for issues in ([2613, 2613], [9999]):
        body = {"amount": 10, "makeup": {
            "issue_numbers": issues, "copies": 1, "recipient_name": "合成",
            "recipient_address": "合成地址", "responsibility": "non_zto",
        }}
        assert client.post(f"{route}/preview", json=body).status_code == 400
    full = {"amount": 100, "item_ids": [iid], "stop_from_issue": 2700}
    preview = client.post(f"{route}/preview", json=full).json()
    assert preview["stop_scope"] == "all" and preview["stop_from_issue"] is None
    assert preview["vacated_postal_delivery_ids"] == [did] and preview["stopped_quantity"] == 3
    assert client.post(route, json={**full, "preview_token": preview["preview_token"]}).status_code == 200
    with sessions() as db:
        assert db.get(PostalDelivery, did).vacated_from_issue is None


def test_cancel_retains_actual_and_blocks_remaining_copies_and_manual_reship(env):
    client, sessions, _ = env
    with sessions.begin() as db:
        order, item, *_ = _order(db, "partial")
        order.refunded_amount = 40
        detail = _shipping(order, item, quantity=5, shipped=2)
        db.add(detail)
        db.flush()
        oid, detail_id = order.id, detail.id
    route = f"/api/orders/{oid}/cancel"
    body = {"reason": "合成取消"}
    preview = client.post(f"{route}/preview", json=body).json()
    assert preview["refund_amount"] == "60.00" and preview["net_paid_after"] == "0.00"
    assert preview["retained_shipped_quantity"] == 2 and preview["stopped_quantity"] == 3
    assert client.post(route, json={**body, "preview_token": preview["preview_token"]}).status_code == 200
    with sessions() as db:
        detail = db.get(ShippingDetail, detail_id)
        assert detail.quantity == 5 and detail.physical_shipped_quantity == 2
        assert detail.status == "停发" and detail.sync_status == "synced"
        adjustment = db.query(ShippingFulfillmentAdjustment).one()
        assert (adjustment.source, adjustment.quantity, adjustment.detail_quantity_snapshot) == ("order_stop", 3, 5)
        adjustment_id = adjustment.id
    summary = client.get("/api/shipping-waybills/issues/1/summary").json()
    assert summary["planned_quantity"] == 5 and summary["handled_quantity"] == 5
    assert summary["pending_quantity"] == 0 and summary["actual_shipped_quantity"] == 2
    assert client.post(f"/api/shipping-details/{detail_id}/ship", json={}).status_code == 409
    assert client.post(f"/api/shipping-details/{detail_id}/unship").status_code == 409
    assert client.put(f"/api/shipping-details/{detail_id}", json={"status": "正常"}).status_code == 409
    assert client.delete(f"/api/shipping-waybills/adjustments/{adjustment_id}").status_code == 409
    assert client.post(f"/api/shipping-waybills/details/{detail_id}/packages", json={
        "carrier": "中通", "tracking_no": "SYNTHETIC-TEST", "quantity": 1,
    }).status_code == 409


def test_bulk_void_token_coverage_and_independent_conflicts(env):
    client, sessions, _ = env
    with sessions.begin() as db:
        ids = [_order(db, suffix)[0].id for suffix in ("one", "two")]
    reason = "合成批量作废"
    tokens = {str(oid): client.post(f"/api/orders/{oid}/void/preview",
                                    json={"reason": reason}).json()["preview_token"] for oid in ids}
    route = "/api/orders/bulk-void"
    body = {"reason": reason, "order_ids": ids}
    assert client.post(route, json={**body, "preview_tokens": {}}).status_code == 422
    with sessions.begin() as db:
        db.get(Order, ids[1]).paid_amount = 99
    result = client.post(route, json={**body, "preview_tokens": tokens}).json()
    assert result["succeeded"] == [ids[0]]
    assert [row["order_id"] for row in result["failed"]] == [ids[1]]
    with sessions() as db:
        assert db.get(Order, ids[0]).status == "void" and db.get(Order, ids[1]).status == "active"
        assert db.query(Refund).count() == 0 and db.query(OrderEvent).count() == 1


def test_postal_cutoff_requires_a_real_issue_even_before_ledger_generation(env):
    client, sessions, _ = env
    with sessions.begin() as db:
        order, item, *_ = _order(db, "no-ledger", ledger=False, start=date(2026, 4, 1))
        oid, iid = order.id, item.id
    route = f"/api/orders/{oid}/refund"
    request = {"amount": 1, "order_item_id": iid}
    assert client.post(f"{route}/preview", json={**request, "stop_from_issue": 2700}).status_code == 422
    assert client.post(route, json={**request, "stop_from_issue": 2700}).status_code == 422
    before_start = client.post(f"{route}/preview", json={**request, "stop_from_issue": 2613})
    assert before_start.status_code == 422 and "订期" in before_start.json()["detail"]
    with sessions() as db:
        assert db.query(Refund).count() == 0


def test_postal_historical_coverage_is_kept_and_pending_boundary_only_moves_earlier(env):
    client, sessions, _ = env
    with sessions.begin() as db:
        order, item, _, slot = _order(db, "past")
        old = PostalDelivery(year=2026, delivery_no="old", order_id=order.id, order_item_id=item.id,
                             coverage_end_date=date(2026, 2, 28), recipient_name="合成读者", recipient_address="合成地址")
        slot.slot_status = "pending_replacement"
        slot.vacated_from_date = date(2026, 6, 1)
        db.add(old)
        db.flush()
        oid, old_id, current_id = order.id, old.id, slot.id
    route = f"/api/orders/{oid}/refund"
    body = {"amount": 5, "stop_from_issue": 2613}
    preview = client.post(f"{route}/preview", json=body).json()
    assert preview["vacated_postal_delivery_ids"] == [current_id]
    assert client.post(route, json={**body, "preview_token": preview["preview_token"]}).status_code == 200
    with sessions() as db:
        assert db.get(PostalDelivery, old_id).slot_status == "normal"
        assert db.get(PostalDelivery, current_id).vacated_from_date == date(2026, 3, 30)


@pytest.mark.parametrize("state,commercial,action", [
    ("draft", None, "refund"),
    ("pending_confirmation", None, "cancel"),
    ("active", "cancelled", "refund"),
    ("active", "refunded", "refund"),
    ("void", None, "cancel"),
])
def test_invalid_action_state_blocks_preview_and_formal_submission(env, state, commercial, action):
    client, sessions, _ = env
    with sessions.begin() as db:
        order, *_ = _order(db, "blocked")
        order.status = state
        order.commercial_status = commercial
        oid = order.id
    route = f"/api/orders/{oid}/{action}"
    body = {"amount": 20} if action == "refund" else {"reason": "合成取消"}
    assert client.post(f"{route}/preview", json=body).status_code == 409
    assert client.post(route, json=body).status_code == 409
    with sessions() as db:
        assert db.query(Refund).count() == 0 and db.query(OrderEvent).count() == 0


def test_makeup_failure_rolls_back_payment_delivery_and_adjustments(env, monkeypatch):
    client, sessions, _ = env
    with sessions.begin() as db:
        order, item, *_ = _order(db, "atomic")
        db.add(_shipping(order, item, quantity=2, shipped=1))
        oid = order.id
    route = f"/api/orders/{oid}/refund"
    body = {"amount": 10, "stop_from_issue": 2613, "makeup": {
        "issue_numbers": [2613], "copies": 1, "recipient_name": "合成读者",
        "recipient_address": "合成地址", "responsibility": "non_zto",
    }}
    token = client.post(f"{route}/preview", json=body).json()["preview_token"]
    create_task = order_service.create_makeup_for_refund

    def fail_after_creation(db, *args):
        create_task(db, *args)
        db.flush()
        assert db.query(Refund).count() == db.query(PostalComplaintMakeupTask).count() == 1
        assert db.query(ShippingFulfillmentAdjustment).count() == 1
        raise HTTPException(409, "模拟补发创建后异常")

    monkeypatch.setattr(order_service, "create_makeup_for_refund", fail_after_creation)
    assert client.post(route, json={**body, "preview_token": token}).status_code == 409
    with sessions() as db:
        assert db.query(Refund).count() == db.query(OrderEvent).count() == 0
        assert db.query(PostalComplaintMakeupTask).count() == db.query(ShippingFulfillmentAdjustment).count() == 0
        assert db.get(Order, oid).refunded_amount == 0
        assert db.query(PostalDelivery).one().slot_status == "normal"
        assert db.query(ShippingDetail).one().status == "正常"


def test_prior_waybill_preview_cannot_reship_remaining_copies_after_scoped_stop(env):
    client, sessions, _ = env
    with sessions.begin() as db:
        order, item, *_ = _order(db, "shipment")
        detail = _shipping(order, item, quantity=2, shipped=1)
        db.add(detail)
        db.flush()
        oid, iid, detail_id = order.id, item.id, detail.id
    with sessions() as db:
        batch = preview_import(db, 1, "合成补单.xlsx", _supplement_workbook_bytes(detail_id), db.get(User, 1))
        assert batch.matched_quantity == 1
        batch_id = batch.id
    route = f"/api/orders/{oid}/refund"
    body = {"amount": 1, "order_item_id": iid}
    preview = client.post(f"{route}/preview", json=body).json()
    assert client.post(route, json={**body, "preview_token": preview["preview_token"]}).status_code == 200
    with sessions() as db:
        with pytest.raises(HTTPException) as error:
            confirm_import(db, batch_id, db.get(User, 1))
        assert error.value.status_code == 409
        assert db.query(ShippingPackage).count() == 0
        assert db.get(ShippingDetail, detail_id).physical_shipped_quantity == 1
