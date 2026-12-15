"""渠道结算按次收付款、单据一票与原件留存。"""

import json
from datetime import date
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy import create_engine, inspect, text

from app.models import ChannelBillingBatch, ChannelSettlement, OperationLog, SettlementAttachment
from app.models.settlement_ledger import SettlementLedgerEntry
from app.services import attachment_service, settlement_ledger_service as service
from test_finance_api import ADMIN, OPERATOR, client


@pytest.fixture(autouse=True)
def isolated_files(tmp_path, monkeypatch):
    monkeypatch.setattr(attachment_service, "UPLOAD_ROOT", tmp_path / "uploads")


def create(client: TestClient, **changes: object) -> str:
    partner = client.post("/api/partners", json={"name": "合成结算机构"}).json()
    response = client.post("/api/settlements", json={
        "partner_id": partner["id"], "entity_code": "media", "direction": "receivable",
        "gross_amount": "100.00", "settlement_start_date": "2026-08-01", "settlement_end_date": "2026-08-31",
        **changes,
    })
    assert response.status_code == 201, response.text
    return f"/api/settlements/{response.json()['id']}"


def post(
    client: TestClient, path: str, kind: str, request_id: str, file: bytes | None = None, **payload: object,
) -> Response:
    return client.post(
        f"{path}/ledger/{kind}", data={"payload_json": json.dumps({"request_id": request_id, **payload})},
        files={"file": ("合成凭据.pdf", file, "application/pdf")} if file else None,
    )


def payment(client: TestClient, path: str, request_id: str, amount: str, **fields: object) -> Response:
    return post(client, path, "payment", request_id, amount=amount, paid_date="2026-09-01", **fields)


def invoice(client: TestClient, path: str, request_id: str, **fields: object) -> Response:
    return post(client, path, "invoice", request_id, invoice_date="2026-09-02",
                **{"invoice_no": "IN-01", "invoice_amount": "100.00", **fields})


@pytest.mark.parametrize("direction", ["receivable", "payable"])
def test_register_correct_void_and_replay_in_either_direction(client, direction):
    path = create(client, direction=direction)
    receipt = {"file": b"simulated-a", "reference": "P-01", "notes": "合成回单", "on_time": True}
    response = payment(client, path, "first", "80", **receipt)
    assert response.status_code == 200, response.text
    result = response.json()
    item, = result["ledger"]
    assert item["reference"] == "P-01" and item["notes"] == "合成回单"
    assert item["attachment_id"] == result["attachments"][0]["id"]
    assert result["paid_amount"] == "80.00" and result["invoice_status"] == "unissued"
    assert payment(client, path, "first", "80", **receipt).json() == result
    assert payment(client, path, "first", "2").status_code == 409
    assert payment(client, path, "second", "30").status_code == 400
    assert payment(client, path, "duplicate", "5", reference="P-01").status_code == 409
    assert payment(client, path, "extra", "0.001").status_code == 422
    assert payment(client, path, "no-reason", "50", replaces_id=item["id"]).status_code == 422
    corrected = payment(client, path, "correct", "50", replaces_id=item["id"], reason="核对回单", reference="P-01")
    assert corrected.status_code == 200, corrected.text
    current, first = corrected.json()["ledger"]
    assert current["replaces_id"] == first["id"]
    assert current["attachment_id"] == first["attachment_id"] and first["void_reason"] == "核对回单"
    assert corrected.json()["paid_amount"] == "50.00"
    paid = payment(client, path, "second", "50").json()
    assert paid["payment_status"] == "paid"
    assert paid["invoice_status"] == "unissued"
    assert invoice(client, path, "invoice", file=b"simulated-b").json()["status"] == "paid"
    void = f"{path}/ledger/{current['id']}/void"
    assert client.post(void, json={"reason": "   "}).status_code == 422
    for _ in range(2):
        after = client.post(void, json={"reason": "入账错误"}).json()
        assert after["paid_amount"] == "50.00" and after["payment_status"] == "partial"
        assert after["invoice_status"] == "issued" and after["status"] == "invoiced"
    assert client.delete(path).status_code == 409
    assert client.delete(f"{path}/attachment").status_code == 409
    assert client.delete(f"{path}/attachments/{item['attachment_id']}").status_code == 409
    assert client.get(f"{path}/attachments/{item['attachment_id']}").content == b"simulated-a"
    with client.session_factory() as db:
        assert db.query(SettlementLedgerEntry).count() == 4
        assert db.query(OperationLog).filter(OperationLog.action == "payment_void").count() == 2
    assert len(list(attachment_service.UPLOAD_ROOT.rglob("*.pdf"))) == 2


def test_invoice_corrections_are_atomic_and_protect_attachments(client):
    path = create(client)
    assert invoice(client, path, "under", invoice_amount="5", file=b"no").status_code == 400
    assert invoice(client, path, "missing").status_code == 400
    result = invoice(client, path, "inv", file=b"original").json()
    first, = result["ledger"]
    assert result["invoice_status"] == "issued" and result["payment_status"] == "unpaid"
    assert invoice(client, path, "inv", file=b"original").json() == result
    assert invoice(client, path, "other", invoice_no="IN-02", file=b"other").status_code == 409
    assert invoice(client, path, "bad", invoice_amount="50", replaces_id=first["id"], reason="错票").status_code == 400
    assert client.get(path).json() == result
    response = invoice(client, path, "fix", invoice_no="IN-02", replaces_id=first["id"], reason="号码更正")
    assert response.status_code == 200, response.text
    second = response.json()["ledger"][0]
    assert second["attachment_id"] == first["attachment_id"]
    replaced = invoice(client, path, "replace", invoice_no="IN-02", file=b"new",
                       replaces_id=second["id"], reason="原件更正").json()
    assert [a["category"] for a in replaced["attachments"]] == ["other", "invoice"]
    assert client.put(f"{path}/attachments/{first['attachment_id']}?category=invoice").status_code == 409
    active = replaced["ledger"][0]
    assert client.delete(f"{path}/attachments/{active['attachment_id']}").status_code == 409
    assert client.post(f"{path}/attachments?category=invoice", files={"file": ("票.pdf", b"extra")}).status_code == 409
    voided = client.post(f"{path}/ledger/{active['id']}/void", json={"reason": "重开"}).json()
    assert voided["invoice_status"] == "unissued" and voided["invoice_date"] is None
    assert len(voided["attachments"]) == 2 and all(a["category"] == "other" for a in voided["attachments"])
    assert invoice(client, path, "next", file=b"final").status_code == 200


def test_admin_entity_and_ordinary_edit_guards(client):
    path = create(client, entity_code=None)
    assert payment(client, path, "payment", "5").status_code == 409
    assert invoice(client, path, "inv", file=b"invoice").status_code == 409
    assert client.put(path, json={"entity_code": "media"}).status_code == 200
    for patch in [{"paid_amount": "25"}, {"invoice_received": True}, {"invoice_date": "2026-09-01"},
                  {"status": "paid"}, {"payment_status": "partial"}]:
        assert client.put(path, json=patch).status_code == 409
    client.set_user(OPERATOR)
    assert client.get(path).status_code == 200
    assert payment(client, path, "payment", "5").status_code == 403
    assert invoice(client, path, "inv", file=b"not-saved").status_code == 403
    assert client.post(f"{path}/ledger/1/void", json={"reason": "测试"}).status_code == 403
    client.set_user(ADMIN)
    assert payment(client, path, "payment", "5").status_code == 200
    for patch in [{"paid_amount": "0"}, {"gross_amount": 1}, {"direction": "payable"}]:
        assert client.put(path, json=patch).status_code == 409
    assert client.put(path, json={"entity_code": "press"}).status_code == 422
    assert client.put(path, json={"entity_code": "press", "entity_change_reason": "核实原件"}).status_code == 200
    assert client.get(path).json()["ledger"][0]["entity_code"] == "media"
    assert not list(attachment_service.UPLOAD_ROOT.rglob("*.pdf"))


def test_explicit_entity_takes_priority_when_switching_partner_or_contract(client):
    path = create(client)
    partner = client.post("/api/partners", json={"name": "合成渠道乙", "entity_code": "press"}).json()
    contract = client.post("/api/contracts", json={"partner_id": partner["id"], "title": "合成合同"}).json()
    for patch in [{"partner_id": partner["id"]}, {"contract_id": contract["id"]}]:
        result = client.put(path, json={**patch, "entity_code": "media", "expected_entity_code": "media"})
        assert result.status_code == 200, result.text
        assert result.json()["entity_code"] == "media"
    fallback = client.put(path, json={"contract_id": None})
    assert fallback.json()["entity_code"] == "press"


def test_linked_return_receipt_blocks_partner_change_but_allows_notes(client):
    path = create(client)
    record = client.get(path).json()
    partner_id = record["partner_id"]
    client.put(f"/api/partners/{partner_id}", json={"has_return_business": True})
    other = client.post("/api/partners", json={"name": "合成退报渠道乙", "entity_code": "media"}).json()
    route = "/api/finance/channel-returns"
    receipt = client.post(route, json={
        "partner_id": partner_id, "settlement_id": record["id"], "amount": "12.34", "received_date": "2026-09-01",
    })
    assert receipt.status_code == 201, receipt.text
    rejected = client.put(path, json={"partner_id": other["id"]})
    assert rejected.status_code == 409 and "退报款" in rejected.json()["detail"]
    assert client.get(path).json() == record
    assert client.get(route).json()["rows"] == [receipt.json()]
    assert client.delete(path).status_code == 409
    assert client.put(path, json={"partner_id": partner_id, "notes": "核对原单"}).status_code == 200
    assert client.delete(f"{route}/{receipt.json()['id']}").status_code == 204
    assert client.put(path, json={"partner_id": other["id"]}).status_code == 200


def test_invoice_register_validates_effective_values_and_preserves_them_on_correction(client):
    path = create(client, invoice_quantity="10", invoice_unit_price="9")
    before = client.get(path).json()
    assert before["invoice_amount"] == "90.00"
    for patch in [{}, {"invoice_quantity": "20"}, {"invoice_unit_price": "5"}]:
        result = invoice(client, path, "inv", file=b"manual", **patch)
        assert result.status_code == 400 and "数量" in result.json()["detail"]
        assert client.get(path).json() == before
    registered = invoice(client, path, "inv", file=b"manual", invoice_unit_price="10")
    assert registered.status_code == 200, registered.text
    item, = registered.json()["ledger"]
    correction = {"replaces_id": item["id"], "reason": "核对票号", "invoice_no": "IN-NEW"}
    assert invoice(client, path, "fix", **correction, invoice_unit_price="5").status_code == 400
    assert client.get(path).json() == registered.json()
    fixed = invoice(client, path, "fix", **correction).json()
    assert fixed["invoice_quantity"] == "10.00" and fixed["invoice_unit_price"] == "10.0000"
    audit = next(row["changes"] for row in client.get(f"{path}/history").json()
                 if row["action"] == "invoice_register")
    assert audit["invoice_quantity"] == "10.00" and audit["invoice_unit_price"] == "10.0000"


def test_invoice_register_allows_unavailable_basis_and_rejects_changed_retry(client):
    path = create(client, invoice_quantity="10", invoice_unit_price="9")
    clear = {"invoice_quantity": None, "invoice_unit_price": None, "file": b"multiple-prices"}
    result = invoice(client, path, "clear", **clear)
    assert result.status_code == 200, result.text
    record = result.json()
    assert record["invoice_quantity"] is record["invoice_unit_price"] is None
    assert record["invoice_amount"] == "100.00"
    assert invoice(client, path, "clear", **clear).json() == record
    assert invoice(client, path, "clear", file=b"multiple-prices").status_code == 409
    entry, = record["ledger"]
    correction = invoice(client, path, "partial", invoice_quantity="10", replaces_id=entry["id"], reason="仅核实份数")
    assert correction.status_code == 200 and correction.json()["invoice_unit_price"] is None


def test_invoice_estimate_and_legacy_registration_round_half_up_to_cents(client):
    path = create(client, gross_amount="1.01", invoice_quantity="3", invoice_unit_price="0.3350")
    record = client.get(path).json()
    assert record["invoice_amount"] == "1.01"
    for patch in [{"invoice_quantity": "1.001"}, {"invoice_unit_price": "0.33333"}]:
        assert client.put(path, json=patch).status_code == 422
        assert client.post("/api/settlements", json={
            "partner_id": record["partner_id"], "period": "旧周期", **patch,
        }).status_code == 422
    assert client.put(path, json={"invoice_quantity": "1000000", "invoice_unit_price": "10000"}).status_code == 422
    estimate = client.put(path, json={"invoice_quantity": "1", "invoice_unit_price": "1.0050"})
    assert estimate.json()["invoice_amount"] == "1.01"
    uploaded = client.post(f"{path}/attachments?category=invoice", files={"file": ("合成发票.pdf", b"round")})
    assert uploaded.status_code == 200
    data = {"invoice_no": "INV-ROUND", "invoice_date": "2026-09-03"}
    assert client.post(f"{path}/invoice", json={**data, "invoice_quantity": "2"}).status_code == 400
    registered = client.post(f"{path}/invoice", json=data)
    assert registered.status_code == 200, registered.text
    assert registered.json()["invoice_amount"] == "1.01"


def test_explicit_unknown_price_keeps_mixed_price_estimate_blank(client):
    partner = client.post("/api/partners", json={
        "name": "合成多价渠道", "entity_code": "media", "default_invoice_unit_price": "2.75",
    }).json()
    data = {"partner_id": partner["id"], "period": "合成多价周期", "gross_amount": "20", "invoice_quantity": 10}
    estimate = client.post("/api/settlements", json=data).json()
    assert estimate["invoice_amount"] == "27.50" and estimate["invoice_unit_price"] == "2.7500"
    mixed = client.post("/api/settlements", json={**data, "invoice_unit_price": None}).json()
    assert mixed["invoice_amount"] is mixed["invoice_unit_price"] is None


@pytest.mark.parametrize("kind", ["payment", "invoice"])
def test_booked_free_period_allows_only_first_complete_date_backfill(client, kind):
    path = create(client, period="旧八月单", settlement_start_date=None, settlement_end_date=None)
    if kind == "payment":
        before = payment(client, path, "payment", "25").json()
    else:
        before = invoice(client, path, "invoice", file=b"historical").json()
    dates = {"settlement_start_date": "2026-08-01", "settlement_end_date": "2026-08-31"}
    for patch in [{**dates, "period": None}, {**dates, "gross_amount": "200"},
                  {"settlement_start_date": "2026-08-01"}]:
        assert client.put(path, json=patch).status_code == 409
    response = client.put(path, json={**dates, "period": "旧八月单"})
    assert response.status_code == 200, response.text
    assert client.put(path, json={"settlement_start_date": "2026-08-02"}).status_code == 409
    after = client.get(path).json()
    assert after["period"] == "旧八月单" and after["ledger"] == before["ledger"]
    for key, value in dates.items():
        assert after[key] == value
    history = client.get(f"{path}/history").json()
    updates = [item["changes"] for item in history if item["action"] == "update"]
    assert len(updates) == 1
    assert updates[0]["period"] == "旧八月单"
    assert dates.items() <= updates[0].items()


def test_linked_guangzhou_receivable_and_fee_must_stay_with_media(client):
    path = create(client)
    receipt = client.get(path).json()
    fee = client.post("/api/settlements", json={
        "partner_id": receipt["partner_id"], "entity_code": "media", "direction": "payable",
        "gross_amount": "20", "settlement_start_date": "2026-08-01", "settlement_end_date": "2026-08-31",
    }).json()
    with client.session_factory() as db:
        db.add(ChannelBillingBatch(
            partner_id=receipt["partner_id"], category="guangzhou", period_start=date(2026, 7, 1),
            period_end=date(2026, 9, 30), settlement_id=receipt["id"], fee_settlement_id=fee["id"],
            token="test", request_hash="test", snapshot={}, created_by=ADMIN.id,
        ))
        db.commit()
    for document in [receipt, fee]:
        url = f"/api/settlements/{document['id']}"
        for code in ["press", None]:
            patch = {"entity_code": code, "entity_change_reason": "核对测试"}
            assert client.put(url, json=patch).status_code == 422
        assert client.get(url).json()["entity_code"] == "media"
        assert client.put(url, json={"notes": "补充核对说明"}).status_code == 200


@pytest.mark.parametrize("invalid", [{"entity_code": None}, {"gross_amount": 0}])
def test_manual_attachment_create_and_reclassification_obey_booking_guards(client, invalid):
    path = create(client, **invalid)
    record = client.get(path).json()
    payload = {key: record[key] for key in ("partner_id", "settlement_start_date", "settlement_end_date",
                                             "entity_code", "gross_amount")}
    for values in [{"paid_amount": "5"}, {"invoice_received": True}, {"invoice_no": "TEST"}]:
        assert client.post("/api/settlements", json={**payload, **values}).status_code == 409
    rejected = client.post("/api/settlements/with-attachments", data={
        "payload_json": json.dumps(payload), "categories_json": '["invoice"]',
    }, files={"files": ("合成发票.pdf", b"test")})
    assert rejected.status_code == 409 and len(client.get("/api/settlements").json()) == 1
    assert not list(attachment_service.UPLOAD_ROOT.rglob("*.pdf"))
    upload = client.post(f"{path}/attachments", files={"file": ("合成附件.pdf", b"test")}).json()
    attachment = upload["attachments"][0]
    assert client.put(f"{path}/attachments/{attachment['id']}?category=invoice").status_code == 409
    after = client.get(path).json()
    assert after["attachments"] == [attachment]
    assert after["invoice_status"] == "unissued" and not after["ledger"]


def test_manual_money_cannot_round_into_a_zero_ledger_or_invoice(client):
    path = create(client)
    partner_id = client.get(path).json()["partner_id"]
    payload = {"partner_id": partner_id, "entity_code": "media", "period": "旧周期", "amount_due": 100}
    assert client.post("/api/settlements", json={**payload, "paid_amount": "0.001"}).status_code == 422
    assert client.put(path, json={"gross_amount": "0.001"}).status_code == 422
    invoice_payload = {**payload, "amount_due": "0.001"}
    rejected = client.post("/api/settlements/with-attachments", data={
        "payload_json": json.dumps(invoice_payload), "categories_json": '["invoice"]',
    }, files={"files": ("合成发票.pdf", b"test")})
    assert rejected.status_code == 422
    assert not list(attachment_service.UPLOAD_ROOT.rglob("*.pdf"))


def test_legacy_delete_all_cannot_reset_migrated_invoice_without_typed_file(client):
    path = create(client)
    with client.session_factory() as db:
        record = db.query(ChannelSettlement).one()
        record.invoice_received = True
        record.invoice_status = "issued"
        record.invoice_date = date(2026, 8, 19)
        record.invoice_no = "HISTORIC"
        record.invoice_amount = record.amount_due
        db.add(SettlementLedgerEntry(
            settlement_id=record.id, system_no=record.system_no, direction=record.direction.value,
            invoice_for=record.id, kind="invoice", legacy=True, reference=record.invoice_no,
            event_date=record.invoice_date, amount=record.amount_due,
        ))
        db.commit()
    before = client.get(path).json()
    assert client.delete(f"{path}/attachment").status_code == 409
    assert client.get(path).json() == before


def test_failed_registration_rolls_back_uploaded_original_and_summary(client, monkeypatch):
    path = create(client)

    def broken_audit(*args, **kwargs):
        raise RuntimeError("合成故障")

    monkeypatch.setattr(service, "log_operation", broken_audit)
    with pytest.raises(RuntimeError, match="合成故障"):
        invoice(client, path, "fail", file=b"rollback")
    with client.session_factory() as db:
        assert db.query(SettlementLedgerEntry).count() == db.query(SettlementAttachment).count() == 0
        assert db.query(ChannelSettlement).one().invoice_status.value == "unissued"
    assert not list(attachment_service.UPLOAD_ROOT.rglob("*.pdf"))


def test_partial_disk_write_cleans_file_and_uncommitted_ledger(client, monkeypatch):
    path = create(client)
    original = Path.write_bytes

    def interrupted_write(target: Path, content: bytes) -> int:
        original(target, content[:1])
        raise OSError("模拟写入中断")

    monkeypatch.setattr(Path, "write_bytes", interrupted_write)
    with pytest.raises(OSError, match="模拟写入中断"):
        invoice(client, path, "partial-disk", file=b"half-written")
    assert not list(attachment_service.UPLOAD_ROOT.rglob("*.pdf"))
    assert client.get(path).json()["ledger"] == []


def test_stale_partial_payments_are_rechecked_after_lock_and_retries_remain_safe(client):
    path = create(client)
    basis = dict(expected_entity_code="media", expected_direction="receivable",
                 expected_amount_due="100.00", expected_paid_amount="0")
    assert payment(client, path, "ok", "10", **basis).status_code == 200
    assert payment(client, path, "ok", "10", **basis).status_code == 200
    assert payment(client, path, "other", "10", **basis).status_code == 409
    assert payment(client, path, "other", "10", expected_entity_code="press").status_code == 409
    assert payment(client, path, "other", "10", expected_direction="payable").status_code == 409
    assert payment(client, path, "other", "10", expected_amount_due=99).status_code == 409
    assert client.get(path).json()["paid_amount"] == "10.00"


def test_settlement_ledger_upgrade_preserves_history_and_downgrade_keeps_totals(monkeypatch):
    migration = ScriptDirectory(str(Path(__file__).parents[1] / "alembic")).get_revision("d47e2b3c4f02").module
    with create_engine("sqlite://").begin() as conn:
        monkeypatch.setattr(migration, "op", Operations(MigrationContext.configure(conn)))
        conn.execute(text("""
            CREATE TABLE channel_settlements (
                id INTEGER PRIMARY KEY, system_no TEXT, direction TEXT, entity_code TEXT, paid_amount NUMERIC,
                paid_date DATE, on_time BOOLEAN, invoice_no TEXT, invoice_amount NUMERIC,
                invoice_date DATE, invoice_status TEXT
            )
        """))
        conn.execute(text("CREATE TABLE settlement_attachments (id INTEGER PRIMARY KEY, settlement_id INT, category TEXT)"))
        conn.execute(text("INSERT INTO settlement_attachments VALUES (4,1,'invoice')"))
        conn.execute(text("""
            INSERT INTO channel_settlements VALUES
              (1,'S1','receivable','media',70,'2026-09-03',1,'T1',90,'2026-09-01','issued'),
              (2,'S2','payable',NULL,0,NULL,NULL,NULL,NULL,NULL,'issued')
        """))
        migration.upgrade()
        assert conn.execute(text("""
            SELECT kind, amount, legacy, attachment_id FROM settlement_ledger_entries ORDER BY id
        """)).all() == [("payment", 70, 1, None), ("invoice", 90, 1, 4)]
        migration.downgrade()
        assert not inspect(conn).has_table("settlement_ledger_entries")
        assert conn.scalar(text("SELECT paid_amount FROM channel_settlements WHERE id=1")) == 70
