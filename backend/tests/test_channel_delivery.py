"""合成刊期验证渠道采用、历史实寄、实物退报与成都调整。"""
from datetime import date, datetime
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
    ChannelDeliveryEvent, ChannelDemand, ChannelDemandAdoption, ChannelDemandLine, Issue, IssueStatus,
    OperationLog, Partner, ReportEntry, ReportSourceDocument, ReportSourceItem, ShippingDetail,
    ShippingDetailSourceType, User, UserRole,
)
from app.services import channel_delivery_service as service
from app.services.shipping_plan import shipping_plan_total


@pytest.fixture
def env():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, autoflush=False)()
    user = User(username="synthetic", password_hash="unused", role=UserRole.admin)
    issue = Issue(issue_number=2901, publish_date=date(2026, 1, 5), status=IssueStatus.confirmed)
    partner = Partner(name="合成渠道")
    db.add_all([user, issue, partner])
    db.flush()
    doc = ChannelDemand(partner_id=partner.id, display_name="合成渠道", document_type="order", cycle="month",
                        received_date=issue.publish_date, category="chengdu", status="confirmed",
                        transport="zto", recipient_name="合成收件", recipient_address="合成地址", recipient_phone="000",
                        created_by=user.id)
    line = ChannelDemandLine(issue_number=issue.issue_number, publish_date=issue.publish_date,
                             sub_category="成都杂志铺", quantity=100, review_status="confirmed")
    doc.lines = [line]
    db.add(doc)
    db.flush()
    db.add(ChannelDemandAdoption(issue_number=issue.issue_number, category="chengdu", sub_category=line.sub_category,
        quantity=100, adopted_by=user.id, fingerprint="f" * 64, apply_token="d" * 64, source_snapshot=[
            dict(demand_id=doc.id, line_id=line.id, quantity=100, partner_id=partner.id, display_name=doc.display_name)
        ]))
    for category, sub, value in [("chengdu", line.sub_category, 100), ("retail", "东部", 1000),
                                 ("postal", "本市", 900), ("guangzhou", "订阅", 5)]:
        db.add(ReportEntry(issue_id=issue.id, category=category, sub_category=sub, value=value))
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: user
    try:
        yield TestClient(app), db, issue, user
    finally:
        app.dependency_overrides.clear()
        db.close()
        engine.dispose()


def url(issue):
    return f"/api/issues/{issue.id}/channel-delivery"


def row(env, category):
    client, _, issue, _ = env
    response = client.get(url(issue))
    assert response.status_code == 200, response.text
    return next(r for r in response.json()["rows"] if r["category"] == category)


def request_for(env, category, action, **kwargs):
    return {"row_key": row(env, category)["row_key"], "action": action, "event_date": "2026-02-10",
            "reason": "合成记录核验", **kwargs}


def preview(env, body):
    client, _, issue, _ = env
    return client.post(url(issue) + "/preview", json=body)


def apply(env, body):
    client, _, issue, _ = env
    response = preview(env, body)
    assert response.status_code == 200, response.text
    payload = dict(request=body, token=response.json()["token"])
    result = client.post(url(issue) + "/apply", json=payload)
    assert result.status_code == 200, result.text
    assert client.post(url(issue) + "/apply", json=payload).json() == result.json()
    return result.json()["event_id"]


def test_delivery_return_and_negative_quantity_are_independent_of_cash(env):
    _, db, _, _ = env
    assert row(env, "retail")["delivered_quantity"] is None
    apply(env, request_for(env, "retail", "deliver", quantity=1000, reference="交付1"))
    request = request_for(env, "retail", "return", quantity=300, reference="退报1")
    first = apply(env, request)
    retail = row(env, "retail")
    assert (retail["delivered_quantity"], retail["return_quantity"], retail["settlement_quantity"]) == (1000, 300, 700)
    assert preview(env, request).status_code == 409
    apply(env, request_for(env, "retail", "return", quantity=800, reference="退报2"))
    assert row(env, "retail")["settlement_quantity"] == -100
    apply(env, request_for(env, "retail", "void", related_id=first))
    assert row(env, "retail")["settlement_quantity"] == 200
    assert db.query(OperationLog).filter_by(table_name="channel_delivery_events").count() == 4
    assert preview(env, request_for(env, "postal", "return", quantity=1, reference="退报")).status_code == 409
    assert preview(env, request_for(env, "guangzhou", "deliver", quantity=5, reference="直接交付")).status_code == 409


def test_settlement_quantity_separate_from_delivery_and_returns(env):
    apply(env, request_for(env, "postal", "deliver", quantity=800, reference="实交"))
    event = apply(env, request_for(env, "postal", "settlement", quantity=780, reference="凭证1"))
    postal = row(env, "postal")
    assert (postal["quantity"], postal["delivered_quantity"], postal["settlement_quantity"]) == (900, 800, 780)
    for category in ("postal", "retail", "chengdu"):
        duplicate = request_for(env, category, "settlement", quantity=100, reference="凭证2")
        assert preview(env, duplicate).status_code == 409
    apply(env, request_for(env, "postal", "void", related_id=event))
    assert row(env, "postal")["settlement_quantity"] is None
    apply(env, request_for(env, "guangzhou", "settlement", quantity=-5, reference="跨期追减"))
    assert row(env, "guangzhou")["settlement_quantity"] == -5
    assert preview(env, request_for(env, "retail", "return", quantity=-1, reference="错误")).status_code == 422


def test_dispatch_links_active_plan_and_preserves_print_and_legacy_adjustments(env):
    _, db, issue, _ = env
    applied = apply(env, request_for(env, "chengdu", "dispatch"))
    detail = db.query(ShippingDetail).one()
    assert shipping_plan_total(db, issue.issue_number) == 100
    assert row(env, "chengdu")["delivered_quantity"] == 0
    assert preview(env, request_for(env, "chengdu", "dispatch")).status_code == 409
    detail.shipped_at = datetime(2026, 1, 7)
    detail.shipped_quantity = 95
    db.commit()
    assert row(env, "chengdu")["delivered_quantity"] == 95
    apply(env, request_for(env, "chengdu", "void", related_id=applied))
    assert shipping_plan_total(db, issue.issue_number) == 100
    assert preview(env, request_for(env, "chengdu", "dispatch")).status_code == 409
    apply(env, request_for(env, "chengdu", "link", shipping_detail_id=detail.id))
    assert row(env, "chengdu")["shipping_detail_ids"] == [detail.id]
    extra = apply(env, request_for(env, "chengdu", "billable_addition", quantity=10, reference="计费"))
    apply(env, request_for(env, "chengdu", "replacement", quantity=9, reference="补损"))
    apply(env, request_for(env, "chengdu", "reduction", quantity=7, reference="冲减"))
    apply(env, request_for(env, "chengdu", "supplement", quantity=8, related_id=extra, reference="运单"))
    assert preview(env, request_for(env, "chengdu", "supplement", quantity=3,
                                    related_id=extra, reference="运单2")).status_code == 409
    assert preview(env, request_for(env, "chengdu", "void", related_id=extra)).status_code == 409
    cd = row(env, "chengdu")
    assert (cd["settlement_quantity"], cd["supplement_quantity"], cd["supplement_shipped_quantity"]) == (103, 19, 8)
    for status in ("active", "superseded"):
        source = ReportSourceDocument(channel="chengdu", document_type="adjustment", original_filename="s.png",
                                      display_name="原调整", stored_path="unused", size=1, sha256=status.ljust(64, "0"))
        db.add(source)
        db.flush()
        db.add(ReportSourceItem(document_id=source.id, issue_number=issue.issue_number, category="chengdu",
                                sub_category="成都杂志铺", item_kind="adjustment", source_status="confirmed",
                                source_action="postpress_addition", effect_status=status, shipping_delta=4,
                                settlement_delta=4, shipped_quantity=2))
    db.commit()
    cd = row(env, "chengdu")
    assert (cd["settlement_quantity"], cd["supplement_quantity"], cd["supplement_shipped_quantity"]) == (107, 23, 10)
    assert shipping_plan_total(db, issue.issue_number) == db.query(ReportEntry).filter_by(category="chengdu").one().value == 100


def test_previews_recheck_inputs_and_candidate_eligibility(env):
    client, db, issue, _ = env
    request = request_for(env, "chengdu", "dispatch")
    token = preview(env, request).json()["token"]
    for source in (ShippingDetailSourceType.order_generated, ShippingDetailSourceType.complaint_makeup,
                   ShippingDetailSourceType.manual):
        db.add(ShippingDetail(issue_number=issue.issue_number, quantity=5, sheet_name="ZTO-MF",
                              name="合成收件", channel="渠道订阅", source_type=source))
    db.commit()
    assert client.post(url(issue) + "/apply", json={"request": request, "token": token}).status_code == 409
    candidates = client.get(url(issue)).json()["candidates"]
    assert len(candidates) == 1
    detail_id = candidates[0]["id"]
    link = request_for(env, "guangzhou", "link", shipping_detail_id=detail_id)
    stale_link = preview(env, link).json()["token"]
    db.get(ShippingDetail, detail_id).address = "更正合成地址"
    db.commit()
    assert client.post(url(issue) + "/apply", json={"request": link, "token": stale_link}).status_code == 409
    apply(env, request_for(env, "guangzhou", "link", shipping_detail_id=detail_id))
    for detail in db.query(ShippingDetail).all():
        assert preview(env, request_for(env, "chengdu", "link", shipping_detail_id=detail.id)).status_code == 409
    assert db.query(ChannelDeliveryEvent).count() == 1


def test_legacy_chengdu_alias_includes_only_confirmed_adjustments_and_correct_company(env):
    _, db, issue, _ = env
    db.query(ChannelDemandAdoption).delete()
    entry = db.query(ReportEntry).filter_by(category="chengdu").one()
    entry.category, entry.sub_category = "other", "杂志铺"
    source = ReportSourceDocument(channel="chengdu", document_type="adjustment", original_filename="s.png",
                                  display_name="原调整", stored_path="unused", size=1, sha256="f" * 64)
    detail = ShippingDetail(issue_number=issue.issue_number, quantity=100, sheet_name="ZTO-MF",
                            name="合成收件", channel="渠道订阅", company="广州日报")
    db.add_all([source, detail])
    db.flush()
    db.add(ReportSourceItem(document_id=source.id, issue_number=issue.issue_number, category="chengdu",
                            sub_category="成都杂志铺", item_kind="adjustment", source_status="confirmed",
                            source_action="reduction", settlement_delta=-4))
    db.commit()
    assert row(env, "chengdu")["settlement_quantity"] == 96
    assert preview(env, request_for(env, "chengdu", "dispatch")).status_code == 409
    link = request_for(env, "chengdu", "link", shipping_detail_id=detail.id)
    assert preview(env, link).status_code == 409
    detail.company = "成都杂志铺"
    db.commit()
    apply(env, link)
    assert row(env, "chengdu")["planned_quantity"] == 100


def test_guangzhou_combined_shipment_is_counted_once_and_rechecked(env):
    from app.services.circulation_service import get_circulation

    client, db, issue, _ = env
    detail = ShippingDetail(issue_number=issue.issue_number, quantity=35, sheet_name="ZTO-MF",
                            name="合成渠道", channel="渠道订阅", company="广州日报",
                            shipped_at=datetime(2026, 1, 8), shipped_quantity=34)
    db.add_all([detail, ReportEntry(issue_id=issue.id, category="guangzhou", sub_category="零售", value=30)])
    db.commit()
    link = request_for(env, "guangzhou", "link", shipping_detail_id=detail.id)
    assert preview(env, link).status_code == 409
    detail.shipped_quantity = 35
    db.commit()
    check = preview(env, link).json()
    assert "订阅 5 份" in check["impact"] and "零售 30 份" in check["impact"]
    detail.tracking_no = "合成运单"
    db.commit()
    assert client.post(url(issue) + "/apply", json={"request": link, "token": check["token"]}).status_code == 409
    apply(env, link)
    assert db.query(ChannelDeliveryEvent).filter_by(shipping_detail_id=detail.id).count() == 1
    assert preview(env, link).status_code == 409
    dashboard = get_circulation(db, issue.id)
    assert dashboard.zto_shipped == dashboard.delivered == 35
    assert dashboard.retail_delivered == 30
    assert dashboard.planned == 1000 + 900 + 35
    retail = next(r for r in service.channel_delivery_rows(db, issue) if r.category == "guangzhou" and r.is_retail)
    assert retail.planned_quantity == retail.delivered_quantity == 30
    assert row(env, "guangzhou")["delivered_quantity"] == 5
    apply(env, dict(row_key=retail.row_key, action="return", event_date="2026-02-13",
                    reason="退报", reference="返回单", quantity=9))
    assert get_circulation(db, issue.id).retail_sales == 21

    detail.shipped_quantity = 20
    db.commit()
    dashboard = get_circulation(db, issue.id)
    assert dashboard.delivered == 20 and dashboard.retail_delivered == 0
    assert row(env, "guangzhou")["errors"]
    # 从第二分项也能整组撤销，旧明细继续按原实寄统计，恢复足额后仍需重新关联。
    remove = dict(row_key=retail.row_key, action="void", event_date="2026-02-14",
                  reason="重核分项", related_id=retail.events[0].id)
    assert "两项一并" in preview(env, remove).json()["impact"]
    apply(env, remove)
    assert db.query(ChannelDeliveryEvent).filter_by(shipping_detail_id=detail.id).count() == 0
    detail.shipped_quantity = 35
    db.commit()
    assert get_circulation(db, issue.id).retail_delivered == 0
    apply(env, link)
    assert get_circulation(db, issue.id).retail_sales == 21


def test_roles_locking_stale_previews_and_atomicity(env, monkeypatch):
    client, db, issue, user = env
    action = request_for(env, "postal", "deliver", quantity=890, reference="交接1")
    for role in (UserRole.operator, UserRole.viewer):
        user.role = role
        db.commit()
        assert client.get(url(issue)).json()["candidates"] == []
        assert preview(env, action).status_code == 403
        assert client.post(url(issue) + "/apply", json={"request": action, "token": "a" * 64}).status_code == 403
    user.role = UserRole.admin
    issue.status = IssueStatus.draft
    db.commit()
    assert preview(env, action).status_code == 409
    issue.status = IssueStatus.confirmed
    db.commit()
    token = preview(env, action).json()["token"]
    apply(env, request_for(env, "postal", "deliver", quantity=2, reference="交接2"))
    assert client.post(url(issue) + "/apply", json={"request": action, "token": token}).status_code == 409
    assert row(env, "postal")["delivered_quantity"] == 2

    def fail(*args, **kwargs):
        raise RuntimeError("审计故障")

    monkeypatch.setattr(service, "record_operation", fail)
    with pytest.raises(RuntimeError, match="审计故障"):
        apply(env, request_for(env, "chengdu", "dispatch"))
    assert db.query(ShippingDetail).count() == 0
    assert db.query(ChannelDeliveryEvent).count() == 1


def test_delivery_migration_roundtrip(monkeypatch):
    migration = ScriptDirectory(str(Path(__file__).parents[1] / "alembic")).get_revision("c36d1a2b3e01").module
    with create_engine("sqlite://").begin() as connection:
        monkeypatch.setattr(migration, "op", Operations(MigrationContext.configure(connection)))
        migration.upgrade()
        table = ChannelDeliveryEvent.__table__
        assert set(table.columns.keys()) == {c["name"] for c in inspect(connection).get_columns(table.name)}
        assert {k["column_names"][0] for k in inspect(connection).get_unique_constraints(table.name)} == {
            "shipping_detail_id", "token",
        }
        migration.downgrade()
        assert not inspect(connection).has_table(table.name)
        migration.upgrade()
        assert inspect(connection).has_table(table.name)
