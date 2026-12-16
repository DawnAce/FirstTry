"""双主体应收应付总览。使用合成数据并与现有发票工作台逐单对账。"""
from datetime import date
from decimal import Decimal

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.auth import get_current_user
from app.database import Base, get_db
from app.main import app
from app.models.channel_return_receipt import ChannelReturnReceipt
from app.models.channel_settlement import ChannelSettlement
from app.models.invoice import Invoice
from app.models.order import Order
from app.models.order_source import OrderSource, OrderSourceLink
from app.models.partner import Partner
from app.models.payment import Payment
from app.models.refund import Refund
from app.models.settlement_ledger import SettlementLedgerEntry
from app.models.user import User, UserRole
from app.services.finance_service import summarize_order_invoices

PATH = "/api/finance-overview"
DAY = date(2026, 6, 30)


@pytest.fixture
def env(monkeypatch):
    engine = sa.create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        user = User(id=1, username="合成运营", role=UserRole.operator, password_hash="unused")
        db.add(Partner(id=1, name="合成渠道", entity_code="press"))
        db.commit()
        monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db)
        monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: user)
        yield TestClient(app), db
    engine.dispose()


def order(number: str, **attrs) -> Order:
    return Order(**{
        "order_code": number, "order_date": DAY, "entry_method": "manual", "payer_name": "合成客户",
        "status": "active", "total_amount": 100, "paid_amount": 60, "invoice_required": True,
        **attrs,
    })


def settlement(number: str, amount: int | None, **attrs) -> ChannelSettlement:
    return ChannelSettlement(**{
        "system_no": number, "direction": "receivable", "partner_id": 1, "entity_code": "media",
        "settlement_end_date": DAY, "amount_due": amount, **attrs,
    })


def read(client: TestClient, **params) -> dict:
    response = client.get(PATH, params=params)
    assert response.status_code == 200, response.text
    return response.json()


def test_sums_before_paging_independent_cash_and_invoice_and_returns(env):
    client, db = env
    db.add_all([
        order("A", id=1, entity_code="press", refunded_amount=10, commercial_status="partial_refund"),
        Payment(order_id=1, amount=60, collected_at=DAY),
        Refund(order_id=1, amount=10, refunded_at=DAY),
        Invoice(order_id=1, invoice_type="normal", amount=20, invoice_no="票号-A"),
        Invoice(order_id=1, invoice_type="normal", amount=40, invoice_no="票号-B"),
        order("B", payment_method="corporate_transfer", paid_amount=0),
        order("C", status="draft"),
        order("D", status="pending_confirmation"),
        settlement("S1", 75, id=11, gross_amount=100, return_deduction_amount=25, paid_amount=25,
                   invoice_status="issued", invoice_amount=75, invoice_date=DAY, external_no="渠道-A"),
        settlement("S2", 60, direction="payable", paid_amount=10),
        settlement("S3", 50, paid_amount=50, invoice_amount=50),
        settlement("S4", -20),
        ChannelReturnReceipt(partner_id=1, settlement_id=11, amount=5, entity_code="media",
                             reference_no="退报-1", received_date=DAY),
    ])
    db.commit()
    data = read(client, page_size=1)
    assert data["total"] == 7 and len(data["rows"]) == 1
    assert data["summary"] == {
        "receivable": "325.00", "payable": "60.00",
        "outstanding_receivable": "190.00", "outstanding_payable": "50.00",
        "collected": "140.00", "refunded": "10.00", "net_collected": "130.00", "paid": "10.00",
        "invoice": "180.00", "receive_invoice": "60.00", "reversal": "0.00",
        "return_amount": "5.00", "shipping_fee_net": "0.00", "carry": "-20.00",
        "review_count": 1, "entity_pending_count": 1,
    }
    assert read(client, page=2, page_size=1)["rows"] != data["rows"]
    media = read(client, entity_code="media")
    assert media["total"] == 5
    assert media["summary"]["net_collected"] == "80.00"
    assert read(client, entity_code="press")["summary"]["net_collected"] == "50.00"
    assert read(client, entity_code="pending")["rows"][0]["document_no"] == "B"
    assert read(client, task="invoice", kind="settlement")["rows"][0]["document_no"] == "S3"
    assert read(client, task="receive_invoice")["rows"][0]["document_no"] == "S2"
    assert read(client, task="receivable")["total"] == 3
    assert read(client, task="payable")["total"] == 1
    assert read(client, task="carry")["rows"][0]["document_no"] == "S4"
    assert read(client, q="票号-b")["summary"]["invoice"] == "30.00"
    assert read(client, q="渠道-A", task="receivable")["total"] == 1
    assert read(client, q="合成客户")["total"] == 2
    receipt = read(client, q="退报-1")["rows"][0]
    assert receipt["related_settlement_id"] == 11
    assert receipt["invoice_state"] == "not_required"
    assert receipt["outstanding"] == "0.00"


@pytest.mark.parametrize("commercial,refund,normal,red", [
    (None, 0, [], []),
    ("cancelled", 0, [], []),
    ("refunded", 60, [100], [-20]),
    ("partial_refund", 20, [50], []),
    ("partial_refund", 20, [90], [3]),
    ("partial_refund", 20, [100], [None]),
    ("partial_refund", 20, [None], [5]),
    ("partial_refund", 20, [None], [20]),
    ("partial_refund", 20, [], []),
    ("partial_refund", 5, [100], [-10]),
    (None, 0, [100, 10], [-10]),
    (None, 0, [Decimal("0.30")], [Decimal("0.10"), Decimal("-0.20")]),
])
def test_invoice_consistent_with_existing_workbench(env, commercial, refund, normal, red):
    client, db = env
    row = order("A", id=1, commercial_status=commercial, refunded_amount=refund)
    invoices = [Invoice(order_id=1, invoice_type="normal", amount=v) for v in normal]
    invoices += [Invoice(order_id=1, invoice_type="red_reversal", amount=v) for v in red]
    db.add_all([row, *invoices])
    db.commit()
    expected = summarize_order_invoices(row, invoices)
    actual = read(client)["rows"][0]
    assert actual["invoice_state"] == expected.state
    assert Decimal(actual["invoice_balance"]) == expected.remaining_invoice_amount
    assert Decimal(actual["reversal_balance"]) == expected.required_red_reversal_amount
    assert actual["outstanding"] == ("0.00" if commercial in ("refunded", "cancelled") else "40.00")


def test_voided_reversal_visible_and_unknown_balances_for_review(env):
    client, db = env
    db.add_all([
        order("A", id=1, status="void", refunded_amount=60),
        Invoice(order_id=1, invoice_type="normal", amount=100),
        order("B", status="void", paid_amount=0),
        order("C", status="void"),
        settlement("S1", None, settlement_end_date=None, period="历史期间"),
        settlement("S2", 10, invoice_status="issued", invoice_amount=10, paid_amount=10),
        settlement("S3", 10, invoice_status="issued", invoice_amount=2, invoice_date=DAY),
    ])
    db.commit()
    assert read(client)["total"] == 5
    assert read(client, task="reversal")["summary"]["reversal"] == "100.00"
    review = read(client, task="review")
    assert {r["document_no"] for r in review["rows"]} == {"S1", "S2", "S3"}
    assert review["summary"]["net_collected"] == "10.00"
    assert review["summary"]["invoice"] == "0.00"
    assert read(client, q="历史期间")["rows"][0]["outstanding"] is None


def test_void_preserves_cash_and_reconciled_refunds_but_never_creates_debt(env):
    client, db = env
    db.add_all([
        order("作废部分退", status="void", refunded_amount=10, commercial_status="partial_refund"),
        order("作废已退清", status="void", refunded_amount=60, commercial_status="refunded"),
        order("已取消", refunded_amount=60, commercial_status="cancelled"),
        order("已全退", refunded_amount=60, commercial_status="refunded"),
    ])
    db.commit()
    data = read(client)
    assert data["total"] == 4
    assert data["summary"]["collected"] == "240.00"
    assert data["summary"]["refunded"] == "190.00"
    assert data["summary"]["net_collected"] == "50.00"
    assert data["summary"]["review_count"] == 0
    for field in ("invoice", "receivable", "outstanding_receivable"):
        assert data["summary"][field] == "0.00"


def test_unreconciled_imports_and_voided_duplicate_do_not_inflate_net(env):
    client, db = env
    db.add_all([
        order("退单未核", entry_method="excel_import", commercial_status="refunded"),
        order("部分待核", entry_method="excel_import", commercial_status="partial_refund"),
        order("已取消未退清", refunded_amount=30, commercial_status="cancelled"),
        order("多退", refunded_amount=61),
        order("在账", paid_amount=100, source_platform="CBJ+", external_order_no="X"),
        order("误建", status="void", paid_amount=100, source_platform="微信小程序", external_order_no="X"),
        order("其他平台", status="void", paid_amount=10, source_platform="有赞", external_order_no="X"),
    ])
    db.commit()
    data = read(client, task="review")
    assert {r["document_no"] for r in data["rows"]} == {"退单未核", "部分待核", "已取消未退清", "多退", "误建"}
    assert all(row["net_amount"] is None for row in data["rows"])
    assert read(client, q="已取消未退清")["rows"][0]["refunded_amount"] == "30.00"
    assert read(client, q="退单未核")["rows"][0]["refunded_amount"] == "0.00"
    assert read(client)["summary"]["net_collected"] == "110.00"
    assert read(client)["summary"]["refunded"] == "0.00"


def test_legacy_shipping_sources_deduplicate_by_canonical_identity_and_require_verified_refund(env):
    client, db = env
    db.add_all([
        order("已入账", status="void", paid_amount=12, source_platform="淘宝", external_order_no="同号"),
        OrderSource(kind="shipping_fee", platform="淘宝发行部", external_order_no="同号", paid_amount=12),
        OrderSource(kind="shipping_fee", platform="CBJ+", external_order_no="多原件", paid_amount=3),
        OrderSource(kind="shipping_fee", platform="微信小程序", external_order_no="多原件", paid_amount=3),
        OrderSource(kind="shipping_fee", platform="有赞", external_order_no="退款矛盾",
                    commercial_status="refunded", verified_refund_amount=2, verified_refund_date=DAY, paid_amount=6),
        OrderSource(kind="shipping_fee", platform="有赞", external_order_no="日期待核",
                    commercial_status="partial_refund", verified_refund_amount=2, paid_amount=6),
    ])
    db.commit()
    assert read(client)["summary"]["net_collected"] == "12.00"
    assert read(client, task="review", kind="shipping_fee")["total"] == 5


def test_search_only_current_vouchers_and_count_the_settlement_once(env):
    client, db = env
    db.add(settlement("S1", 100, id=11, paid_amount=30))
    for number in range(3):
        db.add(SettlementLedgerEntry(
            settlement_id=11, system_no="S1", direction="receivable", entity_code="media", kind="payment",
            amount=15, event_date=DAY, reference=f"回单-{number}", voided_at=DAY if number == 0 else None,
        ))
    db.commit()
    assert read(client, q="回单-0")["total"] == 0
    data = read(client, q="回单-")
    assert data["total"] == 1
    assert data["summary"]["collected"] == "30.00"


def test_only_independent_verified_shipping_is_added_once(env):
    client, db = env
    db.add(order("A", id=1, source_platform="微信小程序", external_order_no="重复", paid_amount=100))
    db.add_all([
        OrderSource(id=1, kind="shipping_fee", platform="CBJ+", external_order_no="运费",
                    paid_amount=10, verified_refund_amount=3, verified_refund_date=DAY, commercial_status="partial_refund"),
        OrderSource(id=2, kind="shipping_fee", platform="CBJ+", external_order_no="重复", paid_amount=20),
        OrderSource(id=3, kind="shipping_fee", platform="淘宝", external_order_no="不平", paid_amount=30),
        OrderSource(id=4, kind="shipping_fee", platform="淘宝", external_order_no="退",
                    paid_amount=40, commercial_status="refunded"),
        OrderSource(id=5, kind="subscription", platform="淘宝", external_order_no="订阅", paid_amount=500),
        OrderSource(id=6, kind="shipping_fee", platform="未知", external_order_no="不明", paid_amount=60),
        OrderSource(id=7, kind="shipping_fee", platform="有赞", external_order_no="已核", paid_amount=8),
        OrderSourceLink(source_id=1, order_id=1, amount=4, refund_amount=1, reason="合成分摊"),
        OrderSourceLink(source_id=1, order_id=1, amount=6, refund_amount=2, reason="合成分摊"),
        OrderSourceLink(source_id=3, order_id=1, amount=1, reason="合成分摊"),
    ])
    db.commit()
    summary = read(client)["summary"]
    assert summary["shipping_fee_net"] == "15.00"
    assert summary["net_collected"] == "115.00"
    assert summary["collected"] == "118.00"
    assert summary["refunded"] == "3.00"
    assert summary["review_count"] == 4
    assert read(client, entity_code="press", kind="shipping_fee")["summary"]["net_collected"] == "7.00"
    assert read(client, entity_code="media")["summary"]["net_collected"] == "8.00"
    assert all(r["net_amount"] is None for r in read(client, task="review")["rows"])


def test_dates_search_escaping_decimal_precision_and_validation(env):
    client, db = env
    assert read(client)["summary"]["net_collected"] == "0.00"
    db.add_all([
        order("A_%", paid_amount=Decimal("0.10"), total_amount=Decimal("0.30")),
        order("ABC", paid_amount=Decimal("0.20"), total_amount=Decimal("0.30"), order_date=date(2026, 7, 1)),
    ])
    db.commit()
    assert read(client, q="_%")["total"] == 1
    assert read(client, date_from=DAY, date_to=DAY)["total"] == 1
    assert read(client)["summary"]["outstanding_receivable"] == "0.30"
    for params in [{"date_from": "2026-07-01", "date_to": DAY}, {"entity_code": "other"},
                   {"kind": "wrong"}, {"task": "wrong"}, {"page": 0}, {"page_size": 201}]:
        assert client.get(PATH, params=params).status_code == 422
