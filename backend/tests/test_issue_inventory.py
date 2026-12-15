"""经营报两库台账、核销来源与并发写入约束。"""

from datetime import date, datetime
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, inspect
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.auth import get_current_user
from app.database import Base, get_db
from app.main import app
from app.models import (
    Issue, OperationLog, ShippingDetail, ShippingFulfillmentAdjustment, ShippingPackage,
    ShippingPackageAllocation, User, UserRole,
)
from app.models.issue_inventory import IssueInventoryMovement
from app.services import issue_inventory_service as service

PATH = "/api/issues/1/inventory"


@pytest.fixture
def inventory(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)

    @event.listens_for(engine, "connect")
    def enforce_foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys = ON")

    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, autoflush=False)
    with sessions.begin() as db:
        db.add_all([
            Issue(id=1, issue_number=2600, publish_date=date(2026, 1, 5)),
            Issue(id=2, issue_number=2601, publish_date=date(2026, 1, 12)),
            User(id=1, username="合成管理员", password_hash="synthetic", role=UserRole.admin),
        ])

    def isolated_db():
        with sessions() as db:
            yield db

    user = User(id=1, username="合成管理员", role=UserRole.admin)
    monkeypatch.setitem(app.dependency_overrides, get_db, isolated_db)
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: user)
    # 只经路由请求内存库，跳过主应用启动时的连接池预热。
    client = TestClient(app)
    try:
        yield client, sessions, user
    finally:
        client.close()
        engine.dispose()


def movement(kind: str, quantity: int, version: int = 0, balance: int = 0, **fields: object) -> dict:
    return {
        "warehouse": "office", "kind": kind, "version": version, "balance_before": balance,
        "quantity": quantity, "reason": "合成测试凭据", **fields,
    }


def test_manual_ledger_is_scoped_idempotent_and_audited(inventory):
    client, sessions, user = inventory
    opening = movement("opening", 11)
    assert client.get("/api/issues/3/inventory").status_code == 404
    for role in (UserRole.operator, UserRole.viewer):
        user.role = role
        assert client.get(PATH).json()["entries"] == []
        assert client.post(PATH, json=opening).status_code == 403
    user.role = UserRole.admin
    assert client.post(PATH, json=opening).json() == {"id": 1}
    assert client.delete("/api/issues/1").status_code == 409
    receipt = movement("receipt", 4, 1, 11, reference="单据-A")
    assert client.post(PATH, json=receipt).json() == {"id": 2}
    assert client.post(PATH, json=opening).json() == {"id": 1}
    for conflict in [
        movement("opening", 12), movement("opening", 1, 2, 15),
        movement("receipt", 1, 2, 15, reference=" 单据-A "),
        movement("withdrawal", 16, 2, 15), movement("loss", 2, 2, 16),
    ]:
        assert client.post(PATH, json=conflict).status_code == 409
    for invalid in [
        movement("loss", 0), movement("receipt", -1), movement("transfer", 1),
        movement("makeup", 1), movement("stocktake", 2, reason=" "),
        movement("receipt", 1, destination="其它"), movement("opening", 1, warehouse="other"),
    ]:
        assert client.post(PATH, json=invalid).status_code == 422
    for body in [
        movement("withdrawal", 3, 2, 15, destination="合成单位"),
        movement("loss", 2, 3, 12), movement("stocktake", 8, 4, 10),
        movement("stocktake", 9, 5, 8), movement("receipt", 1, warehouse="zto", reference="单据-A"),
    ]:
        assert client.post(PATH, json=body).status_code == 200
    result = client.get(PATH).json()
    office, zto = result["balances"]
    assert office == {
        "warehouse": "office", "version": 6, "opening": 11, "received": 4, "transferred": 0,
        "issued": 3, "lost": 2, "adjustment": -1, "stocktaken": True, "makeup": 0, "balance": 9,
    }
    assert zto["balance"] == 1
    assert next(row for row in result["entries"] if row["kind"] == "withdrawal")["destination"] == "合成单位"
    assert client.get("/api/issues/2/inventory").json()["entries"] == []
    with sessions() as db:
        assert db.query(IssueInventoryMovement).count() == db.query(OperationLog).count() == 7
        assert db.get(OperationLog, 5).changes["balance_after"] == 8
        assert [row.model_dump() for row in service.inventory_summary(db, db.get(Issue, 1))] == result["balances"]


def add_detail(db: Session, quantity: int, **fields: object) -> ShippingDetail:
    row = ShippingDetail(sheet_name="测试", name="模拟读者", channel="测试", quantity=quantity,
                         **{"issue_number": 2600, **fields})
    db.add(row)
    db.flush()
    return row


def test_transfer_and_makeup_use_physical_quantity_once_and_follow_corrections(inventory):
    client, sessions, _ = inventory
    with sessions.begin() as db:
        current = add_detail(db, 10)
        stale = add_detail(db, 10, sync_status="orphaned")
        for detail, kind, quantity in [
            (current, "warehouse_stock_in", 5), (stale, "warehouse_stock_in", 9),
            (current, "no_shipment_required", 5), (None, "warehouse_stock_in", 1),
        ]:
            db.add(ShippingFulfillmentAdjustment(
                issue_id=1, issue_number=2600, adjustment_type=kind, quantity=quantity,
                reason="调拨凭证", shipping_detail=detail,
            ))
        add_detail(db, 4, source_type="complaint_makeup")  # 待发
        add_detail(db, 3, source_type="complaint_makeup", shipping_requirement="no_tracking_required")
        manual = add_detail(db, 5, source_type="complaint_makeup", shipped_quantity=2)
        manual_id = manual.id
        combined = add_detail(db, 5, source_type="complaint_makeup", shipped_quantity=5)
        other = add_detail(db, 8, issue_number=2601, source_type="complaint_makeup")
        package = ShippingPackage(shipping_detail_id=combined.id, quantity=12, shipped_at=datetime(2026, 1, 20),
                                  carrier="合成物流", tracking_no="SYN-1")
        db.add(package)
        db.flush()
        for detail, quantity in [(combined, 4), (other, 8)]:
            db.add(ShippingPackageAllocation(shipping_package_id=package.id, shipping_detail_id=detail.id,
                                             quantity=quantity))
    result = client.get(PATH).json()
    office, zto = result["balances"]
    assert office["balance"] == 0 and zto["opening"] is None
    assert (zto["transferred"], zto["makeup"], zto["balance"]) == (6, 9, -3)
    assert len(result["entries"]) == 5
    assert client.get("/api/issues/2/inventory").json()["balances"][1]["makeup"] == 8
    with sessions.begin() as db:
        db.get(ShippingDetail, manual_id).shipped_quantity = 0
    assert client.post(PATH, json=movement("stocktake", 2, balance=-3, warehouse="zto")).status_code == 409
    assert client.post(PATH, json=movement("stocktake", 0, balance=-1, warehouse="zto")).status_code == 200
    corrected = client.get(PATH).json()["balances"][1]
    assert corrected["balance"] == 0 and corrected["adjustment"] == 1 and corrected["makeup"] == 7
    assert client.post(PATH, json=movement("opening", 4, version=1, warehouse="zto")).status_code == 409
    with sessions() as db:
        assert db.query(IssueInventoryMovement).count() == 1
        assert db.query(ShippingDetail).count() == 7


def test_audit_failure_rolls_back_inventory(inventory, monkeypatch):
    client, sessions, _ = inventory

    def fail(*args, **kwargs):
        raise RuntimeError("合成日志故障")

    monkeypatch.setattr(service, "record_operation", fail)
    with pytest.raises(RuntimeError, match="合成日志故障"):
        client.post(PATH, json=movement("receipt", 3))
    with sessions() as db:
        assert db.query(IssueInventoryMovement).count() == 0


def test_receipt_corrections_follow_one_chain_and_reconcile_print_destination(inventory):
    client, sessions, _ = inventory
    assert client.post(PATH, json=movement("receipt", 6)).json() == {"id": 1}
    revision = movement("revise_receipt", 9, 1, 6, correction_of=1)
    assert client.post(PATH, json={**revision, "warehouse": "zto", "version": 0, "balance_before": 0}).status_code == 409
    assert client.post(PATH, json={**revision, "quantity": 6}).status_code == 422
    assert client.post(PATH, json=revision).json() == {"id": 2}
    assert client.post(PATH, json=revision).json() == {"id": 2}
    assert client.post(PATH, json=movement("revise_receipt", 0, 2, 9, correction_of=1)).status_code == 409
    assert client.post(PATH, json=movement("revise_receipt", 0, 2, 9, correction_of=2)).status_code == 200
    ledger = client.get(PATH).json()
    assert ledger["balances"][0]["received"] == ledger["balances"][0]["balance"] == 0
    assert [(row["correction_of"], row["delta"]) for row in ledger["entries"]] == [(2, -9), (1, 3), (None, 6)]
    with sessions() as db:
        assert db.query(OperationLog).count() == 3
        assert service.inventory_summary(db, db.get(Issue, 1))[0].received == 0


def test_issue_inventory_migration_roundtrip(monkeypatch):
    script = ScriptDirectory(str(Path(__file__).parents[1] / "alembic")).get_revision("c36d1a2b3e02").module
    with create_engine("sqlite://").begin() as connection:
        monkeypatch.setattr(script, "op", Operations(MigrationContext.configure(connection)))
        script.upgrade()
        table = IssueInventoryMovement.__tablename__
        assert {col["name"] for col in inspect(connection).get_columns(table)} == set(
            IssueInventoryMovement.__table__.columns.keys()
        )
        assert len(inspect(connection).get_unique_constraints(table)) == 3
        script.downgrade()
        assert not inspect(connection).has_table(table)
