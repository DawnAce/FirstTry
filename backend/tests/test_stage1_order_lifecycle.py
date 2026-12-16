"""第一阶段订单停发、合寄、邮局和财务生命周期回归（合成数据，SQLite）。"""

from datetime import date, datetime
from decimal import Decimal

import pytest
from fastapi import HTTPException

from app.cache import get_overview_cache, set_overview_cache
from app.models import (
    DeliveryMethod,
    OrderCommercialStatus,
    OrderEvent,
    OrderEventType,
    Payment,
    Refund,
    ShippingDeferral,
    ShippingDetail,
    ShippingDetailSyncStatus,
    ShippingPackage,
    ShippingPackageAllocation,
    User,
    UserRole,
)
from app.schemas.order import OrderItemsUpdate, OrderItemUpdate, OrderUpdate
from app.schemas.shipping_waybill import ConsolidatedPackageIn
from app.services.order_service import cancel_order, record_payment, refund_order, update_order
from app.services.order_shipping_batch_service import apply_all_for_issue, reconcile_issue, ship_all_for_issue
from app.services.shipping_plan import shipping_plan_total
from app.services.order_shipping_sync_service import apply_order_shipping_sync, preview_order_shipping_sync
from app.services.postal_renewal_service import generate_renewals, list_renewals
from app.services.shipping_waybill_service import (
    confirm_import,
    create_consolidated_package,
    list_pending_shipping_deferrals,
    preview_import,
)
from test_order_shipping_sync_service import db, seed_active_subscription_order, seed_issue
from test_shipping_waybill_reconciliation import _month_end_registered_workbook_bytes


def _detail(db, order, issue):
    apply_order_shipping_sync(db, order.id, issue.issue_number, operator_id=None)
    return db.query(ShippingDetail).filter_by(order_id=order.id, issue_number=issue.issue_number).one()


def _defer(db, issue, detail, target_issue, *, status="pending"):
    deferral = ShippingDeferral(
        issue_id=issue.id,
        issue_number=issue.issue_number,
        shipping_detail_id=detail.id,
        target_issue_number=target_issue.issue_number,
        target_publish_date=target_issue.publish_date,
        consolidation_batch=f"{target_issue.publish_date:%Y-%m}-month_end",
        quantity=detail.quantity,
        reason="合成月底待寄",
        status=status,
        detail_name_snapshot=detail.name,
        detail_phone_snapshot=detail.phone,
        detail_address_snapshot=detail.address,
    )
    db.add(deferral)
    return deferral


def test_replace_item_stops_scheduled_rows_and_preserves_previous_issues(db):
    past = seed_issue(db, 2653, date(2026, 5, 25))
    earlier = seed_issue(db, 2654, date(2026, 6, 1))
    effective = seed_issue(db, 2655, date(2026, 6, 8))
    order, old, _, _ = seed_active_subscription_order(db)
    sent = _detail(db, order, past)
    before = _detail(db, order, earlier)
    obsolete = _detail(db, order, effective)
    obsolete.order_item_id = None  # 早期数据有的只保留履约目标 ID。
    sent.shipped_quantity = 1
    deferred = _defer(db, effective, obsolete, effective)
    db.commit()
    change = OrderUpdate(items_update=OrderItemsUpdate(
        effective_from_issue=2655, change_reason="替换合成订单明细",
        items=[OrderItemUpdate(
            fulfillment_type="subscription", delivery_method="zto_mf",
            coverage_start_date=old.coverage_start_date, coverage_end_date=old.coverage_end_date,
            unit_price=195, subtotal=195, targets=[dict(
                recipient_name="合成新目标", recipient_address="合成新地址", quantity=1,
            )],
        )],
    ))
    with pytest.raises(HTTPException) as exc:
        update_order(db, order.id, change, can_manage_postal=False)
    assert exc.value.status_code == 403
    db.rollback()
    obsolete.shipped_quantity = 1
    db.flush()
    with pytest.raises(HTTPException, match="实寄"):
        update_order(db, order.id, change)
    db.rollback()
    update_order(db, order.id, change)
    assert sent.shipped_quantity == 1 and shipping_plan_total(db, 2653) == 1
    assert before.sync_status == ShippingDetailSyncStatus.synced
    assert shipping_plan_total(db, 2654) == 1
    assert obsolete.sync_status == ShippingDetailSyncStatus.orphaned
    assert deferred.status == "cancelled"
    assert apply_all_for_issue(db, 2655, operator_id=None).rows_created == 1
    assert shipping_plan_total(db, 2655) == 1
    assert ship_all_for_issue(db, 2655, date(2026, 6, 8), None).shipped_rows == 1
    assert obsolete.shipped_at is None
    event = db.query(OrderEvent).filter_by(event_type=OrderEventType.item_removed).one()
    assert event.payload_json["orphaned_shipping_ids"] == [obsolete.id]


def test_scoped_partial_refund_blocks_unplanned_issues_and_clears_only_affected_deferrals(db):
    earlier = seed_issue(db, 2654, date(2026, 6, 1))
    stop = seed_issue(db, 2655, date(2026, 6, 8))
    later = seed_issue(db, 2656, date(2026, 6, 15))
    order, item, _, target = seed_active_subscription_order(db)
    before_stop = _detail(db, order, earlier)
    stopped = _detail(db, order, stop)
    before_deferral = _defer(db, earlier, before_stop, later)
    stopped_deferral = _defer(db, stop, stopped, later)
    db.commit()

    refund_order(db, order.id, amount=Decimal("20"), order_item_id=item.id, stop_from_issue=2655)
    target.recipient_address = "合成测试变更地址"
    db.commit()

    assert db.query(Refund).one().stop_from_issue == 2655
    assert preview_order_shipping_sync(db, order.id, earlier.issue_number).summary.to_update == 1
    for number in (2655, 2656):
        preview = preview_order_shipping_sync(db, order.id, number)
        assert preview.summary.to_create == preview.summary.to_update == 0
        assert "停发" in preview.items[0].reason
        apply_order_shipping_sync(db, order.id, number, operator_id=None)
    assert stopped.sync_status == ShippingDetailSyncStatus.orphaned
    assert db.query(ShippingDetail).count() == 2
    assert stopped_deferral.status == "cancelled"
    assert before_deferral.status == "pending"
    assert [row.id for row in list_pending_shipping_deferrals(db)] == [before_deferral.id]
    event = db.query(OrderEvent).filter_by(event_type=OrderEventType.refunded).one()
    assert event.payload_json["orphaned_shipping_details"] == 1
    assert event.payload_json["cancelled_shipping_deferrals"] == 1


def test_money_only_refund_does_not_stop_and_sync_does_not_revive_orphan(db):
    issue = seed_issue(db)
    future = seed_issue(db, 2656, date(2026, 6, 8))
    order, _, _, target = seed_active_subscription_order(db)
    detail = _detail(db, order, issue)
    deferral = _defer(db, issue, detail, future)
    db.commit()
    refund_order(db, order.id, amount=Decimal("5"))
    assert detail.sync_status == ShippingDetailSyncStatus.synced
    assert deferral.status == "pending"
    assert preview_order_shipping_sync(db, order.id, future.issue_number).summary.to_create == 1

    detail.sync_status = ShippingDetailSyncStatus.orphaned
    target.recipient_address = "合成测试另一地址"
    db.commit()
    preview = preview_order_shipping_sync(db, order.id, issue.issue_number)
    assert preview.summary.to_update == 0
    assert "孤儿" in preview.items[0].reason
    apply_order_shipping_sync(db, order.id, issue.issue_number, operator_id=None)
    assert detail.sync_status == ShippingDetailSyncStatus.orphaned
    assert detail.address != target.recipient_address


@pytest.mark.parametrize("transition", ["cancel", "full_refund", "partial_refund_with_cutoff"])
def test_stop_preserves_shipped_timestamp_and_actual_package_allocation(db, transition):
    issues = [seed_issue(db, 2655 + i, date(2026, 6, day)) for i, day in enumerate((1, 8, 15))]
    order, _, _, _ = seed_active_subscription_order(db)
    set_overview_cache("periods", 2026, {"before": "sync"})
    sent, allocated, pending = [_detail(db, order, issue) for issue in issues]
    assert get_overview_cache("periods", 2026) is None
    sent.shipped_at = datetime(2026, 6, 2)
    sent.shipped_quantity = 1
    package = ShippingPackage(
        shipping_detail_id=sent.id, carrier="合成快递", tracking_no="SYNTHETIC-STAGE1", quantity=1,
        shipped_at=datetime(2026, 6, 10),
    )
    db.add(package)
    db.flush()
    delivered_deferral = _defer(db, issues[1], allocated, issues[2], status="fulfilled")
    db.flush()
    db.add(ShippingPackageAllocation(
        shipping_package_id=package.id, shipping_detail_id=allocated.id,
        deferral_id=delivered_deferral.id, quantity=1,
    ))
    pending_deferral = _defer(db, issues[2], pending, issues[2])
    # 已寄明细也可能有尚未执行的剩余待合寄记录，停发时应一并取消。
    residual_deferral = _defer(db, issues[1], allocated, issues[2])
    db.commit()
    assert allocated.shipped_at is None

    set_overview_cache("periods", 2026, {"before": "stop"})
    if transition == "cancel":
        cancel_order(db, order.id, reason="合成取消")
    elif transition == "full_refund":
        refund_order(db, order.id, amount=order.paid_amount)
    else:
        refund_order(db, order.id, amount=Decimal("20"), stop_from_issue=2655)

    assert get_overview_cache("periods", 2026) is None
    assert sent.sync_status == allocated.sync_status == ShippingDetailSyncStatus.synced
    assert (sent.shipped_at, sent.shipped_quantity, allocated.physical_shipped_quantity) == (datetime(2026, 6, 2), 1, 1)
    assert pending.sync_status == ShippingDetailSyncStatus.orphaned
    assert delivered_deferral.status == "fulfilled"
    assert pending_deferral.status == residual_deferral.status == "cancelled"
    assert db.query(ShippingPackage).count() == 1
    assert db.query(ShippingPackageAllocation).count() == 1
    assert reconcile_issue(db, issues[1].issue_number).shipped_quantity == 1


@pytest.mark.parametrize("blocked_by", ["orphaned", "cancelled", "full_refund", "refund_cutoff"])
def test_legacy_pending_deferral_cannot_be_consumed_manually_or_by_stale_import(db, blocked_by):
    prior = seed_issue(db, 2655, date(2026, 6, 1))
    final = seed_issue(db, 2656, date(2026, 6, 29))
    order, _, _, target = seed_active_subscription_order(db)
    target.recipient_name = "月底测试客户"
    target.recipient_phone = "13900000888"
    target.recipient_address = "北京市月底测试路8号"
    target.quantity = 4
    db.commit()
    linked = _detail(db, order, prior)
    # 本期正常行不属于旧订单；停发只应挡住旧的待合寄内容。
    db.add(ShippingDetail(
        issue_number=final.issue_number, sheet_name="月底-整月", channel="样报",
        name=linked.name, phone=linked.phone, address=linked.address, quantity=4,
    ))
    deferral = _defer(db, prior, linked, final)
    user = User(username="stage1-synthetic", password_hash="unused", role=UserRole.admin)
    db.add(user)
    db.commit()
    batch = preview_import(db, final.id, "stage1-month-end.xlsx", _month_end_registered_workbook_bytes(), user)
    assert batch.rows[0].consolidation_deferral_ids == [deferral.id]

    if blocked_by == "orphaned":
        linked.sync_status = ShippingDetailSyncStatus.orphaned
    elif blocked_by == "cancelled":
        order.commercial_status = OrderCommercialStatus.cancelled
    elif blocked_by == "full_refund":
        order.commercial_status = OrderCommercialStatus.refunded
    else:
        db.add(Refund(order_id=order.id, amount=1, stop_from_issue=prior.issue_number, refunded_at=prior.publish_date))
    db.commit()

    assert list_pending_shipping_deferrals(db) == []
    with pytest.raises(HTTPException) as import_error:
        confirm_import(db, batch.id, user)
    assert import_error.value.status_code == 409
    db.rollback()
    body = ConsolidatedPackageIn(carrier="合成快递", tracking_no="STAGE1-MANUAL", deferrals=[{"deferral_id": deferral.id}])
    with pytest.raises(HTTPException) as manual_error:
        create_consolidated_package(db, body, user)
    assert manual_error.value.status_code == 409
    db.rollback()
    assert deferral.status == "pending"
    assert db.query(ShippingPackage).count() == 0


@pytest.mark.parametrize("status", [OrderCommercialStatus.refunded, OrderCommercialStatus.cancelled])
def test_active_postal_order_with_terminal_commercial_status_is_not_renewed(db, status):
    order, item, _, _ = seed_active_subscription_order(db)
    item.delivery_method = DeliveryMethod.post_office
    db.commit()
    assert len(list_renewals(db, "2026-06")["rows"]) == 1
    order.commercial_status = status
    db.commit()
    assert list_renewals(db, "2026-06")["rows"] == []


def test_partial_refund_postal_cutoff_preserves_current_year_but_blocks_next_year(db):
    issue = seed_issue(db, 2682, date(2026, 12, 14))
    order, item, _, target = seed_active_subscription_order(
        db, coverage_start_date=date(2026, 12, 1), coverage_end_date=date(2027, 3, 31),
    )
    item.delivery_method = DeliveryMethod.post_office
    db.commit()
    assert len(list_renewals(db, "2027-01")["rows"]) == 1
    refund_order(db, order.id, amount=Decimal("20"), order_item_id=item.id, stop_from_issue=issue.issue_number)

    assert len(list_renewals(db, "2026-12")["rows"]) == 1
    assert list_renewals(db, "2027-01")["rows"] == []
    result = generate_renewals(db, target_month="2027-01", fulfillment_target_ids=[target.id])
    assert result["created_count"] == 0 and result["skipped_count"] == 1


def test_active_paid_amount_requires_ledger_and_cancelled_order_rejects_receipts(db):
    order, _, _, _ = seed_active_subscription_order(db)
    with pytest.raises(HTTPException) as edit_error:
        update_order(db, order.id, OrderUpdate(paid_amount=196, notes="不得保存"))
    assert edit_error.value.status_code == 422
    assert "收款/退款" in edit_error.value.detail
    assert order.paid_amount == 195 and order.notes is None
    assert update_order(db, order.id, OrderUpdate(paid_amount=Decimal("195.0"), notes="可兼容旧值")).notes == "可兼容旧值"
    record_payment(db, order.id, amount=Decimal("5"))
    cancel_order(db, order.id, reason="合成取消")
    with pytest.raises(HTTPException) as payment_error:
        record_payment(db, order.id, amount=Decimal("5"))
    assert payment_error.value.status_code == 409
    assert db.query(Payment).one().amount == 5
    assert order.paid_amount == 200 and order.refunded_amount == 200
