"""阶段一：以合成刊期、报数及中通资料验证事务和导出差异。"""
from datetime import date, datetime
from io import BytesIO
from zipfile import ZipFile

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import issues
from app.api.reports import confirm_report
from app.auth import get_current_user
from app.database import Base, get_db
from app.main import app
from app.services.overview_service import build_overview
from app.services.shipping_waybill_service import fulfillment_summary
from app.models import (
    Issue, IssueAuditSnapshot, IssueStatus, OperationLog, Order, OrderEntryMethod, OrderStatus,
    PublicationSchedule, ReportEntry, ReportItemTemplate, ShippingDetail,
    ShippingDetailSourceType, ShippingDetailSyncStatus, TempPrintDetail, User, UserRole,
)


@pytest.fixture
def env():
    engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
    Base.metadata.create_all(engine)
    make_session = sessionmaker(bind=engine, autoflush=False)
    user = User(id=1, username='synthetic-stage1', password_hash='unused', role=UserRole.admin)

    def db_override():
        with make_session() as db:
            yield db

    app.dependency_overrides[get_db] = db_override
    app.dependency_overrides[get_current_user] = lambda: user
    try:
        with make_session() as db:
            db.add(User(id=user.id, username=user.username, password_hash='unused', role=user.role))
            db.commit()
            yield TestClient(app, raise_server_exceptions=False), db, user
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def _schedule(db):
    db.add_all([
        PublicationSchedule(year=2026, issue_number=2801, publish_date=date(2026, 8, 3), page_count=32),
        PublicationSchedule(year=2026, issue_number=2802, publish_date=date(2026, 8, 10), is_suspended=True),
        ReportItemTemplate(category='postal', sub_category='本市', display_name='本市', default_value=7),
    ])
    db.commit()


def test_create_requires_exact_nonholiday_schedule_and_audits(env):
    client, db, _ = env
    assert client.post('/api/issues', json={'issue_number': 2801, 'publish_date': '2026-08-03'}).status_code == 400
    _schedule(db)
    assert client.post('/api/issues', json={'issue_number': 2801}).status_code == 422
    for issue_number, publish_date in [(2801, '2026-08-04'), (2802, '2026-08-10'), (9999, '2026-08-03')]:
        assert client.post('/api/issues', json={'issue_number': issue_number, 'publish_date': publish_date}).status_code == 400
    assert db.query(Issue).count() == 0

    payload = {'issue_number': 2801, 'publish_date': '2026-08-03'}
    response = client.post('/api/issues', json=payload)
    assert response.status_code == 201, response.text
    assert response.json()['page_count'] == 32
    assert client.post('/api/issues', json=payload).status_code == 409
    assert db.query(ReportEntry).one().value == 7
    assert db.query(OperationLog).filter_by(action='create_issue').one().record_id == response.json()['id']


def test_create_rolls_back_issue_and_entries_if_audit_fails(env, monkeypatch):
    client, db, _ = env
    _schedule(db)

    def broken_audit(db, **kwargs):
        assert db.query(Issue).count() == 1
        assert db.query(ReportEntry).count() == 1
        raise RuntimeError('synthetic audit failure')

    monkeypatch.setattr(issues, 'record_operation', broken_audit)
    response = client.post('/api/issues', json={'issue_number': 2801, 'publish_date': '2026-08-03'})
    assert response.status_code == 500
    assert db.query(Issue).count() == db.query(ReportEntry).count() == db.query(OperationLog).count() == 0


def _draft(db, number=2801):
    issue = Issue(issue_number=number, publish_date=date(2026, 8, 3), status=IssueStatus.draft)
    db.add(issue)
    db.flush()
    db.add(ReportEntry(issue_id=issue.id, category='social_use', sub_category='营报传媒_读者', value=7))
    db.commit()
    return issue


def _report_payload(value):
    return {'entries': [{'category': 'social_use', 'sub_category': '营报传媒_读者', 'value': value}]}


def test_confirm_validates_without_mutation_and_blocks_replay_until_revoked(env):
    client, db, _ = env
    issue = _draft(db)
    db.add_all([
        ReportEntry(issue_id=issue.id, category='social_use', sub_category='临时加印', value=0),
        ReportEntry(issue_id=issue.id, category='social_use', sub_category='临时加印_自留', value=2),
        TempPrintDetail(issue_id=issue.id, department='合成部门', quantity=2, self_quantity=2),
    ])
    db.commit()
    report_url = f'/api/issues/{issue.id}/report'
    for value in (0, -1):
        failed = client.post(f'{report_url}/confirm', json=_report_payload(value))
        assert failed.status_code == 422, failed.text
        assert db.query(ReportEntry).filter_by(sub_category='营报传媒_读者').one().value == 7
        assert db.query(TempPrintDetail).count() == 1
        assert db.query(IssueAuditSnapshot).count() == 0

    assert client.post(f'{report_url}/confirm', json=_report_payload(9)).status_code == 200
    assert client.post(f'{report_url}/confirm', json=_report_payload(-1)).status_code == 409
    assert client.put(report_url, json=_report_payload(10)).status_code == 403
    assert client.put(f'{report_url}/temp-details', json=[]).status_code == 403
    assert db.query(TempPrintDetail).count() == 0
    assert db.query(ReportEntry).filter_by(sub_category='营报传媒_读者').one().value == 9
    assert db.query(IssueAuditSnapshot).filter_by(snapshot_type='confirm').one().report_total == 9

    assert client.post(f'{report_url}/revoke', params={'reason': '合成更正'}).status_code == 200
    assert client.put(report_url, json=_report_payload(10)).status_code == 200
    assert client.post(f'{report_url}/confirm').status_code == 200
    assert [row.report_total for row in db.query(IssueAuditSnapshot).order_by(IssueAuditSnapshot.id)] == [9, 10]


def test_confirm_reloads_issue_state_after_another_session_confirms(env):
    client, db, user = env
    issue_id = _draft(db).id
    with Session(bind=db.bind, expire_on_commit=False, autoflush=False) as waiting:
        cached = waiting.get(Issue, issue_id)
        waiting.commit()
        assert cached.status == IssueStatus.draft
        assert client.post(f'/api/issues/{issue_id}/report/confirm').status_code == 200
        assert cached.status == IssueStatus.draft
        with pytest.raises(HTTPException) as blocked:
            confirm_report(issue_id, db=waiting, user=user)
        assert blocked.value.status_code == 409
    assert db.query(IssueAuditSnapshot).filter_by(snapshot_type='confirm').count() == 1


def test_confirm_export_excel_share_valid_plan_and_keep_makeup_separate(env):
    client, db, user = env
    issue = _draft(db)
    issue_id = issue.id
    void_order = Order(status=OrderStatus.void, payer_name='合成作废订单', order_date=date(2026, 8, 1),
                       entry_method=OrderEntryMethod.manual)
    db.add(void_order)
    db.flush()
    rows = [
        dict(name='=1+1', address='+测试地址', phone='00123', notes='\t测试备注',
             channel='@测试渠道', sub_channel='-测试子渠道', extra_info='\r合成附加信息', quantity=5),
        dict(name='留存测试', channel='库房留存', quantity=2),
        dict(name='作废不计', quantity=13, order_id=void_order.id),
        dict(name='孤儿不计', quantity=11, sync_status=ShippingDetailSyncStatus.orphaned),
        dict(name='=2+2', quantity=3, order_id=void_order.id, source_type=ShippingDetailSourceType.complaint_makeup),
    ]
    for fields in rows:
        db.add(ShippingDetail(**({'issue_number': issue.issue_number, 'sheet_name': '合成面单', 'channel': '测试'} | fields)))
    db.commit()

    report_url = f'/api/issues/{issue_id}/report'
    export_url = f'/api/issues/{issue_id}/export'
    assert client.get(f'{export_url}/shipping').status_code == 409
    confirm = client.post(f'{report_url}/confirm')
    assert confirm.status_code == 200, confirm.text
    assert confirm.json()['zt_shipping_total'] == confirm.json()['zt_report_total'] == 7
    assert client.get(report_url).json()['shipping_check']['shipping_total'] == 7

    result = client.get(f'{export_url}/shipping')
    assert result.status_code == 200, result.text
    wb = load_workbook(BytesIO(result.content), data_only=False)
    assert wb.sheetnames == ['ZTO-MF', '投诉补发']
    normal = wb['ZTO-MF']
    assert [normal[f'G{row}'].value for row in (2, 3)] == ['=1+1', '留存测试']
    for cell, value in {'D2': '@测试渠道', 'E2': '-测试子渠道', 'G2': '=1+1', 'H2': '00123',
                        'I2': '+测试地址', 'P2': '\t测试备注', 'Q2': '\r合成附加信息'}.items():
        # The XML reader may normalize a carriage return to a newline.
        assert normal[cell].value.replace('\r', '\n') == value.replace('\r', '\n')
        assert normal[cell].data_type == 's'
    assert normal['I4'].value == '正常计划合计' and normal['J4'].value == 7
    makeup = wb['投诉补发']
    assert makeup['G2'].value == '=2+2' and makeup['G2'].data_type == 's'
    assert makeup['I3'].value == '投诉补发小计' and makeup['J3'].value == 3

    archive = client.get(f'{export_url}/all')
    assert archive.status_code == 200
    with ZipFile(BytesIO(archive.content)) as zipped:
        shipping_name = next(name for name in zipped.namelist() if '快递发货明细' in name)
        assert load_workbook(BytesIO(zipped.read(shipping_name)))['ZTO-MF']['J4'].value == 7
    assert {snapshot.shipping_total for snapshot in db.query(IssueAuditSnapshot)} == {7}

    valid_detail = db.query(ShippingDetail).filter_by(name='留存测试').one()
    valid_detail.quantity += 1
    db.commit()
    assert client.get(f'{export_url}/shipping').status_code == 409
    user.role = UserRole.viewer
    assert client.get(f'{export_url}/shipping').status_code == 403
    assert client.get(f'{export_url}/all').status_code == 403
    user.role = UserRole.admin
    assert db.query(IssueAuditSnapshot).count() == 4


def test_plan_totals_match_across_detail_overview_fulfillment_and_confirm(env):
    client, db, _ = env
    issue = _draft(db)
    issue.publish_date = date(2025, 8, 4)
    db.add(PublicationSchedule(year=2025, issue_number=issue.issue_number, publish_date=issue.publish_date))
    void = Order(status=OrderStatus.void, payer_name='合成作废订单', order_date=date(2025, 8, 1),
                 entry_method=OrderEntryMethod.manual)
    db.add(void)
    db.flush()
    for fields in (
        dict(name='留存', quantity=2, channel='库房留存'),
        dict(name='正常', quantity=4),
        dict(name='停发', quantity=1),
        dict(name='孤立', quantity=7, sync_status=ShippingDetailSyncStatus.orphaned),
        dict(name='作废未寄', quantity=9, order_id=void.id),
        dict(name='作废前实寄', quantity=2, order_id=void.id, shipped_at=datetime(2025, 8, 4), shipped_quantity=1),
        dict(name='补发单列', quantity=3, source_type=ShippingDetailSourceType.complaint_makeup),
    ):
        db.add(ShippingDetail(**({'issue_number': issue.issue_number, 'sheet_name': '合成', 'channel': '合成'} | fields)))
    db.commit()
    stopped = db.query(ShippingDetail).filter_by(name='停发').one()
    assert client.put(f'/api/shipping-details/{stopped.id}', json={'status': '停发'}).status_code == 200
    report_url = f'/api/issues/{issue.id}/report'
    assert client.post(f'{report_url}/confirm').json()['zt_shipping_total'] == 7
    report = client.get(report_url).json()
    assert report['shipping_check']['shipping_total'] == 7
    assert report['shipping_check']['is_match']
    assert report['confirmation_summary']['current_shipping_total'] == 6
    assert not report['confirmation_summary']['has_shipping_drift']
    assert report['confirmation_summary']['plan_is_reconciled']
    details = client.get('/api/shipping-details', params={'issue_number': issue.issue_number}).json()
    assert len(details) == 7
    assert {row['name'] for row in details if row['in_shipping_plan']} == {'留存', '正常', '停发'}
    overview = build_overview(db, scope='periods', year=2025).rows[0]
    summary = fulfillment_summary(db, issue.id)
    assert overview.detail_count == 3
    assert overview.shipping_total == summary.planned_quantity == 7
    assert overview.actual_shipped_total == summary.actual_shipped_quantity == 1
    assert overview.handled_total == summary.handled_quantity == 2
    assert overview.pending_quantity == summary.pending_quantity == 5
    assert summary.pending_detail_count == 2
    assert client.get(f'/api/issues/{issue.id}/export/shipping').status_code == 200

    # 计划超额一份时，不能用恰好一份的停发来抵消超额。
    db.query(ShippingDetail).filter_by(name='正常').one().quantity += 1
    db.commit()
    changed = client.get(report_url).json()
    assert changed['shipping_check']['delta'] == -1
    assert changed['confirmation_summary']['plan_unexplained_delta'] == 1
    assert not changed['confirmation_summary']['plan_is_reconciled']
    assert client.get(f'/api/issues/{issue.id}/export/shipping').status_code == 409
