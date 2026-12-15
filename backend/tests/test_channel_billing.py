"""渠道按交付归属结算。测试仅使用内存库与合成单据。"""
from datetime import date
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.auth import get_current_user
from app.database import Base, get_db
from app.main import app
from app.models import (
    ChannelBillingBatch, ChannelBillingLine, ChannelDeliveryEvent, ChannelDemand, ChannelDemandAdoption,
    ChannelDemandProfile, ChannelSettlement, Contract,
    Issue, IssueStatus, OperationLog, Partner, ReportEntry, SalesModePolicy, User, UserRole,
)
from app.services import channel_billing_service as billing

URL = "/api/channel-billing"


@pytest.fixture
def env():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, autoflush=False)()
    user = User(username="synthetic", password_hash="unused", role=UserRole.admin)
    issue = Issue(issue_number=2901, publish_date=date(2026, 1, 5), status=IssueStatus.confirmed)
    db.add_all([user, issue])
    db.flush()
    for category, sub in [("retail", "东部"), ("postal", "外埠"), ("chengdu", "成都杂志铺"), ("guangzhou", "零售")]:
        partner = Partner(name=f"合成{category}", entity_code="press" if category == "postal" else "media",
                          sales_mode_policy=SalesModePolicy.required if category == "retail" else SalesModePolicy.not_applicable)
        db.add(partner)
        db.flush()
        db.add(ChannelDemandProfile(partner_id=partner.id, category=category, display_name=partner.name))
        db.add(ReportEntry(issue_id=issue.id, category=category, sub_category=sub, destination="渠道交接", value=1000))
        event(db, issue, category, sub, "deliver", 1000)
    event(db, issue, "postal", "外埠", "settlement", 980)
    event(db, issue, "retail", "东部", "return", 300, date(2026, 2, 2))
    for action in ("billable_addition", "replacement", "reduction"):
        event(db, issue, "chengdu", "成都杂志铺", action, 3 if action == "reduction" else 10)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: user
    try:
        yield TestClient(app), db, issue, user
    finally:
        app.dependency_overrides.clear()
        db.close()
        engine.dispose()


def event(db, issue, category, sub, action, quantity, when=date(2026, 1, 7)):
    number = db.query(ChannelDeliveryEvent).count() + 1
    db.add(ChannelDeliveryEvent(issue_id=issue.id, category=category, sub_category=sub, action=action, quantity=quantity,
        event_date=when, reference=f"合成凭证{number}", reason="核对记录", created_by=1, token=str(number), request_hash="1"))
    db.flush()


def request_for(env, category, *, month=1, mode="buyout"):
    client, db, _, _ = env
    partner_id = db.query(ChannelDemandProfile).filter_by(category=category).one().partner_id
    scope = dict(partner_id=partner_id, category=category, period=f"2026-{month:02d}-15")
    if category == "retail":
        scope["settlement_type"] = mode
    response = client.get(URL + "/sources", params=scope)
    assert response.status_code == 200, response.text
    rows = response.json()["rows"]
    request = dict(scope=scope, gross_amount="200.00", reason="合成结算单", confirmed_legacy=True,
                   lines=[dict(source_key=r["source_key"], quantity=r["available"]) for r in rows])
    if category == "guangzhou":
        request["fee_amount"] = "40.00"
    return request


def reviewed(env, body):
    client = env[0]
    result = client.post(URL + "/preview", json=body)
    assert result.status_code == 200, result.text
    return {"request": body, "token": result.json()["token"], "reviewed": True}


def save(env, body):
    client = env[0]
    payload = reviewed(env, body)
    result = client.post(URL + "/apply", json=payload)
    assert result.status_code == 200, result.text
    assert client.post(URL + "/apply", json=payload).json() == result.json()
    return result.json()


def test_monthly_modes_partial_allocation_and_cross_period_return(env):
    client, db, _, _ = env
    body = request_for(env, "retail")
    assert body["lines"][0]["quantity"] == 1000
    body["lines"][0]["quantity"] = 600
    first = save(env, body)
    remaining = request_for(env, "retail", mode="consignment")
    assert remaining["lines"][0]["quantity"] == 400
    assert client.post(URL + "/preview", json=body).status_code == 409
    second = save(env, remaining)
    assert second["settlement_id"] != first["settlement_id"]
    assert client.post(URL + "/preview", json=remaining).status_code == 409
    feb = request_for(env, "retail", month=2)
    assert feb["lines"][0]["quantity"] == -300
    feb["return_deduction_amount"] = "210.00"
    batch = save(env, feb)
    statement = db.get(ChannelSettlement, batch["settlement_id"])
    assert statement.amount_due == -10 and statement.return_start_date == date(2026, 1, 5)
    assert statement.settlement_start_date == date(2026, 2, 1)
    assert client.get(URL + "/" + str(first["id"])).json()["lines"][0]["changed"] is False


def test_postal_net_historical_registration_and_permissions(env):
    client, db, issue, user = env
    body = request_for(env, "postal")
    assert client.post(URL + "/preview", json={**body, "confirmed_legacy": False}).status_code == 422
    assert client.post(URL + "/preview", json={**body, "return_deduction_amount": "10"}).status_code == 422
    original = ChannelSettlement(partner_id=body["scope"]["partner_id"], entity_code="press",
                                 settlement_start_date=date(2026, 1, 1), settlement_end_date=date(2026, 1, 31),
                                 direction="receivable", system_no="TEST", external_no="HIST", gross_amount=200, amount_due=200)
    db.add(original)
    db.commit()
    assert client.post(URL + "/preview", json=body).status_code == 422
    body["settlement_id"] = original.id
    original.settlement_start_date = date(2026, 1, 6)
    db.commit()
    assert client.post(URL + "/preview", json=body).status_code == 409
    original.settlement_start_date = date(2026, 1, 1)
    db.commit()
    payload = reviewed(env, body)
    user.role = UserRole.operator
    db.commit()
    assert client.post(URL + "/apply", json=payload).status_code == 403
    assert client.get(URL + "/partners").status_code == 200
    user.role = UserRole.admin
    db.commit()
    assert client.post(URL + "/apply", json={**payload, "reviewed": False}).status_code == 422
    batch = save(env, body)
    assert batch["settlement_id"] == original.id
    assert db.query(ChannelSettlement).count() == 1
    assert billing.billing_batch_id(db, original.id) == batch["id"]
    assert client.get(URL).json()["total"] == 1
    issue.status = IssueStatus.draft
    db.commit()
    detail = client.get(f"{URL}/{batch['id']}").json()
    assert detail["external_no"] == "HIST"
    assert detail["lines"][0]["changed"] and detail["lines"][0]["quantity"] == 980


def test_formal_demand_contract_and_prior_legacy_allocation(env):
    client, db, issue, user = env
    body = request_for(env, "postal")
    partner_id = body["scope"]["partner_id"]
    db.get(Partner, partner_id).entity_code = "media"
    contract = Contract(title="合成渠道合同", partner_id=partner_id, entity_code="press")
    db.add(contract)
    db.flush()
    demand = ChannelDemand(partner_id=partner_id, contract_id=contract.id, category="postal", status="confirmed",
                           display_name="合成邮发", transport="channel", document_type="notice", cycle="month",
                           received_date=date(2026, 1, 1), created_by=user.id)
    db.add(demand)
    db.flush()
    adoption = ChannelDemandAdoption(issue_number=issue.issue_number, category="postal", sub_category="外埠",
        quantity=1000, fingerprint="f", apply_token="a", adopted_by=user.id,
        source_snapshot=[{"demand_id": demand.id, "line_id": 55, "quantity": 1000}])
    db.add(adoption)
    for item in db.query(ChannelDeliveryEvent).filter_by(category="postal"):
        item.line_id = 55
    db.commit()
    body = request_for(env, "postal")
    body["confirmed_legacy"] = False
    body["lines"][0]["quantity"] = 500
    preview = client.post(URL + "/preview", json=body).json()
    assert preview["contract_id"] == contract.id and preview["entity_code"] == "press"
    batch = save(env, body)
    assert db.get(ChannelSettlement, batch["settlement_id"]).contract_id == contract.id
    # 重新采用造成分项从正式需求退回历史来源，不能将已结算的 500 份重复入账。
    db.delete(adoption)
    for item in db.query(ChannelDeliveryEvent).filter_by(category="postal"):
        item.line_id = None
    db.commit()
    candidate = client.get(URL + "/sources", params=body["scope"]).json()["rows"][0]
    assert candidate["allocated"] == 500 and candidate["blocked"]
    assert client.post(URL + "/preview", json=request_for(env, "postal")).status_code == 409


def test_guangzhou_pair_is_atomic_and_chengdu_half_year_checks_adjustments(env, monkeypatch):
    client, db, issue, _ = env
    body = request_for(env, "guangzhou", month=3)
    assert client.post(URL + "/preview", json={**body, "fee_amount": None}).status_code == 422
    with monkeypatch.context() as patch:
        def fail(*args, **kwargs):
            raise RuntimeError("合成审计失败")
        patch.setattr(billing, "record_operation", fail)
        with pytest.raises(RuntimeError, match="合成审计失败"):
            save(env, body)
    assert db.query(ChannelSettlement).count() == db.query(ChannelBillingBatch).count() == 0
    saved = save(env, body)
    receipt = db.get(ChannelSettlement, saved["settlement_id"])
    fee = db.get(ChannelSettlement, saved["fee_settlement_id"])
    assert receipt.direction.value == "receivable" and receipt.amount_due == 200
    assert fee.direction.value == "payable" and fee.amount_due == 40
    assert receipt.entity_code == fee.entity_code == "media"
    assert saved["period_end"] == "2026-03-31" and db.query(ChannelBillingLine).count() == 1
    assert client.post(URL + "/preview", json=body).status_code == 409
    body = request_for(env, "chengdu", month=6)
    assert body["lines"][0]["quantity"] == 1007
    old = reviewed(env, body)
    event(db, issue, "chengdu", "成都杂志铺", "replacement", 10)
    db.commit()
    assert client.post(URL + "/apply", json=old).status_code == 409
    cd = save(env, body)
    assert cd["period_end"] == "2026-06-30"
    event(db, issue, "chengdu", "成都杂志铺", "reduction", 9)
    db.commit()
    detail = client.get(f"{URL}/{cd['id']}").json()
    assert detail["lines"][0]["source"]["quantity"] == 1007
    assert detail["lines"][0]["current"]["quantity"] == 998 and detail["lines"][0]["changed"]
    assert db.query(OperationLog).filter_by(action="link_channel_billing").count() == 3


def test_billing_migration_roundtrip(monkeypatch):
    migration = ScriptDirectory(str(Path(__file__).parents[1] / "alembic")).get_revision("d47e2b3c4f01").module
    with create_engine("sqlite://").begin() as connection:
        monkeypatch.setattr(migration, "op", Operations(MigrationContext.configure(connection)))
        migration.upgrade()
        for model in (ChannelBillingBatch, ChannelBillingLine):
            assert set(model.__table__.columns.keys()) == {column["name"] for column in inspect(connection).get_columns(model.__tablename__)}
        migration.downgrade()
        assert not inspect(connection).has_table(ChannelBillingLine.__tablename__)
        migration.upgrade()
        assert inspect(connection).has_table(ChannelBillingBatch.__tablename__)
