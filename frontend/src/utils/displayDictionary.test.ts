import { describe, expect, it, vi } from 'vitest';
import type { FulfillmentAllocationOut, FulfillmentTargetOut, OrderItemOut } from '../api/orders';
import type { PostalDelivery } from '../api/postal';
import {
  channelDemandStatusMeta, computeInvoiceReversalMetrics, formatMoney, formatUnitCost, invoiceStatusMeta, invoiceTypeMeta,
  effectiveTargets, orderCommercialStatusMeta, orderStatusMeta, paymentMethodMeta, resolveEffectiveRecipient, salesSourceMeta,
} from './displayDictionary';
import type { InvoiceReversalInput } from './displayDictionary';

const sampleInvoiceOrder = {
  total_amount: '100.00',
  refunded_amount: '50.00',
  normal_invoiced_amount: '70.00',
  order_voided: false,
  invoices: [{ invoice_type: 'normal', amount: '70.00' }],
} satisfies InvoiceReversalInput;

function target(overrides: Partial<FulfillmentTargetOut> = {}): FulfillmentTargetOut {
  return {
    id: 9, status: 'active', recipient_name: '测试收报人', recipient_address: '测试原地址',
    recipient_phone: null, recipient_postal_code: null, shipping_channel: 'zto_outsource',
    quantity: 1, effective_from_issue: null, effective_until_issue: null, notes: null,
    ...overrides,
  };
}

function allocation(version_no: number, targets: FulfillmentTargetOut[], effective_until_issue: number | null = null): FulfillmentAllocationOut {
  return { id: version_no, version_no, targets, effective_from_issue: null, effective_until_issue, change_reason: null, created_at: '2026-01-01' };
}

function item(allocations: FulfillmentAllocationOut[], overrides: Partial<Pick<OrderItemOut, 'id' | 'status' | 'delivery_method'>> = {}) {
  return { id: 7, status: 'active', delivery_method: 'post_office', allocations, ...overrides } as const;
}

function postalDelivery(overrides: Partial<PostalDelivery> = {}): PostalDelivery {
  return {
    id: 1, year: 2026, delivery_no: 'TEST', order_id: 3, order_item_id: 7, fulfillment_target_id: 9,
    order_code: null, external_order_no: null, recipient_name: '测试台账收报人', recipient_phone: null,
    recipient_province: null, recipient_city: null, recipient_district: null, recipient_address: '测试邮局现址',
    recipient_postal_code: null, product: null, copies: 1, amount: null, coverage_start_date: null,
    coverage_end_date: null, source_channel: null, distribution_unit_id: null, distribution_unit_name: null,
    salesperson: null, remittance_name: null, source_type: 'order_generated', link_status: 'linked', link_message: null,
    ...overrides,
  };
}

describe('display dictionary', () => {
  it('uses the standard labels and gives every entry a semantic tone and tag color', () => {
    expect(orderStatusMeta.active).toEqual({ label: '生效', tone: 'success', tagColor: 'green' });
    expect(orderCommercialStatusMeta.partial_refund).toEqual({ label: '部分退款', tone: 'warning', tagColor: 'volcano' });
    expect(invoiceStatusMeta.pending.label).toBe('待开票');
    expect(invoiceStatusMeta.issued.label).toBe('已开票');
    expect(invoiceStatusMeta.needs_red_reversal).toEqual({ label: '需冲红', tone: 'danger', tagColor: 'red' });
    expect(invoiceTypeMeta.normal.label).toBe('正票');
    expect(invoiceTypeMeta.red_reversal.label).toBe('红冲');
    expect(channelDemandStatusMeta.void).toMatchObject({ label: '已撤回', tone: 'danger' });
    expect(paymentMethodMeta.corporate_transfer.label).toBe('对公转账');
  });

  it('normalizes known aliases without erasing unrecognized or missing sales sources', () => {
    expect(salesSourceMeta(' CBJ+ ')).toEqual({ label: '微信小程序', tone: 'success', tagColor: 'green' });
    expect(salesSourceMeta('自定义来源')).toEqual({ label: '自定义来源', tone: 'neutral', tagColor: 'default' });
    expect(salesSourceMeta(null).label).toBe('未记录平台');
  });
});

describe('formatMoney', () => {
  it('keeps four decimals for unit costs and distinguishes missing costs from zero', () => {
    expect(formatUnitCost('0.0049')).toBe('¥0.0049');
    expect(formatUnitCost(0)).toBe('¥0.0000');
    expect(formatUnitCost(null)).toBe('—');
  });

  it('formats valid amounts with a fixed prefix, grouping and two decimal places', () => {
    expect(formatMoney('12345.6')).toBe('¥12,345.60');
    expect(formatMoney(-1200)).toBe('¥-1,200.00');
    expect(formatMoney('1.005')).toBe('¥1.01');
    expect(formatMoney(0, '—')).toBe('¥0.00');
  });

  it.each([null, undefined, '', '  ', 'not-a-number', NaN, Infinity])('falls back for %s', value => {
    expect(formatMoney(value)).toBe('¥0.00');
    expect(formatMoney(value, '—')).toBe('—');
  });
});

describe('computeInvoiceReversalMetrics', () => {
  it('uses receivable minus refunds, not cash collected, for the remaining invoice allowance', () => {
    expect(computeInvoiceReversalMetrics(sampleInvoiceOrder)).toEqual({
      effectiveInvoicable: 50, normalInvoiced: 70, redReversed: 0, netInvoiced: 70,
      requiredRedReversal: 20, remainingNormal: 0,
    });
  });

  it('subtracts absolute red reversals across records', () => {
    const result = computeInvoiceReversalMetrics({
      ...sampleInvoiceOrder,
      invoices: [...sampleInvoiceOrder.invoices,
        { invoice_type: 'red_reversal', amount: '-7.55' }, { invoice_type: 'red_reversal', amount: '2.45' }],
    });
    expect(result).toMatchObject({ redReversed: 10, netInvoiced: 60, requiredRedReversal: 10, remainingNormal: 0 });
  });

  it('zeros the invoice allowance after full refunds or voiding, but keeps outstanding reversals', () => {
    for (const change of [{ refunded_amount: '100' }, { order_voided: true }, { commercial_status: 'refunded' }, { commercial_status: 'cancelled' }] as const) {
      expect(computeInvoiceReversalMetrics({ ...sampleInvoiceOrder, ...change })).toMatchObject({
        effectiveInvoicable: 0, remainingNormal: 0, requiredRedReversal: 70,
      });
    }
  });

  it('uses the backend remaining amount when provided and calculates it from net invoices otherwise', () => {
    const row = { ...sampleInvoiceOrder, normal_invoiced_amount: 30, invoices: [{ invoice_type: 'red_reversal', amount: '-10' }] } satisfies InvoiceReversalInput;
    expect(computeInvoiceReversalMetrics(row)).toMatchObject({ remainingNormal: 30, netInvoiced: 20 });
    expect(computeInvoiceReversalMetrics({ ...row, remaining_invoice_amount: '0.00' }).remainingNormal).toBe(0);
    expect(computeInvoiceReversalMetrics({
      ...row, invoices: [{ invoice_type: 'red_reversal', amount: null }],
    }).remainingNormal).toBe(0);
  });

  it('uses authoritative reversal metrics when supplied by the caller', () => {
    const result = computeInvoiceReversalMetrics({
      ...sampleInvoiceOrder, effective_invoicable_amount: '0.00', required_red_reversal_amount: '55.00',
    });
    expect(result).toMatchObject({ effectiveInvoicable: 0, requiredRedReversal: 55, remainingNormal: 0 });
  });

  it('falls back to the refund only for historical normal invoices with a missing amount and a backend warning', () => {
    const row = { ...sampleInvoiceOrder, normal_invoiced_amount: '0', invoices: [{ invoice_type: 'normal', amount: null }] } satisfies InvoiceReversalInput;
    expect(computeInvoiceReversalMetrics({ ...row, needs_red_reversal: true }).requiredRedReversal).toBe(50);
    expect(computeInvoiceReversalMetrics({ ...row, needs_red_reversal: false }).requiredRedReversal).toBe(0);
    expect(computeInvoiceReversalMetrics({ ...row, needs_red_reversal: true, invoices: [] }).requiredRedReversal).toBe(0);
    expect(computeInvoiceReversalMetrics({
      ...sampleInvoiceOrder, invoices: [...sampleInvoiceOrder.invoices, { invoice_type: 'red_reversal', amount: null }],
    })).toMatchObject({ remainingNormal: 0, requiredRedReversal: 0 });
    expect(computeInvoiceReversalMetrics({
      ...sampleInvoiceOrder, commercial_status: 'cancelled', refunded_amount: 0,
    })).toMatchObject({ remainingNormal: 0, requiredRedReversal: 0 });
  });

  it('rounds to cents and never reports a negative net balance or a second reversal after over-reversing', () => {
    expect(computeInvoiceReversalMetrics({ ...sampleInvoiceOrder, normal_invoiced_amount: '50.005' }).requiredRedReversal).toBe(0.01);
    const result = computeInvoiceReversalMetrics({ ...sampleInvoiceOrder, invoices: [{ invoice_type: 'red_reversal', amount: -71 }] });
    expect(result).toMatchObject({ netInvoiced: 0, requiredRedReversal: 0, remainingNormal: 0 });
  });
});

describe('resolveEffectiveRecipient', () => {
  it('uses the last published issue until the next address or delivery version becomes effective', () => {
    vi.useFakeTimers();
    try {
      vi.setSystemTime(new Date(2026, 5, 14, 12));
      const original = target({ replaced_by_target_id: 10, shipping_channel: 'post_office' });
      const moved = target({ id: 10, effective_recipient: {
        recipient_name: '变更后收件人', recipient_address: '已生效工单地址',
        recipient_phone: null, recipient_postal_code: null,
      } });
      const entry = {
        ...item([allocation(1, [original], 100), { ...allocation(2, [moved]), effective_from_issue: 101 }]),
        delivery_segments: [
          { target_id: 9, from_issue: 99, until_issue: 100, start_date: '2026-06-01', end_date: '2026-06-08', shipping_channel: 'post_office' as const },
          { target_id: 10, from_issue: 101, until_issue: 110, start_date: '2026-06-15', end_date: '2026-08-17', shipping_channel: 'zto_outsource' as const },
        ],
      };
      const order = { id: 3, items: [entry] };
      expect(effectiveTargets(entry)).toEqual([original]);
      expect(effectiveTargets({ ...entry, delivery_segments: [] })).toEqual([original]);
      expect(effectiveTargets({ ...entry, delivery_segments: entry.delivery_segments.slice(1) })).toEqual([original]);
      expect(resolveEffectiveRecipient(order, [postalDelivery()])?.postal_delivery_id).toBe(1);
      expect(resolveEffectiveRecipient(order, [], 10)).toBeNull();
      vi.setSystemTime(new Date(2026, 5, 15, 12));
      expect(effectiveTargets(entry)).toEqual([moved]);
      expect(resolveEffectiveRecipient(order, [postalDelivery()], 10)).toMatchObject({
        recipient_name: '变更后收件人', recipient_address: '已生效工单地址', postal_delivery_id: null,
      });
    } finally {
      vi.useRealTimers();
    }
  });

  it('returns null rather than substituting the payer or a cancelled, historical, suspended, or replaced target', () => {
    const order = { id: 3, payer_name: '测试付款方', items: [
      item([allocation(1, [target()])], { status: 'cancelled' }),
      item([allocation(1, [target()], 118)]),
      item([allocation(1, [target()]), allocation(2, [
        target({ status: 'suspended' }), target({ status: 'replaced' }), target({ replaced_by_target_id: 12 }),
      ])]),
    ] };
    expect(resolveEffectiveRecipient(order, [postalDelivery()])).toBeNull();
  });

  it('uses the newest open allocation without mutating incoming allocation order', () => {
    const allocations = [allocation(1, [target({ id: 8 })]), allocation(2, [target()]), allocation(3, [target({ id: 10 })], 117)];
    const order = { id: 3, items: [item(allocations)] };
    expect(resolveEffectiveRecipient(order)?.fulfillment_target_id).toBe(9);
    expect(allocations.map(row => row.version_no)).toEqual([1, 2, 3]);
  });

  it('does not use an old postal record for a converted ZTO target or a target explicitly set to ZTO', () => {
    for (const candidate of [target({ resolved_shipping_channel: 'zto_outsource' }), target()]) {
      const order = { id: 3, items: [item([allocation(1, [candidate])])] };
      expect(resolveEffectiveRecipient(order, [postalDelivery()])).toMatchObject({
        recipient_name: '测试收报人', recipient_address: '测试原地址', postal_delivery_id: null,
      });
    }
  });

  it('uses only same-target postal records in effect, not past/future segments or same-name guesses', () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date(2026, 5, 15, 12));
    try {
      const order = { id: 3, items: [item([allocation(1, [target({ resolved_shipping_channel: 'post_office' })])])] };
      const deliveries = [
        postalDelivery({ id: 5, coverage_end_date: '2026-04-30' }),
        postalDelivery({ id: 4, coverage_start_date: '2026-07-01' }),
        postalDelivery({ id: 3, order_id: 4 }),
        postalDelivery({ id: 2, fulfillment_target_id: 5, recipient_name: '测试收报人' }),
        postalDelivery({ id: 1, coverage_start_date: '2026-05-01', coverage_end_date: '2026-06-30' }),
      ];
      expect(resolveEffectiveRecipient(order, deliveries)).toMatchObject({
        recipient_name: '测试台账收报人', recipient_address: '测试邮局现址', postal_delivery_id: 1,
      });
      expect(resolveEffectiveRecipient(order, deliveries.slice(0, 4))?.postal_delivery_id).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });
});
