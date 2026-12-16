"""订报转投 → 投递明细 汇入 + 历史导入「新值优先」单元测试。"""

import io
from datetime import date

import pytest
from fastapi import HTTPException
from openpyxl import Workbook
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.models import (
    Partner,
    PartnerType,
    PostalAddressChange,
    PostalDelivery,
    PostalDeliverySourceType,
    PublicationSchedule,
)
from app.services import attachment_service as att
from app.services import postal_delivery_service as delivery_svc
from app.services import subscription_generation_service as gen
from app.services import subscription_import_service as imp
from app.services import subscription_postal_sync_service as sync_svc
from app.services import subscription_service as bs

A_HEADERS = ["地区", "姓名", "联系电话", "省", "市", "区", "详细地址", "邮编", "年度",
             "产品名称", "起月日", "止月日", "份数", "金额", "渠道", "汇款名称", "汇款日期"]


@pytest.fixture(autouse=True)
def _isolate_uploads(tmp_path, monkeypatch):
    monkeypatch.setattr(att, "UPLOAD_ROOT", tmp_path / "uploads")


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    s = sessionmaker(autocommit=False, autoflush=False, bind=engine)()
    for n in ["北京集订分送", "安徽集订分送", "广东集订分送"]:
        s.add(Partner(name=n, partner_type=PartnerType.distribution))
    s.commit()
    try:
        yield s
    finally:
        s.close()


def _unit_id(db, name):
    return db.query(Partner.id).filter(Partner.name == name).scalar()


def _source_a(records):
    wb = Workbook(); ws = wb.active
    ws.append(A_HEADERS)
    for name, phone, addr in records:
        ws.append(["", name, phone, addr, "", "", "", "", "2026年", "中国经营报",
                   "0801", "1231", 1, 100, "中经报有赞", "高汇通", "20260316到账100"])
    bio = io.BytesIO(); wb.save(bio); return bio.getvalue()


def _activate_batch(db, records, year=2026, month=8):
    batch = bs.create_batch(db, {"year": year, "start_month": month, "make_date": None,
                                 "unit_price": None, "notes": None}, operator_id=None)
    v = imp.create_version(db, batch, [("A", "a.xlsx", _source_a(records))], operator_id=None)
    bs.activate_version(db, v.id, operator_id=1)
    return batch, v


# --- 投递单位映射 -----------------------------------------------------------

def test_resolve_distribution_unit_beijing_fallback(db):
    assert sync_svc.resolve_distribution_unit(db, "安徽省") == _unit_id(db, "安徽集订分送")
    assert sync_svc.resolve_distribution_unit(db, "广东省") == _unit_id(db, "广东集订分送")
    # 无专属单位的省 → 北京兜底
    for prov in ("上海市", "北京市", "四川省", "福建省"):
        assert sync_svc.resolve_distribution_unit(db, prov) == _unit_id(db, "北京集订分送")


# --- 汇入 -------------------------------------------------------------------

def test_activate_syncs_into_postal_delivery(db):
    batch, v = _activate_batch(db, [
        ("张三", "13800138000", "北京市朝阳区建国路1号"),
        ("李四", "13911112222", "广东省广州市天河区体育西路100号"),
    ])
    pds = db.query(PostalDelivery).filter(PostalDelivery.subscription_batch_id == batch.id).all()
    assert len(pds) == 2
    for p in pds:
        assert p.source_type == PostalDeliverySourceType.subscription_generated
        assert p.coverage_start_date.isoformat() == "2026-08-01"
        assert p.coverage_end_date.isoformat() == "2026-12-31"
        assert p.delivery_no.isdigit()
    # 北京兜底 vs 广东专属
    by_name = {p.recipient_name: p for p in pds}
    assert by_name["李四"].distribution_unit_id == _unit_id(db, "广东集订分送")
    assert by_name["张三"].distribution_unit_id == _unit_id(db, "北京集订分送")


def test_reactivate_replaces_no_duplicates(db):
    batch, _ = _activate_batch(db, [("张三", "13800138000", "北京市朝阳区建国路1号")])
    original = (
        db.query(PostalDelivery)
        .filter(PostalDelivery.subscription_batch_id == batch.id)
        .one()
    )
    original_id = original.id
    original_no = original.delivery_no
    # 重导新版并再激活
    v2 = imp.create_version(db, batch, [("A", "a2.xlsx", _source_a([
        ("张三", "13800138000", "北京市朝阳区建国路1号"),
        ("王五", "13712345678", "广东省深圳市南山区科技路5号"),
    ]))], operator_id=None)
    ver2 = bs.activate_version(db, v2.id, operator_id=1)
    assert ver2.postal_sync == {
        "created": 1,
        "updated": 1,
        "archived": 0,
        "replaced": 1,
        "skipped_sent": 0,
    }
    assert (
        db.query(PostalDelivery)
        .filter(PostalDelivery.subscription_batch_id == batch.id)
        .count()
        == 2
    )
    synced = db.query(PostalDelivery).filter(PostalDelivery.recipient_name == "张三").one()
    assert (synced.id, synced.delivery_no) == (original_id, original_no)


def test_delivery_no_sequences_after_existing(db):
    # 预置一条 2026 年编号 700 的历史记录
    db.add(PostalDelivery(year=2026, delivery_no="700", source_type=PostalDeliverySourceType.historical_import,
                          recipient_name="老王", recipient_address="北京市西城区", copies=1))
    db.commit()
    batch, _ = _activate_batch(db, [("张三", "13800138000", "北京市朝阳区建国路1号")])
    p = db.query(PostalDelivery).filter(PostalDelivery.subscription_batch_id == batch.id).first()
    assert int(p.delivery_no) == 701  # max(700)+1


def test_reactivate_archives_removed_delivery_and_preserves_ticket_link(db):
    """新版移除订户时保留旧投递记录，避免关联工单被 SET NULL。"""
    batch, _ = _activate_batch(db, [("张三", "13800138000", "北京市朝阳区建国路1号")])
    old = (
        db.query(PostalDelivery)
        .filter(PostalDelivery.subscription_batch_id == batch.id)
        .one()
    )
    ticket = PostalAddressChange(
        year=2026,
        external_order_no=f"2026-{old.delivery_no}",
        postal_delivery_id=old.id,
        new_address="北京市西城区新地址1号",
    )
    db.add(ticket)
    db.commit()

    v2 = imp.create_version(
        db,
        batch,
        [("A", "a2.xlsx", _source_a([
            ("赵六", "13500000000", "北京市海淀区中关村1号")
        ]))],
        operator_id=None,
    )
    ver2 = bs.activate_version(db, v2.id, operator_id=1)
    assert ver2.postal_sync["archived"] == 1

    db.expire_all()
    archived = db.get(PostalDelivery, old.id)
    assert archived is not None and archived.is_archived is True
    assert db.get(PostalAddressChange, ticket.id).postal_delivery_id == old.id

    active, total = delivery_svc.list_deliveries(db)
    assert total == 1
    assert [row.recipient_name for row in active] == ["赵六"]


@pytest.mark.parametrize("scope,from_issue", [("full_period", None), ("from_issue", 9812), ("manual_stop", None)])
def test_activated_list_does_not_restore_stopped_ledger_and_new_batch_is_independent(db, scope, from_issue):
    from app.schemas.order_source import DeliveryArrangementIn
    from app.services.order_source_arrangement_service import preview_links, save_links
    from app.services.order_source_service import candidates
    from test_order_sources import fee_source, link_request, subscription

    year = date.today().year + 1
    order, item, target = subscription(db, start=date(year, 1, 1), end=date(year, 12, 31))
    name, phone = target.recipient_name, target.recipient_phone
    batch, _ = _activate_batch(db, [
        (name, phone, "北京市朝阳区合成路1号"),
        ("合成正常订户", "00000000001", "北京市朝阳区合成路2号"),
    ], year=year, month=1)
    protected = db.query(PostalDelivery).filter_by(subscription_batch_id=batch.id, recipient_name=name).one()
    protected.order_id = order.id
    protected.order_item_id = item.id
    protected.fulfillment_target_id = target.id
    db.commit()
    if scope == "manual_stop":
        protected.coverage_end_date = date(year, 3, 10)
        db.commit()
    else:
        db.add_all([
            PublicationSchedule(year=year, issue_number=9811, publish_date=date(year, 1, 1)),
            PublicationSchedule(year=year, issue_number=9812, publish_date=date(year, 1, 12)),
        ])
        db.commit()
        source = fee_source(db)
        request = link_request(source, candidates(db, source.id)["rows"])
        request.allocations[0].delivery = DeliveryArrangementIn(
            scope=scope, effective_from_issue=from_issue, postal_confirmed=True,
        )
        request.allocations = preview_links(db, source.id, request)["allocations"]
        save_links(db, source.id, request, None)
        db.commit()
        assert protected.is_archived is (scope == "full_period")
        assert protected.coverage_end_date == (date(year, 12, 31) if scope == "full_period" else date(year, 1, 11))
    protected_state = (protected.id, protected.is_archived, protected.coverage_end_date, protected.recipient_address, protected.order_id)

    records = [(name, phone, "北京市朝阳区重传合成地址91号"), ("合成正常订户", "00000000001", "北京市朝阳区合成路22号")]
    new_version = imp.create_version(db, batch, [("A", "synthetic-reupload.xlsx", _source_a(records))], operator_id=None)
    result = bs.activate_version(db, new_version.id, operator_id=1).postal_sync
    assert result["updated"] == 1 and result["created"] == 0
    assert result["skipped_protected"] == 1 and "停投" in result["warnings"][0]
    assert (protected.id, protected.is_archived, protected.coverage_end_date, protected.recipient_address, protected.order_id) == protected_state
    normal = db.query(PostalDelivery).filter_by(subscription_batch_id=batch.id, recipient_name="合成正常订户").one()
    assert normal.recipient_address == "北京市朝阳区合成路22号"
    with pytest.raises(HTTPException) as conflict:
        gen.generate(db, batch)
    assert conflict.value.status_code == 409 and f"{year}-{protected.delivery_no}" in conflict.value.detail
    corrected = imp.create_version(db, batch, [("A", "corrected.xlsx", _source_a(records[1:]))], operator_id=None)
    bs.activate_version(db, corrected.id, operator_id=1)
    assert gen.generate(db, batch).version_id == corrected.id

    new_batch, _ = _activate_batch(db, [(name, phone, "北京市朝阳区复购合成地址3号")], year=year, month=2)
    independent = db.query(PostalDelivery).filter_by(subscription_batch_id=new_batch.id, recipient_name=name).one()
    assert independent.id != protected.id and independent.order_id is None and not independent.is_archived
    assert independent.coverage_end_date == date(year, 12, 31)
    assert gen.generate(db, new_batch).artifacts
    assert (protected.id, protected.is_archived, protected.coverage_end_date, protected.recipient_address, protected.order_id) == protected_state


def test_postal_stop_while_rendering_does_not_publish_partial_files(db, monkeypatch):
    from app.models import SubscriptionGenerationRun

    batch, _ = _activate_batch(db, [("合成订户", "00000000003", "北京市合成街3号")])
    original_store = att.store_file
    paths = []

    def stop_during_write(category, filename, content):
        path = original_store(category, filename, content)
        paths.append(att.resolve_path(path))
        if len(paths) == 1:
            db.query(PostalDelivery).update({PostalDelivery.slot_status: "pending_replacement"},
                                           synchronize_session=False)
        return path

    monkeypatch.setattr(att, "store_file", stop_during_write)
    with pytest.raises(HTTPException) as conflict:
        gen.generate(db, batch)
    assert conflict.value.status_code == 409
    assert paths and not any(path.exists() for path in paths)
    failed = db.query(SubscriptionGenerationRun).one()
    assert failed.status.value == "failed" and not failed.artifacts


# --- 历史导入「新值优先」 ---------------------------------------------------

def test_historical_import_applies_new_contact(db):
    from app.services import postal_delivery_import_service as him
    hdr = ["编号", "地区", "新姓名", "新电话", "新地址", "姓名", "联系电话", "省", "市", "区",
           "详细地址", "邮编", "年度", "产品名称", "起月日", "止月日", "份数", "金额", "渠道",
           "汇款名称", "汇款日期", "投递单位", "赠阅/关联", "备注"]
    wb = Workbook(); ws = wb.active
    ws.append(hdr)
    ws.append([680, "北京", "", "", "北京市海淀区中关村大街5号新址", "张三", "13800138000",
               "北京市", "北京市", "朝阳区", "朝阳区建国路1号", "100000", "2024年", "中国经营报",
               "0101", "1231", 1, 240, "CBJ+小程序", "发行部", "20231201到账238", "北京集订分送", "", ""])
    bio = io.BytesIO(); wb.save(bio)
    out, sid = him.preview_import(db, bio.getvalue())
    assert out["counts"]["import"] == 1
    him.commit_import(db, sid, operator_id=1)
    rec = db.query(PostalDelivery).filter(PostalDelivery.year == 2024, PostalDelivery.delivery_no == "680").one()
    # 新地址生效、原详址留痕
    assert "中关村大街5号新址" in rec.recipient_address
    assert rec.notes and "原址" in rec.notes
    assert rec.recipient_province == "北京市"
