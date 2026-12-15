"""阶段 1 后端业务规则回归测试。"""

import os
import sys
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("MYSQL_HOST", "localhost")
os.environ.setdefault("MYSQL_USER", "test")
os.environ.setdefault("MYSQL_PASSWORD", "test")
os.environ.setdefault("MYSQL_DATABASE", "test")

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.auth import get_current_user
from app.database import Base, get_db
from app.main import app
from app.models import Issue, Recipient, RecipientStatus, ShippingRecord, Subscription, User, UserRole
from app.models.bs_issue import BsIssue
from app.models.invoice import Invoice, InvoiceType
from app.models.order import Order, OrderEntryMethod, OrderStatus
from app.models.order_item import FulfillmentType, OrderItem, OrderItemStatus, Publication
from app.models.recipient import RecipientType


@pytest.fixture
def sessions() -> Iterator[sessionmaker[Session]]:
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    try:
        yield sessionmaker(bind=engine)
    finally:
        engine.dispose()


@pytest.fixture
def client(sessions: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch) -> TestClient:
    def override_get_db() -> Iterator[Session]:
        with sessions() as db:
            yield db

    admin = User(id=1, username="test-admin", password_hash="unused", role=UserRole.admin)
    monkeypatch.setitem(app.dependency_overrides, get_db, override_get_db)
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: admin)
    return TestClient(app)


def _invoice_order(sessions: sessionmaker[Session], *, paid: int = 100) -> int:
    with sessions.begin() as db:
        order = Order(
            order_date=date(2026, 2, 1),
            entry_method=OrderEntryMethod.manual,
            payer_name="测试客户",
            status=OrderStatus.active,
            total_amount=Decimal("100.00"),
            paid_amount=Decimal(paid),
            invoice_required=True,
        )
        db.add(order)
        db.flush()
        return order.id


def _post_invoice(client: TestClient, order_id: int, amount: str, *, kind: str = "normal") -> int:
    response = client.post("/api/invoices", json={"order_id": order_id, "invoice_type": kind, "amount": amount})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _assert_invoice_state(
    client: TestClient, order_id: int, state: str, remaining: str, *, visible: bool = True,
) -> None:
    detail = client.get(f"/api/orders/{order_id}")
    assert detail.status_code == 200, detail.text
    workbench = client.get("/api/invoices/orders")
    assert workbench.status_code == 200, workbench.text
    data = workbench.json()
    expected = {
        "invoice_state": state,
        "remaining_invoice_amount": remaining,
        "needs_red_reversal": state == "needs_red_reversal",
    }
    assert {key: detail.json()[key] for key in expected} == expected
    if visible:
        row, = data["rows"]
        assert row["order_id"] == order_id
        assert {key: row[key] for key in expected} == expected
    else:
        assert data["rows"] == []
    assert data["pending_count"] == int(visible and state == "pending")
    assert data["needs_red_reversal_count"] == int(visible and state == "needs_red_reversal")


def _refund(client: TestClient, order_id: int, amount: str) -> None:
    response = client.post(f"/api/orders/{order_id}/refund", json={"amount": amount})
    assert response.status_code == 200, response.text


@pytest.mark.parametrize(
    ("action", "paid", "payload"),
    [
        ("refund", 100, {"amount": "100.00"}),
        ("refund", 80, {"amount": "80.00"}),  # 全退实收后仍有名义应收差额
        ("cancel", 0, {"reason": "未收款订单取消"}),
        ("void", 0, {"reason": "作废录入错误订单"}),
    ],
)
def test_terminal_orders_without_normal_invoice_cannot_issue_or_show_as_pending(
    client: TestClient, sessions: sessionmaker[Session], action: str, paid: int, payload: dict[str, str],
) -> None:
    order_id = _invoice_order(sessions, paid=paid)
    _assert_invoice_state(client, order_id, "pending", "100.00")
    response = client.post(f"/api/orders/{order_id}/{action}", json=payload)
    assert response.status_code == 200, response.text

    blocked = client.post("/api/invoices", json={"order_id": order_id, "amount": "0.01"})
    assert blocked.status_code in (400, 409), blocked.text
    assert "可开正票额度为零" in blocked.json()["detail"]
    _assert_invoice_state(client, order_id, "not_required", "0.00", visible=False)
    assert client.get("/api/invoices/orders", params={"status": "pending"}).json()["rows"] == []
    with sessions() as db:
        assert db.query(Invoice).count() == 0


def test_first_invoice_after_partial_refund_is_limited_by_receivable_less_refund(
    client: TestClient, sessions: sessionmaker[Session],
) -> None:
    order_id = _invoice_order(sessions, paid=80)
    _refund(client, order_id, "20.00")
    _assert_invoice_state(client, order_id, "pending", "80.00")  # 扣应收，不是扣实收

    blocked = client.post("/api/invoices", json={"order_id": order_id, "amount": "80.01"})
    assert blocked.status_code == 400, blocked.text
    assert blocked.json()["detail"] == "开票金额超过待开金额 ¥80.00"
    _post_invoice(client, order_id, "80.00")
    _assert_invoice_state(client, order_id, "issued", "0.00")


def test_existing_invoice_below_adjusted_ceiling_stays_pending_and_cannot_be_edited_over_ceiling(
    client: TestClient, sessions: sessionmaker[Session],
) -> None:
    order_id = _invoice_order(sessions, paid=80)
    invoice_id = _post_invoice(client, order_id, "70.00")
    _refund(client, order_id, "20.00")
    _assert_invoice_state(client, order_id, "pending", "10.00")  # 已开 70 不超过有效应收 80

    path = f"/api/invoices/{invoice_id}"
    blocked = client.put(path, json={"amount": "80.01"})
    assert blocked.status_code == 400, blocked.text
    assert blocked.json()["detail"] == "开票金额超过待开金额 ¥80.00"
    _assert_invoice_state(client, order_id, "pending", "10.00")

    updated = client.put(path, json={"amount": "75.00"})
    assert updated.status_code == 200, updated.text
    _assert_invoice_state(client, order_id, "pending", "5.00")
    _post_invoice(client, order_id, "5.00")
    _assert_invoice_state(client, order_id, "issued", "0.00")


@pytest.mark.parametrize(("normal_amount", "refund_amount"), [("100.00", "20.00"), ("70.00", "50.00")])
def test_red_reversal_covers_only_the_excess_of_issued_invoice_over_the_ceiling(
    client: TestClient, sessions: sessionmaker[Session], normal_amount: str, refund_amount: str,
) -> None:
    order_id = _invoice_order(sessions)
    _post_invoice(client, order_id, normal_amount)
    _refund(client, order_id, refund_amount)
    _assert_invoice_state(client, order_id, "needs_red_reversal", "0.00")

    _post_invoice(client, order_id, "19.99", kind="red_reversal")
    _assert_invoice_state(client, order_id, "needs_red_reversal", "0.00")
    _post_invoice(client, order_id, "0.01", kind="red_reversal")
    _assert_invoice_state(client, order_id, "issued", "0.00")


@pytest.mark.parametrize(("action", "payload"), [("refund", {"amount": "80.00"}), ("cancel", {"reason": "取消"})])
def test_terminal_orders_with_refund_need_to_reverse_the_entire_issued_amount(
    client: TestClient, sessions: sessionmaker[Session], action: str, payload: dict[str, str],
) -> None:
    order_id = _invoice_order(sessions, paid=80)
    invoice_id = _post_invoice(client, order_id, "100.00")  # 允许先票后款
    response = client.post(f"/api/orders/{order_id}/{action}", json=payload)
    assert response.status_code == 200, response.text
    _assert_invoice_state(client, order_id, "needs_red_reversal", "0.00")
    blocked = client.put(f"/api/invoices/{invoice_id}", json={"amount": "1.00"})
    assert blocked.status_code in (400, 409), blocked.text

    _post_invoice(client, order_id, "80.00", kind="red_reversal")
    _assert_invoice_state(client, order_id, "needs_red_reversal", "0.00")
    _post_invoice(client, order_id, "20.00", kind="red_reversal")
    _assert_invoice_state(client, order_id, "issued", "0.00")


@pytest.mark.parametrize("action", ["cancel", "void"])
def test_closing_an_invoice_order_without_a_refund_does_not_create_red_reversal_task(
    client: TestClient, sessions: sessionmaker[Session], action: str,
) -> None:
    order_id = _invoice_order(sessions, paid=0)
    _post_invoice(client, order_id, "70.00")
    response = client.post(f"/api/orders/{order_id}/{action}", json={"reason": "更正"})
    assert response.status_code == 200, response.text
    assert Decimal(response.json()["refunded_amount"]) == 0
    _assert_invoice_state(client, order_id, "issued", "0.00", visible=action != "void")


def test_legacy_normal_invoice_with_unknown_amount_assumes_fully_issued_and_uses_refund_fallback(
    client: TestClient, sessions: sessionmaker[Session],
) -> None:
    order_id = _invoice_order(sessions, paid=80)
    with sessions.begin() as db:
        db.add(Invoice(order_id=order_id, invoice_type=InvoiceType.normal, amount=None))
    _assert_invoice_state(client, order_id, "issued", "0.00")
    _refund(client, order_id, "80.00")
    _assert_invoice_state(client, order_id, "needs_red_reversal", "0.00")
    _post_invoice(client, order_id, "80.00", kind="red_reversal")
    _assert_invoice_state(client, order_id, "issued", "0.00")


@pytest.fixture
def mixed_order_items(sessions: sessionmaker[Session]) -> None:
    label = "2026-02~03"
    with sessions.begin() as db:
        db.add(BsIssue(issue_label=label, year=2026, month_start=2, month_end=3))
        order = Order(
            order_date=date(2026, 2, 1),
            entry_method=OrderEntryMethod.manual,
            payer_name="测试客户",
            status=OrderStatus.active,
        )
        order.items = [
            OrderItem(
                publication=Publication.business_school,
                fulfillment_type=FulfillmentType.single_issue,
                issue_label=issue_label,
                total_quantity=quantity,
                subtotal=subtotal,
                status=status,
            )
            for issue_label, quantity, subtotal, status in (
                (label, 2, Decimal("40.00"), OrderItemStatus.active),
                (label, 7, Decimal("140.00"), OrderItemStatus.cancelled),
                ("2026-04", 9, Decimal("180.00"), OrderItemStatus.cancelled),
            )
        ] + [
            OrderItem(
                publication=Publication.business_school,
                fulfillment_type=FulfillmentType.subscription,
                coverage_start_date=start,
                coverage_end_date=end,
                total_quantity=quantity,
                status=status,
            )
            for start, end, quantity, status in (
                (date(2026, 2, 1), date(2026, 3, 31), 3, OrderItemStatus.active),
                (date(2026, 2, 1), date(2026, 3, 31), 11, OrderItemStatus.cancelled),
                (None, None, 1, OrderItemStatus.cancelled),
            )
        ]
        db.add(order)


def test_issue_sales_exclude_cancelled_items_on_an_active_order(
    client: TestClient, mixed_order_items: None,
) -> None:
    response = client.get("/api/analytics/issues", params={"publication": "business_school"})
    assert response.status_code == 200
    data = response.json()
    assert data["total_issues"] == 1
    assert data["grand_total_quantity"] == 2
    assert Decimal(data["grand_total_paid"]) == Decimal("40.00")
    row, = data["rows"]
    assert row["issue_label"] == "2026-02~03"
    assert row["line_count"] == 1
    assert row["total_quantity"] == 2
    assert Decimal(row["total_paid"]) == Decimal("40.00")


def test_bs_circulation_excludes_cancelled_single_issues_and_subscriptions(
    client: TestClient, mixed_order_items: None,
) -> None:
    response = client.get("/api/analytics/bs-circulation", params={"year": 2026})
    assert response.status_code == 200
    data = response.json()
    assert data["grand_total_single"] == 2
    assert data["grand_total_subscription"] == 3
    assert data["grand_total"] == 5
    assert data["unexpanded_subscriptions"] == 0
    row, = data["rows"]
    assert row["issue_label"] == "2026-02~03"
    assert (row["single_issue_qty"], row["subscription_qty"], row["total_qty"]) == (2, 3, 5)


def _assert_gone(responses: list) -> None:
    assert [response.status_code for response in responses] == [410] * len(responses)
    for response in responses:
        detail = response.json()["detail"]
        assert "已下线" in detail
        assert "/api/shipping-details" in detail
        assert "/api/orders" in detail


def test_legacy_shipping_routes_are_gone_without_generating_or_writing_records(
    client: TestClient, sessions: sessionmaker[Session],
) -> None:
    with sessions.begin() as db:
        db.add_all([
            Issue(id=1, issue_number=2601, publish_date=date(2026, 1, 5)),
            Issue(id=2, issue_number=2602, publish_date=date(2026, 1, 12)),
            Recipient(id=1, name="测试收件人", type=RecipientType.sample),
        ])
        db.flush()
        db.add(ShippingRecord(issue_id=2, recipient_id=1, quantity=7))

    empty_path = "/api/issues/1/shipping"
    populated_path = "/api/issues/2/shipping"
    _assert_gone([
        client.get(empty_path),  # 旧 GET 在无记录时会自动生成
        client.put(populated_path, json={"records": [{"recipient_id": 1, "quantity": 20}]}),
        client.post(f"{populated_path}/regenerate"),
        client.post(empty_path),
        client.delete(populated_path),
    ])
    with sessions() as db:
        assert db.query(ShippingRecord.issue_id, ShippingRecord.quantity).all() == [(2, 7)]
    assert client.get("/api/shipping-details").status_code == 200
    assert client.get("/api/issues/1").status_code == 200


def test_legacy_recipient_routes_are_gone_without_modifying_recipients_or_subscriptions(
    client: TestClient, sessions: sessionmaker[Session],
) -> None:
    with sessions.begin() as db:
        db.add(Recipient(id=1, name="原测试收件人", type=RecipientType.sample))

    path = "/api/recipients"
    _assert_gone([
        client.get(path),
        client.post(path, json={"name": "新增测试收件人", "type": "sample"}),
        client.put(f"{path}/1", json={"name": "改名测试收件人", "type": "sample"}),
        client.patch(f"{path}/1/status", json={"status": "suspended"}),
        client.delete(f"{path}/1"),
        client.get(f"{path}/1/subscriptions"),
        client.post(f"{path}/1/subscriptions", json={
            "type": "new", "start_date": "2026-01-01", "end_date": "2026-12-31",
        }),
    ])
    with sessions() as db:
        assert db.query(Recipient.name, Recipient.status).all() == [("原测试收件人", RecipientStatus.active)]
        assert db.query(Subscription).count() == 0


def test_legacy_routes_return_gone_before_auth_or_database_access(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def reject_dependency() -> None:
        pytest.fail("封存路由不能访问鉴权或数据库依赖")

    monkeypatch.setitem(app.dependency_overrides, get_db, reject_dependency)
    monkeypatch.setitem(app.dependency_overrides, get_current_user, reject_dependency)
    _assert_gone([
        client.get("/api/issues/1/shipping"),
        client.post("/api/recipients", content="{", headers={"Content-Type": "application/json"}),
    ])
