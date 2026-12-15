"""订期提醒以正式订单为准。全部输入均为内存库的合成记录。"""
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.auth import get_current_user
from app.database import Base, get_db
from app.main import app
from app.models import (
    BsIssue, FulfillmentAllocation, FulfillmentTarget, Order, OrderEvent, OrderItem,
    PostalAddressChange, PostalDelivery, PublicationSchedule, Refund, User, UserRole,
)
from app.services import subscription_reminders

TODAY = date(2026, 1, 1)
ENDPOINT = "/api/subscription-reminders"


@pytest.fixture
def env(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db)
        monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: User(id=7, role=UserRole.viewer))
        # 通过真实路由访问，不执行连接池启动预热。
        yield TestClient(app), db
    engine.dispose()


def day(offset):
    return TODAY + timedelta(days=offset)


def item(db, code, *, start=-300, end=30, name="合成甲", phone="13800000001", copies=1,
         order_status="active", commercial=None, **kwargs):
    order = Order(order_code=code, external_order_no=f"EXT-{code}", payer_name="合成付款人",
                  status=order_status, commercial_status=commercial, order_date=day(-310), entry_method="manual")
    kwargs.setdefault("fulfillment_type", "subscription")
    line = OrderItem(order=order, total_quantity=copies, **kwargs,
                     coverage_start_date=day(start) if start is not None else None,
                     coverage_end_date=day(end) if end is not None else None)
    db.add(order)
    if name is not None:
        allocation = FulfillmentAllocation(order_item=line, version_no=1)
        target = FulfillmentTarget(order_item=line, allocation=allocation, recipient_name=name,
                                   recipient_phone=phone, recipient_address="合成地址", quantity=copies)
        db.add_all([allocation, target])
    db.flush()
    return line


def schedule(db, offset, number, suspended=False):
    db.add(PublicationSchedule(year=day(offset).year, publish_date=day(offset),
                               issue_number=number, is_suspended=suspended))


def reminders(client, **params):
    response = client.get(ENDPOINT, params={"as_of": TODAY.isoformat(), **params})
    assert response.status_code == 200, response.text
    return response.json()


def test_windows_search_sort_pagination_and_outstanding(env):
    client, db = env
    for offset in [-1, 0, 30, 31, 60, 61]:
        item(db, f"source-{offset}", name=f"收件人{offset}", end=offset)
    item(db, "later", name="收件人30", start=31, end=395)
    db.commit()
    result = reminders(client, window="31-60", status="outstanding", limit=1, skip=1)
    assert result["as_of"] == TODAY.isoformat()
    assert result["summary"] == dict(due_30=2, due_60=2, outstanding_30=1, outstanding_60=3,
                                     pending=3, partial=0, renewed=1, review=0)
    assert result["total"] == 2
    assert [row["days_remaining"] for row in result["rows"]] == [60]
    assert [row["days_remaining"] for row in reminders(client, window="0-30")["rows"]] == [0, 30]
    for search in ("later", "EXT-source-30", "收件人30", "EXT-later"):
        result = reminders(client, search=search)
        assert result["summary"]["renewed"] == 1
        assert result["total"] == 1
    assert reminders(client, search="合成付款人")["total"] == 0
    assert reminders(client, status="outstanding", window="0-30")["total"] == 1


def test_same_reader_multiple_targets_and_partial_renewals(env):
    client, db = env
    source = item(db, "source", copies=3)
    source.total_quantity = 5
    other = FulfillmentTarget(order_item=source, allocation=source.allocations[0],
                              recipient_name="合成乙", recipient_phone="13800000002",
                              recipient_address="第二地址", quantity=2)
    db.add(other)
    renewal_a = item(db, "renew-A", start=31, end=390, name="合 成甲 ", phone="+86 138-0000-0001")
    renewal_b = item(db, "renew-B", start=31, end=396, fulfillment_type="extension")
    item(db, "different-phone", start=31, end=370, phone="13800000007")
    item(db, "different-name", start=31, end=370, name="合成丙")
    item(db, "other-format", start=31, end=370, publication_format="digital")
    item(db, "other-publication", start=31, end=370, publication="business_school")
    db.commit()
    result = reminders(client, search="138-0000-0001")
    assert result["total"] == 1
    row = result["rows"][0]
    assert (row["status"], row["quantity"], row["renewed_quantity"], row["remaining_quantity"]) == ("partial", 3, 2, 1)
    assert row["order_item_id"] == source.id and row["target_id"] == source.targets[0].id
    assert [ref["order_id"] for ref in row["renewals"]] == [renewal_a.order_id, renewal_b.order_id]
    assert sum(ref["quantity"] for ref in row["renewals"]) == 2
    assert reminders(client, search="合成乙")["rows"][0]["status"] == "pending"
    assert reminders(client, status="outstanding")["total"] == 2


def test_ambiguous_split_never_counts_same_new_copy_twice_even_after_search(env):
    client, db = env
    item(db, "due-A")
    item(db, "due-B")
    item(db, "only-one", start=31, end=395)
    db.commit()
    assert reminders(client)["summary"]["review"] == 2
    assert reminders(client, search="due-B")["rows"][0]["status"] == "review"
    item(db, "another", start=31, end=395)
    db.commit()
    result = reminders(client)
    assert result["summary"]["renewed"] == 2
    assert len({row["renewals"][0]["target_id"] for row in result["rows"]}) == 2


def test_full_renewal_split_across_two_due_addresses(env):
    client, db = env
    item(db, "due-A")
    second = item(db, "due-B")
    second.targets[0].recipient_address = "合成分部"
    new = item(db, "only-one", start=31, end=395)
    new.targets[0].recipient_address = "合成分部"
    db.commit()
    assert [row["status"] for row in reminders(client)["rows"]] == ["pending", "renewed"]


def test_weak_identity_missing_period_and_unavailable_recipient_are_reviewed(env):
    client, db = env
    item(db, "missing-phone", phone=None)
    item(db, "masked", phone="138****0001")
    item(db, "missing-target", name=None)
    item(db, "missing-start", start=None)
    item(db, "missing-end", end=None)
    item(db, "valid", name="合成丙")
    item(db, "candidate", start=31, end=395)
    item(db, "masked-candidate", start=31, end=395, name="合成丙", phone="138****0001")
    db.commit()
    assert reminders(client)["summary"]["review"] == 5
    assert reminders(client, search="missing-target")["rows"][0]["target_id"] is None
    assert reminders(client, search="missing-end")["total"] == 0


def test_coverage_last_and_next_live_issue_across_suspension_and_versions(env):
    client, db = env
    source = item(db, "source", end=60, name="已转出")
    source.allocations[0].effective_until_issue = 701
    allocation = FulfillmentAllocation(order_item=source, version_no=2, effective_from_issue=702)
    target = FulfillmentTarget(order_item=source, allocation=allocation, recipient_name="合成甲",
                               recipient_address="合成地址", recipient_phone="13800000001")
    future = FulfillmentAllocation(order_item=source, version_no=3, effective_from_issue=703)
    future_target = FulfillmentTarget(order_item=source, allocation=future, recipient_name="未来版本",
                                      recipient_address="合成地址", recipient_phone="13800000004")
    db.add_all([allocation, target, future, future_target])
    schedule(db, 53, 701)
    schedule(db, 60, 702)
    schedule(db, 67, None, suspended=True)
    schedule(db, 74, 703)
    schedule(db, 81, 704)
    new = item(db, "new", start=74, end=426, coverage_start_issue=703)
    new.targets[0].effective_until_issue = 703
    target_swap = FulfillmentTarget(order_item=new, allocation=new.allocations[0], recipient_name="后来换址",
                                    recipient_phone="13800000005", recipient_address="合成地址", effective_from_issue=704)
    db.add(target_swap)
    db.commit()
    row = reminders(client)["rows"][0]
    assert row["recipient_name"] == "合成甲" and row["status"] == "renewed"
    assert row["renewals"][0]["target_id"] == new.targets[0].id
    new.coverage_start_date, new.coverage_start_issue = day(81), 704
    db.commit()
    assert reminders(client)["rows"][0]["status"] == "pending"


def test_no_renewal_by_overlap_gap_in_issues_or_duplicate_platform_transaction(env):
    client, db = env
    source = item(db, "source")
    schedule(db, 30, 100)
    schedule(db, 37, 101)
    schedule(db, 44, 102)
    item(db, "overlap", start=28, end=393)
    item(db, "gap", start=44, end=393)
    db.commit()
    assert reminders(client)["rows"][0]["status"] == "pending"
    duplicate = item(db, "duplicate", start=31, end=393)
    duplicate.order.external_order_no = source.order.external_order_no
    db.commit()
    assert reminders(client)["rows"][0]["status"] == "review"


def test_monthly_combined_issue_is_independent_of_newspaper(env):
    client, db = env
    db.add(BsIssue(issue_label="2026-01~02", year=2026, month_start=1, month_end=2))
    schedule(db, 30, 501)
    schedule(db, 31, 502)
    item(db, "magazine", publication="business_school")
    new = item(db, "same-issue", start=31, end=58, publication="business_school")
    db.commit()
    assert reminders(client, search="magazine")["rows"][0]["status"] == "pending"
    new.coverage_end_date = day(393)
    db.commit()
    assert reminders(client, search="magazine")["rows"][0]["status"] == "renewed"


def test_cancelled_unpaid_gift_suspended_and_postal_handoffs_excluded(env):
    client, db = env
    source = item(db, "formal", delivery_method="post_office")
    source.order.is_historical_archive = True
    for index, attrs in enumerate((
        {"order_status": "void"}, {"order_status": "draft"}, {"commercial": "cancelled"},
        {"commercial": "refunded"}, {"commercial": "pending_payment"}, {"status": "cancelled"},
        {"fulfillment_type": "gift"}, {"fulfillment_type": "makeup"}, {"fulfillment_type": "single_issue"},
        {"billing_type": "free_gift"}, {"billing_type": "bundle_gift"},
    )):
        item(db, f"ineligible-{index}", **attrs)
        item(db, f"ineligible-renewal-{index}", start=31, end=395, **attrs)
    disabled = item(db, "suspended")
    disabled.targets[0].status = "suspended"
    db.add(PostalDelivery(year=2026, delivery_no="1", recipient_name="合成甲", recipient_phone="13800000001",
                          recipient_address="合成地址", order_id=source.order_id, order_item_id=source.id,
                          segment_kind="handover", coverage_start_date=day(31), coverage_end_date=day(60)))
    db.commit()
    result = reminders(client)
    assert result["total"] == 1
    assert (result["rows"][0]["order_code"], result["rows"][0]["status"]) == ("formal", "pending")


def test_only_scoped_refunds_stop_delivery_and_pure_money_refunds_continue(env):
    client, db = env
    schedule(db, 17, 201)
    schedule(db, 24, 202)
    schedule(db, 31, 203)
    stopped = item(db, "stopped", commercial="partial_refund")
    second = item(db, "second", commercial="partial_refund")
    second.order = stopped.order
    pure = item(db, "money-only", commercial="partial_refund")
    later = item(db, "after-term", commercial="partial_refund")
    renewal = item(db, "cancelled-renewal", commercial="partial_refund", start=31, end=396)
    for line, scope, issue in ((stopped, stopped.id, 202), (pure, None, None),
                               (later, None, 203), (renewal, renewal.id, None)):
        db.add(Refund(order_id=line.order_id, amount=1, refunded_at=TODAY, order_item_id=scope, stop_from_issue=issue))
    db.add(OrderEvent(order_id=stopped.order_id, event_type="refunded",
                      payload_json={"additional_stop_item_ids": [second.id], "stop_from_issue": 202}))
    db.commit()
    result = reminders(client)
    assert [row["order_code"] for row in result["rows"]] == ["money-only", "after-term"]
    assert result["summary"]["pending"] == 2


def test_bounded_sql_readonly_and_validation(env):
    client, db = env
    for i in range(25):
        item(db, f"SYN-{i}", name=f"合成{i}")
    db.commit()
    statements = []
    event.listen(db.get_bind(), "before_cursor_execute", lambda *args: statements.append(args[2]))
    assert reminders(client, limit=3)["total"] == 25
    assert 0 < len(statements) <= 5 and all(sql.startswith("SELECT") for sql in statements)
    for params in ({"window": "90"}, {"status": "unknown"}, {"limit": 201}, {"skip": -1}, {"as_of": "9999-12-31"}):
        assert client.get(ENDPOINT, params=params).status_code == 422
    client.app.dependency_overrides.pop(get_current_user)
    assert client.get(ENDPOINT).status_code in (401, 403)


def test_duplicate_renewal_orders_across_legacy_platform_aliases_do_not_pay_for_more_copies(env):
    client, db = env
    item(db, "due", copies=2)
    first = item(db, "new1", start=31, end=390)
    archived = item(db, "new2", start=31, end=390)
    first.order.source_platform, archived.order.source_platform = "微信小程序", "CBJ小程序"
    archived.order.external_order_no = first.order.external_order_no
    archived.order.is_historical_archive = True
    db.commit()
    row = reminders(client)["rows"][0]
    assert row["status"] == "review" and row["remaining_quantity"] == 2
    assert not row["renewals"]
    archived.order.source_platform = "淘宝"
    db.commit()
    assert reminders(client)["rows"][0]["status"] == "renewed"


def test_confirmed_uncollected_business_subscriptions_and_legacy_no_order_numbers(env):
    client, db = env
    source = item(db, "credit-terms", copies=2)
    renewal = item(db, "renewal", start=31, end=395, copies=3)
    for line in (source, renewal):
        line.order.paid_amount = 0
        line.order.total_amount = 680
        line.order.external_order_no = None
        line.order.order_code = None
    db.commit()
    row = reminders(client)["rows"][0]
    assert row["status"] == "renewed" and row["renewed_quantity"] == 2
    assert row["order_id"] == source.order_id
    assert row["renewals"][0]["order_id"] == renewal.order_id
    renewal.order.commercial_status = "pending_payment"
    db.commit()
    assert reminders(client)["rows"][0]["status"] == "pending"


def test_multiple_same_names_use_phone_before_comparing_periods(env, monkeypatch):
    client, db = env
    count = 120
    for i in range(count):
        phone = f"138{i:08}"
        item(db, f"due-{i}", phone=phone)
        item(db, f"renewal-{i}", phone=phone, start=31, end=396)
    db.commit()
    comparisons = 0
    check = subscription_reminders._Calendar.continues

    def counted(*args):
        nonlocal comparisons
        comparisons += 1
        return check(*args)

    monkeypatch.setattr(subscription_reminders._Calendar, "continues", counted)
    statements = []
    event.listen(db.get_bind(), "before_cursor_execute", lambda *args: statements.append(args[2]))
    result = reminders(client, skip=109, limit=10)
    assert result["summary"]["renewed"] == count and len(result["rows"]) == 10
    assert comparisons <= count
    assert len(statements) <= 5


def test_no_automatic_renewal_from_suspension_only_interval(env):
    client, db = env
    item(db, "due")
    item(db, "one-week", start=31, end=37)
    schedule(db, 30, 101)
    schedule(db, 37, None, suspended=True)
    schedule(db, 44, 102)
    db.commit()
    assert reminders(client, search="due")["rows"][0]["status"] == "review"


def test_address_history_resolves_source_last_issue_and_candidate_first_without_writes(env):
    client, db = env
    source = item(db, "old", end=31, delivery_method="post_office", name="旧版提前覆盖")
    new = item(db, "new", start=32, end=390, delivery_method="post_office", name="合成乙")
    schedule(db, 30, 501)
    schedule(db, 37, 502)
    for index, line in enumerate((source, new)):
        delivery = PostalDelivery(year=2026, delivery_no=str(index), recipient_name="合成甲",
                                  recipient_address="合成地址", order_id=line.order_id, order_item_id=line.id,
                                  fulfillment_target_id=line.targets[0].id)
        db.add(delivery)
        db.flush()
        change = PostalAddressChange(
            postal_delivery_id=delivery.id, year=2026, applied_to_order=True,
            old_name="合成甲" if not index else "合成乙", new_name="旧版提前覆盖" if not index else "合成甲",
            effective_start_month="0201" if not index else "0206",
        )
        db.add(change)
    db.commit()
    statements = []
    event.listen(db.get_bind(), "before_cursor_execute", lambda *args: statements.append(args[2]))
    row = reminders(client)["rows"][0]
    assert row["recipient_name"] == "合成甲" and row["status"] == "renewed"
    assert len(statements) <= 6 and all(sql.startswith("SELECT") for sql in statements)
    assert source.targets[0].recipient_name == "旧版提前覆盖" and new.targets[0].recipient_name == "合成乙"
    change.unresolved_copies = 1
    db.commit()
    assert reminders(client)["rows"][0]["status"] == "review"
