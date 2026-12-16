import { QueryClient } from '@tanstack/react-query';
import type { QueryKey } from '@tanstack/react-query';
import { describe, expect, it, vi } from 'vitest';
import { demandKeys } from './channelDemands';
import { customerQueryKeys } from './customers';
import { invoiceQueryKeys, settlementQueryKeys } from './finance';
import {
  appQueryKeys, invalidateChannelDemandDomain, invalidateCirculationQueries, invalidateInvoiceDomain, invalidateLogisticsSyncDomain,
  invalidateOrderDomain, invalidatePostalChangeDomain, invalidateReportDomain, invalidateSettlementDomain,
  invalidateChannelReturns, invalidateZtoBillingDomain,
} from './invalidation';
import { orderQueryKeys } from './orders';
import { sourceQueryKeys } from './orderSources';

const orderId = 24;
const issueId = 42;
const issueNumber = 117;
const demandId = 12;
const orderViews = [
  orderQueryKeys.list({ skip: 20, limit: 20 }),
  orderQueryKeys.detail(orderId),
  orderQueryKeys.events(orderId),
  orderQueryKeys.progress(orderId),
  ['orders', 'detail', orderId, 'sync-preview', issueId],
  ['orders', 'portal-summary'],
  ['orders', 'subscription-reminders', { window: '0-30' }],
];
const invoiceViews = [invoiceQueryKeys.orders({ status: 'pending' }), invoiceQueryKeys.orders({ q: 'sample' })];
const postalViews = [
  ['postalDeliveries', { year: 2026 }],
  ['postalDeliveries', 'order', orderId],
  ['postal-deliveries', { orderId }],
  ['postalDelivery', 1],
  ['postalTickets', { type: 'address' }],
  ['postalTickets', 'order', orderId],
  ['postalAddrChanges', { page: 1 }],
  ['postalAddrDetail', 1],
  ['postalRenewals', '2026-01'],
  ['postalRenewals', 'summary', '2026-01'],
];
const logisticsViews = [
  ['logistics-overview', 'workbench'],
  ['logistics-overview', 'periods'],
  ['shippingDetails', issueId, { page: 1 }],
  ['shippingDetailsAll', issueNumber],
  ['shippingDetailsAll', issueNumber, 'waybill-workbench'],
  ['shippingFulfillment', issueId],
  ['shipping', String(issueId)],
  ['waybillImportDraft', issueId],
];
const reportViews = [
  ['report', issueId], ['report', String(issueId)], ['reportSources', issueId], ['issue', String(issueId)],
  ['issues', 0, 100], ['issues', 'history'], ['dashboard'],
];
const demandViews = [
  ['channelDemands', 'list', { status: 'confirmed' }], demandKeys.detail(demandId),
  demandKeys.trace(demandId), demandKeys.trace(demandId + 1), demandKeys.print(issueId), demandKeys.print(issueId + 1),
];

function seedCache(...keys: QueryKey[]) {
  const qc = new QueryClient({ defaultOptions: { queries: { gcTime: Infinity } } });
  keys.forEach(key => qc.setQueryData(key, 'seeded'));
  return { qc, spy: vi.spyOn(qc, 'invalidateQueries') };
}

function expectInvalidated(qc: QueryClient, keys: readonly QueryKey[], expected = true) {
  for (const key of keys) expect(qc.getQueryState(key)?.isInvalidated, JSON.stringify(key)).toBe(expected);
}

describe('appQueryKeys', () => {
  it('uses numeric issue IDs without changing existing key prefixes', () => {
    expect(appQueryKeys.report(issueId)).toEqual(['report', 42]);
    expect(appQueryKeys.shippingDetails(issueId)).toEqual(['shippingDetails', 42]);
    expect(appQueryKeys.shippingDetailsAll(issueNumber)).toEqual(['shippingDetailsAll', 117]);
    expect(appQueryKeys.orderSyncPreview(orderId)).toEqual(['orders', 'detail', 24, 'sync-preview']);
    expect(appQueryKeys.logisticsOverviewWorkbench).toEqual(['logistics-overview', 'workbench']);
    expect(appQueryKeys.logisticsOverviewPeriods).toEqual(['logistics-overview', 'periods']);
    expect(appQueryKeys.settlements).toBe(settlementQueryKeys);
  });
});

describe('cross-domain invalidation', () => {
  it('refreshes combined receipts and candidate delivery targets on cash corrections and address changes', async () => {
    const sources = [
      sourceQueryKeys.list({ pending: true }),
      sourceQueryKeys.detail(7),
      ['order-sources', 'financial-summary', orderId],
      ['order-sources', 7, 'candidates', '合成订户'],
      ['order-sources', 7, 'delivery-options', 12],
    ];
    for (const refresh of [invalidateOrderDomain, invalidatePostalChangeDomain]) {
      const { qc, spy } = seedCache(...sources);
      await refresh(qc, { orderId });
      expectInvalidated(qc, sources);
      expect(spy.mock.calls.filter(([filters]) => filters?.queryKey?.[0] === 'order-sources')).toHaveLength(1);
    }
  });

  it('updates the portal, filtered sales statistics and order search after order writes', async () => {
    const views = [
      ['analytics', 'campaigns', {}],
      ['analytics', 'campaigns', { date_from: '2026-01-01' }],
      ['analytics', 'issues', { date_to: '2026-05-31' }],
      ['analytics', 'bs-circulation', 2026],
      ['analytics', 'outstanding'],
      ['globalSearch', '合成订户'],
    ];
    const { qc } = seedCache(...views);
    await invalidateOrderDomain(qc, { orderId, includeFinance: true, includePostal: true });
    expectInvalidated(qc, views);
  });

  it('refreshes the audit timeline after cash, invoice, stop and waybill actions', async () => {
    const recent = ['operationLogs', 'recent-workbench'];
    for (const refresh of [invalidateOrderDomain, invalidateInvoiceDomain]) {
      const { qc } = seedCache(recent);
      await refresh(qc, { orderId });
      expectInvalidated(qc, [recent]);
    }
    const logViews = [recent, ['operationLogs', 'issue', issueNumber], ['operationLogs', 42]];
    const stop = seedCache(...logViews);
    await invalidateOrderDomain(stop.qc, { orderId, includeLogistics: true });
    expectInvalidated(stop.qc, logViews);
    const waybill = seedCache(...logViews);
    await invalidateLogisticsSyncDomain(waybill.qc, { issueId });
    expectInvalidated(waybill.qc, logViews);
  });

  it('refreshes the customer total, filtered lists and old and new recipient details after address changes', async () => {
    const customers = [
      customerQueryKeys.list({ page: 1, page_size: 1 }),
      customerQueryKeys.list({ search: '合成旧址', page: 2, page_size: 20 }),
      customerQueryKeys.detail('合成读者', '00000000001'),
      customerQueryKeys.detail('合成读者', null),
    ];
    for (const refresh of [invalidateOrderDomain, invalidatePostalChangeDomain]) {
      const { qc } = seedCache(...customers);
      await refresh(qc, { orderId });
      expectInvalidated(qc, customers);
    }
  });

  it('refreshes balances, linked documents and batch snapshots without treating return receipts as invoices', async () => {
    const finance = [...appQueryKeys.financeOverview, { entity_code: 'pending' }];
    const batch = [...appQueryKeys.channelBilling, 8];
    const settlements = [settlementQueryKeys.list(), settlementQueryKeys.detail(6), settlementQueryKeys.history(6)];
    const receipts = ['channel-returns', { partner_id: 3 }];
    const all = [finance, batch, ...settlements, receipts, ...invoiceViews];
    const returns = seedCache(...all);
    await invalidateChannelReturns(returns.qc);
    expectInvalidated(returns.qc, [finance, receipts]);
    expectInvalidated(returns.qc, [...settlements, batch, ...invoiceViews], false);
    const billing = seedCache(...all);
    await invalidateSettlementDomain(billing.qc);
    expectInvalidated(billing.qc, [batch, ...settlements, finance, receipts]);
    for (const refresh of [invalidateOrderDomain, invalidateInvoiceDomain]) {
      const { qc } = seedCache(finance);
      await refresh(qc);
      expectInvalidated(qc, [finance]);
    }
  });

  it('refreshes the home metrics and operating analysis after source mutations', async () => {
    const views = [[...appQueryKeys.operations, 'home'], [...appQueryKeys.operations, { month: '2026-12' }]];
    for (const refresh of [
      invalidateOrderDomain, invalidateInvoiceDomain, invalidateChannelReturns, invalidateSettlementDomain,
      invalidateLogisticsSyncDomain, invalidatePostalChangeDomain, invalidateReportDomain, invalidateCirculationQueries,
      invalidateZtoBillingDomain, invalidateChannelDemandDomain,
    ]) {
      const { qc } = seedCache(...views);
      await refresh(qc);
      expectInvalidated(qc, views);
    }
  });

  it('refreshes monthly freight with deliveries, settlements and finance', async () => {
    const freight = [...appQueryKeys.ztoBilling, '2026-12', { status: 'pending' }];
    for (const refresh of [invalidateSettlementDomain, invalidateLogisticsSyncDomain, invalidatePostalChangeDomain]) {
      const { qc } = seedCache(freight);
      await refresh(qc);
      expectInvalidated(qc, [freight]);
    }
    const views = [freight, settlementQueryKeys.detail(4), appQueryKeys.financeOverview, ['operationLogs']];
    const { qc } = seedCache(...views);
    await invalidateZtoBillingDomain(qc);
    expectInvalidated(qc, views);
  });

  it('refreshes issue statistics, channel deliveries and inventory after source changes', async () => {
    const views = [appQueryKeys.circulation(issueId), ['circulation', issueId, 'channels'],
      ['circulation', issueId, 'inventory'], ['circulation', issueId + 1], ['channel-billing', 'preview']];
    for (const refresh of [invalidateCirculationQueries, invalidateOrderDomain, invalidatePostalChangeDomain,
      invalidateReportDomain, invalidateChannelDemandDomain, invalidateLogisticsSyncDomain]) {
      const { qc } = seedCache(...views);
      await refresh(qc);
      expectInvalidated(qc, views);
    }
  });

  it('keeps report and plan projections in sync after stops and report confirmation', async () => {
    const keys = [...logisticsViews, appQueryKeys.report(issueId)];
    const order = seedCache(...keys);
    await invalidateOrderDomain(order.qc, { orderId, includeLogistics: true });
    expectInvalidated(order.qc, keys);
    const report = seedCache(...keys);
    await invalidateReportDomain(report.qc, { issueId });
    expectInvalidated(report.qc, keys);
  });

  it('invalidates order queries and opt-in domains without touching unrelated order details', async () => {
    const otherDetail = orderQueryKeys.detail(orderId + 1);
    const { qc } = seedCache(...orderViews, ...invoiceViews, ...postalViews, ...logisticsViews, otherDetail);
    await invalidateOrderDomain(qc, { orderId, includeFinance: true, includePostal: true, includeLogistics: true });
    expectInvalidated(qc, [...orderViews, ...invoiceViews, ...postalViews, ...logisticsViews]);
    expectInvalidated(qc, [otherDetail], false);
  });

  it('keeps optional domains out of a basic order refresh', async () => {
    const { qc } = seedCache(...orderViews, ...invoiceViews, ...postalViews, ...logisticsViews);
    await invalidateOrderDomain(qc);
    expectInvalidated(qc, orderViews);
    expectInvalidated(qc, [...invoiceViews, ...postalViews, ...logisticsViews], false);
  });

  it('refreshes invoice workbench and the entire order domain after an invoice write', async () => {
    const otherDetail = orderQueryKeys.detail(orderId + 1);
    const { qc, spy } = seedCache(...orderViews, ...invoiceViews, otherDetail);
    await invalidateInvoiceDomain(qc, { orderId });
    expect(spy).toHaveBeenCalledWith({ queryKey: invoiceQueryKeys.all });
    expect(spy).toHaveBeenCalledWith({ queryKey: orderQueryKeys.all });
    expectInvalidated(qc, [...orderViews, ...invoiceViews, otherDetail]);
  });

  it('refreshes orders, number-keyed shipment lists, waybill tools, and both forms of the matching issue', async () => {
    const related = [...orderViews, ...logisticsViews, ['report', issueId], ['report', String(issueId)]];
    const unrelated = [['report', issueId + 1], ['shippingFulfillment', issueId + 1]];
    const { qc } = seedCache(...related, ...unrelated);
    await invalidateLogisticsSyncDomain(qc, { orderId, issueId });
    expectInvalidated(qc, related);
    expectInvalidated(qc, unrelated, false);
  });

  it('refreshes postal ledger, tickets, changes and order views from either change entry point', async () => {
    const { qc } = seedCache(...postalViews, ...orderViews, ...invoiceViews);
    await invalidatePostalChangeDomain(qc, { orderId });
    expectInvalidated(qc, [...postalViews, ...orderViews]);
    expectInvalidated(qc, invoiceViews, false);
  });

  it('refreshes report sources, issue history, and channel demand trace after a report write', async () => {
    const { qc, spy } = seedCache(...reportViews, ...demandViews);
    await invalidateReportDomain(qc, { issueId });
    expect(spy).toHaveBeenCalledWith({ queryKey: demandKeys.all });
    expectInvalidated(qc, [...reportViews, ...demandViews]);
  });

  it('refreshes demand versions and print previews together with report and the correctly spelled logistics overview', async () => {
    const affected = [...reportViews, ...demandViews, ...logisticsViews.slice(0, 2)];
    const { qc, spy } = seedCache(...affected, ['report', issueId + 1]);
    await invalidateChannelDemandDomain(qc, { demandId, issueId });
    expect(spy).toHaveBeenCalledWith({ queryKey: ['logistics-overview'] });
    expectInvalidated(qc, affected);
    expectInvalidated(qc, [['report', issueId + 1]], false);
  });

  it('refreshes all report issues when no issue is known', async () => {
    const { qc } = seedCache(['report', issueId], ['report', String(issueId + 1)]);
    await invalidateChannelDemandDomain(qc, { demandId });
    expectInvalidated(qc, [['report', issueId], ['report', String(issueId + 1)]]);
  });
});
