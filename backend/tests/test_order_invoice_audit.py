"""订单发票写操作需在锁内重读当前金额，审计与业务同事务。"""

from decimal import Decimal

import pytest
from fastapi import HTTPException

from app.api import invoices
from app.models import Invoice, OperationLog, Order
from app.schemas.finance import InvoiceCreate, InvoiceUpdate
from app.services import attachment_service
from test_finance_api import ADMIN, _order, client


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
