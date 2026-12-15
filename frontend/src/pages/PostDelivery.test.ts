import { beforeEach, describe, expect, it, vi } from 'vitest';
import api from '../api/client';
import {
  createComplaintMakeup,
  generatePostalRenewals,
  getPostalRenewalPeriodMismatches,
  getPostalReplacementPeriodMismatch,
  getSelectedPostalRenewalMismatches,
  listDeliveries,
  markPostalDeliveryGiftKept,
  replacePostalDelivery,
} from '../api/postal';
import type { PostalDeliveryReplacePayload, PostalRenewalRow } from '../api/postal';

vi.mock('../api/client', () => ({ default: { get: vi.fn(), post: vi.fn() } }));

const dates = {
  entitlement_start_date: '2027-04-04',
  entitlement_end_date: '2027-12-30',
  proposed_start_date: '2027-04-01',
  proposed_end_date: '2027-12-31',
};

function renewalRow(id: number, overrides: Partial<PostalRenewalRow> = {}): PostalRenewalRow {
  return {
    ...dates, fulfillment_target_id: id, order_id: 1, order_item_id: 2, order_code: 'TEST-1',
    external_order_no: null, recipient_name: '测试收件人', recipient_phone: null, recipient_address: '测试地址',
    product: '报纸', copies: 1, previous_delivery_id: null, previous_delivery_no: null, previous_end_date: null,
    proposed_amount: '0', status: 'pending', overlap_delivery_id: null, overlap_delivery_no: null, ...overrides,
  };
}

const apiError = (detail: unknown, status = 409) => ({ response: { status, data: { detail } } });

beforeEach(() => vi.clearAllMocks());

describe('邮局换人顶替', () => {
  it('传递坑位筛选参数及无顶替操作', async () => {
    await listDeliveries({ slot_status: 'pending_replacement', page: 1 });
    await markPostalDeliveryGiftKept(12);
    expect(api.get).toHaveBeenCalledWith('/postal/deliveries', { params: { slot_status: 'pending_replacement', page: 1 } });
    expect(api.post).toHaveBeenCalledWith('/postal/deliveries/12/mark-gift-kept');
  });

  it('提交独立的交接及正式订期，人工确认前不会传入差异确认标记', async () => {
    const request: PostalDeliveryReplacePayload = {
      recipient_name: '测试新收件人', new_order_id: 23, handover_start_date: '2027-03-19',
      handover_end_date: '2027-03-31', formal_start_date: '2027-04-01', formal_end_date: '2027-12-31',
    };
    await replacePostalDelivery(12, request);
    expect(api.post).toHaveBeenNthCalledWith(1, '/postal/deliveries/12/replace', request);
    expect(vi.mocked(api.post).mock.calls[0][1]).not.toHaveProperty('confirm_period_mismatch');
    await replacePostalDelivery(12, { ...request, confirm_period_mismatch: true });
    expect(api.post).toHaveBeenNthCalledWith(2, '/postal/deliveries/12/replace', { ...request, confirm_period_mismatch: true });
  });

  it('仅将含完整日期对比的 409 识别为可确认的顶替订期差异', () => {
    const detail = { message: '订期范围不一致', ...dates, entitlement_end_date: null };
    expect(getPostalReplacementPeriodMismatch(apiError(detail))).toEqual(detail);
    expect(getPostalReplacementPeriodMismatch(apiError(detail, 422))).toBeNull();
    expect(getPostalReplacementPeriodMismatch(apiError('只有正常或待顶替台账可以换人顶替'))).toBeNull();
    expect(getPostalReplacementPeriodMismatch(apiError({ ...detail, proposed_end_date: undefined }))).toBeNull();
  });
});

describe('待续投非整月确认', () => {
  it('只核对选中的、可生成的、明确有差异的记录', () => {
    const rows = [
      renewalRow(1, { has_period_mismatch: true }),
      renewalRow(2, { has_period_mismatch: false }),
      renewalRow(3, { has_period_mismatch: true }),
      renewalRow(4, { has_period_mismatch: true, status: 'needs_link' }),
      renewalRow(5),
      renewalRow(6, { has_period_mismatch: true }),
    ];
    expect(getSelectedPostalRenewalMismatches(rows, [1, 2, 4, 5, 6]).map((row) => row.fulfillment_target_id)).toEqual([1, 6]);
    expect(getSelectedPostalRenewalMismatches(rows, [2, 4, 5])).toEqual([]);
  });

  it('支持生成时服务端发现的差异，但不会确认不属于本次选择的差异', () => {
    const row = { ...dates, fulfillment_target_id: 6 };
    expect(getPostalRenewalPeriodMismatches(apiError({ rows: [row] }), [6])).toEqual([row]);
    expect(getPostalRenewalPeriodMismatches(apiError({ rows: [row] }), [7])).toEqual([]);
    expect(getPostalRenewalPeriodMismatches(apiError({ rows: [row, { fulfillment_target_id: 7 }] }), [6, 7])).toEqual([]);
  });

  it('生成请求只有在明确确认后才发送 confirm_period_mismatch: true', async () => {
    await generatePostalRenewals('2027-04', [1, 6]);
    await generatePostalRenewals('2027-04', [1, 6], true);
    expect(api.post).toHaveBeenNthCalledWith(1, '/postal/renewals/generate', { target_month: '2027-04', fulfillment_target_ids: [1, 6] });
    expect(api.post).toHaveBeenNthCalledWith(2, '/postal/renewals/generate', {
      target_month: '2027-04', fulfillment_target_ids: [1, 6], confirm_period_mismatch: true,
    });
  });
});

it('中通补发保留办单员选择的运费责任归属', async () => {
  const payload = { items: [{ issue_number: 1, quantity: 1 }], responsibility: 'zto' } as const;
  const request = { ...payload, items: [...payload.items] };
  await createComplaintMakeup(42, request);
  expect(api.post).toHaveBeenCalledWith('/postal/tickets/42/makeups', request);
});
