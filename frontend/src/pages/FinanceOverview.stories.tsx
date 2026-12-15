import type { Meta, StoryObj } from '@storybook/react-vite';
import { http, HttpResponse } from 'msw';
import { reactRouterParameters, withRouter } from 'storybook-addon-remix-react-router';
import { expect, userEvent, waitFor } from 'storybook/test';
import type { FinanceOverviewData, FinanceRow } from '../api/financeOverview';
import FinanceOverview from './FinanceOverview';

const order: FinanceRow = {
  kind: 'order', source_id: 7, document_no: '订单-A', external_no: null, counterparty: '合成客户',
  entity_code: 'press', business_date: '2026-06-30', period: null, related_settlement_id: null,
  order_voided: false, commercial_status: 'partial_refund', direction: 'receivable',
  amount_due: '100.00', cash_amount: '60.00', refunded_amount: '10.00', net_amount: '50.00',
  outstanding: '40.00', invoice_state: 'needs_red_reversal', invoice_balance: '0.00',
  reversal_balance: '10.00', review_reason: null,
};
const settlement: FinanceRow = {
  ...order, kind: 'settlement', source_id: 8, document_no: '结算-B', counterparty: '合成渠道',
  entity_code: 'media', direction: 'payable', commercial_status: null, cash_amount: '20.00',
  refunded_amount: '0.00', net_amount: '20.00', outstanding: '80.00', invoice_state: 'pending',
  invoice_balance: '100.00', reversal_balance: '0.00',
};
const receipt: FinanceRow = {
  ...settlement, kind: 'channel_return', source_id: 9, document_no: '退报-C', related_settlement_id: 8,
  direction: 'receipt', amount_due: null, outstanding: '0.00', invoice_state: 'not_required', invoice_balance: '0.00',
};
const fee: FinanceRow = {
  ...receipt, kind: 'shipping_fee', source_id: 10, document_no: '运费-D', related_settlement_id: null,
  counterparty: '合成平台', entity_code: null, net_amount: null, review_reason: '来源平台或店铺待核对',
};
const data: FinanceOverviewData = {
  rows: [order, settlement, receipt, fee], total: 4, page: 1, page_size: 20,
  summary: {
    receivable: '100.00', payable: '100.00', outstanding_receivable: '40.00', outstanding_payable: '80.00',
    collected: '80.00', refunded: '10.00', net_collected: '70.00', paid: '20.00', invoice: '0.00',
    receive_invoice: '100.00', reversal: '10.00', carry: '0.00', return_amount: '20.00',
    shipping_fee_net: '0.00', review_count: 1, entity_pending_count: 1,
  },
};
const endpoint = '/api/finance-overview';
const success = http.get(endpoint, ({ request }) => {
  const params = new URL(request.url).searchParams;
  if (params.get('task') === 'payable') {
    return HttpResponse.json({ ...data, rows: [settlement], total: 1 });
  }
  if (params.get('q') === '找不到') return HttpResponse.json({ ...data, rows: [], total: 0 });
  return HttpResponse.json(data);
});
const meta = {
  title: '页面/财务工作台/应收应付', component: FinanceOverview, decorators: [withRouter],
  parameters: {
    reactRouter: reactRouterParameters({ routing: { path: '/finance' } }),
    msw: { handlers: [success] },
  },
} satisfies Meta<typeof FinanceOverview>;
export default meta;
type Story = StoryObj<typeof meta>;

export const Trace: Story = {
  name: '双主体及四类凭证',
  play: async ({ canvas }) => {
    await expect(await canvas.findByRole('link', { name: '订单-A' })).toHaveAttribute('href', '/orders/7');
    await expect(canvas.getByRole('link', { name: '订单发票' })).toHaveAttribute('href', '/finance?tab=invoices&invoice_order_id=7');
    await expect(canvas.getByRole('link', { name: '结算-B' })).toHaveAttribute('href', '/finance?tab=settlements&settlement_id=8');
    await expect(canvas.getByRole('link', { name: '退报-C' })).toHaveAttribute('href', '/finance?tab=channel-returns&receipt_id=9');
    await expect(canvas.getByRole('link', { name: '运费-D' })).toHaveAttribute('href', '/orders/sources?source=10');
    await expect(canvas.getByText('未计入合计')).toBeVisible();
  },
};

export const DrillAndSearch: Story = {
  name: '暗色紧凑键盘筛选与空结果',
  globals: { theme: 'dark', density: 'compact' },
  play: async ({ canvas }) => {
    const card = await canvas.findByRole('button', { name: /^待付款/ });
    card.focus();
    await userEvent.keyboard('{Enter}');
    await waitFor(() => expect(canvas.queryByText('订单-A')).not.toBeInTheDocument());
    await expect(await canvas.findByText('结算-B')).toBeVisible();
    await userEvent.click(canvas.getByRole('button', { name: /重\s*置/ }));
    await expect(await canvas.findByText('订单-A')).toBeVisible();
    await userEvent.type(canvas.getByLabelText('搜索财务单据'), '找不到{Enter}');
    await expect(await canvas.findByText('没有符合当前条件的财务单据')).toBeVisible();
  },
};

export const Failed: Story = {
  name: '加载失败可重试',
  parameters: { msw: { handlers: [http.get(endpoint, () =>
    HttpResponse.json({ detail: '合成财务错误' }, { status: 500 }))] } },
  play: async ({ canvas }) => {
    await expect(await canvas.findByText('应收应付加载失败')).toBeVisible();
    await expect(canvas.getByRole('button', { name: /重\s*试/ })).toBeEnabled();
    await expect(canvas.queryByText('没有符合当前条件的财务单据')).not.toBeInTheDocument();
  },
};

export const OperatingSource: Story = {
  name: '经营分析追溯单期待分摊单据',
  parameters: {
    reactRouter: reactRouterParameters({
      routing: { path: '/finance' },
      location: { searchParams: {
        tab: 'overview', issue_id: '12', allocation_pending: 'true', channel: 'guangzhou', entity_code: 'media',
      } },
    }),
    msw: { handlers: [http.get(endpoint, ({ request }) => {
      const params = new URL(request.url).searchParams;
      if (params.get('issue_id') === '12' && params.get('allocation_pending') === 'true'
        && params.get('entity_code') === 'media' && params.get('channel') === 'guangzhou'
        && !params.has('date_from') && !params.has('date_to')) {
        return HttpResponse.json({ ...data, rows: [settlement], total: 1 });
      }
      return HttpResponse.json(data);
    })] },
  },
  play: async ({ canvas }) => {
    await expect(await canvas.findByText('结算-B')).toBeVisible();
    await expect(canvas.queryByText('订单-A')).not.toBeInTheDocument();
    await expect(canvas.getByRole('link', { name: '查看刊期' })).toHaveAttribute('href', '/circulation/12');
    await userEvent.click(canvas.getByRole('button', { name: /重\s*置/ }));
    await expect(await canvas.findByText('订单-A')).toBeVisible();
    await expect(canvas.queryByText('本期待分摊的整笔单据')).not.toBeInTheDocument();
  },
};

export const HomePayables: Story = {
  name: '首页待付款定位',
  parameters: { reactRouter: reactRouterParameters({
    routing: { path: '/finance' }, location: { searchParams: { tab: 'overview', task: 'payable' } },
  }) },
  play: async ({ canvas }) => {
    await expect(await canvas.findByText('结算-B')).toBeVisible();
    await expect(canvas.queryByText('订单-A')).not.toBeInTheDocument();
    await userEvent.click(canvas.getByRole('button', { name: /重\s*置/ }));
    await expect(await canvas.findByText('订单-A')).toBeVisible();
  },
};
