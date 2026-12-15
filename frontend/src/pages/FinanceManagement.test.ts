import { QueryClient } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import api from '../api/client';
import { createPartner, updatePartner } from '../api/contracts';
import {
  channelReturnQueryKeys, createChannelReturnReceipt, deleteChannelReturnReceipt, invoiceQueryKeys,
  listChannelReturnReceipts, settlementQueryKeys,
} from '../api/finance';
import { invalidateLogisticsSyncDomain, invalidateOrderDomain } from '../api/invalidation';
import { refundOrder } from '../api/orders';
import { getMakeupFreightReconciliation, makeupFreightQueryKeys } from '../api/shippingDetails';
import type { RefundPayload } from '../api/orders';
import type { MakeupFreightReconciliationParams } from '../api/shippingDetails';

vi.mock('../api/client', () => ({ default: { get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn() } }));

beforeEach(() => vi.clearAllMocks());

describe('阶段 3 前端财务契约', () => {
  it('退报款增删只走独立端点，查询透传收款日期和分页', async () => {
    const params = { partner_id: 7, date_from: '2026-07-01', date_to: '2026-07-31', page: 2, page_size: 20 };
    const receipt = { partner_id: 7, settlement_id: 12, amount: '103.20', received_date: '2026-07-15', reference_no: 'TEST' };
    const aggregate = { rows: [], total: 25, total_amount: '1030.20' };
    vi.mocked(api.get).mockResolvedValueOnce({ data: aggregate });

    expect((await listChannelReturnReceipts(params)).data).toEqual(aggregate);
    await createChannelReturnReceipt(receipt);
    await deleteChannelReturnReceipt(21);
    expect(api.get).toHaveBeenCalledWith('/finance/channel-returns', { params });
    expect(api.post).toHaveBeenCalledWith('/finance/channel-returns', receipt);
    expect(api.delete).toHaveBeenCalledWith('/finance/channel-returns/21');
  });

  it('刷新所有退报款筛选和分页，不失效发票或结算查询', async () => {
    const queryClient = new QueryClient();
    const returnKeys = [channelReturnQueryKeys.list({ page: 1 }), channelReturnQueryKeys.list({ partner_id: 7, page: 2 })];
    const otherKeys = [invoiceQueryKeys.orders(), settlementQueryKeys.list()];
    [...returnKeys, ...otherKeys].forEach(key => queryClient.setQueryData(key, []));

    await queryClient.invalidateQueries({ queryKey: channelReturnQueryKeys.all });

    returnKeys.forEach(key => expect(queryClient.getQueryState(key)?.isInvalidated).toBe(true));
    otherKeys.forEach(key => expect(queryClient.getQueryState(key)?.isInvalidated).toBe(false));
    queryClient.clear();
  });

  it('中通对账透传责任、日期与分页，并返回服务端汇总', async () => {
    const params: MakeupFreightReconciliationParams = {
      responsibility: 'zto', start_date: '2026-07-01', end_date: '2026-07-31', page: 2, page_size: 20,
    };
    const aggregate = { rows: [], total: 24, summary: {
      total_rows: 24, total_copies: 45, freight_exempt_rows: 24, freight_exempt_copies: 45, billable_rows: 0, billable_copies: 0,
    } };
    vi.mocked(api.get).mockResolvedValueOnce({ data: aggregate });

    expect((await getMakeupFreightReconciliation(params)).data).toEqual(aggregate);
    expect(api.get).toHaveBeenCalledWith('/shipping/makeup-freight-reconciliation', { params });
  });

  it('退款和物流域刷新覆盖补发对账的全部分类和分页', async () => {
    const queryClient = new QueryClient();
    const allKey = makeupFreightQueryKeys.list({ page: 1 });
    const ztoKey = makeupFreightQueryKeys.list({ responsibility: 'zto', page: 2 });
    queryClient.setQueryData(allKey, []);
    queryClient.setQueryData(ztoKey, []);

    await invalidateOrderDomain(queryClient, { orderId: 7, includeFinance: true, includePostal: true, includeLogistics: true });
    expect(queryClient.getQueryState(allKey)?.isInvalidated).toBe(true);
    expect(queryClient.getQueryState(ztoKey)?.isInvalidated).toBe(true);

    queryClient.setQueryData(allKey, []);
    queryClient.setQueryData(ztoKey, []);
    await invalidateLogisticsSyncDomain(queryClient, { issueId: 4 });
    expect(queryClient.getQueryState(allKey)?.isInvalidated).toBe(true);
    expect(queryClient.getQueryState(ztoKey)?.isInvalidated).toBe(true);
    queryClient.clear();
  });

  it('一次退款请求原样提交多明细和补发；仅退款时不增加补发载荷', async () => {
    const payload: RefundPayload = { amount: '10.00', item_ids: [4, 5], makeup: {
      issue_numbers: [2645, 2646], copies: 1, recipient_name: '测试收件人', recipient_address: '测试地址', responsibility: 'non_zto',
    } };
    await refundOrder(22, payload);
    await refundOrder(22, { amount: '2.00' });
    expect(api.post).toHaveBeenNthCalledWith(1, '/orders/22/refund', payload);
    expect(api.post).toHaveBeenNthCalledWith(2, '/orders/22/refund', { amount: '2.00' });
  });

  it('创建和更新机构时保留退报款开关的 false 和 true', async () => {
    await createPartner({ name: '测试机构', has_return_business: false });
    await updatePartner(7, { has_return_business: true });
    expect(api.post).toHaveBeenCalledWith('/partners', { name: '测试机构', has_return_business: false });
    expect(api.put).toHaveBeenCalledWith('/partners/7', { has_return_business: true });
  });
});
