"""Integration tests for the orders REST API.

Strategy: spin up the FastAPI app against an in-memory SQLite database
so the routing, schemas, service layer and ORM all execute end-to-end.
Authentication is bypassed via dependency override so tests don't need
to mint tokens.

What this complements (and does *not* duplicate):

* ``test_order_service.py`` already covers the service-layer business
  rules with a FakeDb. Here we just verify HTTP wiring, status codes,
  request validation and the round-trip serialisation.
* MySQL-specific schema concerns (FK use_alter, server_default text,
  index drops) are covered by the migration round-trip already run
  against the dev database; SQLite glosses over them.
"""

import os
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("MYSQL_HOST", "localhost")
os.environ.setdefault("MYSQL_USER", "test")
os.environ.setdefault("MYSQL_PASSWORD", "test")
os.environ.setdefault("MYSQL_DATABASE", "test")

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.auth import get_current_user
from app.database import Base, get_db
from app.main import app
from app.models import Issue, IssueStatus, PublicationSchedule
from app.models.user import User, UserRole


# ---------------------------------------------------------------------------
# Test app + DB fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def client():
    """A TestClient backed by a fresh in-memory SQLite database.

    StaticPool keeps the same connection across the session so the in-memory
    DB persists between requests. ``Base.metadata.create_all`` builds the
    full schema from the SQLAlchemy models.
    """
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    seed_db = TestingSessionLocal()
    seed_db.add_all(
        [
            PublicationSchedule(year=2026, issue_number=2601, publish_date=date(2026, 1, 5), is_suspended=False),
            PublicationSchedule(year=2026, issue_number=None, publish_date=date(2026, 2, 16), is_suspended=True),
            PublicationSchedule(year=2026, issue_number=2625, publish_date=date(2026, 6, 29), is_suspended=False),
            Issue(issue_number=2625, publish_date=date(2026, 6, 29), status=IssueStatus.draft),
        ]
    )
    seed_db.commit()
    seed_db.close()

    fake_user = User(
        id=1,
        username="tester",
        password_hash="x",
        role=UserRole.admin,
    )

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    def override_get_current_user():
        return fake_user

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = override_get_current_user

    # Plain instantiation (no context manager) avoids triggering main.py's
    # @app.on_event("startup") warmup_pool, which would try to connect to
    # the real MySQL engine and hang the test suite.
    c = TestClient(app)
    c.db_engine = engine
    try:
        yield c
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(bind=engine)


def _make_create_payload(
    *,
    payer_name="Alice",
    targets_count=2,
    total_quantity=2,
    entry_method="excel_import",
    fulfillment_type="subscription",
    coverage_start="2026-03-01",
    coverage_end="2026-12-31",
) -> dict:
    targets = [
        {
            "recipient_name": f"R{i}",
            "recipient_address": f"Addr {i}",
            "quantity": 1,
        }
        for i in range(targets_count)
    ]
    return {
        "order_date": "2026-03-01",
        "entry_method": entry_method,
        "payer_name": payer_name,
        "total_amount": "180",
        "items": [
            {
                "fulfillment_type": fulfillment_type,
                "coverage_start_date": coverage_start,
                "coverage_end_date": coverage_end,
                "total_quantity": total_quantity,
                "unit_price": "60",
                "subtotal": "180",
                "targets": targets,
            }
        ],
    }


# ---------------------------------------------------------------------------
# POST /api/orders (create)
# ---------------------------------------------------------------------------


def test_create_order_returns_201_with_draft_status(client):
    r = client.post("/api/orders", json=_make_create_payload())
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["status"] == "draft"
    assert body["order_code"] is None
    # 即使客户端 payload 传 entry_method="excel_import"，服务端也会硬归一为
    # manual（provenance 由 entrypoint 控制，手工录入接口固定写 manual）
    assert body["entry_method"] == "manual"
    assert len(body["items"]) == 1
    assert body["items"][0]["total_quantity"] == 2
    # nested progress is computed even at draft (snapshot=None, so drift=None)
    progress = body["items"][0]["progress"]
    assert progress["expected_at_creation"] is None
    assert progress["drift"] is None


def test_create_order_ignores_client_entry_method_and_persists_manual(client):
    """Invariant via the HTTP layer: even if a client (or 3rd-party integration)
    POSTs a non-manual entry_method, the manual-entry endpoint must persist 'manual'.
    Provenance is controlled by the entrypoint, not trusted from the request body.
    """
    for spoofed in ("excel_import", "api_sync"):
        payload = _make_create_payload(entry_method=spoofed)
        r = client.post("/api/orders", json=payload)
        assert r.status_code == 201, f"{spoofed}: {r.text}"
        assert r.json()["entry_method"] == "manual", (
            f"client claimed entry_method={spoofed}, "
            f"server must normalize to manual"
        )


def test_create_order_validates_targets_quantity_sum(client):
    """Pydantic validator rejects mismatched targets sum -> HTTP 422."""
    payload = _make_create_payload(total_quantity=5, targets_count=2)
    r = client.post("/api/orders", json=payload)
    assert r.status_code == 422
    assert "target quantities" in r.text.lower() or "sum" in r.text.lower()


def test_create_order_rejects_empty_items(client):
    payload = _make_create_payload()
    payload["items"] = []
    r = client.post("/api/orders", json=payload)
    assert r.status_code == 422


def test_refund_and_cancel_endpoints_round_trip(client):
    payload = _make_create_payload()
    payload["paid_amount"] = "180"
    r = client.post("/api/orders", json=payload)
    assert r.status_code == 201, r.text
    oid = r.json()["id"]
    client.post(f"/api/orders/{oid}/confirm")

    # partial refund (money-only) → partial_refund + refunds[1]
    rr = client.post(
        f"/api/orders/{oid}/refund", json={"amount": "60", "reason": "退差价"}
    )
    assert rr.status_code == 200, rr.text
    body = rr.json()
    assert body["commercial_status"] == "partial_refund"
    assert float(body["refunded_amount"]) == 60.0
    assert len(body["refunds"]) == 1
    assert float(body["refunds"][0]["amount"]) == 60.0

    # over-refund (60 + 200 > 180) → 422
    bad = client.post(f"/api/orders/{oid}/refund", json={"amount": "200"})
    assert bad.status_code == 422

    # cancel → full refund of the outstanding 120, status cancelled, two refunds
    cc = client.post(f"/api/orders/{oid}/cancel", json={"reason": "客户取消"})
    assert cc.status_code == 200, cc.text
    cbody = cc.json()
    assert cbody["commercial_status"] == "cancelled"
    assert float(cbody["refunded_amount"]) == 180.0
    assert len(cbody["refunds"]) == 2
    payment = client.post(f"/api/orders/{oid}/payments", json={"amount": "1"})
    assert payment.status_code == 409
    assert "取消" in payment.json()["detail"]
    assert client.get(f"/api/orders/{oid}").json()["payments"] == []


def test_batch_shipping_sync_endpoints_round_trip(client):
    # 创建并确认一张订阅单（coverage 2026-03-01~12-31，覆盖刊期 2625）
    r = client.post("/api/orders", json=_make_create_payload())
    assert r.status_code == 201, r.text
    oid = r.json()["id"]
    client.post(f"/api/orders/{oid}/confirm")

    # 漏期报表：2 个收件人待排（路由不被 /{order_id} 抢占）
    gap = client.get("/api/orders/shipping-sync/issues/2625/gap-report")
    assert gap.status_code == 200, gap.text
    gbody = gap.json()
    assert gbody["issue_number"] == 2625
    assert gbody["synced_count"] == 0
    assert len(gbody["missing"]) == 2

    # 本单同步全部期 → 排进 2625（2 行）
    alli = client.post(f"/api/orders/{oid}/shipping-sync/apply-all-issues")
    assert alli.status_code == 200, alli.text
    assert alli.json()["issues_synced"] == 1
    assert alli.json()["rows_created"] == 2

    # 报表现在已同步
    gap2 = client.get("/api/orders/shipping-sync/issues/2625/gap-report").json()
    assert gap2["synced_count"] == 2
    assert len(gap2["missing"]) == 0

    # 某期批量：已排 → unchanged，不再建行
    batch = client.post("/api/orders/shipping-sync/issues/2625/apply-all")
    assert batch.status_code == 200, batch.text
    bbody = batch.json()
    assert bbody["orders_total"] == 1
    assert bbody["orders_unchanged"] == 1
    assert bbody["rows_created"] == 0


def test_shipped_writeback_and_reconciliation_endpoints(client):
    r = client.post("/api/orders", json=_make_create_payload())
    oid = r.json()["id"]
    client.post(f"/api/orders/{oid}/confirm")
    client.post(f"/api/orders/{oid}/shipping-sync/apply-all-issues")  # 排 2 行

    # 对账：应发 2 / 已发 0 / 缺口 2
    recon = client.get("/api/orders/shipping-sync/issues/2625/reconciliation").json()
    assert recon["planned_quantity"] == 2
    assert recon["shipped_quantity"] == 0
    assert recon["shortfall_quantity"] == 2
    assert len(recon["unshipped"]) == 2

    # 一键标已发
    ship = client.post(
        "/api/orders/shipping-sync/issues/2625/ship-all",
        json={"shipped_at": "2026-06-30"},
    )
    assert ship.status_code == 200, ship.text
    assert ship.json()["shipped_rows"] == 2

    # 对账：缺口 0
    recon2 = client.get("/api/orders/shipping-sync/issues/2625/reconciliation").json()
    assert recon2["shipped_quantity"] == 2
    assert recon2["shortfall_quantity"] == 0

    # 订单进度卡 shipped_count
    prog = client.get(f"/api/orders/{oid}").json()["items"][0]["progress"]
    assert prog["synced_count"] == 2
    assert prog["shipped_count"] == 2

    # 单行 unship / 部分实发 ship
    did = client.get("/api/shipping-details", params={"issue_number": 2625}).json()[0]["id"]
    un = client.post(f"/api/shipping-details/{did}/unship")
    assert un.status_code == 200
    assert un.json()["shipped_at"] is None
    sh = client.post(f"/api/shipping-details/{did}/ship", json={"shipped_quantity": 0})
    assert sh.status_code == 200
    assert sh.json()["shipped_quantity"] == 0


def test_payment_collection_outstanding_and_unpaid_filter(client):
    payload = _make_create_payload()  # total 180, paid 0
    r = client.post("/api/orders", json=payload)
    oid = r.json()["id"]
    client.post(f"/api/orders/{oid}/confirm")

    d = client.get(f"/api/orders/{oid}").json()
    assert float(d["total_amount"]) == 180.0
    assert float(d["paid_amount"]) == 0.0
    assert float(d["outstanding_amount"]) == 180.0
    assert d["payments"] == []

    # 未付清筛选包含它
    rows = client.get("/api/orders", params={"unpaid": "true"}).json()["rows"]
    assert any(row["id"] == oid for row in rows)

    # 对公流水须显式确认主体，即使原订单为普通销售。
    assert client.post(f"/api/orders/{oid}/payments", json={"amount": "100", "method": "对公转账"}).status_code == 422
    assert client.put(f"/api/orders/{oid}/entity", json={
        "entity_code": "media", "expected_code": d["entity_code"], "expected_confirmed": False,
    }).status_code == 200
    # 记一笔收款 100 → 欠款 80
    p1 = client.post(f"/api/orders/{oid}/payments", json={"amount": "100", "method": "对公转账"})
    assert p1.status_code == 200, p1.text
    b1 = p1.json()
    assert float(b1["paid_amount"]) == 100.0
    assert float(b1["outstanding_amount"]) == 80.0
    assert len(b1["payments"]) == 1
    assert float(b1["payments"][0]["amount"]) == 100.0
    assert b1["payments"][0]["method"] == "对公转账"

    # 再收 80 → 付清
    b2 = client.post(f"/api/orders/{oid}/payments", json={"amount": "80"}).json()
    assert float(b2["paid_amount"]) == 180.0
    assert float(b2["outstanding_amount"]) == 0.0
    assert len(b2["payments"]) == 2

    # 付清后未付清筛选不再包含它
    rows2 = client.get("/api/orders", params={"unpaid": "true"}).json()["rows"]
    assert all(row["id"] != oid for row in rows2)

    # 欠款汇总
    summ = client.get("/api/analytics/outstanding").json()
    assert float(summ["total_outstanding"]) == 0.0
    assert summ["unpaid_orders"] == 0


@pytest.mark.parametrize("action,body", [
    ("refund", {"amount": "30"}), ("cancel", {"reason": "取消"}), ("void", {"reason": "误建"}),
])
def test_closed_order_no_longer_appears_in_unpaid_views(client, action, body):
    oid = client.post("/api/orders", json={**_make_create_payload(), "paid_amount": "30"}).json()["id"]
    base = f"/api/orders/{oid}"
    client.post(f"{base}/confirm")
    assert float(client.get(base).json()["outstanding_amount"]) == 150
    closed = client.post(f"{base}/{action}", json=body)
    assert closed.status_code == 200
    assert float(closed.json()["outstanding_amount"]) == 0
    assert client.get("/api/orders?unpaid=true").json()["total"] == 0
    assert client.get("/api/analytics/outstanding").json()["unpaid_orders"] == 0
    assert float(client.get("/api/orders").json()["rows"][0]["outstanding_amount"]) == 0


def test_order_cash_adjustment_audit_and_invoice_balance(client):
    payload = {**_make_create_payload(), "paid_amount": "30", "invoice_required": True}
    oid = client.post("/api/orders", json=payload).json()["id"]
    base = f"/api/orders/{oid}"
    assert client.post(f"{base}/confirm").status_code == 200
    payment = {"amount": "150", "request_id": "synthetic-cash-A"}
    paid = client.post(f"{base}/payments", json=payment).json()
    pid = paid["payments"][0]["id"]
    assert client.post(f"{base}/payments", json=payment).json()["paid_amount"] == "180.00"
    assert client.post(f"{base}/payments", json={**payment, "amount": "10"}).status_code == 409
    assert client.post("/api/invoices", json={"order_id": oid, "amount": "180"}).status_code == 201
    refunded = client.post(f"{base}/refund", json={"amount": "40"}).json()
    rid = refunded["refunds"][0]["id"]
    path = f"{base}/cash-adjustments"
    correction = {"kind": "payment", "entry_id": pid, "expected_version": 0, "amount": "100", "reason": "核对回单"}
    assert client.post(path, json={**correction, "amount": 0}).status_code == 409
    assert client.post(path, json={**correction, "amount": 10}).status_code == 409
    assert client.post(path, json={**correction, "reason": " "}).status_code == 422
    assert client.post(path, json={**correction, "entry_id": pid + 1}).status_code == 404
    user = app.dependency_overrides[get_current_user]()
    user.role = UserRole.operator
    assert client.post(path, json=correction).status_code == 403
    user.role = UserRole.admin
    result = client.post(path, json=correction).json()
    assert result["paid_amount"] == "130.00"
    assert result["payments"][0]["amount"] == "150.00"
    assert result["payments"][0]["adjustments"][0]["amount_after"] == "100.00"
    assert client.post(path, json=correction).status_code == 409
    adjust_refund = {**correction, "entry_id": rid, "kind": "refund", "amount": "25"}
    assert client.post(path, json={**adjust_refund, "amount": "130"}).status_code == 409
    changed = client.post(path, json=adjust_refund).json()
    assert changed["refunded_amount"] == "25.00"
    assert changed["required_red_reversal_amount"] == "25.00"
    voided = client.post(path, json={**adjust_refund, "amount": 0, "expected_version": 1}).json()
    assert voided["commercial_status"] is None and not voided["needs_red_reversal"]
    assert voided["refunds"][0]["adjustments"][-1]["amount_before"] == "25.00"
    assert client.post(path, json={**adjust_refund, "expected_version": 2}).status_code == 409
    assert client.post(path, json={**correction, "amount": 0, "expected_version": 1}).json()["paid_amount"] == "30.00"
    assert client.post(f"{base}/cancel", json={"reason": "终止"}).status_code == 200
    assert client.post(path, json=correction).status_code == 409
    assert client.post(f"{base}/void", json={"reason": "终止"}).status_code == 200
    assert client.delete(base).status_code == 409


def test_list_search_and_sort(client):
    p1 = _make_create_payload()
    p1["external_order_no"] = "EXT-AAA"
    p1["total_amount"] = "100"
    p2 = _make_create_payload()
    p2["external_order_no"] = "EXT-BBB"
    p2["total_amount"] = "300"
    id1 = client.post("/api/orders", json=p1).json()["id"]
    client.post("/api/orders", json=p2)

    # 按来源单号搜索
    rows = client.get("/api/orders", params={"search": "AAA"}).json()["rows"]
    assert [r["id"] for r in rows] == [id1]

    # 按金额排序
    asc = client.get("/api/orders", params={"sort": "total_amount", "order": "asc"}).json()["rows"]
    amounts = [float(r["total_amount"]) for r in asc]
    assert amounts == sorted(amounts) and amounts[0] == 100.0
    desc = client.get("/api/orders", params={"sort": "total_amount", "order": "desc"}).json()["rows"]
    assert float(desc[0]["total_amount"]) == 300.0


def test_bulk_confirm_and_void(client):
    id1 = client.post("/api/orders", json=_make_create_payload()).json()["id"]
    id2 = client.post("/api/orders", json=_make_create_payload()).json()["id"]

    res = client.post("/api/orders/bulk-confirm", json={"order_ids": [id1, id2]}).json()
    assert sorted(res["succeeded"]) == sorted([id1, id2])
    assert res["failed"] == []

    # 再次确认 → 都已激活 → 全部 failed（不中断）
    res2 = client.post("/api/orders/bulk-confirm", json={"order_ids": [id1, id2]}).json()
    assert res2["succeeded"] == []
    assert len(res2["failed"]) == 2

    vres = client.post(
        "/api/orders/bulk-void", json={"order_ids": [id1, id2], "reason": "批量作废"}
    ).json()
    assert sorted(vres["succeeded"]) == sorted([id1, id2])
    assert client.get(f"/api/orders/{id1}").json()["status"] == "void"


def test_export_orders_xlsx(client):
    client.post("/api/orders", json=_make_create_payload())
    resp = client.get("/api/orders/export")
    assert resp.status_code == 200, resp.text
    assert "spreadsheet" in resp.headers["content-type"]
    assert len(resp.content) > 0


def test_sensitive_endpoints_require_admin(client):
    # 默认 fixture 是 admin：先建一单
    oid = client.post("/api/orders", json=_make_create_payload()).json()["id"]

    # 切到 operator
    operator = User(id=2, username="op", password_hash="x", role=UserRole.operator)
    app.dependency_overrides[get_current_user] = lambda: operator

    # 敏感操作 → operator 403
    assert client.post("/api/orders", json=dict(_make_create_payload(), entity_code="press")).status_code == 403
    assert client.put(f"/api/orders/{oid}/entity", json={
        "entity_code": "media", "expected_code": "media", "expected_confirmed": False,
    }).status_code == 403
    assert client.post(f"/api/orders/{oid}/void", json={"reason": "xx"}).status_code == 403
    assert client.post(f"/api/orders/{oid}/refund", json={"amount": "1"}).status_code == 403
    assert client.post(f"/api/orders/{oid}/cancel", json={"reason": "xx"}).status_code == 403
    assert (
        client.post("/api/orders/bulk-void", json={"order_ids": [oid], "reason": "xx"}).status_code
        == 403
    )
    assert client.delete(f"/api/orders/{oid}").status_code == 403
    assert client.post("/api/orders/bulk-delete", json={"order_ids": [oid]}).status_code == 403
    assert client.get("/api/orders/export").status_code == 403

    assert client.post(f"/api/orders/{oid}/payments", json={"amount": "1"}).status_code == 403
    assert client.post(f"/api/orders/{oid}/shipping-sync/apply", json={"issue_number": 2625}).status_code == 403
    assert client.post(f"/api/orders/{oid}/shipping-sync/apply-all-issues").status_code == 403
    assert client.post("/api/orders/shipping-sync/issues/2625/apply-all").status_code == 403
    assert client.post("/api/orders/shipping-sync/issues/2625/ship-all", json={}).status_code == 403

    # 运营可录入、修改、确认，手工草稿也不能作为登记收款入口。
    assert client.get("/api/orders").status_code == 200
    assert client.post("/api/orders", json={**_make_create_payload(), "paid_amount": 100}).status_code == 403
    assert client.put(f"/api/orders/{oid}", json={"notes": "未保存", "paid_amount": 20}).status_code == 403
    original = client.get(f"/api/orders/{oid}").json()
    assert original["notes"] is None and not original["payments"]
    assert client.put(f"/api/orders/{oid}", json={"notes": "已核对"}).status_code == 200
    created = client.post("/api/orders", json=_make_create_payload())
    assert created.status_code == 201
    assert client.post(f"/api/orders/{created.json()['id']}/confirm").status_code == 200
    bulk = client.post("/api/orders/bulk-confirm", json={"order_ids": [oid]})
    assert bulk.json()["succeeded"] == [oid]
    assert client.put(f"/api/orders/{oid}", json={"paid_amount": 20}).status_code == 403


@pytest.mark.parametrize("role", [UserRole.operator, UserRole.viewer])
def test_read_only_business_modules_and_sensitive_files(client, role):
    app.dependency_overrides[get_current_user] = lambda: User(id=2, role=role)
    assert client.get("/api/issues").status_code == 200
    assert client.get("/api/shipping-details", params={"issue_number": 2625}).status_code == 200
    for method, path in [
        ("post", "issues"),
        ("put", "issues/1/report"),
        ("delete", "report-sources/1"),
        ("post", "channel-demands"),
        ("post", "products"),
        ("post", "templates"),
        ("post", "shipping-details"),
        ("post", "shipping-waybills/issues/1/preview"),
        ("post", "postal/deliveries"),
        ("post", "invoices"),
        ("get", "orders/export"),
        ("get", "subscription/artifacts/1/download"),
        ("get", "report-sources/1/download"),
        ("get", "channel-demands/1/attachments/1/download"),
        ("get", "issues/1/export/shipping"),
        ("get", "issues/1/export/all"),
    ]:
        assert client.request(method, f"/api/{path}").status_code == 403, path
    if role == UserRole.viewer:
        assert client.post("/api/orders", json=_make_create_payload()).status_code == 403
        assert client.post("/api/orders/1/confirm").status_code == 403
        assert client.post("/api/order-import/preview").status_code == 403


def test_operator_cannot_unlink_existing_postal_delivery_by_renumbering(client):
    from app.models import PostalDelivery

    data = {**_make_create_payload(), "external_order_no": "SYNTHETIC-OLD"}
    oid = client.post("/api/orders", json=data).json()["id"]
    session = sessionmaker(bind=client.db_engine)
    with session.begin() as db:
        db.add(PostalDelivery(year=2026, delivery_no="1", recipient_name="合成测试",
                              recipient_address="合成地址", order_id=oid, external_order_no="SYNTHETIC-OLD"))
    app.dependency_overrides[get_current_user] = lambda: User(id=2, role=UserRole.operator)
    response = client.put(f"/api/orders/{oid}", json={"external_order_no": "SYNTHETIC-NEW"})
    assert response.status_code == 403
    assert client.get(f"/api/orders/{oid}").json()["external_order_no"] == "SYNTHETIC-OLD"
    with session() as db:
        assert db.query(PostalDelivery).one().order_id == oid


# ---------------------------------------------------------------------------
# POST /api/orders/{id}/confirm
# ---------------------------------------------------------------------------


def test_confirm_order_transitions_to_active_and_assigns_code(client):
    created = client.post("/api/orders", json=_make_create_payload()).json()
    r = client.post(f"/api/orders/{created['id']}/confirm")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "active"
    assert body["order_code"] is not None
    assert body["order_code"].startswith("ORD-2026-")


def test_confirm_order_already_active_returns_409(client):
    created = client.post("/api/orders", json=_make_create_payload()).json()
    client.post(f"/api/orders/{created['id']}/confirm")
    r = client.post(f"/api/orders/{created['id']}/confirm")
    assert r.status_code == 409


def test_confirm_order_not_found_returns_404(client):
    r = client.post("/api/orders/99999/confirm")
    assert r.status_code == 404


# ---------------------------------------------------------------------------
# Order shipping detail sync
# ---------------------------------------------------------------------------


def test_preview_order_shipping_sync_returns_candidates(client):
    created = client.post("/api/orders", json=_make_create_payload()).json()
    client.post(f"/api/orders/{created['id']}/confirm")

    r = client.get(f"/api/orders/{created['id']}/shipping-sync/preview?issue_number=2625")

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["order_id"] == created["id"]
    assert body["issue_number"] == 2625
    assert body["summary"]["to_create"] == 2


def test_apply_order_shipping_sync_creates_rows_and_updates_progress(client):
    created = client.post("/api/orders", json=_make_create_payload()).json()
    client.post(f"/api/orders/{created['id']}/confirm")

    r = client.post(
        f"/api/orders/{created['id']}/shipping-sync/apply",
        json={"issue_number": 2625},
    )

    assert r.status_code == 200, r.text
    detail = client.get(f"/api/orders/{created['id']}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["items"][0]["progress"]["synced_count"] == 2


# ---------------------------------------------------------------------------
# PUT /api/orders/{id} (update)
# ---------------------------------------------------------------------------


def test_update_draft_allows_structural_fields(client):
    created = client.post("/api/orders", json=_make_create_payload()).json()
    r = client.put(
        f"/api/orders/{created['id']}",
        json={"payer_name": "Bob", "notes": "edited"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["payer_name"] == "Bob"
    assert body["notes"] == "edited"


def test_update_active_blocks_structural_fields_with_422(client):
    created = client.post("/api/orders", json=_make_create_payload()).json()
    client.post(f"/api/orders/{created['id']}/confirm")
    r = client.put(
        f"/api/orders/{created['id']}",
        json={"payer_name": "Changed"},
    )
    assert r.status_code == 422
    assert "payer_name" in r.text


def test_update_active_allows_notes_but_paid_amount_requires_ledger(client):
    created = client.post("/api/orders", json=_make_create_payload()).json()
    path = f"/api/orders/{created['id']}"
    client.post(path + "/confirm")
    denied = client.put(path, json={"notes": "not saved", "paid_amount": "1.00"})
    assert denied.status_code == 422
    assert "收款/退款流水" in denied.json()["detail"]
    assert client.get(path).json()["notes"] == created["notes"]
    r = client.put(path, json={"notes": "after confirm", "paid_amount": created["paid_amount"]})
    assert r.status_code == 200
    assert r.json()["notes"] == "after confirm"
    assert r.json()["paid_amount"] == created["paid_amount"]


def test_invoice_fields_round_trip_on_create_and_active_update(client):
    """V1.1 发票拆分：抬头 / 税号 / 接收邮箱 三个字段独立持久化，
    在 active 状态下都允许编辑（运营经常事后补 / 改这些信息）。
    """
    payload = _make_create_payload()
    payload.update(
        {
            "invoice_required": True,
            "invoice_title": "东莞农村商业银行股份有限公司",
            "invoice_tax_no": "914419007829859746",
            "invoice_recipient_email": "ar@example.com",
        }
    )
    created = client.post("/api/orders", json=payload).json()
    assert created["invoice_required"] is True
    assert created["invoice_title"] == "东莞农村商业银行股份有限公司"
    assert created["invoice_tax_no"] == "914419007829859746"
    assert created["invoice_recipient_email"] == "ar@example.com"

    # confirm → active, then edit invoice fields
    client.post(f"/api/orders/{created['id']}/confirm")
    r = client.put(
        f"/api/orders/{created['id']}",
        json={
            "invoice_title": "新抬头",
            "invoice_tax_no": "91440100MA5XXXXXX0",
            "invoice_recipient_email": "finance@example.com",
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["invoice_title"] == "新抬头"
    assert body["invoice_tax_no"] == "91440100MA5XXXXXX0"
    assert body["invoice_recipient_email"] == "finance@example.com"


def test_create_order_round_trips_subscription_pricing_fields(client):
    payload = _make_create_payload()
    payload["items"][0].update(
        {
            "subscription_term": "half_year",
            "delivery_method": "zto_mf",
            "term_start_month": "2026-01",
            "unit_price": "195",
            "subtotal": "390",
            "total_quantity": 2,
        }
    )

    r = client.post("/api/orders", json=payload)

    assert r.status_code == 201, r.text
    item = r.json()["items"][0]
    assert item["subscription_term"] == "half_year"
    assert item["delivery_method"] == "zto_mf"
    assert item["term_start_month"] == "2026-01"
    assert item["unit_price"] == "195.00"
    assert item["subtotal"] == "390.00"


def test_create_order_recalculates_non_custom_subscription_package_fields(client):
    payload = _make_create_payload()
    payload["items"][0].update(
        {
            "subscription_term": "half_year",
            "delivery_method": "zto_mf",
            "term_start_month": "2026-01",
            "coverage_start_date": "2020-01-01",
            "coverage_end_date": "2020-01-02",
            "total_quantity": 2,
            "unit_price": "1",
            "subtotal": "2",
        }
    )

    r = client.post("/api/orders", json=payload)

    assert r.status_code == 201, r.text
    item = r.json()["items"][0]
    assert item["coverage_start_date"] == "2026-01-05"
    assert item["coverage_end_date"] == "2026-06-29"
    assert item["unit_price"] == "195.00"
    assert item["subtotal"] == "390.00"


def test_create_order_rejects_invalid_subscription_term_start_month(client):
    payload = _make_create_payload()
    payload["items"][0].update({"term_start_month": "2026-13"})

    r = client.post("/api/orders", json=payload)

    assert r.status_code == 422
    assert "term_start_month" in r.text


def test_update_order_not_found_returns_404(client):
    r = client.put("/api/orders/99999", json={"notes": "x"})
    assert r.status_code == 404


@pytest.mark.parametrize("role", [UserRole.admin, UserRole.operator])
def test_update_active_items_creates_new_allocation_and_records_event(client, role):
    app.dependency_overrides[get_current_user] = lambda: User(id=1, role=role)
    created = client.post("/api/orders", json=_make_create_payload()).json()
    confirmed = client.post(f"/api/orders/{created['id']}/confirm").json()
    item = confirmed["items"][0]

    r = client.put(
        f"/api/orders/{created['id']}/items",
        json={
            "effective_from_issue": 2660,
            "change_reason": "customer moved",
            "items": [
                {
                    "id": item["id"],
                    "fulfillment_type": item["fulfillment_type"],
                    "billing_type": item["billing_type"],
                    "coverage_start_date": item["coverage_start_date"],
                    "coverage_end_date": item["coverage_end_date"],
                    "total_quantity": item["total_quantity"],
                    "unit_price": item["unit_price"],
                    "subtotal": item["subtotal"],
                    "targets": [
                        {
                            "recipient_name": "新收件人",
                            "recipient_address": "上海市浦东新区",
                            "quantity": item["total_quantity"],
                        }
                    ],
                }
            ],
        },
    )
    assert r.status_code == 200, r.text
    updated_item = r.json()["items"][0]
    assert len(updated_item["allocations"]) == 2
    latest_alloc = max(updated_item["allocations"], key=lambda alloc: alloc["version_no"])
    assert latest_alloc["effective_from_issue"] == 2660
    assert latest_alloc["targets"][0]["recipient_name"] == "新收件人"

    events = client.get(f"/api/orders/{created['id']}/events").json()
    assert "item_modified" in [event["event_type"] for event in events]


def test_update_active_items_twice_creates_v3_allocation(client):
    """Consecutive edits: v1 → v2 → v3, each with correct effective boundaries."""
    created = client.post("/api/orders", json=_make_create_payload()).json()
    confirmed = client.post(f"/api/orders/{created['id']}/confirm").json()
    item = confirmed["items"][0]

    def _item_payload(item_id, recipient_name, addr, qty):
        return {
            "id": item_id,
            "fulfillment_type": item["fulfillment_type"],
            "billing_type": item["billing_type"],
            "coverage_start_date": item["coverage_start_date"],
            "coverage_end_date": item["coverage_end_date"],
            "total_quantity": qty,
            "unit_price": item["unit_price"],
            "subtotal": item["subtotal"],
            "targets": [
                {"recipient_name": recipient_name, "recipient_address": addr, "quantity": qty}
            ],
        }

    # First edit: v1 → v2
    r1 = client.put(
        f"/api/orders/{created['id']}/items",
        json={
            "effective_from_issue": 2660,
            "change_reason": "第一次换地址",
            "items": [_item_payload(item["id"], "李四", "上海市", item["total_quantity"])],
        },
    )
    assert r1.status_code == 200
    item_after_v2 = r1.json()["items"][0]
    assert len(item_after_v2["allocations"]) == 2

    # Second edit: v2 → v3
    r2 = client.put(
        f"/api/orders/{created['id']}/items",
        json={
            "effective_from_issue": 2670,
            "change_reason": "第二次换地址",
            "items": [_item_payload(item["id"], "王五", "广州市", item["total_quantity"])],
        },
    )
    assert r2.status_code == 200
    item_after_v3 = r2.json()["items"][0]
    allocs = sorted(item_after_v3["allocations"], key=lambda a: a["version_no"])
    assert len(allocs) == 3

    # v1: closed at 2659
    assert allocs[0]["version_no"] == 1
    assert allocs[0]["effective_until_issue"] == 2659

    # v2: closed at 2669
    assert allocs[1]["version_no"] == 2
    assert allocs[1]["effective_from_issue"] == 2660
    assert allocs[1]["effective_until_issue"] == 2669

    # v3: open (current)
    assert allocs[2]["version_no"] == 3
    assert allocs[2]["effective_from_issue"] == 2670
    assert allocs[2]["effective_until_issue"] is None
    assert allocs[2]["targets"][0]["recipient_name"] == "王五"


def test_update_active_items_field_only_no_new_allocation(client):
    """Changing item-level fields (e.g. notes, unit_price) without
    changing targets should NOT create a new allocation version."""
    created = client.post("/api/orders", json=_make_create_payload()).json()
    confirmed = client.post(f"/api/orders/{created['id']}/confirm").json()
    item = confirmed["items"][0]
    alloc_before = item["allocations"]

    # Same targets, different notes and unit_price
    r = client.put(
        f"/api/orders/{created['id']}/items",
        json={
            "effective_from_issue": 2660,
            "items": [
                {
                    "id": item["id"],
                    "fulfillment_type": item["fulfillment_type"],
                    "billing_type": item["billing_type"],
                    "coverage_start_date": item["coverage_start_date"],
                    "coverage_end_date": item["coverage_end_date"],
                    "total_quantity": item["total_quantity"],
                    "unit_price": "999.00",
                    "subtotal": "999.00",
                    "notes": "价格调整",
                    "targets": [
                        {
                            "recipient_name": t["recipient_name"],
                            "recipient_address": t["recipient_address"],
                            "quantity": t["quantity"],
                        }
                        for t in alloc_before[0]["targets"]
                    ],
                }
            ],
        },
    )
    assert r.status_code == 200
    updated_item = r.json()["items"][0]
    # Still only 1 allocation — no version bump
    assert len(updated_item["allocations"]) == len(alloc_before)
    assert updated_item["allocations"][0]["version_no"] == 1
    # But the item fields DID change
    assert updated_item["unit_price"] == "999.00"
    assert updated_item["notes"] == "价格调整"

    # Event should still be logged (item_modified with field_diff)
    events = client.get(f"/api/orders/{created['id']}/events").json()
    mod_events = [e for e in events if e["event_type"] == "item_modified"]
    assert len(mod_events) == 1
    assert mod_events[0]["payload_json"]["targets_changed"] is False
    assert "unit_price" in mod_events[0]["payload_json"]["field_diff"]


def test_update_items_accepts_draft_order(client):
    created = client.post("/api/orders", json=_make_create_payload()).json()
    r = client.put(
        f"/api/orders/{created['id']}/items",
        json={
            "effective_from_issue": 2660,
            "items": [
                {
                    "fulfillment_type": "subscription",
                    "total_quantity": 1,
                    "unit_price": "0",
                    "subtotal": "0",
                    "targets": [
                        {
                            "recipient_name": "X",
                            "recipient_address": "Y",
                            "quantity": 1,
                        }
                    ],
                }
            ],
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "draft"


# ---------------------------------------------------------------------------
# POST /api/orders/{id}/void
# ---------------------------------------------------------------------------


def test_void_order_transitions_to_void(client):
    created = client.post("/api/orders", json=_make_create_payload()).json()
    client.post(f"/api/orders/{created['id']}/confirm")
    r = client.post(
        f"/api/orders/{created['id']}/void",
        json={"reason": "customer cancelled"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "void"


def test_void_order_requires_reason(client):
    created = client.post("/api/orders", json=_make_create_payload()).json()
    r = client.post(
        f"/api/orders/{created['id']}/void", json={"reason": ""}
    )
    assert r.status_code == 422


def test_void_order_already_void_returns_409(client):
    created = client.post("/api/orders", json=_make_create_payload()).json()
    client.post(f"/api/orders/{created['id']}/void", json={"reason": "x"})
    r = client.post(
        f"/api/orders/{created['id']}/void", json={"reason": "again"}
    )
    assert r.status_code == 409


# ---------------------------------------------------------------------------
# GET /api/orders (list)
# ---------------------------------------------------------------------------


def test_list_orders_returns_rows_and_total(client):
    client.post("/api/orders", json=_make_create_payload(payer_name="A"))
    client.post("/api/orders", json=_make_create_payload(payer_name="B"))
    r = client.get("/api/orders")
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 2
    assert len(body["rows"]) == 2
    payers = {row["payer_name"] for row in body["rows"]}
    assert payers == {"A", "B"}
    assert all("fulfilled_count" in row for row in body["rows"])


def test_list_orders_filters_by_status(client):
    a = client.post("/api/orders", json=_make_create_payload(payer_name="Active")).json()
    client.post("/api/orders", json=_make_create_payload(payer_name="StillDraft"))
    client.post(f"/api/orders/{a['id']}/confirm")

    r = client.get("/api/orders?status=active")
    body = r.json()
    assert body["total"] == 1
    assert body["rows"][0]["payer_name"] == "Active"


def test_list_orders_filters_by_payer_name_like(client):
    client.post("/api/orders", json=_make_create_payload(payer_name="李四"))
    client.post("/api/orders", json=_make_create_payload(payer_name="张三"))
    r = client.get("/api/orders?payer_name_like=李")
    body = r.json()
    assert body["total"] == 1
    assert body["rows"][0]["payer_name"] == "李四"


def test_list_orders_search_matches_payer_name(client):
    client.post("/api/orders", json=_make_create_payload(payer_name="宋女士"))
    client.post("/api/orders", json=_make_create_payload(payer_name="张先生"))
    r = client.get("/api/orders?search=宋女士")
    body = r.json()
    assert body["total"] == 1
    assert body["rows"][0]["payer_name"] == "宋女士"


def test_list_orders_needs_attention_includes_outstanding_orders(client):
    client.post("/api/orders", json=_make_create_payload(payer_name="待收款客户"))
    paid_payload = _make_create_payload(payer_name="已付清客户")
    paid_payload["paid_amount"] = "180"
    client.post("/api/orders", json=paid_payload)

    r = client.get("/api/orders?needs_attention=true")
    body = r.json()
    assert body["total"] == 1
    assert body["rows"][0]["payer_name"] == "待收款客户"


def test_list_orders_pagination(client):
    for i in range(3):
        client.post("/api/orders", json=_make_create_payload(payer_name=f"P{i}"))
    r = client.get("/api/orders?limit=2&skip=0")
    body = r.json()
    assert body["total"] == 3
    assert len(body["rows"]) == 2


def test_order_view_counts_returns_all_tabs_in_one_response(client):
    active = client.post("/api/orders", json=_make_create_payload(payer_name="Active")).json()
    client.post("/api/orders", json=_make_create_payload(payer_name="Draft"))
    voided = client.post("/api/orders", json=_make_create_payload(payer_name="Void")).json()
    client.post(f"/api/orders/{active['id']}/confirm")
    client.post(f"/api/orders/{voided['id']}/void", json={"reason": "test"})

    r = client.get("/api/orders/view-counts")

    assert r.status_code == 200, r.text
    server_timing = r.headers["server-timing"]
    assert server_timing.startswith("db;dur=")
    assert 'desc="' in server_timing
    assert "queries\", app;dur=" in server_timing
    assert r.json() == {
        "all": 3,
        "active": 1,
        "pending_confirmation": 0,
        "draft": 1,
        "attention": 2,  # 作废单停止追款，只剩生效单和草稿存在未付余额
        "void": 1,
    }

    combined = client.get("/api/orders", params={"include_view_counts": "true"})
    assert combined.status_code == 200, combined.text
    assert combined.json()["view_counts"] == r.json()
    assert combined.json()["total"] == 3


def test_order_portal_summary_uses_one_select(client):
    client.post(
        "/api/orders",
        json={**_make_create_payload(payer_name="平台单"), "source_platform": "小程序"},
    )
    pending = client.post(
        "/api/orders",
        json={**_make_create_payload(payer_name="待确认"), "source_platform": "抖音"},
    ).json()
    client.post(f"/api/orders/{pending['id']}/confirm")

    statements: list[str] = []

    def capture_sql(_conn, _cursor, statement, _params, _context, _many):
        statements.append(statement)

    event.listen(client.db_engine, "before_cursor_execute", capture_sql)
    try:
        response = client.get("/api/orders/portal-summary")
    finally:
        event.remove(client.db_engine, "before_cursor_execute", capture_sql)

    assert response.status_code == 200
    assert response.json()["total"] == 2
    assert {row["label"] for row in response.json()["channels"]} == {"小程序", "抖音"}
    assert sum(sql.lstrip().upper().startswith("SELECT") for sql in statements) == 1


def test_order_view_counts_applies_shared_search_filter(client):
    client.post("/api/orders", json=_make_create_payload(payer_name="目标客户"))
    client.post("/api/orders", json=_make_create_payload(payer_name="其他客户"))

    r = client.get("/api/orders/view-counts", params={"search": "目标"})

    assert r.status_code == 200, r.text
    assert r.json()["all"] == 1
    assert r.json()["draft"] == 1
    assert r.json()["attention"] == 1


# ---------------------------------------------------------------------------
# GET /api/orders/{id} (detail)
# ---------------------------------------------------------------------------


def test_get_order_detail_returns_nested_allocations_and_targets(client):
    created = client.post("/api/orders", json=_make_create_payload()).json()
    r = client.get(f"/api/orders/{created['id']}")
    assert r.status_code == 200
    body = r.json()
    assert len(body["items"]) == 1
    item = body["items"][0]
    assert len(item["allocations"]) == 1
    assert item["allocations"][0]["version_no"] == 1
    assert len(item["allocations"][0]["targets"]) == 2
    assert "progress" in item


def test_get_order_detail_not_found(client):
    r = client.get("/api/orders/99999")
    assert r.status_code == 404


# ---------------------------------------------------------------------------
# GET /api/orders/{id}/events
# ---------------------------------------------------------------------------


def test_list_events_after_full_lifecycle(client):
    created = client.post("/api/orders", json=_make_create_payload()).json()
    client.put(f"/api/orders/{created['id']}", json={"notes": "edited"})
    client.post(f"/api/orders/{created['id']}/confirm")
    client.post(
        f"/api/orders/{created['id']}/void", json={"reason": "done"}
    )

    r = client.get(f"/api/orders/{created['id']}/events")
    assert r.status_code == 200
    types = [e["event_type"] for e in r.json()]
    # newest-first ordering
    assert types[0] == "voided"
    assert "confirmed" in types
    assert "modified" in types
    assert "created" in types


def test_list_events_not_found_propagates_404(client):
    r = client.get("/api/orders/99999/events")
    assert r.status_code == 404


# ---------------------------------------------------------------------------
# GET /api/orders/{id}/fulfillment-progress
# ---------------------------------------------------------------------------


def test_get_progress_returns_per_item_summary(client):
    created = client.post("/api/orders", json=_make_create_payload()).json()
    client.post(f"/api/orders/{created['id']}/confirm")
    r = client.get(f"/api/orders/{created['id']}/fulfillment-progress")
    assert r.status_code == 200
    progress_list = r.json()
    assert len(progress_list) == 1
    p = progress_list[0]
    assert "expected_at_creation" in p
    assert "current_expected" in p
    assert "drift" in p
    assert p["synced_count"] == 0
    assert p["skipped_count"] == 0


def test_get_progress_not_found_404(client):
    r = client.get("/api/orders/99999/fulfillment-progress")
    assert r.status_code == 404


def test_pricing_preview_endpoint_returns_coverage_and_price(client):
    r = client.post(
        "/api/orders/pricing-preview",
        json={
            "subscription_term": "half_year",
            "delivery_method": "zto_mf",
            "term_start_month": "2026-01",
            "total_quantity": 2,
        },
    )

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["coverage_start_date"] == "2026-01-05"
    assert body["coverage_end_date"] == "2026-06-29"
    assert body["expected_issue_count"] == 2
    assert body["unit_price"] == "195"
    assert body["subtotal"] == "390"
    assert body["price_label"] == "ZTO-MF 快递半年套餐"


# ---------------------------------------------------------------------------
# DELETE /api/orders/{id}  +  POST /api/orders/bulk-delete
# ---------------------------------------------------------------------------


def _open_session():
    """Grab a live session on the same in-memory engine the app uses (via the
    active get_db override) — for inserting/inspecting rows directly in tests."""
    from app.database import get_db

    gen = app.dependency_overrides[get_db]()
    db = next(gen)
    return db, gen


def test_delete_draft_order_removes_it_and_cascades_children(client):
    oid = client.post("/api/orders", json=_make_create_payload()).json()["id"]
    # draft order has items — deletion must cascade them away
    r = client.delete(f"/api/orders/{oid}")
    assert r.status_code == 200, r.text
    assert r.json()["id"] == oid
    assert client.get(f"/api/orders/{oid}").status_code == 404

    db, _ = _open_session()
    from app.models import OrderItem

    assert db.query(OrderItem).filter(OrderItem.order_id == oid).count() == 0
    db.close()


def test_delete_void_order_succeeds(client):
    oid = client.post("/api/orders", json=_make_create_payload()).json()["id"]
    client.post(f"/api/orders/{oid}/confirm")
    client.post(f"/api/orders/{oid}/void", json={"reason": "测试"})
    assert client.get(f"/api/orders/{oid}").json()["status"] == "void"
    assert client.delete(f"/api/orders/{oid}").status_code == 200
    assert client.get(f"/api/orders/{oid}").status_code == 404


def test_delete_active_order_is_rejected_409(client):
    oid = client.post("/api/orders", json=_make_create_payload()).json()["id"]
    client.post(f"/api/orders/{oid}/confirm")
    assert client.get(f"/api/orders/{oid}").json()["status"] == "active"
    r = client.delete(f"/api/orders/{oid}")
    assert r.status_code == 409, r.text
    assert "作废" in r.json()["detail"]
    # still there
    assert client.get(f"/api/orders/{oid}").status_code == 200


def test_delete_missing_order_returns_404(client):
    assert client.delete("/api/orders/999999").status_code == 404


def test_delete_order_with_shipping_details_is_rejected_409(client):
    oid = client.post("/api/orders", json=_make_create_payload()).json()["id"]
    client.post(f"/api/orders/{oid}/confirm")
    client.post(f"/api/orders/{oid}/void", json={"reason": "测试"})

    # attach a shipping detail to this order directly
    db, _ = _open_session()
    from app.models import ShippingDetail

    db.add(
        ShippingDetail(
            issue_number=2625,
            sheet_name="测试",
            channel="渠道订阅",
            name="测试明细",
            quantity=1,
            order_id=oid,
        )
    )
    db.commit()
    db.close()

    r = client.delete(f"/api/orders/{oid}")
    assert r.status_code == 409, r.text
    assert "发货明细" in r.json()["detail"]
    assert client.get(f"/api/orders/{oid}").status_code == 200


def test_bulk_delete_partial_success(client):
    d1 = client.post("/api/orders", json=_make_create_payload()).json()["id"]  # draft → deletable
    a1 = client.post("/api/orders", json=_make_create_payload()).json()["id"]
    client.post(f"/api/orders/{a1}/confirm")  # active → not deletable

    res = client.post("/api/orders/bulk-delete", json={"order_ids": [d1, a1]})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["succeeded"] == [d1]
    assert len(body["failed"]) == 1
    assert body["failed"][0]["order_id"] == a1
    # draft gone, active survives
    assert client.get(f"/api/orders/{d1}").status_code == 404
    assert client.get(f"/api/orders/{a1}").status_code == 200


def test_delete_order_writes_operation_log(client):
    oid = client.post("/api/orders", json=_make_create_payload()).json()["id"]
    client.delete(f"/api/orders/{oid}")

    db, _ = _open_session()
    from app.models.operation_log import OperationLog

    log = (
        db.query(OperationLog)
        .filter(OperationLog.table_name == "orders", OperationLog.action == "delete_order")
        .first()
    )
    assert log is not None
    assert log.record_id == oid
    db.close()


@pytest.mark.parametrize("platform, expected", [
    ("CBJ小程序", "press"), ("微信小程序", "press"), ("CBJ+", "press"),
    ("淘宝发行部", "media"), ("有赞", "media"), (None, "media"),
])
def test_order_entity_shared_with_invoice_workbench(client, platform, expected):
    payload = dict(_make_create_payload(), source_platform=platform, invoice_required=True)
    order = client.post("/api/orders", json=payload).json()
    assert order["entity_code"] == expected
    assert not order["entity_confirmed"]
    assert client.post(f"/api/orders/{order['id']}/confirm").status_code == 200
    assert client.get("/api/orders").json()["rows"][0]["entity_code"] == expected
    workbench = client.get("/api/invoices/orders", params={"entity_code": expected}).json()
    assert workbench["rows"][0]["entity_code"] == expected
    assert workbench["pending_count"] == 1
    assert client.get("/api/invoices/orders?entity_code=pending").json()["pending_count"] == 0


def test_corporate_order_confirmation_and_audited_correction(client):
    payload = dict(_make_create_payload(), source_platform="CBJ+", payment_method="corporate_transfer",
                   invoice_required=True)
    assert client.post("/api/orders", json={**payload, "paid_amount": 5}).status_code == 422
    order = client.post("/api/orders", json=payload).json()
    assert order["entity_code"] is None
    assert client.get("/api/orders?entity_code=pending&include_view_counts=true").json()["total"] == 1
    assert client.get("/api/orders?entity_code=media").json()["total"] == 0
    path = f"/api/orders/{order['id']}"
    client.post(path + "/confirm")
    invoice = {"order_id": order["id"], "amount": 30}
    assert client.post("/api/invoices", json=invoice).status_code == 422
    assert client.post(path + "/payments", json={"amount": 5}).status_code == 422
    old = {"entity_code": "press", "expected_code": None, "expected_confirmed": False}
    assert client.put(path + "/entity", json=old).status_code == 200
    assert client.put(path + "/entity", json=old).status_code == 409
    assert client.post("/api/invoices", json=invoice).status_code == 201
    change = {"entity_code": "media", "expected_code": "press", "expected_confirmed": True}
    assert client.put(path + "/entity", json=change).status_code == 422
    assert client.get(path).json()["entity_code"] == "press"
    corrected = client.put(path + "/entity", json=dict(change, reason="客户确认开票要求")).json()
    assert corrected["entity_code"] == "media"
    assert client.post(path + "/payments", json={"amount": 5}).status_code == 200
    assert client.get("/api/invoices/orders?entity_code=media").json()["rows"][0]["order_id"] == order["id"]
    from app.models import OrderEvent
    from sqlalchemy.orm import Session
    with Session(client.db_engine) as db:
        changes = [e.payload_json for e in db.query(OrderEvent).all() if e.payload_json.get("reason")]
    assert changes[-1]["reason"] == "客户确认开票要求"
    assert changes[-1]["diff"]["entity_code"] == {"from": "press", "to": "media"}


def test_auto_entity_changes_only_before_financial_activity(client):
    order = client.post("/api/orders", json=_make_create_payload()).json()
    path = f"/api/orders/{order['id']}"
    assert client.put(path, json={"source_platform": "CBJ+"}).json()["entity_code"] == "press"
    client.post(path + "/confirm")
    assert client.post(path + "/payments", json={"amount": 10}).status_code == 200
    assert client.put(path, json={"source_platform": "淘宝", "source_store": None}).status_code == 409
    assert client.get(path).json()["entity_code"] == "press"


def test_draft_entity_uses_balance_before_edit(client):
    draft = client.post("/api/orders", json=_make_create_payload()).json()
    path = f"/api/orders/{draft['id']}"
    paid = client.put(path, json={"source_platform": "CBJ+", "paid_amount": 100})
    assert paid.status_code == 200 and paid.json()["entity_code"] == "press"
    rejected = client.put(path, json={"source_platform": "淘宝", "source_store": None, "paid_amount": 0})
    assert rejected.status_code == 409
    unchanged = client.get(path).json()
    assert unchanged["entity_code"] == "press"
    assert float(unchanged["paid_amount"]) == 100
