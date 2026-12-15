"""中通双刊月结端到端回归。合成原件只写到临时目录。"""
from datetime import datetime
from decimal import Decimal
from io import BytesIO
import json
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.auth import get_current_user
from app.database import Base, get_db
from app.main import app
from app.models import (
    ChannelSettlement, OperationLog, Partner, ShippingDetail, User, UserRole,
    ZtoBillBatch, ZtoBillDocument, ZtoBillLine,
)
from app.services import attachment_service

BASE = "/api/zto-billing/2026-11"
FIRST = "00100000000001"
SECOND = "00100000000002"
WEIGHT = {"publication": "cbj", "issue_no": "3001", "version": 0, "unit_weight_g": "500"}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(attachment_service, "UPLOAD_ROOT", tmp_path / "uploads")
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    with Session(engine, autoflush=False) as db:
        user = User(username="synthetic", password_hash="unused", role=UserRole.admin)
        db.add_all([user, Partner(id=1, name="合成中通", partner_type="logistics", entity_code="media"),
                    Partner(id=2, name="合成报零", partner_type="retail")])
        db.commit()
        app.dependency_overrides[get_current_user] = lambda: user
        app.dependency_overrides[get_db] = lambda: db
        try:
            yield TestClient(app), db, user
        finally:
            app.dependency_overrides.clear()
    engine.dispose()


def ship(db: Session, number: str, **fields: object) -> ShippingDetail:
    item = ShippingDetail(**{
        "tracking_no": number, "issue_number": 3001, "name": "合成读者", "channel": "合成渠道",
        "sheet_name": "合成计划", "address": "北京市合成地", "quantity": 1,
        "shipped_at": datetime(2026, 11, 2), **fields,
    })
    db.add(item)
    db.commit()
    return item


def book(cbj=(), bs=(), *, label=None, month=11) -> bytes:
    wb = Workbook()
    del wb["Sheet"]
    for publication, entries in (("经营报", cbj), ("商学院", bs)):
        if not entries:
            continue
        ws = wb.create_sheet(publication)
        paper = publication == "经营报"
        ws.append([f"2026年{month}月2日3001期经营报发货表" if paper else f"商学院26年{month}月刊邮寄费明细"])
        ws.append(["运单号", "姓名", "地址", "份数" if paper else "本数", "重量", "金额"])
        for number, amount in entries:
            ws.append([number, "合成读者", "北京市合成地", 1, 500, amount])
        total = sum(amount for _, amount in entries)
        ws.append(["合计", None, None, None, None, total])
        if not paper and label:
            ws.append([None, label, total])
            ws.append([None, "合计", total])
    output = BytesIO()
    wb.save(output)
    return output.getvalue()


def upload(client, *books, url=BASE, **fields):
    return client.post(url + "/upload", data={"version": 0, "partner_id": 1, **fields},
                       files=[("files", (f"合成{index}.xlsx", content)) for index, content in enumerate(books)])


def review(client, row, version, amount, *, url=BASE, **fields):
    return client.post(f"{url}/lines/{row['id']}/review", json={
        "version": version, "amount": amount, "decision": "accept", "reason": "中通已核实",
        "publication": "cbj", "cost_publication": "cbj", **fields,
    })


def test_excel_preview_review_close_finance_and_filtered_export(env):
    client, db, _ = env
    assert client.get(BASE).json()["partners"] == [{"id": 1, "name": "合成中通"}]
    ship(db, FIRST)
    assert client.put(BASE + "/weights", json=WEIGHT).json()["version"] == 1
    content = book([(FIRST, 5)], [(SECOND, 7)])
    result = upload(client, content)
    assert result.status_code == 200, result.text
    batch = result.json()
    assert (batch["total"], batch["pending"], batch["version"]) == (2, 1, 1)
    assert upload(client, content).json() == batch
    assert client.get(BASE + "/files/0").content == content
    assert db.query(ChannelSettlement).count() == 0
    assert client.post(BASE + "/confirm", json={"version": 1}).status_code == 409
    data = client.get(BASE, params={"status": "pending", "publication": "bs", "page_size": 1}).json()
    assert data["total"] == 1 and Decimal(data["batch"]["original_amount"]) == 12
    row, = data["rows"]
    assert row["difference"] == "2.00" and row["final_amount"] is None
    assert review(client, row, 1, 7).status_code == 422
    for values in [{"reason": " "}, {"amount": "1.001"}, {"amount": 6}, {"amount": -1, "decision": "adjust"}]:
        assert review(client, row, 1, **{"publication": "bs", "amount": 7, **values}).status_code == 422
    done = review(client, row, 1, 6, decision="adjust", publication="bs", cost_publication="mixed")
    assert done.status_code == 200, done.text
    assert done.json()["pending"] == 0
    assert review(client, row, 1, 7, publication="bs").status_code == 409
    assert client.post(BASE + "/confirm", json={"version": 1}).status_code == 409
    saved = client.post(BASE + "/confirm", json={"version": 2})
    assert saved.status_code == 200, saved.text
    batch = saved.json()
    assert [Decimal(batch[key]) for key in ("cbj_amount", "bs_amount", "cbj_cost", "bs_cost", "mixed_cost")] == [5, 6, 5, 0, 6]
    assert client.post(BASE + "/confirm", json={"version": 2}).json() == batch
    assert db.query(ChannelSettlement).count() == 2
    listed = client.get("/api/settlements").json()
    assert {(s["zto_month"], s["zto_publication"]) for s in listed} == {("2026-11", "cbj"), ("2026-11", "bs")}
    assert db.query(OperationLog).filter_by(action="zto_confirm").count() == 1
    for publication, amount in (("cbj", 5), ("bs", 6)):
        url = "/api/settlements/" + str(batch[f"{publication}_settlement_id"])
        detail = client.get(url).json()
        assert detail["zto_month"] == "2026-11" and detail["entity_code"] == "press"
        assert detail["zto_publication"] == publication
        assert detail["direction"] == "payable" and Decimal(detail["amount_due"]) == amount
        for patch in ({"gross_amount": 11}, {"entity_code": "media"}, {"direction": "receivable"}):
            assert client.put(url, json=patch).status_code == 409
        assert client.delete(url).status_code == 409
        invoice = {"invoice_date": "2026-12-04", "invoice_amount": amount, "invoice_no": publication, "request_id": publication}
        response = client.post(
            url + "/ledger/invoice", data={"payload_json": json.dumps(invoice)},
            files={"file": (f"{publication}.pdf", b"%PDF synthetic", "application/pdf")},
        )
        assert response.status_code == 200 and response.json()["invoice_status"] == "issued"
    assert client.post(BASE + "/refresh", json={"version": 3}).status_code == 409
    assert upload(client, book([(FIRST, 8)]), version=3, reason="调整").status_code == 409
    content = client.get(BASE + "/export?status=reviewed").content
    report = load_workbook(BytesIO(content))
    entries = list(report["核对明细"].values)
    assert len(entries) == 2 and entries[1][8:11] == (7, 5, 2) and entries[1][13] == 6
    assert all(value not in str(entries) for value in [SECOND, "合成读者", "北京市合成地", "中通已核实"])


def test_weight_refresh_retains_only_unchanged_reviews_and_actual_dates(env):
    client, db, _ = env
    item = ship(db, FIRST)
    upload(client, book([(FIRST, 5), (SECOND, 5)]))
    data = client.get(BASE).json()
    assert data["weights"] == [{**WEIGHT, "unit_weight_g": None}]
    for version, row in enumerate(data["rows"], 1):
        assert review(client, row, version, 5).status_code == 200
    assert client.put(BASE + "/weights", json=WEIGHT).status_code == 200
    assert client.put(BASE + "/weights", json={**WEIGHT, "unit_weight_g": 600}).status_code == 409
    assert client.get(BASE + "/weights?publication=cbj&issue_no=3001").json()["version"] == 1
    assert client.post(BASE + "/confirm", json={"version": 3}).status_code == 409
    response = client.post(BASE + "/refresh", json={"version": 3})
    assert response.status_code == 200, response.text
    assert response.json()["reviewed"] == 1 and response.json()["pending"] == 0
    assert client.get(BASE).json()["rows"][0]["status"] == "normal"
    item.shipped_at = datetime(2026, 10, 31, 23, 59)
    db.commit()
    assert client.post(BASE + "/confirm", json={"version": 4}).status_code == 409
    assert client.post(BASE + "/refresh", json={"version": 4}).json()["pending"] == 1
    row, = client.get(BASE + "?status=pending").json()["rows"]
    assert review(client, row, 5, 5).status_code == 422
    assert review(client, row, 5, 0, decision="deduct").status_code == 200
    assert client.post(BASE + "/confirm", json={"version": 6}).status_code == 200
    assert db.query(ChannelSettlement).one().amount_due == 5


@pytest.mark.parametrize("deduction", [0, 2, 5])
def test_responsibility_netting_and_zero_total(env, deduction):
    client, db, _ = env
    ship(db, FIRST, makeup_responsibility="zto", freight_exempt=True, source_type="complaint_makeup")
    client.put(BASE + "/weights", json=WEIGHT)
    rows = [(FIRST, 5)]
    if deduction:
        rows.append((FIRST, -deduction))
    result = upload(client, book(rows))
    assert Decimal(result.json()["exempt_amount"]) == 5 - deduction
    data = client.get(BASE).json()
    version = 1
    for row in data["rows"]:
        response = review(client, row, version, row["source"]["amount"])
        assert response.status_code == 200
        version += 1
    if deduction < 5:
        assert client.post(BASE + "/confirm", json={"version": version}).status_code == 422
        assert review(client, data["rows"][0], version, deduction, decision="deduct").status_code == 200
        version += 1
    assert client.post(BASE + "/confirm", json={"version": version}).status_code == 200
    assert db.query(ChannelSettlement).count() == 0


def test_duplicate_charge_and_other_month_guard(env):
    client, db, _ = env
    upload(client, book([(FIRST, 5)]), book(bs=[(FIRST, 5)]))
    first, second = client.get(BASE).json()["rows"]
    assert second["source"]["file_index"] == 1
    review(client, first, 1, 5)
    review(client, second, 2, 5, publication="bs")
    assert client.post(BASE + "/confirm", json={"version": 3}).status_code == 422
    assert review(client, second, 3, 0, publication="bs", decision="deduct").status_code == 200
    assert client.post(BASE + "/confirm", json={"version": 4}).status_code == 200
    other = "/api/zto-billing/2026-12"
    assert upload(client, book([(FIRST, 5)], month=12), url=other).status_code == 200
    row, = client.get(other).json()["rows"]
    assert any("其他月份" in flag for flag in row["flags"])
    review(client, row, 1, 5, url=other)
    assert client.post(other + "/confirm", json={"version": 2}).status_code == 409
    assert db.query(ChannelSettlement).count() == 1


def test_month_warning_requires_reason_and_existing_payable(env):
    client, db, _ = env
    result = upload(client, book(bs=[(SECOND, 5)], label="10月刊"))
    assert result.status_code == 200 and result.json()["warnings"]
    row, = client.get(BASE).json()["rows"]
    assert review(client, row, 1, 5, publication="bs").status_code == 200
    assert client.post(BASE + "/confirm", json={"version": 2}).status_code == 422
    original = client.post("/api/settlements", json={
        "partner_id": 1, "entity_code": "press", "gross_amount": "5.00",
        "settlement_start_date": "2026-11-01", "settlement_end_date": "2026-11-30",
    }).json()
    assert client.get(BASE).json()["existing"][0]["id"] == original["id"]
    payload = {"version": 2, "warning_reason": "已核对原始月份"}
    assert client.post(BASE + "/confirm", json=payload).status_code == 409
    result = client.post(BASE + "/confirm", json={**payload, "bs_settlement_id": original["id"]})
    assert result.status_code == 200, result.text
    assert result.json()["warning_reason"] and db.query(ChannelSettlement).count() == 1


def test_permissions_replacement_and_missing_source_protection(env):
    client, db, user = env
    content = book([(FIRST, 5)])
    assert upload(client, b"bad").status_code == 422
    assert upload(client, content, partner_id=2).status_code == 422
    assert upload(client, content, content).status_code == 422
    assert db.query(ZtoBillBatch).count() == 0
    assert upload(client, content).status_code == 200
    assert client.delete("/api/partners/1").status_code == 409
    for role in (UserRole.operator, UserRole.viewer):
        user.role = role
        db.commit()
        assert client.get(BASE).status_code == 200
        assert client.get(BASE + "/files/0").status_code == 403
        assert client.get(BASE + "/export").status_code == 200
        assert client.put(BASE + "/weights", json=WEIGHT).status_code == 403
        assert upload(client, content).status_code == 403
        assert client.post(BASE + "/confirm", json={"version": 1}).status_code == 403
    user.role = UserRole.admin
    db.commit()
    replacement = book([(SECOND, 8)])
    assert upload(client, replacement, version=1).status_code == 422
    assert upload(client, replacement, version=1, reason="重传").status_code == 200
    assert db.query(ZtoBillDocument).count() == 2 and db.query(ZtoBillLine).count() == 2
    assert client.get(BASE + "/files/0").content == replacement
    row, = client.get(BASE).json()["rows"]
    assert review(client, row, 2, 8).status_code == 200
    doc = db.query(ZtoBillDocument).filter_by(file_version=2).one()
    attachment_service.resolve_path(doc.path).write_bytes(b"changed")
    assert client.post(BASE + "/confirm", json={"version": 3}).status_code == 409
    assert db.query(ChannelSettlement).count() == 0
    restored = upload(client, replacement, version=3, reason="核实后重新归档原件")
    assert restored.json()["pending"] == 1
    assert client.get(BASE + "/files/0").content == replacement


def test_second_publication_failure_does_not_leave_first_payable(env):
    client, db, _ = env
    assert upload(client, book([(FIRST, 5)], [(SECOND, -1)])).status_code == 200
    first, second = client.get(BASE).json()["rows"]
    assert review(client, first, 1, 5).status_code == 200
    assert review(client, second, 2, -1, publication="bs", cost_publication="bs").status_code == 200
    assert client.post(BASE + "/confirm", json={"version": 3}).status_code == 422
    assert db.query(ChannelSettlement).count() == 0
    assert db.query(ZtoBillBatch).one().status == "draft"
    assert db.query(ZtoBillDocument).one().confirmed_digest is None
    assert db.query(ZtoBillLine).filter(ZtoBillLine.charged_tracking.is_not(None)).count() == 0
    assert db.query(OperationLog).filter_by(action="link_zto_billing").count() == 0


def test_file_write_failure_rolls_back_database_and_first_attachment(env, monkeypatch):
    client, db, _ = env
    store_file = attachment_service.store_file

    def failure(category, filename, content):
        if "1.xlsx" in filename:
            raise OSError
        return store_file(category, filename, content)

    monkeypatch.setattr(attachment_service, "store_file", failure)
    assert upload(client, book([(FIRST, 5)]), book(bs=[(SECOND, 5)])).status_code == 500
    assert not list(attachment_service.UPLOAD_ROOT.rglob("*.xlsx"))
    for model in (ZtoBillBatch, ZtoBillDocument, ZtoBillLine):
        assert db.query(model).count() == 0


@pytest.mark.parametrize("second,reviewed,first", [(5, 0, 5), (-1, -1, 6)])
def test_duplicate_waiver_cannot_replace_mixed_liability_reduction(env, second, reviewed, first):
    client, db, _ = env
    ship(db, FIRST, makeup_responsibility="zto", freight_exempt=True, source_type="complaint_makeup")
    ship(db, FIRST, issue_number=3002)
    assert upload(client, book([(FIRST, 5), (FIRST, second)])).status_code == 200
    a, b = client.get(BASE).json()["rows"]
    assert a["responsibility"] == "mixed"
    assert review(client, a, 1, first, decision="adjust").status_code == 200
    assert review(client, b, 2, reviewed, decision="adjust").status_code == 200
    assert client.post(BASE + "/confirm", json={"version": 3}).status_code == 422
    assert review(client, a, 3, 4, decision="deduct").status_code == 200
    assert client.post(BASE + "/confirm", json={"version": 4}).status_code == 200
    assert db.query(ChannelSettlement).one().amount_due == 4 + reviewed


def test_partner_rename_requires_audited_replacement(env):
    client, db, _ = env
    content = book([(FIRST, 5)])
    assert upload(client, content).status_code == 200
    db.get(Partner, 1).name = "合成中通新名称"
    db.commit()
    assert upload(client, content, version=1).status_code == 422
    result = upload(client, content, version=1, reason="核实合作机构更名")
    assert result.json()["partner_name"] == "合成中通新名称" and result.json()["version"] == 2


def test_migration_roundtrip(monkeypatch):
    migration = ScriptDirectory(str(Path(__file__).parents[1] / "alembic")).get_revision("e58f3c4d5a01").module
    with create_engine("sqlite://").begin() as db:
        monkeypatch.setattr(migration, "op", Operations(MigrationContext.configure(db)))
        for table in ("shipping_packages", "shipping_details"):
            db.execute(text(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY, shipped_at DATETIME, tracking_no TEXT)"))
            db.execute(text(f"INSERT INTO {table} (id) VALUES (1)"))
        migration.upgrade()
        assert inspect(db).has_table("zto_bill_lines")
        migration.downgrade()
        assert not inspect(db).has_table("zto_bill_batches")
        for table in ("shipping_packages", "shipping_details"):
            assert db.scalar(text(f"SELECT id FROM {table}")) == 1 and not inspect(db).get_indexes(table)
        migration.upgrade()
        assert inspect(db).has_table("zto_issue_weights")
