"""第三阶段单期核对，纯合成数据走实际路由。"""
from datetime import date, datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.auth import get_current_user
from app.database import Base, get_db
from app.main import app
from app.models import (
    ChannelDeliveryEvent, CirculationRecord, Issue, IssueStatus, OperationLog, PostalDelivery,
    ReportEntry, ShippingDetail, ShippingFulfillmentAdjustment, User, UserRole,
)
from app.services import circulation_service


PATH = "/api/issues/7/circulation"


@pytest.fixture
def env(monkeypatch):
    engine = sa.create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    with Session(engine, autoflush=False) as db:
        user = User(id=1, username="合成管理员", role=UserRole.admin, password_hash="unused")
        issue = Issue(id=7, issue_number=2850, publish_date=date(2026, 5, 4), status=IssueStatus.confirmed)
        db.add_all([user, issue])
        db.commit()
        monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db)
        monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: user)
        yield TestClient(app), db, user
    engine.dispose()


def report(category: str, sub: str, value: int) -> ReportEntry:
    return ReportEntry(issue_id=7, category=category, sub_category=sub, value=value)


def shipping(detail_id: int, channel: str, quantity: int, **kwargs) -> ShippingDetail:
    return ShippingDetail(id=detail_id, issue_number=2850, channel=channel, name="合成", sheet_name="合成",
                          quantity=quantity, **kwargs)


def channel(category: str, sub: str, action: str, quantity: int, index: int, **kwargs) -> ChannelDeliveryEvent:
    return ChannelDeliveryEvent(issue_id=7, category=category, sub_category=sub, action=action,
                                quantity=quantity, event_date=date(2026, 5, 4), reference=str(index),
                                reason="合成凭证", created_by=1, token=str(index), request_hash=str(index), **kwargs)


def get(client: TestClient) -> dict:
    response = client.get(PATH)
    assert response.status_code == 200, response.text
    return response.json()


def submit(client: TestClient, item: dict, **values):
    return client.post(PATH, json={"key": item["key"], "token": item["token"], "reason": "合成核对单", **values})


def test_five_distinct_quantities_retail_postal_and_stock_no_double_count(env):
    client, db, _ = env
    db.add_all([
        report("retail", "东部", 1010), report("postal", "本市", 10), report("chengdu", "成都杂志铺", 6),
        report("social_use", "新闻中心", 4), report("social_use", "临时加印_自留", 100),
        channel("retail", "东部", "deliver", 1000, 1), channel("retail", "东部", "return", 300, 2),
        channel("postal", "本市", "deliver", 10, 3),
        PostalDelivery(year=2026, delivery_no="TEST", recipient_name="合成", recipient_address="合成",
                       copies=2, slot_status="gift_kept", vacated_from_issue=2849, coverage_start_date=date(2026, 1, 1)),
        shipping(11, "渠道订阅", 6, shipped_quantity=6),
        channel("chengdu", "成都杂志铺", "link", 6, 4, shipping_detail_id=11),
        shipping(12, "库房留存", 3), shipping(13, "自用", 1, shipping_requirement="no_tracking_required"),
        ShippingFulfillmentAdjustment(issue_id=7, issue_number=2850, shipping_detail_id=12,
                                      adjustment_type="warehouse_stock_in", quantity=3, reason="合成入库"),
        shipping(14, "补发", 1, source_type="complaint_makeup", shipped_at=datetime(2026, 5, 7)),
    ])
    db.commit()
    summary = get(client)
    assert summary["reported"] == summary["demand"] == summary["planned"] == 1030
    assert summary["printing"]["quantity"] is None
    assert summary["unaccounted"] is None
    assert summary["zto_reported"] == summary["zto_planned"] == 10
    assert summary["zto_shipped"] == 7 and summary["delivered"] == 1017
    assert summary["retail_sales"] == 700 and summary["return_rate"] == 30
    assert summary["settlement"] == 706 and summary["unsettled_rows"] == 1
    totals = {t["scene"]: t["quantity"] for t in summary["totals"]}
    assert totals["postal"] == 8 and totals["postal_gift"] == summary["postal_expected"] == 2
    assert totals["retail"] == 1000 and totals["chengdu"] == 6
    assert totals["inventory"] == 3 and totals["makeup"] == 1
    assert submit(client, summary["printing"], quantity=1022).status_code == 200
    assert get(client)["unaccounted"] == 2
    assert client.put("/api/shipping-details/11", json={"quantity": 7}).status_code == 409
    assert client.delete("/api/issues/7").status_code == 409


def test_administrator_review_idempotent_split_stale_source_and_reaudit(env):
    client, db, user = env
    db.add_all([shipping(13, "其他", 10, shipped_quantity=8), report("social_use", "临时加印", 10)])
    db.commit()
    item = get(client)["rows"][0]
    assert item["allocations"] == {"pending": 8}
    assert submit(client, item, allocations={"event": 7}).status_code == 422
    assert submit(client, item, allocations={"makeup": 8}).status_code == 422
    assert submit(client, item, quantity=8, allocations={"event": 8}).status_code == 422
    for role in (UserRole.operator, UserRole.viewer):
        user.role = role
        assert client.get(PATH).status_code == 200
        assert submit(client, item, allocations={"event": 8}).status_code == 403
    user.role = UserRole.admin
    split = {"department": 5, "government": 3}
    first = submit(client, item, allocations=split)
    assert first.status_code == 200
    assert submit(client, item, allocations=split).json() == first.json()
    assert submit(client, item, allocations={"event": 8}).status_code == 409
    assert db.query(OperationLog).count() == db.query(CirculationRecord).count() == 1
    updated = get(client)["rows"][0]
    assert updated["allocations"] == split and updated["operator"] == user.username
    db.get(ShippingDetail, 13).shipped_quantity = 9
    db.commit()
    assert submit(client, updated, allocations=split).status_code == 409
    stale = get(client)["rows"][0]
    assert stale["stale"] and stale["allocations"] == {"pending": 9}
    assert submit(client, stale, allocations={"relationship": 9}).status_code == 200
    assert db.query(CirculationRecord).count() == 2
    assert client.delete("/api/issues/7").status_code == 409


def test_draft_zero_missing_issue_and_onsite_delivery(env):
    client, db, _ = env
    db.add_all([report("binding", "合订本", 8), report("postal", "外埠", 5)])
    db.get(Issue, 7).status = IssueStatus.draft
    db.commit()
    assert client.get("/api/issues/18/circulation").status_code == 404
    assert client.get("/api/issues?issue_number=18").json() == []
    assert client.get("/api/issues?issue_number=2850").json()[0]["id"] == 7
    summary = get(client)
    assert summary["postal_delivered"] is None and summary["settlement"] is None
    assert submit(client, summary["printing"], quantity=0).status_code == 409
    db.get(Issue, 7).status = IssueStatus.confirmed
    db.commit()
    row = next(r for r in get(client)["rows"] if r["action"] == "deliver")
    assert submit(client, row, quantity=6, allocations={"department": 6}).status_code == 200
    result = get(client)
    assert result["planned"] == 13 and result["delivered"] == 6
    assert submit(client, result["reconciliation"]).status_code == 200
    assert submit(client, result["printing"], quantity=0).status_code == 200
    assert get(client)["reconciliation"]["stale"]


def test_department_demand_kept_separate_from_actual_print_and_channel(env):
    client, db, _ = env
    db.add_all([report("social_use", "出版中心", 8), report("postal", "外埠", 5)])
    db.commit()
    result = get(client)
    rows = {r["title"]: r for r in result["report_lines"]}
    assert rows["外埠"]["review"] is None
    assert submit(client, rows["出版中心"]["review"], quantity=12).status_code == 200
    current = get(client)
    assert current["demand"] == 17 and current["reported"] == 13
    assert current["printing"]["quantity"] is None
    assert db.query(ReportEntry).filter_by(sub_category="出版中心").one().value == 8


def test_audit_failure_rolls_back_record(env, monkeypatch):
    client, db, _ = env

    def fail(*args, **kwargs):
        raise RuntimeError("audit failure")

    monkeypatch.setattr(circulation_service, "record_operation", fail)
    with pytest.raises(RuntimeError, match="audit failure"):
        submit(client, get(client)["printing"], quantity=100)
    assert db.query(CirculationRecord).count() == 0


def test_circulation_migration_roundtrip(monkeypatch):
    versions = ScriptDirectory(str(Path(__file__).parents[1] / "alembic"))
    migration = versions.get_revision("c36d1a2b3e03").module
    with sa.create_engine("sqlite://").begin() as connection:
        monkeypatch.setattr(migration, "op", Operations(MigrationContext.configure(connection)))
        migration.upgrade()
        name = CirculationRecord.__tablename__
        assert {c["name"] for c in sa.inspect(connection).get_columns(name)} == set(CirculationRecord.__table__.columns.keys())
        migration.downgrade()
        assert not sa.inspect(connection).has_table(name)
        migration.upgrade()
