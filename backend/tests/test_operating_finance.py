"""经营财务按业务日对齐工作台，按期只认有独立依据的部分。"""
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
from app.models import (
    ChannelBillingBatch, ChannelBillingLine, ChannelDemandProfile, ChannelReturnReceipt, ChannelSettlement,
    Invoice, Issue, Order, OrderItem, OrderSource, OrderSourceLink, Partner, User, UserRole, ZtoBillBatch, ZtoBillLine,
)
from app.schemas.finance_overview import FinanceSummary
from app.schemas.operating_finance import OperatingTotals
from app.services.operating_finance import operating_finance

DAY = date(2026, 6, 30)
MONTH = {"date_from": date(2026, 6, 1), "date_to": DAY}
YEAR = {"date_from": date(2026, 1, 1), "date_to": date(2026, 12, 31)}
PATH = "/api/finance-overview"


@pytest.fixture
def env(monkeypatch):
    engine = sa.create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as db:
        user = User(id=1, username="合成运营", role=UserRole.operator, password_hash="unused")
        issue = Issue(id=1, issue_number=9001, publish_date=DAY)
        db.add_all([user, issue, Issue(id=2, issue_number=9002, publish_date=date(2026, 7, 7))])
        for i, category in enumerate(("postal", "retail", "guangzhou", "chengdu"), 1):
            db.add(Partner(id=i, name=f"合成渠道{i}"))
            db.add(ChannelDemandProfile(partner_id=i, category=category, display_name=f"渠道{i}"))
        db.add_all([Partner(id=5, name="合成快递", partner_type="logistics"),
                    Partner(id=6, name="其他快递", partner_type="logistics")])
        db.commit()
        monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db)
        monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: user)
        yield TestClient(app), db, issue
    engine.dispose()


def _order(index: int, **changes) -> Order:
    return Order(**{
        "id": index, "order_code": f"O{index}", "order_date": DAY, "entry_method": "manual", "payer_name": "合成",
        "status": "active", "total_amount": 100, "paid_amount": 60, "invoice_required": True, **changes,
    })


def _bill(index: int, partner: int, amount: int, **changes) -> ChannelSettlement:
    return ChannelSettlement(**{
        "id": index, "system_no": f"S{index}", "partner_id": partner, "amount_due": amount,
        "settlement_start_date": MONTH["date_from"], "settlement_end_date": DAY, "direction": "receivable",
        "entity_code": "press" if partner in (1, 5, 6) else "media", **changes,
    })


def _batch(db: Session, category: str, partner: int, bill: int, issues: list[int], fee: int | None = None) -> None:
    db.add(ChannelBillingBatch(
        id=bill, partner_id=partner, category=category, period_start=MONTH["date_from"], period_end=DAY,
        settlement_id=bill, fee_settlement_id=fee, token=str(bill), request_hash=str(bill), created_by=1, snapshot={},
    ))
    for n, issue_id in enumerate(issues, 1):
        db.add(ChannelBillingLine(batch_id=bill, issue_id=issue_id, source_key=f"{bill}-{n}", quantity=2, snapshot={}))


def _assert_overview(client: TestClient, totals: OperatingTotals, **params) -> dict:
    response = client.get(PATH, params=params)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["total"] == totals.total
    assert data["summary"] == totals.model_dump(mode="json", include=set(FinanceSummary.model_fields))
    return data


def test_calendar_month_and_year_match_finance_including_negative_and_voided(env):
    client, db, _ = env
    db.add_all([
        _order(1, source_platform="CBJ+", refunded_amount=10, commercial_status="partial_refund"),
        _order(2, source_platform="微信小程序", entity_code="media"),
        _order(3, source_platform="淘宝发行部", status="void", refunded_amount=60),
        Invoice(order_id=3, invoice_type="normal", amount=60),
        _order(4, payment_method="corporate_transfer", paid_amount=0),
        _order(5, source_platform="微信小程序", source_store="未知店铺"),
        _order(6, status="draft"), _order(7, order_date=date(2026, 7, 1)),
        _bill(1, 1, 85, paid_amount=80), _bill(2, 2, -30), _bill(3, 3, 140, paid_amount=20),
        _bill(4, 3, 29, paid_amount=10, direction="payable"), _bill(5, 4, 100), _bill(6, 6, 12, direction="payable"),
        ChannelReturnReceipt(partner_id=3, entity_code="media", settlement_id=3, amount=5, received_date=DAY),
        OrderSource(kind="shipping_fee", platform="有赞", external_order_no="F", paid_amount=7, order_date=DAY),
        OrderSource(kind="shipping_fee", platform="有赞", external_order_no="待核", paid_amount=21, order_date=DAY,
                    finance_review_required=True),
    ])
    _batch(db, "guangzhou", 3, 3, [1, 1], fee=4)
    db.commit()
    month = operating_finance(db, **MONTH)
    _assert_overview(client, month.summary, **MONTH)
    assert month.summary.order_count == 5 and month.summary.order_receivable == 400
    assert month.summary.channel_receivable == 325 and month.summary.receivable == 725
    assert month.summary.carry == -30 and month.summary.reversal == 60
    assert month.summary.payable == 41 and month.summary.paid == 10
    assert month.summary.return_amount == 5 and month.summary.shipping_fee_net == 7
    assert month.unallocated.total == 0 and not month.monthly
    keys = {(g.channel, g.entity_code): g for g in month.groups}
    assert keys["postal", "press"].receivable == 85
    assert keys["guangzhou", "media"].payable == 29 and keys["guangzhou", "media"].return_amount == 5
    assert keys["wechat", "press"].net_collected == 50 and keys["wechat", "media"].net_collected == 60
    assert keys["taobao", "media"].receivable == 0 and keys["taobao", "media"].refunded == 60
    assert keys["manual", None].review_count == 1 and keys["other", "media"].order_count == 1
    assert keys["logistics", "press"].outstanding_payable == 12
    for channel, entity in [("wechat", "press"), ("manual", "pending"), ("guangzhou", "media")]:
        scoped = operating_finance(db, **MONTH, channel=channel, entity_code=entity)
        assert len(scoped.groups) == 1
        _assert_overview(client, scoped.summary, channel=channel, entity_code=entity, **MONTH)

    statements = []
    sa.event.listen(db.bind, "before_cursor_execute", lambda *args: statements.append(args[2]))
    year = operating_finance(db, **YEAR)
    assert len(statements) == 1 and len(year.monthly) == 12
    assert year.monthly[0].net_collected == 0 and year.monthly[5].month == "2026-06"
    assert year.monthly[5].net_collected == month.summary.net_collected
    assert year.monthly[6].order_count == 1
    assert year.summary.net_collected == sum(m.net_collected for m in year.monthly)
    _assert_overview(client, year.summary, **YEAR)


def test_issue_keeps_single_source_and_separates_multi_period_documents(env):
    client, db, issue = env
    db.add_all([
        _order(1, order_date=date(2025, 1, 1)), _order(2), _order(3), _order(4), _order(5),
        OrderItem(order_id=1, issue_number=9001, fulfillment_type="single_issue"),
        OrderItem(order_id=1, issue_number=9001, fulfillment_type="single_issue"),
        OrderItem(order_id=1, issue_number=9002, fulfillment_type="gift", billing_type="free_gift"),
        OrderItem(order_id=2, fulfillment_type="subscription", coverage_start_date=date(2026, 1, 1),
                  coverage_end_date=date(2026, 12, 31)),
        OrderItem(order_id=3, issue_number=9001, fulfillment_type="single_issue"),
        OrderItem(order_id=3, issue_label="2026-06", publication="business_school", fulfillment_type="single_issue"),
        OrderItem(order_id=4, issue_number=9001, fulfillment_type="single_issue", status="cancelled"),
        OrderItem(order_id=5, issue_number=9002, fulfillment_type="single_issue"),
        _bill(1, 1, 75), _bill(2, 2, 30), _bill(3, 3, 80), _bill(4, 3, 5, direction="payable"),
        _bill(5, 4, 100), _bill(6, 1, 20),
        ChannelReturnReceipt(partner_id=1, entity_code="press", settlement_id=1, amount=12, received_date=DAY),
    ])
    _batch(db, "postal", 1, 1, [1, 1])
    _batch(db, "retail", 2, 2, [2])
    _batch(db, "guangzhou", 3, 3, [1, 2], fee=4)
    _batch(db, "chengdu", 4, 5, [1, 2])
    db.commit()
    report = operating_finance(db, **MONTH, issue=issue)
    assert not report.monthly and report.summary.order_count == 1 and report.summary.total == 3
    assert report.summary.receivable == 175 and report.summary.return_amount == 12
    assert report.unallocated.order_count == 2 and report.unallocated.channel_receivable == 200
    assert report.unallocated.payable == 5
    assigned = _assert_overview(client, report.summary, issue_id=issue.id)
    pending = _assert_overview(client, report.unallocated, issue_id=issue.id, allocation_pending=True)
    assert {r["document_no"] for r in assigned["rows"]} == {"O1", "S1", None}
    assert {r["document_no"] for r in pending["rows"]} == {"O2", "O3", "S3", "S4", "S5", "S6"}
    assert client.get(PATH, params={"issue_id": issue.id, "kind": "order", "q": "O1"}).json()["total"] == 1
    assert client.get(PATH, params={"issue_id": 999}).status_code == 404
    assert client.get(PATH, params={"allocation_pending": True}).status_code == 422


def test_independent_shipping_fee_splits_use_verified_target_amounts_and_refunds(env):
    client, db, issue = env
    db.add_all([
        _order(1), _order(2),
        OrderItem(id=10, order_id=1, issue_number=9001, fulfillment_type="single_issue"),
        OrderItem(id=11, order_id=2, issue_number=9002, fulfillment_type="single_issue"),
        OrderSource(id=1, kind="shipping_fee", platform="CBJ+", order_date=DAY, external_order_no="f",
                    paid_amount="20.80", verified_refund_amount=3, verified_refund_date=DAY),
        OrderSourceLink(source_id=1, order_id=1, order_item_id=10, amount="9.15", refund_amount=1, reason="分摊"),
        OrderSourceLink(source_id=1, order_id=2, order_item_id=11, amount="11.65", refund_amount=2, reason="分摊"),
    ])
    db.commit()
    selected = operating_finance(db, **MONTH, issue=issue, channel="wechat")
    other = operating_finance(db, **MONTH, issue=db.get(Issue, 2), channel="wechat")
    assert selected.summary.shipping_fee_net == Decimal("8.15") and selected.summary.refunded == 1
    assert selected.summary.net_collected + other.summary.net_collected == Decimal("17.80")
    _assert_overview(client, selected.summary, issue_id=1, channel="wechat", kind="shipping_fee")
    # 历史运费退款已撤回，不能再扣原分摊行上的退款。
    db.get(OrderSource, 1).verified_refund_amount = 0
    db.commit()
    selected = operating_finance(db, **MONTH, issue=issue, channel="wechat")
    assert selected.summary.shipping_fee_net == Decimal("9.15") and selected.summary.refunded == 0


def test_zto_current_confirmed_ledger_groups_by_invoice_and_requires_whole_document(env):
    client, db, issue = env
    db.add_all([
        _bill(1, 5, 15, direction="payable"), _bill(2, 5, 9, direction="payable"),
        ZtoBillBatch(id=1, month="2026-06", partner_id=5, partner_name="合成快递", status="confirmed",
                     version=5, revision=2, file_version=1, issue_keys=[], warnings=[], cbj_settlement_id=1, bs_settlement_id=2),
    ])
    for index, (revision, publication, number) in enumerate([(1, "cbj", 9002), (2, "cbj", 9001), (2, "bs", 9002)]):
        db.add(ZtoBillLine(id=index + 1, batch_id=1, file_version=1, revision=revision, status="normal",
            publication=publication, cost_publication=publication, final_amount=15 if publication == "cbj" else 9,
            snapshot={"shipped_date": "2026-06-10", "contents": [
                {"publication": publication, "issue_no": str(number), "quantity": 1},
            ]}))
    db.commit()
    assert operating_finance(db, **MONTH, channel="zto").summary.payable == 24
    report = operating_finance(db, **MONTH, issue=issue)
    assert report.summary.payable == 15 and report.unallocated.total == 0
    _assert_overview(client, report.summary, issue_id=1, channel="zto")
    db.add(ZtoBillLine(batch_id=1, revision=2, file_version=1, status="normal", publication="cbj",
        cost_publication="cbj", final_amount=2, snapshot={"contents": [{"publication": "cbj", "issue_no": "9002"}]}))
    db.commit()
    report = operating_finance(db, **MONTH, issue=issue)
    assert report.summary.payable == 0 and report.unallocated.payable == 15


def test_unverified_zto_source_and_split_order_cannot_become_exact(env):
    _, db, issue = env
    db.add_all([
        _bill(1, 5, 10, direction="payable"),
        ZtoBillBatch(id=1, month="2026-06", partner_id=5, partner_name="合成快递", status="confirmed",
                     version=1, revision=1, file_version=1, issue_keys=[], warnings=[], cbj_settlement_id=1),
        ZtoBillLine(batch_id=1, revision=1, file_version=1, status="reviewed", publication="cbj",
                    cost_publication="cbj", final_amount=10,
                    snapshot={"contents": [{"publication": "cbj", "issue_no": "9001", "quantity": 1}]}),
        _order(1, paid_amount=100, refunded_amount=30, commercial_status="partial_refund"),
        OrderItem(order_id=1, issue_number=9001, fulfillment_type="single_issue", subtotal=70),
        OrderItem(order_id=1, issue_number=9002, fulfillment_type="single_issue", subtotal=30, status="cancelled"),
    ])
    db.commit()
    report = operating_finance(db, **MONTH, issue=issue)
    assert report.summary.total == 0
    assert report.unallocated.payable == 10 and report.unallocated.net_collected == 70
