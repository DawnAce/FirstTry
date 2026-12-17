"""导入核对与运费归属：合成 Excel / SQLite，禁止连接业务库。"""
import io
from datetime import date
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api.order_import import router
from app.api.order_coverage import router as coverage_router
from app.api.order_sources import router as source_router
from app.auth import get_current_user
from app.database import Base, get_db
from app.models import Order, OrderEntryMethod, OrderEvent, OrderStatus, Product, User
from app.models.order_item import BillingType, FulfillmentType, Publication
from app.models.order_source import OrderSource, OrderSourceEvent, OrderSourceLink, OrderSourceVersion
from app.models.user import UserRole
from app.seeds.products import seed_products
from app.services.search_service import global_search

NATIVE = '《中国经营报》半年订阅（中通 周送）X1,单价:195'
POSTAL = '《中国经营报》半年订阅（邮局周投）X1,单价:120'
ANNUAL_POST = '《中国经营报》全年订阅（邮局周投）X1,单价:240'
FEE = '《中国经营报》运费补拍（邮局转中通）X1,单价:30'
BUNDLE = '《中国经营报》和《商学院》全年订阅（8折优惠）X1,单价:200'
DIGITAL = '《商学院》合成电子刊X1,单价:36'


@pytest.fixture
def env():
    engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        seed_products(db)
        user = User(id=1, username='synthetic-import-admin', password_hash='unused', role=UserRole.admin)
        db.add(user)
        db.commit()
        app = FastAPI()
        app.include_router(router)
        app.include_router(coverage_router)
        app.include_router(source_router)
        app.dependency_overrides[get_db] = lambda: db
        app.dependency_overrides[get_current_user] = lambda: user
        yield TestClient(app, raise_server_exceptions=False), db, user
    engine.dispose()


def preview(client, rows, *, when='2026-01-26 12:00:00', settings=None):
    wb = Workbook()
    ws = wb.active
    ws.append(['订单号', '产品名称', '付款金额', '地址', '订单状态', '下单时间', '支付时间'])
    for number, product, paid, status in rows:
        ws.append([number, product, paid, '合成订户,,合成测试路', status, when, when])
    output = io.BytesIO()
    wb.save(output)
    response = client.post('/api/order-import/preview', files={'file': ('synthetic.xlsx', output.getvalue())},
                           data=settings if settings is not None else {'post_office_start_month': '2026-02', 'zto_start_month': '2026-03'})
    assert response.status_code == 200, response.text
    return response.json()


def review(client, data, number, kind, **values):
    return client.post(f"/api/order-import/sessions/{data['session_id']}/review", json={
        'external_order_no': number, 'expected_version': data['version'], 'kind': kind,
        'reason': '合成核对依据', **values,
    })


def commit(client, data, **extra):
    return client.post('/api/order-import/commit', json={'session_id': data['session_id'], 'expected_version': data.get('version'), **extra})


@pytest.mark.parametrize('order_count', [0, 1, 129])
def test_commit_response_needs_no_database_reads_after_success(env, order_count):
    """提交成功后即使数据库不可读，也应返回结果，不能把已保存误报为失败。"""
    client, db, _ = env
    rows = [(f'SYNTHETIC-SUB-{i}', POSTAL, 120, '卖家已发货') for i in range(order_count)]
    rows += [(f'SYNTHETIC-FEE-{i}', FEE, 30, '卖家已发货') for i in range(2)]
    data = preview(client, rows)
    committed = False

    def after_commit(_session):
        nonlocal committed
        committed = True

    def reject_post_commit_reads(_conn, _cursor, statement, _parameters, _context, _many):
        if committed and statement.lstrip().upper().startswith('SELECT'):
            raise RuntimeError('synthetic database unavailable after successful commit')

    engine = db.get_bind()
    event.listen(db, 'after_commit', after_commit)
    event.listen(engine, 'before_cursor_execute', reject_post_commit_reads)
    try:
        response = commit(client, data)
    finally:
        event.remove(db, 'after_commit', after_commit)
        event.remove(engine, 'before_cursor_execute', reject_post_commit_reads)

    assert committed
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['created'] == order_count
    assert set(result['order_ids']) == {row.id for row in db.query(Order).all()}
    assert result['retained_sources'] == 2
    assert len(result['source_ids']) == order_count + 2
    assert len(result['fee_sources']) == 2
    assert all(not fee['linked'] for fee in result['fee_sources'])
    assert db.query(OrderSourceVersion).count() == order_count + 2
    assert db.query(OrderEvent).count() == order_count
    assert client.get(f"/api/order-import/sessions/{data['session_id']}").status_code == 400
    repeated = preview(client, rows)
    assert repeated['counts']['duplicate'] == order_count + 2
    assert db.query(Order).count() == order_count


def test_imported_bonus_months_remain_available_for_circulation(env):
    client, db, _ = env
    data = preview(client, [('PROMO', NATIVE, 195, '卖家已发货')],
                   settings={'zto_start_month': '2026-03', 'bonus_months': 2})
    assert data['rows'][0]['items'][0]['coverage_end_date'] == '2026-10-31'
    assert commit(client, data).status_code == 200
    assert '促销赠期2个月' in db.query(Order).one().items[0].notes


def test_native_zto_has_no_review_and_fee_transfer_must_be_confirmed(env):
    client, db, _ = env
    data = preview(client, [('NATIVE', NATIVE, 195, '卖家已发货'), ('TRANSFER', POSTAL + '\n' + FEE, 150, '卖家已发货')])
    assert not data['rows'][0]['delivery_overridden_to_zto']
    assert data['rows'][0]['reviews'] == []
    assert data['rows'][1]['reviews'][0]['kind'] == 'delivery'
    assert commit(client, data).status_code == 409
    assert db.query(Order).count() == db.query(OrderSource).count() == 0
    changed = review(client, data, 'TRANSFER', 'delivery', item_index=0, value='zto_mf')
    assert changed.status_code == 200, changed.text
    data = changed.json()
    assert data['rows'][1]['items'][0]['coverage_start_date'] == '2026-03-01'
    assert commit(client, data).status_code == 200
    assert db.query(OrderEvent).filter(OrderEvent.payload_json['operation'].as_string() == 'import_review').count() == 1


def test_zto_product_does_not_change_other_postal_item(env):
    client, _, _ = env
    data = preview(client, [('MIXED', NATIVE + '\n' + POSTAL, 315, '卖家已发货')])
    assert [item['delivery_method'] for item in data['rows'][0]['items']] == ['zto_mf', 'post_office']
    assert data['rows'][0]['reviews'] == []


def test_december_postal_import_routes_one_copy_per_issue_and_renewal(env):
    from app.models import Issue, IssueStatus, PublicationSchedule
    from app.services.excel_service import export_orders_excel
    from app.services.order_service import list_orders
    from app.services.order_shipping_sync_service import preview_order_shipping_sync
    from app.services.postal_renewal_service import list_renewals
    from app.services.subscription_reminders import list_reminders

    client, db, _ = env
    for number, day in [(7101, date(2026, 12, 7)), (7102, date(2026, 12, 28)),
                        (7103, date(2027, 1, 4)), (7104, date(2027, 11, 29))]:
        db.add(Issue(issue_number=number, publish_date=day, status=IssueStatus.draft))
        db.add(PublicationSchedule(year=day.year, issue_number=number, publish_date=day, is_suspended=False))
    db.commit()
    source = [('WINTER', ANNUAL_POST, 192, '卖家已发货')]
    settings = {'post_office_start_month': '2026-12', 'zto_start_month': '2026-11'}
    data = preview(client, source, settings=settings)
    row = data['rows'][0]
    assert data['can_commit'] and db.query(Order).count() == 0
    assert [(it['delivery_method'], it['coverage_start_date'], it['coverage_end_date'], Decimal(it['subtotal']))
            for it in row['items']] == [
        ('post_office', '2027-01-01', '2027-11-30', 176),
        ('zto_mf', '2026-12-01', '2026-12-31', 16),
    ]
    assert Decimal(row['money']['shipping']) == 0
    assert len(row['source_snapshot']['product_lines']) == 1
    assert commit(client, data).status_code == 200
    order = db.query(Order).one()
    assert order.total_amount == order.paid_amount == 192
    assert db.query(OrderSource).count() == 1
    postal, zto = sorted(order.items, key=lambda it: it.id)
    assert [it.allocations[0].targets[0].shipping_channel.value for it in (postal, zto)] == ['post_office', 'zto_outsource']
    assert postal.allocations[0].targets[0].recipient_address == zto.allocations[0].targets[0].recipient_address
    assert [it.total_quantity for it in (postal, zto)] == [1, 1]
    assert [it.expected_issues_at_creation for it in (postal, zto)] == [2, 2]
    assert [preview_order_shipping_sync(db, order.id, n).summary.to_create for n in (7101, 7102, 7103)] == [1, 1, 0]
    assert list_renewals(db, '2026-12')['rows'] == []
    renewal, = list_renewals(db, '2027-01')['rows']
    assert renewal['status'] == 'pending' and renewal['copies'] == 1
    assert renewal['proposed_amount'] == 176 and renewal['proposed_end_date'] == date(2027, 11, 30)
    assert list_reminders(db, as_of=date(2026, 12, 1)).total == 0
    reminder, = list_reminders(db, as_of=date(2027, 11, 1)).rows
    assert reminder.coverage_end_date == date(2027, 11, 30) and reminder.quantity == 1
    exported = load_workbook(export_orders_excel(list_orders(db)[0]), data_only=True)['订单']
    assert exported.max_row == 2 and exported['G2'].value == 1
    assert exported['H2'].value == exported['I2'].value == 192
    assert str(exported['K2'].value).startswith('2026-12-01') and str(exported['L2'].value).startswith('2027-11-30')
    assert preview(client, source, settings=settings)['rows'][0]['decision'] == 'duplicate'


def test_december_promotion_keeps_bonus_out_of_paid_months(env):
    from app.services.circulation_classification import _extension

    client, db, _ = env
    data = preview(client, [('BONUS', POSTAL, 120, '已完成')], settings={
        'post_office_start_month': '2026-12', 'bonus_months': 1, 'gift_publication': 'business_school',
    })
    assert [Decimal(i['subtotal']) for i in data['rows'][0]['items']] == [100, 0, 20]
    assert commit(client, data).status_code == 200
    postal, gift, zto = sorted(db.query(Order).one().items, key=lambda it: it.id)
    assert gift.billing_type == BillingType.free_gift
    assert postal.coverage_end_date == date(2027, 6, 30)
    assert _extension(postal, date(2027, 5, 31)) is None
    assert _extension(postal, date(2027, 6, 7)).scene == 'promotion'
    assert _extension(zto, date(2026, 12, 7)) is None


def test_december_split_recomputes_after_review_and_keeps_bundle_indices(env):
    client, db, _ = env
    data = preview(client, [('BOTH', BUNDLE, 576, '卖家已发货')],
                   settings={'post_office_start_month': '2026-12', 'zto_start_month': '2027-01'})
    row = data['rows'][0]
    assert [Decimal(i['subtotal']) for i in row['items']] == [220, 336, 20]
    assert row['dual_subscription_splits'][0]['business_school_index'] == 1
    assert review(client, data, 'BOTH', 'delivery', item_index=2, value='post_office').status_code == 422
    data = review(client, data, 'BOTH', 'amount', amounts=['192', '384']).json()
    assert [Decimal(i['subtotal']) for i in data['rows'][0]['items']] == [176, 384, 16]
    assert commit(client, data).status_code == 200
    assert sum(item.subtotal for item in db.query(Order).one().items) == 576


def test_december_split_uses_final_month_and_respects_explicit_channels(env):
    client, _, _ = env
    settings = {'post_office_start_month': '2027-11', 'zto_start_month': '2027-11', 'cutoff_date': '2027-10-20'}
    data = preview(client, [
        ('HALF', POSTAL.replace('X1,', 'X2,'), 200, '已完成'),
        ('ZTO', NATIVE, 195, '已完成'),
        ('REFUND', POSTAL, 120, '已退款'),
        ('FEE', POSTAL + '\n' + FEE, 150, '已完成'),
    ], when='2027-10-21 12:00:00', settings=settings)
    half, native, refund, fee = data['rows']
    assert [Decimal(i['subtotal']) for i in half['items']] == [Decimal('166.66'), Decimal('33.34')]
    assert all(i['total_quantity'] == 2 for i in half['items'])
    assert half['items'][0]['coverage_end_date'] == '2028-05-31'
    assert len(native['items']) == len(refund['items']) == len(fee['items']) == 1
    assert fee['reviews'][0]['status'] == 'pending'
    assert commit(client, data).status_code == 409
    data = review(client, data, 'FEE', 'delivery', item_index=0, value='zto_mf').json()
    assert data['rows'][3]['items'][0]['delivery_method'] == 'zto_mf'
    data = review(client, data, 'HALF', 'delivery', item_index=0, value='post_office').json()
    assert len(data['rows'][0]['items']) == 1
    assert Decimal(data['rows'][0]['items'][0]['subtotal']) == 200
    settings['post_office_start_month'] = '2027-12'
    january = preview(client, [('JAN', POSTAL, 120, '已完成')], when='2027-10-21 12:00:00', settings=settings)
    assert len(january['rows'][0]['items']) == 1
    assert january['rows'][0]['items'][0]['coverage_start_date'] == '2028-01-01'


def december_plan(client: TestClient, sid: str, start: str = '2024-12-01', end: str = '2025-05-31') -> dict:
    candidate, = client.get('/api/order-coverage/candidates', params={'import_session_id': sid}).json()['rows']
    return client.post('/api/order-coverage/preview', json={'import_session_id': sid, 'reason': '合成登记表', 'changes': [{
        'key': candidate['key'], 'expected_version': candidate['version'],
        'coverage_start_date': start, 'coverage_end_date': end,
    }]}).json()


def test_historical_december_coverage_split_survives_review_and_retry(env):
    client, db, _ = env
    data = preview(client, [('ARCHIVE', POSTAL, 120, '已完成')], settings={'mode': 'historical'})
    assert len(data['rows'][0]['items']) == 1 and not data['rows'][0]['items'][0]['coverage_start_date']
    sid = data['session_id']
    plan = december_plan(client, sid)
    for _ in range(2):
        applied = client.post('/api/order-coverage/apply', json={'preview_id': plan['preview_id']})
        assert applied.status_code == 200 and applied.json()['import_version'] == 2
        assert applied.json()['refresh_import']
    assert commit(client, data).status_code == 409 and db.query(Order).count() == 0
    data = client.get(f'/api/order-import/sessions/{sid}').json()
    assert [Decimal(i['subtotal']) for i in data['rows'][0]['items']] == [100, 20]
    data = review(client, data, 'ARCHIVE', 'amount', amounts=['120']).json()
    assert [i['coverage_start_date'] for i in data['rows'][0]['items']] == ['2025-01-01', '2024-12-01']
    assert commit(client, data).status_code == 200
    assert len(db.query(Order).one().items) == 2
    assert db.query(OrderEvent).filter(OrderEvent.payload_json['operation'].as_string() == 'coverage_fill').count() == 1


def test_december_coverage_rebuild_rejects_changed_issue_dates(env):
    from app.models import PublicationSchedule

    client, db, _ = env
    for number, day in [(7101, 19), (7102, 26)]:
        db.add(PublicationSchedule(year=2026, issue_number=number, publish_date=date(2026, 1, day)))
    db.commit()
    data = preview(client, [('MIXED', POSTAL + '\n《中国经营报》最新一期订阅X1,单价:5.0', 125, '已完成')],
                   when='2026-01-23 23:00:00', settings={'mode': 'historical'})
    assert data['rows'][0]['items'][1]['issue_review']
    sid = data['session_id']
    plan = december_plan(client, sid)
    db.query(PublicationSchedule).filter_by(issue_number=7102).one().publish_date = date(2026, 1, 27)
    db.commit()
    applied = client.post('/api/order-coverage/apply', json={'preview_id': plan['preview_id']})
    assert applied.status_code == 409 and '刊期' in applied.json()['detail']
    original = client.get(f'/api/order-import/sessions/{sid}').json()
    assert original['version'] == data['version'] and original['rows'] == data['rows']


def test_partial_december_cannot_be_silently_billed_as_a_month(env):
    client, db, _ = env
    data = preview(client, [('PARTIAL', POSTAL, 120, '已完成')], settings={'mode': 'historical'})
    sid = data['session_id']
    plan = december_plan(client, sid, '2024-12-16', '2025-06-15')
    assert client.post('/api/order-coverage/apply', json={'preview_id': plan['preview_id']}).status_code == 200
    data = client.get(f'/api/order-import/sessions/{sid}').json()
    row = data['rows'][0]
    assert not row['december_splits'] and not row['delivery_overridden_to_zto']
    assert row['reviews'][0]['status'] == 'pending' and not data['can_commit']
    assert commit(client, data).status_code == 409 and not db.query(Order).count()
    data = review(client, data, 'PARTIAL', 'delivery', item_index=0, value='zto_mf').json()
    assert not data['can_commit']
    data = review(client, data, 'PARTIAL', 'coverage', item_index=0).json()
    assert commit(client, data).status_code == 200
    item, = db.query(Order).one().items
    assert (item.coverage_start_date, item.coverage_end_date) == (date(2024, 12, 16), date(2025, 6, 15))


def test_unknown_status_requires_choice_and_preserves_raw_source(env):
    client, db, _ = env
    data = preview(client, [('UNKNOWN', POSTAL, 120, '合成未知状态')])
    assert data['rows'][0]['commercial_status'] is None
    assert commit(client, data).status_code == 409
    response = review(client, data, 'UNKNOWN', 'status', value='refunded')
    assert response.status_code == 200, response.text
    assert commit(client, response.json()).status_code == 200
    assert db.query(Order).one().commercial_status.value == 'refunded'
    assert db.query(OrderSourceVersion).one().snapshot['status_raw'] == '合成未知状态'


def test_unknown_status_can_be_excluded_without_creating_order(env):
    client, db, _ = env
    data = preview(client, [('UNKNOWN', POSTAL, 120, '合成未知状态'), ('NORMAL', NATIVE, 195, '卖家已发货')])
    response = review(client, data, 'UNKNOWN', 'status', value='pending_payment')
    assert response.status_code == 200, response.text
    assert response.json()['rows'][0]['decision'] == 'skip_status'
    assert commit(client, response.json()).status_code == 200
    assert db.query(Order).count() == 1
    assert db.query(Order).one().external_order_no == 'NORMAL'


def test_negative_split_cannot_be_acknowledged_and_actual_paid_is_preserved(env):
    client, db, _ = env
    data = preview(client, [('BUNDLE', BUNDLE, 200, '卖家已发货')])
    assert commit(client, data).status_code == 409
    assert review(client, data, 'BUNDLE', 'amount', amounts=['240', '-40']).status_code == 422
    assert review(client, data, 'BUNDLE', 'amount', amounts=['120', '100']).status_code == 422
    response = review(client, data, 'BUNDLE', 'amount', amounts=['120', '80'])
    assert response.status_code == 200, response.text
    assert commit(client, response.json()).status_code == 200
    order = db.query(Order).one()
    assert order.paid_amount == Decimal('200')
    assert sorted(item.subtotal for item in order.items) == [Decimal('80'), Decimal('120')]


def test_multi_set_bundle_with_other_items_and_manual_invoice_split(env):
    client, db, _ = env
    product = '\n'.join([
        '2026年1月刊《合成月刊》X1,单价:40',
        '《中国经营报》和《商学院》全年订阅（8折优惠）X2,单价:576',
        '利润薄如刀片X1,单价:218',
    ])
    rows = [('MULTI', product, 1410, '卖家已发货')]
    data = preview(client, rows, settings={'mode': 'historical', 'gift_publication': 'cbj'})
    row = data['rows'][0]
    assert [Decimal(item['subtotal']) for item in row['items']] == [40, 480, 672, 0]
    assert row['dual_subscription_splits'] == [{'cbj_index': 1, 'business_school_index': 2, 'quantity': 2}]
    assert Decimal(row['money']['excluded']) == 218
    assert review(client, data, 'MULTI', 'amount', amounts=['40', '384', '768'], reason=' ').status_code == 422
    assert review(client, data, 'MULTI', 'amount', amounts=['40', '384', '700']).status_code == 422
    response = review(client, data, 'MULTI', 'amount', amounts=['40', '384', '768'])
    assert response.status_code == 200, response.text
    updated = response.json()
    assert updated['rows'][0]['dual_subscription_splits'] == row['dual_subscription_splits']
    assert updated['rows'][0]['source_snapshot'] == row['source_snapshot']
    assert commit(client, updated).status_code == 200
    order = db.query(Order).one()
    assert order.total_amount == order.paid_amount == 1410
    assert sorted((item.unit_price, item.subtotal) for item in order.items) == [
        (0, 0), (40, 40), (192, 384), (384, 768),
    ]
    assert preview(client, rows)['rows'][0]['decision'] == 'duplicate'


def test_split_choices_only_for_matching_source_bundle_and_price(env):
    client, _, _ = env
    pair = '《中国经营报》和《商学院》全年订阅（8折优惠）X1,单价:576'
    separate = '《中国经营报》全年订阅（邮局周投）X1,单价:240\n《商学院》全年订阅X1,单价:336'
    data = preview(client, [
        ('TWO-LINES', pair + '\n' + pair, 1152, '卖家已发货'),
        ('SEPARATE', separate, 576, '卖家已发货'),
        ('OTHER-PRICE', pair, 612, '卖家已发货'),
        ('FULL', pair, 720, '卖家已发货'),
        ('LOW', pair.replace('X1', 'X2'), 400, '卖家已发货'),
        ('DISCOUNT', pair + '\n' + pair, 1100, '卖家已发货'),
    ])
    both, independent, other, full, low, discount = data['rows']
    assert both['dual_subscription_splits'] == [
        {'cbj_index': 0, 'business_school_index': 1, 'quantity': 1},
        {'cbj_index': 2, 'business_school_index': 3, 'quantity': 1},
    ]
    assert all(not row['dual_subscription_splits'] for row in (independent, other, full, low, discount))
    assert [Decimal(item['subtotal']) for item in other['items']] == [240, 372]
    assert [Decimal(item['subtotal']) for item in full['items']] == [240, 480]
    assert [Decimal(item['subtotal']) for item in low['items']] == [480, -80]
    assert data['pending_review_count'] == 2
    assert commit(client, data).status_code == 409


@pytest.mark.parametrize(('list_price', 'amounts'), [(40, ['192', '384']), (0, ['0', '192', '384'])])
def test_split_with_catalog_gift_accepts_paid_fields_and_legacy_full_list(env, list_price, amounts):
    client, db, _ = env
    db.add(Product(
        code='SYNTHETIC-GIFT', display_name='合成赠品', publication=Publication.cbj,
        fulfillment_type=FulfillmentType.gift, billing_type=BillingType.free_gift,
    ))
    db.commit()
    product = f'合成赠品X1,单价:{list_price}\n《中国经营报》和《商学院》全年订阅（8折优惠）X1,单价:576'
    data = preview(client, [('WITH-GIFT', product, 576, '卖家已发货')])
    assert Decimal(data['rows'][0]['items'][0]['subtotal']) == 0
    assert data['rows'][0]['dual_subscription_splits'] == [
        {'cbj_index': 1, 'business_school_index': 2, 'quantity': 1},
    ]
    assert review(client, data, 'WITH-GIFT', 'amount', amounts=['576']).status_code == 409
    with_price = review(client, data, 'WITH-GIFT', 'amount', amounts=['1', '191', '384'])
    assert with_price.status_code == 422
    assert '赠品' in with_price.json()['detail']
    result = review(client, data, 'WITH-GIFT', 'amount', amounts=amounts)
    assert result.status_code == 200, result.text
    assert [Decimal(item['subtotal']) for item in result.json()['rows'][0]['items']] == [0, 192, 384]
    assert commit(client, result.json()).status_code == 200
    assert sorted(item.subtotal for item in db.query(Order).one().items) == [0, 192, 384]


def test_stale_review_and_missing_review_version_rejected(env):
    client, db, _ = env
    data = preview(client, [('TRANSFER', POSTAL + '\n' + FEE, 150, '卖家已发货')])
    response = review(client, data, 'TRANSFER', 'delivery', item_index=0, value='post_office')
    assert response.status_code == 200, response.text
    assert review(client, data, 'TRANSFER', 'delivery', item_index=0, value='zto_mf').status_code == 409
    assert commit(client, data).status_code == 409
    assert client.post('/api/order-import/commit', json={'session_id': data['session_id']}).status_code == 409
    assert db.query(Order).count() == 0


def test_fee_can_link_to_same_batch_without_writing_until_commit(env):
    client, db, _ = env
    data = preview(client, [('SUB', POSTAL, 120, '卖家已发货'), ('FEE', FEE, 30, '卖家已发货')])
    url = f"/api/order-import/sessions/{data['session_id']}"
    candidates = client.get(url + '/fee-candidates', params={'external_order_no': 'FEE'}).json()['rows']
    candidate = next(row for row in candidates if row.get('draft_key') == 'SUB#0')
    response = client.post(url + '/fee-links', json={
        'external_order_no': 'FEE', 'expected_version': data['version'], 'reason': '合成费用归属',
        'allocations': [{'draft_key': candidate['draft_key'], 'expected_target_version': candidate['expected_target_version'], 'amount': '30'}],
    })
    assert response.status_code == 200, response.text
    assert db.query(Order).count() == db.query(OrderSource).count() == 0
    result = commit(client, response.json())
    assert result.status_code == 200, result.text
    fee = db.query(OrderSource).filter_by(kind='shipping_fee').one()
    link = db.query(OrderSourceLink).filter_by(source_id=fee.id, active=1).one()
    assert link.order_item_id is not None and link.target_id is not None
    assert link.delivery_from_issue is None
    assert db.query(Order).one().items[0].delivery_method.value == 'post_office'
    assert result.json()['fee_sources'][0]['linked'] is True


def fee_candidates(client, data):
    response = client.get(f"/api/order-import/sessions/{data['session_id']}/fee-candidates", params={'external_order_no': 'FEE'})
    assert response.status_code == 200, response.text
    return response.json()['rows']


def save_fee(client, data, candidate, amount='30', **extra):
    allocation = {k: candidate[k] for k in ('draft_key', 'order_id', 'order_item_id', 'target_id', 'expected_target_version')
                  if candidate.get(k) is not None}
    return client.post(f"/api/order-import/sessions/{data['session_id']}/fee-links", json={
        'external_order_no': 'FEE', 'expected_version': data['version'], 'reason': '合成费用归属',
        'allocations': [{**allocation, 'amount': amount, **extra}],
    })


def test_existing_fee_target_invalid_amount_identity_and_stale_target(env):
    client, db, _ = env
    assert commit(client, preview(client, [('EXISTING', POSTAL, 120, '卖家已发货')])).status_code == 200
    data = preview(client, [('FEE', FEE, 30, '卖家已发货')])
    candidate = fee_candidates(client, data)[0]
    assert candidate['order_id'] == db.query(Order).one().id
    assert save_fee(client, data, candidate, amount='29').status_code == 422
    assert save_fee(client, data, candidate, order_id=99999).status_code == 422
    assert save_fee(client, data, candidate, draft_key='FAKE#0').status_code == 422
    saved = save_fee(client, data, candidate)
    assert saved.status_code == 200, saved.text
    from app.models import FulfillmentTarget
    target = db.query(FulfillmentTarget).one()
    target.recipient_address = '合成变更地址'
    db.commit()
    assert commit(client, saved.json()).status_code == 409
    assert db.query(OrderSource).filter_by(kind='shipping_fee').count() == 0
    updated = save_fee(client, saved.json(), fee_candidates(client, saved.json())[0])
    assert updated.status_code == 200, updated.text
    assert commit(client, updated.json()).status_code == 200
    assert db.query(Order).count() == 1


def test_same_batch_target_change_requires_reselect(env):
    client, db, _ = env
    data = preview(client, [('SUB', POSTAL, 120, '卖家已发货'), ('FEE', FEE, 30, '卖家已发货')])
    saved = save_fee(client, data, fee_candidates(client, data)[0]).json()
    edited = review(client, saved, 'SUB', 'delivery', item_index=0, value='zto_mf').json()
    result = commit(client, edited)
    assert result.status_code == 409, result.text
    assert '本批关联订阅已变化' in result.text
    assert db.query(Order).count() == db.query(OrderSource).count() == 0
    reselected = save_fee(client, edited, fee_candidates(client, edited)[0])
    assert reselected.status_code == 200, reselected.text
    assert commit(client, reselected.json()).status_code == 200


def test_link_failure_rolls_back_entire_import_and_preserves_draft(env, monkeypatch):
    from app.services import order_import_fee_service as service
    client, db, _ = env
    data = preview(client, [('SUB', POSTAL, 120, '卖家已发货'), ('FEE', FEE, 30, '卖家已发货')])
    saved = save_fee(client, data, fee_candidates(client, data)[0]).json()
    original = service.link_source

    def fail_after_link(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError('synthetic failure after link and audit')

    monkeypatch.setattr(service, 'link_source', fail_after_link)
    assert commit(client, saved).status_code == 500
    assert db.query(Order).count() == db.query(OrderSource).count() == db.query(OrderEvent).count() == 0
    assert client.get(f"/api/order-import/sessions/{data['session_id']}").status_code == 200
    monkeypatch.setattr(service, 'link_source', original)
    db.expunge_all()  # 模拟失败请求结束后，新请求使用新的 identity map。
    assert commit(client, saved).status_code == 200


def test_unmatched_fee_can_be_retained_for_follow_up(env):
    client, db, _ = env
    data = preview(client, [('FEE', FEE, 30, '卖家已发货')])
    assert fee_candidates(client, data) == []
    result = commit(client, data)
    assert result.status_code == 200, result.text
    assert result.json()['fee_sources'][0]['linked'] is False
    assert db.query(Order).count() == 0


def test_missing_date_and_product_can_be_repaired_without_changing_source(env):
    from app.models import Product
    client, db, _ = env
    data = preview(client, [('REPAIR', '合成未识别商品X1,单价:120', 120, '卖家已发货')], when=None)
    assert data['rows'][0]['decision'] == 'unresolved'
    fixed = review(client, data, 'REPAIR', 'date', value='2026-01-25')
    assert fixed.status_code == 200, fixed.text
    assert fixed.json()['rows'][0]['order_date'] == '2026-01-25'
    product = db.query(Product).filter(Product.delivery_method == 'post_office', Product.is_bundle.is_(False)).first()
    fixed = review(client, fixed.json(), 'REPAIR', 'product', item_index=0, product_id=product.id)
    assert fixed.status_code == 200, fixed.text
    assert fixed.json()['rows'][0]['decision'] == 'import'
    assert commit(client, fixed.json()).status_code == 200
    source = db.query(OrderSourceVersion).one().snapshot
    assert source['order_date'] is None
    assert source['product_lines'][0]['name'] == '合成未识别商品'
    assert db.query(Order).one().order_date.isoformat() == '2026-01-25'
    assert db.query(OrderEvent).filter(OrderEvent.payload_json['operation'].as_string() == 'import_review').count() == 2
    date_audit = db.query(OrderEvent).filter(OrderEvent.payload_json['kind'].as_string() == 'date').one().payload_json
    assert date_audit['before']['order_date'] is None
    assert date_audit['after']['order_date'] == '2026-01-25'


def test_review_permissions_owner_and_expired_session(env, monkeypatch):
    from app import order_import_cache
    client, _, user = env
    data = preview(client, [('SUB', POSTAL, 120, '卖家已发货')])
    user.role = UserRole.viewer
    assert review(client, data, 'SUB', 'status', value='paid').status_code == 403
    user.role = UserRole.admin
    client.app.dependency_overrides[get_current_user] = lambda: User(id=999, username='synthetic-other', role=UserRole.admin)
    assert client.get(f"/api/order-import/sessions/{data['session_id']}").status_code == 403
    assert review(client, data, 'SUB', 'status', value='paid').status_code == 403
    client.app.dependency_overrides[get_current_user] = lambda: user
    monkeypatch.setattr(order_import_cache, '_TTL_SECONDS', 0)
    assert review(client, data, 'SUB', 'status', value='paid').status_code == 400


def test_cbj_digital_source_only_preserves_status_and_stays_out_of_fees(env):
    client, db, user = env
    user.role = UserRole.operator
    db.commit()
    rows = [('APP-DIGITAL', DIGITAL, 36, '已支付，卖家待发货')]
    data = preview(client, rows, settings={'gift_publication': 'cbj'})
    row = data['rows'][0]
    assert row['decision'] == 'retain' and '电子刊' in row['reason']
    assert not row['items'] and not row['is_shipping_fee']
    assert data['counts']['retain'] == 1 and data['counts']['import'] == 0 and data['can_commit']
    assert db.query(OrderSource).count() == 0
    result = commit(client, data).json()
    assert result['created'] == 0 and result['retained_sources'] == 1 and not result['fee_sources']
    source = db.query(OrderSource).one()
    assert source.kind == 'digital' and source.paid_amount == 36 and source.commercial_status == 'paid'
    assert db.query(OrderSourceVersion).one().snapshot == row['source_snapshot']
    assert db.query(OrderSourceLink).count() == db.query(Order).count() == 0
    assert client.get('/api/order-sources?pending=true').json()['total'] == 0
    assert client.get('/api/order-sources', params={'search': '电子刊'}).json()['total'] == 1
    assert client.get('/api/order-sources/financial-summary').json()['fee_count'] == 0
    assert '电子刊' in global_search(db, 'APP-DIGITAL')[0]['subtitle']
    repeated = preview(client, rows)
    assert repeated['counts']['duplicate'] == 1
    assert commit(client, repeated).json()['retained_sources'] == 0
    changed = preview(client, [('APP-DIGITAL', DIGITAL, 36, '部分退款')])
    assert changed['counts']['source_update'] == 1
    assert commit(client, changed, confirmed_source_updates=['APP-DIGITAL']).status_code == 403
    user.role = UserRole.admin
    db.commit()
    assert commit(client, changed).status_code == 409
    assert commit(client, changed, confirmed_source_updates=['APP-DIGITAL']).status_code == 200
    db.refresh(source)
    assert source.revision == 2 and source.commercial_status == 'partial_refund'
    assert source.verified_refund_amount is None and db.query(Order).count() == 0


def test_cbj_digital_guard_source_type_and_concurrent_new_business_order(env):
    client, db, _ = env
    data = preview(client, [('RETRY', DIGITAL, 36, '已完成')])
    other = preview(client, [('RETRY', DIGITAL, 36, '已完成')])
    assert commit(client, other).json()['retained_sources'] == 1
    assert commit(client, data).json()['retained_sources'] == 0
    assert db.query(OrderSourceVersion).count() == 1
    for product in (FEE, POSTAL):
        collision = preview(client, [('RETRY', product, 36, '已完成')])
        assert not collision['can_commit']
        assert collision['rows'][0]['decision'] == 'unresolved'
        assert not collision['rows'][0]['is_shipping_fee']
    assert db.query(OrderSourceLink).count() == 0
    assert commit(client, preview(client, [('POST', FEE, 30, '已完成')])).status_code == 200
    collision = preview(client, [('POST', DIGITAL, 36, '已完成')])
    assert not collision['can_commit'] and collision['rows'][0]['decision'] == 'unresolved'

    digital = preview(client, [('RACE', DIGITAL, 36, '已完成')])
    db.add(Order(
        external_order_no='RACE', order_date=date(2026, 1, 1), payer_name='合成测试',
        entry_method=OrderEntryMethod.manual, status=OrderStatus.active,
        source_platform='微信小程序', source_store='CBJ+',
    ))
    db.commit()
    assert commit(client, digital).status_code == 409
    assert db.query(OrderSource).filter_by(external_order_no='RACE').count() == 0


@pytest.mark.parametrize('freight', [None, 0, 5])
def test_cbj_ticket_does_not_hide_a_paid_digital_issue_or_turn_a_gift_into_a_purchase(env, freight):
    client, db, _ = env
    ticket = '合成论坛门票X1,单价:88'
    shipping_line = '' if freight is None else f'\n运费X1,单价:{freight}'
    rows = [
        ('WITH-DIGITAL', ticket + '\n' + DIGITAL + shipping_line, 124 + (freight or 0), '已完成'),
        ('WITH-GIFT', ticket + '\n赠送' + DIGITAL + shipping_line, 88 + (freight or 0), '已完成'),
    ]
    data = preview(client, rows)
    assert [row['decision'] for row in data['rows']] == ['retain', 'skip_status']
    assert not data['rows'][0]['is_shipping_fee']
    assert commit(client, data).json()['retained_sources'] == 1
    source = db.query(OrderSource).one()
    assert source.kind == 'digital' and source.external_order_no == 'WITH-DIGITAL'
    assert source.paid_amount == 124 + (freight or 0)
    assert db.query(OrderSourceVersion).one().snapshot == data['rows'][0]['source_snapshot']
    assert db.query(Order).count() == 0
    assert preview(client, rows)['counts']['duplicate'] == 1


def test_cbj_digital_skip_gifts_and_keep_mixed_order_in_balance(env):
    client, db, _ = env
    gift = '《商学院》电子刊X1,单价:0'
    rows = [
        ('ZERO', gift, 0, '已完成'),
        ('GIFT', '赠送' + DIGITAL, 0, '已完成'),
        ('TICKET', '合成论坛门票X1,单价:88', 88, '已完成'),
        ('UNPAID', DIGITAL, 36, '待付款'),
        ('CANCEL', DIGITAL, 36, '已取消'),
        ('REFUND', DIGITAL, 36, '已退款'),
        ('MIX', POSTAL + '\n' + DIGITAL + '\n' + gift, 156, '已完成'),
        ('BONUS', POSTAL + '\n赠送' + DIGITAL, 120, '已完成'),
        ('UNKNOWN', '合成未识别纸刊X1,单价:10\n' + DIGITAL, 46, '已完成'),
    ]
    data = preview(client, rows)
    assert [row['decision'] for row in data['rows']] == ['skip_status'] * 5 + [
        'retain', 'import', 'import', 'unresolved',
    ]
    assert Decimal(data['rows'][6]['money']['excluded']) == 36
    assert Decimal(data['rows'][7]['money']['excluded']) == 0
    assert any('电子刊' in note for note in data['rows'][6]['warnings'])
    result = commit(client, data).json()
    assert result['created'] == 2 and result['retained_sources'] == 1 and not result['fee_sources']
    assert db.query(OrderSource).filter_by(kind='digital').one().commercial_status == 'refunded'
    orders = {o.external_order_no: o for o in db.query(Order)}
    for order in orders.values():
        assert len(order.items) == 1 and order.items[0].subtotal == 120
        assert '赠送' in order.notes and '电子刊' in order.notes
    assert '购买' in orders['MIX'].notes and orders['MIX'].paid_amount == 156
    assert '购买' not in orders['BONUS'].notes and orders['BONUS'].paid_amount == 120
    assert all(not v.snapshot['notes'] for v in db.query(OrderSourceVersion))


def test_cbj_digital_titles_distinguish_a_paid_paper_subscription_with_included_gift(env):
    client, db, _ = env
    rows = [
        ('DIG-ONE', '《商学院》合成全年电子刊X1,单价:120.0', 120, '已完成'),
        ('DIG-BOTH', '《商学院》+《中国经营报》全年电子刊X1,单价:288.0', 288, '已完成'),
        ('PAPER-GIFT', '《商学院》全年订阅（赠合成电子刊）X1,单价:480.0', 480, '已完成'),
        ('CHECK', '合成未知全年订阅（赠电子刊）X1,单价:480.0', 480, '已完成'),
    ]
    data = preview(client, rows)
    assert [row['decision'] for row in data['rows']] == ['retain', 'retain', 'import', 'unresolved']
    assert commit(client, data).json()['retained_sources'] == 2
    paper = db.query(Order).one()
    assert paper.external_order_no == 'PAPER-GIFT' and '赠送电子刊' in paper.notes
    assert len(paper.items) == 1 and paper.items[0].subtotal == 480
    assert paper.items[0].publication == Publication.business_school


def test_cbj_digital_manual_status_and_date_are_audited_without_overwriting_raw_source(env):
    client, db, _ = env
    data = preview(client, [('MANUAL', DIGITAL, 36, '合成未知')], when=None)
    assert not data['can_commit'] and data['rows'][0]['decision'] == 'unresolved'
    dated = review(client, data, 'MANUAL', 'date', value='2026-01-15').json()
    assert not dated['can_commit'] and dated['rows'][0]['decision'] == 'unresolved'
    reviewed = review(client, dated, 'MANUAL', 'status', value='paid').json()
    assert reviewed['can_commit'] and reviewed['rows'][0]['decision'] == 'retain'
    assert commit(client, dated).status_code == 409
    assert commit(client, reviewed).json()['retained_sources'] == 1
    source = db.query(OrderSource).one()
    assert source.kind == 'digital' and source.commercial_status == 'paid'
    assert source.order_date.isoformat() == '2026-01-15'
    assert db.query(OrderSourceVersion).one().snapshot == data['rows'][0]['source_snapshot']
    assert [entry['kind'] for entry in db.query(OrderSourceEvent).one().payload['review_audit']] == ['date', 'status']


def test_operator_import_can_review_new_orders_but_not_replace_source_history(env):
    client, db, user = env
    user.role = UserRole.operator
    db.commit()
    data = preview(client, [('SUB', POSTAL, 120, '合成未知状态')])
    result = review(client, data, 'SUB', 'status', value='paid')
    assert result.status_code == 200, result.text
    assert commit(client, result.json()).status_code == 200
    assert db.query(Order).one().paid_amount == Decimal('120')
    assert db.query(Order).one().entity_code == "press"
    changes = preview(client, [('SUB', POSTAL, 120, '卖家已发货'), ('NEW', POSTAL, 120, '卖家已发货')])
    assert changes['counts']['source_update'] == 1
    assert commit(client, changes, confirmed_source_updates=['SUB']).status_code == 403
    assert db.query(Order).count() == 1
    assert db.query(OrderSourceVersion).count() == 1
    user.role = UserRole.admin
    db.commit()
    assert commit(client, changes, confirmed_source_updates=['SUB']).status_code == 200
    assert db.query(Order).count() == 2


def test_operator_cannot_apply_fee_links_even_from_an_earlier_admin_draft(env):
    client, db, user = env
    data = preview(client, [('SUB', POSTAL, 120, '卖家已发货'), ('FEE', FEE, 30, '卖家已发货')])
    candidate = fee_candidates(client, data)[0]
    saved = save_fee(client, data, candidate).json()
    user.role = UserRole.operator
    db.commit()
    assert save_fee(client, saved, candidate).status_code == 403
    assert commit(client, saved).status_code == 403
    assert db.query(Order).count() == db.query(OrderSource).count() == 0


def test_product_config_change_blocks_stale_draft(env):
    from app.models import Product
    client, db, _ = env
    data = preview(client, [('SUB', POSTAL, 120, '卖家已发货')])
    from app.services.product_resolver_service import match_product
    product = match_product(db.query(Product).all(), POSTAL.split('X1')[0])
    assert product is not None
    product.active = False
    db.commit()
    assert commit(client, data).status_code == 409
    assert db.query(Order).count() == 0


def test_legacy_unknown_status_does_not_create_false_source_revision(env):
    import hashlib
    import json
    client, db, _ = env
    data = preview(client, [('FEE', FEE, 30, '合成旧未知状态')])
    assert commit(client, data).status_code == 200
    version = db.query(OrderSourceVersion).one()
    version.snapshot = {**version.snapshot, 'commercial_status': 'paid'}
    old_content = {k: v for k, v in version.snapshot.items() if k not in {'filename', 'source_sheet', 'source_row'}}
    version.fingerprint = hashlib.sha256(json.dumps(old_content, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    db.commit()
    again = preview(client, [('FEE', FEE, 30, '合成旧未知状态')])
    assert again['rows'][0]['decision'] == 'duplicate'
    assert commit(client, again).status_code == 200
    assert db.query(OrderSourceVersion).count() == 1


def test_manual_coverage_survives_delivery_edit_and_requires_reconfirmation(env):
    client, db, _ = env
    data = preview(client, [('SUB', POSTAL, 120, '卖家已发货')], settings={'mode': 'historical'})
    sid = data['session_id']
    candidate = client.get('/api/order-coverage/candidates', params={'import_session_id': sid}).json()['rows'][0]
    plan = client.post('/api/order-coverage/preview', json={'import_session_id': sid, 'reason': '合成原订期', 'changes': [{
        'key': candidate['key'], 'expected_version': candidate['version'],
        'coverage_start_date': '2026-02-01', 'coverage_end_date': '2026-07-31',
    }]})
    assert plan.status_code == 200, plan.text
    applied = client.post('/api/order-coverage/apply', json={'preview_id': plan.json()['preview_id']})
    assert applied.status_code == 200, applied.text
    assert applied.json()['import_version'] == 2
    data = client.get(f'/api/order-import/sessions/{sid}').json()
    edited = review(client, data, 'SUB', 'delivery', item_index=0, value='zto_mf')
    assert edited.status_code == 200, edited.text
    assert edited.json()['rows'][0]['items'][0]['coverage_start_date'] == '2026-02-01'
    assert commit(client, edited.json()).status_code == 409
    confirmed = review(client, edited.json(), 'SUB', 'coverage', item_index=0)
    assert confirmed.status_code == 200, confirmed.text
    assert commit(client, confirmed.json()).status_code == 200
    assert db.query(Order).one().items[0].coverage_end_date.isoformat() == '2026-07-31'
    assert db.query(Order).one().items[0].term_start_month == '2026-02'


def test_existing_and_batch_matches_are_not_both_reported_as_unique(env):
    from app.models import FulfillmentTarget
    from app.order_import_cache import get_order_import_session
    client, db, _ = env
    assert commit(client, preview(client, [('EXISTING', POSTAL, 120, '卖家已发货')])).status_code == 200
    target = db.query(FulfillmentTarget).one()
    target.recipient_phone = '00000000000'
    db.commit()
    data = preview(client, [('SUB', POSTAL, 120, '卖家已发货'), ('FEE', FEE, 30, '卖家已发货')], when='2026-03-15')
    payload = get_order_import_session(data['session_id'])
    payload['rows'][0]['order_create']['items'][0]['targets'][0]['recipient_phone'] = '00000000000'
    next(r for r in payload['sources'] if r['kind'] == 'shipping_fee')['snapshot']['recipient_phone'] = '00000000000'
    candidates = fee_candidates(client, data)
    assert len(candidates) == 2
    assert all(candidate['confidence'] == 'possible' for candidate in candidates)


def test_status_skip_then_restore_keeps_review_audit(env):
    client, db, _ = env
    data = preview(client, [('SUB', POSTAL, 120, '合成未知状态')])
    skipped = review(client, data, 'SUB', 'status', value='pending_payment').json()
    restored = review(client, skipped, 'SUB', 'status', value='paid')
    assert restored.status_code == 200, restored.text
    assert commit(client, restored.json()).status_code == 200
    assert db.query(OrderEvent).filter(OrderEvent.payload_json['operation'].as_string() == 'import_review').count() == 2
