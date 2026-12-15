import { renderToStaticMarkup } from 'react-dom/server';
import type { ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { FulfillmentTargetOut, OrderCommercialStatus, OrderOut, OrderStatus } from '../api/orders';
import type { PostalDelivery } from '../api/postal';
import OrderDetail from './OrderDetail';

const state = vi.hoisted(() => ({
  role: 'admin',
  tab: 'items',
  status: 'active' as OrderStatus,
  commercialStatus: 'pending_payment' as OrderCommercialStatus,
}));
vi.mock('../contexts/AuthContext', async () => {
  const { capabilitiesForRole } = await import('../permissions');
  return { useAuth: () => capabilitiesForRole(state.role) };
});
vi.mock('react-router-dom', () => ({
  useNavigate: () => vi.fn(), useParams: () => ({ id: '21' }), useLocation: () => ({ state: null, search: '' }),
}));
vi.mock('./OrderSources', () => ({ default: () => null }));
vi.mock('./SourceFinancialSummary', () => ({ default: () => null }));
vi.mock('@tanstack/react-query', () => ({
  useQueryClient: vi.fn(), useMutation: () => ({ isPending: false }), useQueries: () => [],
  useQuery: ({ queryKey }: { queryKey: unknown[] }) => {
    if (queryKey[0] === 'orders' && queryKey[1] === 'detail' && queryKey.length === 3) {
      const items = state.tab === 'shipping' ? order.items.map(item => ({ ...item, delivery_method: 'zto_mf' })) : order.items;
      return { data: { ...order, items, status: state.status, commercial_status: state.commercialStatus } };
    }
    if (queryKey[0] === 'postalDeliveries') return { data: { rows: deliveries, total: deliveries.length } };
    return {};
  },
}));
vi.mock('antd', async (importOriginal) => {
  const actual = await importOriginal<typeof import('antd')>();
  return { ...actual, Tabs: ({ items }: { items: { key: string; children: ReactNode }[] }) => items.find(({ key }) => key === state.tab)?.children };
});

function target(id: number, channel: 'post_office' | 'zto_outsource', name: string): FulfillmentTargetOut {
  return {
    id, quantity: 1, status: 'active', recipient_name: name, recipient_phone: null, recipient_postal_code: null,
    recipient_address: `${name}的目标地址`, shipping_channel: channel, resolved_shipping_channel: channel,
    effective_from_issue: null, effective_until_issue: null, notes: null,
  };
}
function delivery(id: number, targetId: number, name: string, overrides: Partial<PostalDelivery> = {}): PostalDelivery {
  return {
    id, year: 2026, delivery_no: `TEST-${id}`, order_id: 21, order_item_id: 31, fulfillment_target_id: targetId,
    order_code: 'TEST-21', external_order_no: null, recipient_name: name, recipient_phone: null,
    recipient_province: null, recipient_city: null, recipient_district: null, recipient_address: `${name}的邮局地址`,
    recipient_postal_code: null, product: null, copies: 1, amount: null, coverage_start_date: null,
    coverage_end_date: null, source_channel: null, distribution_unit_id: null, distribution_unit_name: null,
    salesperson: null, remittance_name: null, source_type: 'order_generated', link_status: 'linked', link_message: null,
    ...overrides,
  };
}
const order: OrderOut = {
  id: 21, order_code: 'TEST-21', external_order_no: null, order_date: '2026-01-01', entry_method: 'manual',
  source_platform: null, source_store: null, campaign: null, payer_name: '测试付款主体', payer_contact: null,
  payment_method: null, payment_collector: null, total_amount: '300', paid_amount: '100', invoice_required: false,
  invoice_title: null, invoice_tax_no: null, invoice_recipient_email: null, invoice_state: 'not_required',
  normal_invoiced_amount: '0', remaining_invoice_amount: '0', needs_red_reversal: false, status: 'active',
  commercial_status: 'pending_payment', refunded_amount: '0', outstanding_amount: '200', notes: null,
  created_at: '2026-01-01', updated_at: '2026-01-01', refunds: [], payments: [], items: [{
    id: 31, publication: 'cbj', publication_format: 'paper', fulfillment_type: 'subscription', billing_type: 'paid',
    subscription_term: 'half_year', delivery_method: 'post_office', term_start_month: null,
    coverage_start_date: null, coverage_end_date: null, issue_number: null, total_quantity: 2, unit_price: '150', subtotal: '300',
    expected_issues_at_creation: null, status: 'active', notes: null,
    progress: { expected_at_creation: null, current_expected: null, drift: null, synced_count: 0, shipped_count: 0, skipped_count: 0 },
    allocations: [{
      id: 41, version_no: 1, effective_from_issue: null, effective_until_issue: null, change_reason: null, created_at: '2026-01-01',
      targets: [target(51, 'post_office', '订单中的邮局收件人'), target(52, 'zto_outsource', '当前中通收件人')],
    }],
  }],
};
const deliveries = [
  delivery(1, 52, '中通目标旧邮局收件人'),
  delivery(2, 51, '已结束邮局段收件人', { coverage_end_date: '2000-01-01' }),
  delivery(3, 999, '订单中的邮局收件人'),
  delivery(4, 51, '当前邮局收件人'),
  delivery(5, 51, '未来邮局段收件人', { coverage_start_date: '9999-12-31' }),
];

describe('订单详情', () => {
  beforeEach(() => Object.assign(state, { role: 'admin', tab: 'items', status: 'active', commercialStatus: 'pending_payment' }));

  it('操作员保留编辑入口，收款、邮局变更和发货同步由管理员执行', () => {
    state.role = 'operator';
    state.tab = 'fulfillment-dossier';
    const items = renderToStaticMarkup(<OrderDetail />);
    expect(items).toMatch(/编\s*辑/);
    expect(items).not.toMatch(/修改收件信息|记一笔收款|取消订单|记退款/);
    state.tab = 'payments';
    expect(renderToStaticMarkup(<OrderDetail />)).not.toContain('记一笔收款');
    state.tab = 'shipping';
    expect(renderToStaticMarkup(<OrderDetail />)).not.toMatch(/预览同步|确认同步|同步全部期/);
    state.role = 'admin';
    expect(renderToStaticMarkup(<OrderDetail />)).toContain('同步全部期');
  });

  it.each(['items', 'fulfillment-dossier'])('在 %s 只使用同目标当前邮局地址，中通目标保留自身地址', (tab) => {
    state.tab = tab;
    const html = renderToStaticMarkup(<OrderDetail />);
    expect(html).toContain('当前邮局收件人的邮局地址');
    expect(html).toContain('当前中通收件人的目标地址');
    expect(html).not.toContain('中通目标旧邮局收件人');
    expect(html).not.toContain('已结束邮局段收件人');
    expect(html).not.toContain('未来邮局段收件人');
  });

  it('只为未取消的生效订单开放所有收款入口', () => {
    state.tab = 'payments';
    expect(renderToStaticMarkup(<OrderDetail />).match(/记一笔收款/g)).toHaveLength(3);
    state.commercialStatus = 'cancelled';
    expect(renderToStaticMarkup(<OrderDetail />)).not.toContain('记一笔收款');
    state.commercialStatus = 'pending_payment';
    state.status = 'draft';
    expect(renderToStaticMarkup(<OrderDetail />)).not.toContain('记一笔收款');
  });
});
