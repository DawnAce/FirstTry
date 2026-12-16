"""订单发票写操作需在锁内重读当前金额，审计与业务同事务。"""

from decimal import Decimal

import pytest
from fastapi import HTTPException

from app.api import invoices
from app.models import Invoice, OperationLog, Order
from app.schemas.finance import InvoiceCreate, InvoiceUpdate
from app.services import attachment_service
from test_finance_api import ADMIN, _order, client


def test_refund_correction_reopens_only_the_net_invoice_gap(client):
    with client.session_factory.begin() as db:
        order_id = _order(db, invoice_required=True, total=576, code="NET-01").id
    path = f"/api/orders/{order_id}"
    normal = {"order_id": order_id, "amount": "576.00"}
    first = client.post("/api/invoices", json=normal).json()
    refund = client.post(f"{path}/refund", json={"amount": "100.00"}).json()
    assert refund["required_red_reversal_amount"] == "100.00"
    red = {"order_id": order_id, "invoice_type": "red_reversal", "amount": "-100.00"}
    reversal = client.post("/api/invoices", json=red).json()
    assert client.get(path).json()["remaining_invoice_amount"] == "0.00"

    correction = {
        "kind": "refund", "entry_id": refund["refunds"][0]["id"], "expected_version": 0,
        "amount": "60.00", "reason": "核对合成退款流水",
    }
    result = client.post(f"{path}/cash-adjustments", json=correction).json()
    assert result["effective_invoicable_amount"] == "516.00"
    assert result["remaining_invoice_amount"] == "40.00"
    assert result["normal_invoiced_amount"] == "576.00"
    assert result["required_red_reversal_amount"] == "0.00"
    row, = client.get("/api/invoices/orders", params={"status": "pending"}).json()["rows"]
    assert row["remaining_invoice_amount"] == "40.00"
    overview = client.get("/api/finance-overview", params={"task": "invoice"}).json()
    assert overview["summary"]["invoice"] == overview["rows"][0]["invoice_balance"] == "40.00"

    assert client.post("/api/invoices", json={**normal, "amount": "40.01"}).status_code == 400
    supplement = client.post("/api/invoices", json={**normal, "amount": "40.00"})
    assert supplement.status_code == 201
    assert client.post("/api/invoices", json={**normal, "amount": "40.00"}).status_code == 400
    assert client.put(f"/api/invoices/{first['id']}", json={"invoice_no": "SYNTH-01"}).status_code == 200
    assert client.put(f"/api/invoices/{first['id']}", json={"amount": "576.01"}).status_code == 400
    assert client.put(f"/api/invoices/{reversal['id']}", json={"invoice_type": "normal", "amount": 1}).status_code == 400
    assert client.put(f"/api/invoices/{reversal['id']}", json={"amount": None}).status_code == 400
    assert client.delete(f"/api/invoices/{reversal['id']}").status_code == 400
    detail = client.get(path).json()
    assert detail["invoice_state"] == "issued" and detail["remaining_invoice_amount"] == "0.00"
    assert detail["normal_invoiced_amount"] == "616.00"
    assert detail["refunds"][0]["amount"] == "100.00"
    assert client.get("/api/finance-overview").json()["summary"]["invoice"] == "0.00"
    assert client.post(f"{path}/refund", json={"amount": "10"}).json()["required_red_reversal_amount"] == "10.00"


@pytest.mark.parametrize("normal,red", [(None, 10), (100, None), (100, 101)])
def test_uncertain_invoice_history_never_grants_extra_credit(client, normal, red):
    with client.session_factory.begin() as db:
        order_id = _order(db, invoice_required=True, code="NET-02").id
        db.add_all([
            Invoice(order_id=order_id, invoice_type="normal", amount=normal),
            Invoice(order_id=order_id, invoice_type="red_reversal", amount=red),
        ])
    assert client.get(f"/api/orders/{order_id}").json()["remaining_invoice_amount"] == "0.00"
    assert client.get("/api/finance-overview").json()["summary"]["invoice"] == "0.00"
    assert client.post("/api/invoices", json={"order_id": order_id, "amount": "1"}).status_code == 400


def test_reversal_can_never_exceed_recorded_normal_invoices(client):
    with client.session_factory.begin() as db:
        order_id = _order(db, invoice_required=True, code="NET-03").id
    normal = client.post("/api/invoices", json={"order_id": order_id, "amount": 70}).json()
    red = {"order_id": order_id, "invoice_type": "red_reversal", "amount": 40}
    reversal = client.post("/api/invoices", json=red).json()
    assert client.post("/api/invoices", json=red).status_code == 400
    assert client.put(f"/api/invoices/{reversal['id']}", json={"amount": "-70.01"}).status_code == 400
    assert client.put(f"/api/invoices/{normal['id']}", json={"amount": 39}).status_code == 400
    assert client.delete(f"/api/invoices/{normal['id']}").status_code == 400
    assert client.get(f"/api/orders/{order_id}").json()["remaining_invoice_amount"] == "70.00"
    assert client.post("/api/invoices", json={**red, "amount": "0.001"}).status_code == 422
    assert client.post("/api/invoices", json={**red, "amount": 0}).status_code == 400
    assert client.put(f"/api/invoices/{reversal['id']}", json={"amount": -50}).status_code == 200
    assert client.get(f"/api/orders/{order_id}").json()["remaining_invoice_amount"] == "80.00"


@pytest.mark.parametrize("operation", ["create", "update"])
def test_normal_invoice_uses_current_order_and_previous_invoices(client, operation):
    with client.session_factory() as db:
        order = _order(db, invoice_required=True, code="AUDIT-01")
        first = Invoice(order_id=order.id, amount=Decimal("20"))
        next_invoice = Invoice(order_id=order.id, amount=Decimal("5"))
        db.add_all([first, next_invoice])
        db.flush()
        # 模拟已被其他事务更新的金额，保留旧 ORM 对象，以覆盖身份映射复用问题。
        db.execute(Invoice.__table__.update().where(Invoice.id == first.id).values(amount=65))
        db.execute(Order.__table__.update().where(Order.id == order.id).values(refunded_amount=15))
        assert first.amount == 20 and not order.refunded_amount
        with pytest.raises(HTTPException, match="开票金额超过待开金额"):
            if operation == "create":
                invoices.create_invoice(InvoiceCreate(order_id=order.id, amount=Decimal("20")), db, ADMIN)
            else:
                invoices.update_invoice(next_invoice.id, InvoiceUpdate(amount=Decimal("25")), db, ADMIN)
        assert first.amount == 65 and order.refunded_amount == 15
        assert db.query(OperationLog).count() == 0


def test_order_invoice_actions_and_attachments_are_audited(client, tmp_path, monkeypatch):
    monkeypatch.setattr(attachment_service, "UPLOAD_ROOT", tmp_path / "uploads")
    with client.session_factory.begin() as db:
        order_id = _order(db, invoice_required=True, code="AUDIT-02").id
    result = client.post("/api/invoices", json={"order_id": order_id, "amount": "70"}).json()
    path = f"/api/invoices/{result['id']}"
    assert client.put(path, json={"amount": "60", "invoice_no": "FP-AUDIT"}).status_code == 200
    assert client.post(f"{path}/attachment", files={"file": ("合成发票.pdf", b"sample")}).status_code == 200
    assert client.delete(f"{path}/attachment").status_code == 200
    assert client.delete(path).status_code == 204
    with client.session_factory() as db:
        logs = db.query(OperationLog).filter(OperationLog.table_name == "invoices").order_by(OperationLog.id).all()
        assert [row.action for row in logs] == [
            "order_invoice_create", "order_invoice_update", "order_invoice_attachment_upload",
            "order_invoice_attachment_delete", "order_invoice_delete",
        ]
        assert all(row.user_id == ADMIN.id and row.changes["order_id"] == order_id for row in logs)
        assert Decimal(logs[1].changes["before"]["amount"]) == 70
        assert Decimal(logs[1].changes["after"]["amount"]) == 60
        assert logs[-1].changes["before"]["invoice_no"] == "FP-AUDIT"


def test_failed_audit_keeps_original_invoice_and_file(client, tmp_path, monkeypatch):
    monkeypatch.setattr(attachment_service, "UPLOAD_ROOT", tmp_path / "uploads")
    with client.session_factory.begin() as db:
        order_id = _order(db, invoice_required=True, code="AUDIT-03").id
    result = client.post("/api/invoices", json={"order_id": order_id, "amount": "70"}).json()
    path = f"/api/invoices/{result['id']}"
    assert client.post(f"{path}/attachment", files={"file": ("合成发票.pdf", b"old")}).status_code == 200

    def fail(*args, **kwargs):
        raise RuntimeError("合成审计故障")

    monkeypatch.setattr(invoices, "record_operation", fail)
    with pytest.raises(RuntimeError, match="合成审计故障"):
        client.put(path, json={"amount": "50"})
    with pytest.raises(RuntimeError, match="合成审计故障"):
        client.post(f"{path}/attachment", files={"file": ("更正.pdf", b"new")})
    assert client.get(f"{path}/attachment").content == b"old"
    assert len(list(attachment_service.UPLOAD_ROOT.rglob("*.pdf"))) == 1
    with client.session_factory() as db:
        assert db.get(Invoice, result["id"]).amount == 70
