"""阶段一：以合成刊期、报数及中通资料验证事务和导出差异。"""
from datetime import date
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
