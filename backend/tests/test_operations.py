"""首页与经营分析通过正式 HTTP 入口核对，所有记录均为合成数据。"""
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
    ChannelBillingBatch, ChannelBillingLine, ChannelSettlement, Issue, Order, Partner,
    User, UserRole, ZtoBillBatch, ZtoBillLine,
)
from app.services import operations

PATH = "/api/operations"


@pytest.fixture
def env(monkeypatch):
    engine = sa.create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as db:
        user = User(id=1, username="合成访客", role=UserRole.viewer, password_hash="unused")
        db.add_all([
            user, Partner(id=1, name="合成承运方", partner_type="logistics"), Partner(id=2, name="合成渠道"),
        ])
        db.commit()
        monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db)
        monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: user)
        monkeypatch.setattr(operations, "_today", lambda: date(2026, 12, 15))
        yield TestClient(app), db
    engine.dispose()


def _report(client: TestClient, **filters) -> dict:
    response = client.get(PATH, params=filters)
    assert response.status_code == 200, response.text
    assert "合成付款方" not in response.text and "TEST-PARCEL" not in response.text
    return response.json()


def _issues(db: Session) -> None:
    db.add_all([
        Issue(id=1, issue_number=9001, publish_date=date(2026, 11, 30), status="confirmed"),
        Issue(id=2, issue_number=9002, publish_date=date(2026, 12, 7), status="exported"),
        Issue(id=3, issue_number=9003, publish_date=date(2026, 12, 14), status="draft"),
        Issue(id=4, issue_number=9004, publish_date=date(2026, 12, 21), status="confirmed"),
    ])


def _batch(index: int, month: str, status: str = "confirmed", **changes) -> ZtoBillBatch:
    return ZtoBillBatch(
        id=index, month=month, partner_id=1, partner_name="合成承运方", status=status,
        version=3, revision=2, file_version=1, issue_keys=[], warnings=[], **changes,
    )


def _item(number: str, copies: int, publication: str = "cbj") -> dict:
    return {"publication": publication, "issue_no": number, "quantity": copies}


def _charge(
    batch: int, tracking: str | None, amount: str | None, *contents: dict,
    cost: str = "cbj", kind: str = "freight", revision: int = 2, shipped: str | None = "2026-12-02",
) -> ZtoBillLine:
    return ZtoBillLine(
        batch_id=batch, file_version=1, revision=revision, status="reviewed" if amount is not None else "pending",
        publication="bs" if cost == "bs" else "cbj", cost_publication=cost, final_amount=amount,
        tracking_no=tracking, snapshot={"contents": list(contents), "source": {"kind": kind}, "shipped_date": shipped},
    )


def _settlement(index: int, amount: int, partner: int = 1, direction: str = "payable") -> ChannelSettlement:
    return ChannelSettlement(
        id=index, system_no=f"S-{index}", partner_id=partner, amount_due=amount, direction=direction,
        entity_code="press" if partner == 1 else "media",
        settlement_start_date=date(2026, 12, 1), settlement_end_date=date(2026, 12, 31),
    )


def test_empty_scope_validation_and_access(env, monkeypatch):
    client, _ = env
    assert client.get(PATH + "/home").json()["issue"] is None
    report = _report(client)
    assert (report["date_from"], report["date_to"]) == ("2026-12-01", "2026-12-31")
    assert report["circulation"]["issues"] == [] and report["finance"]["summary"]["total"] == 0
    assert report["cost"]["verified_amount"] is None and report["cost"]["freight_per_copy"] is None
    assert any("印刷费" in reason for reason in report["cost"]["missing"])
    assert _report(client, month="2024-02")["date_to"] == "2024-02-29"
    for params in (
        {"issue_id": 0}, {"month": "2026-13"}, {"month": "2026-12", "year": 2026},
        {"issue_id": 1, "month": "2026-12"}, {"entity_code": "invalid"}, {"channel": "invalid"}, {"extra": 1},
    ):
        assert client.get(PATH, params=params).status_code == 422
    assert client.get(PATH, params={"issue_id": 999}).status_code == 404
    monkeypatch.delitem(app.dependency_overrides, get_current_user)
    for path in (PATH, PATH + "/home"):
        assert client.get(path).status_code == 401


def test_home_uses_last_published_issue_and_all_outstanding_documents(env):
    client, db = env
    _issues(db)
    db.add_all([
        Order(order_code="TEST-A", payer_name="合成付款方", order_date=date(2025, 11, 30),
              entry_method="manual", status="active", total_amount=100, paid_amount=60, invoice_required=True),
        _batch(1, "2026-11", "draft"), _charge(1, "OLD", None, revision=1), _charge(1, "CURRENT", None),
        _batch(2, "2026-12", "draft"), _charge(2, "TEST-PARCEL", "50", _item("9002", 1)),
        _charge(2, "STALE", None, revision=1),
    ])
    db.commit()
    data = client.get(PATH + "/home").json()
    assert data["as_of"] == "2026-12-15" and data["issue"]["issue_number"] == 9002
    assert data["issue"]["printed"] is None and data["pending_shipping"] == 0
    assert data["freight_month"] == "2026-11" and data["freight_drafts"] == 2 and data["freight_pending"] == 1
    assert data["finance"] == client.get("/api/finance-overview").json()["summary"]
    assert Decimal(data["finance"]["outstanding_receivable"]) == 40 and Decimal(data["finance"]["invoice"]) == 100
    assert client.get(PATH, params={"issue_id": 3}).status_code == 409
    month = _report(client)
    assert [row["issue_number"] for row in month["circulation"]["issues"]] == [9002, 9004]
    assert month["circulation"]["draft_count"] == 1 and month["finance"]["summary"]["total"] == 0
    assert month["cost"]["verified_amount"] is None and month["cost"]["sources"][0]["status"] == "draft"
    year = _report(client, year=2026)
    assert len(year["finance"]["monthly"]) == 12 and year["cost"]["pending_lines"] == 1
    assert year["cost"]["matched_copies"] == 0 and year["cost"]["verified_amount"] is None


def test_freight_amounts_match_actual_book_month_and_do_not_duplicate_parcels(env):
    client, db = env
    _issues(db)
    cbj, other, bs = _item("9001", 3), _item("9002", 1), _item("2026-12", 2, "bs")
    db.add_all([
        _settlement(1, 31), _settlement(2, 6),
        _batch(1, "2026-12", cbj_settlement_id=1, bs_settlement_id=2),
        _charge(1, "TEST-PARCEL", "99", cbj, revision=1),
        _charge(1, "TEST-PARCEL", "10", cbj), _charge(1, "TEST-PARCEL", "-2", kind="deduction"),
        _charge(1, "B", "6", bs, cost="bs"), _charge(1, "C", "9", cbj, bs, cost="mixed"),
        _charge(1, "D", "7", cbj, other), _charge(1, None, "3", cbj, shipped=None),
        _charge(1, None, "4", kind="delivery"),
    ])
    db.commit()
    month = _report(client, month="2026-12", entity_code="press", channel="zto")
    cost = month["cost"]
    assert Decimal(cost["verified_amount"]) == Decimal(cost["zto_amount"]) == 37
    assert [Decimal(cost[k]) for k in ("cbj_amount", "bs_amount", "mixed_amount")] == [22, 6, 9]
    assert cost["matched_copies"] == 5 and Decimal(cost["matched_amount"]) == 14
    assert cost["freight_per_copy"] == "2.8000" and cost["shared_amount"] is None
    assert cost["sources"][0]["settlement_ids"] == [1, 2]
    assert Decimal(month["finance"]["summary"]["payable"]) == 37
    assert _report(client, month="2026-11")["cost"]["verified_amount"] is None
    single = _report(client, issue_id=1)
    assert single["date_from"] == "2026-11-30" and single["issue_number"] == 9001
    cost = single["cost"]
    assert Decimal(cost["verified_amount"]) == 8 and cost["sources"][0]["settlement_ids"] == [1]
    assert cost["matched_copies"] == 3 and cost["freight_per_copy"] == "2.6667"
    assert Decimal(cost["shared_amount"]) == 19 and cost["shared_count"] == 3
    assert single["finance"]["summary"]["total"] == 0 and Decimal(single["finance"]["unallocated"]["payable"]) == 31
    assert _report(client, issue_id=2)["cost"]["verified_amount"] is None
    assert _report(client, channel="zto", entity_code="media")["cost"]["verified_amount"] is None


def test_confirmed_free_shipment_is_a_real_zero(env):
    client, db = env
    _issues(db)
    db.add_all([_batch(1, "2026-12"), _charge(1, "EXEMPT", "0", _item("9001", 1))])
    db.commit()
    cost = _report(client, issue_id=1)["cost"]
    assert Decimal(cost["verified_amount"]) == 0 and cost["freight_per_copy"] == "0.0000"


def test_per_copy_rate_excludes_wrong_month_and_ambiguous_adjustments(env):
    client, db = env
    _issues(db)
    item = _item("9001", 2)
    db.add_all([
        _batch(1, "2026-12"), _charge(1, "A", "5", item), _charge(1, "B", "3", item),
        _charge(1, "B", "-1", kind="deduction", cost="bs"),
        _charge(1, "C", "0", item, shipped="2026-11-30"), _charge(1, "D", "2", item, shipped=" "),
    ])
    db.commit()
    month = _report(client)["cost"]
    assert Decimal(month["verified_amount"]) == 9
    assert month["matched_copies"] == 2 and month["freight_per_copy"] == "2.5000"
    single = _report(client, issue_id=1)["cost"]
    assert Decimal(single["verified_amount"]) == 5 and Decimal(single["shared_amount"]) == 4


def test_guangzhou_service_fee_uses_separate_settlement_once_per_quarter(env):
    client, db = env
    _issues(db)
    db.add_all([
        _settlement(1, 500, 2, "receivable"), _settlement(2, 30, 2), _settlement(3, 80, 2),
        ChannelBillingBatch(
            id=1, partner_id=2, category="guangzhou", period_start=date(2026, 10, 1), period_end=date(2026, 12, 31),
            settlement_id=1, fee_settlement_id=2, token="test", request_hash="test", created_by=1, snapshot={},
        ),
        ChannelBillingLine(batch_id=1, issue_id=1, source_key="A", quantity=2, snapshot={}),
        ChannelBillingLine(batch_id=1, issue_id=1, source_key="B", quantity=3, snapshot={}),
    ])
    db.commit()
    assert Decimal(_report(client, issue_id=1)["cost"]["verified_amount"]) == 30
    db.add(ChannelBillingLine(batch_id=1, issue_id=2, source_key="C", quantity=5, snapshot={}))
    db.commit()
    for params in ({"year": 2026}, {"month": "2026-12"}):
        report = _report(client, channel="guangzhou", entity_code="media", **params)
        assert Decimal(report["finance"]["summary"]["receivable"]) == 500
        assert Decimal(report["cost"]["verified_amount"]) == Decimal(report["cost"]["guangzhou_amount"]) == 30
        assert report["cost"]["sources"][0]["settlement_ids"] == [2]
    assert _report(client, entity_code="press")["cost"]["verified_amount"] is None
    assert _report(client, month="2026-11")["cost"]["verified_amount"] is None
    single = _report(client, issue_id=1, channel="guangzhou")
    assert single["cost"]["verified_amount"] is None and Decimal(single["cost"]["shared_amount"]) == 30
    assert Decimal(single["finance"]["unallocated"]["payable"]) == 30
    assert len(single["circulation"]["issues"]) == 1
