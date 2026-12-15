import type { Meta, StoryObj } from '@storybook/react-vite';
import { reactRouterParameters, withRouter } from 'storybook-addon-remix-react-router';
import { expect, userEvent, waitFor, within } from 'storybook/test';
import { http, HttpResponse } from 'msw';
import type { BillingDetail, BillingSources, BillingSource, BillingSummary } from '../api/channelBilling';
import ChannelBilling from './ChannelBilling';

const path = '/api/channel-billing';
const source: BillingSource = {
  source_key: 'a'.repeat(64), issue_id: 19, issue_number: 2901, publish_date: '2026-01-05', sub_category: '外埠',
  demand_id: null, line_id: null, contract_id: null, return_id: null, event_date: null, source_ids: [40],
  event_ids: [23, 24], detail_ids: [], reported: 1000, delivered: 1000, returned: 0, supplement: 0,
  supplement_shipped: 0, quantity: 980, warnings: [], blocked: null,
};
const period = {
  partner_name: '合成邮发机构', entity_code: 'press' as const, period_start: '2026-01-01', period_end: '2026-01-31',
};
const sources: BillingSources = {
  ...period, rows: [{ ...source, allocated: 0, available: 980, batch_ids: [] }],
  existing: [], settled_batch_id: null,
};
const batch: BillingSummary = {
  ...period, id: 13, category: 'postal', settlement_type: null, settlement_id: 17, system_no: 'JF-17',
  fee_settlement_id: null, fee_system_no: null, quantity: 980, amount_due: '234.00', fee_amount: null,
  created_at: '2026-02-10T10:00:00',
};
const detail: BillingDetail = {
  ...batch, external_no: 'SYN-03', reason: '邮发原单已核对', operator: '演示管理员', gross_amount: '234.00',
  return_deduction_amount: '0', new_sources: [],
  lines: [{ quantity: 980, source, current: { ...source, quantity: 970 }, changed: true }],
};
let saved = false;
const partners = http.get(path + '/partners', () => HttpResponse.json([
  { partner_id: 1, name: period.partner_name, category: 'postal', entity_code: period.entity_code },
]));
const history = http.get(path, () => HttpResponse.json({ total: saved ? 1 : 0, items: saved ? [batch] : [] }));
const meta = {
  title: '页面/财务工作台/渠道对账', component: ChannelBilling, decorators: [withRouter],
  parameters: {
    auth: { canMutate: true, isAdmin: true },
    reactRouter: reactRouterParameters({ routing: { path: '/finance' },
      location: { searchParams: { tab: 'billing', category: 'postal', period: '2026-01-05' } } }),
    msw: { handlers: [
      partners, history, http.get('/api/contracts', () => HttpResponse.json([])),
      http.get(path + '/sources', ({ request }) => {
        expect(new URL(request.url).searchParams.get('period')).toBe('2026-01-01');
        if (!saved) return HttpResponse.json(sources);
        return HttpResponse.json({ ...sources, rows: [
          { ...sources.rows[0], allocated: 980, available: 0, batch_ids: [13], blocked: '已全部结算' },
        ] });
      }),
      http.post(path + '/preview', async ({ request }) => {
        expect(await request.json()).toMatchObject({
          scope: { category: 'postal', partner_id: 1 }, confirmed_legacy: true,
          lines: [{ source_key: source.source_key, quantity: 980 }], reason: '邮发原单已核对',
        });
        return HttpResponse.json({ ...batch, contract_id: null, rows: sources.rows, token: 'test-preview' });
      }),
      http.post(path + '/apply', async ({ request }) => {
        expect(await request.json()).toMatchObject({ token: 'test-preview', reviewed: true, request: { external_no: 'SYN-03' } });
        saved = true;
        return HttpResponse.json(batch);
      }),
      http.get(path + '/13', () => HttpResponse.json(detail)),
    ] },
  },
} satisfies Meta<typeof ChannelBilling>;
export default meta;
type Story = StoryObj<typeof meta>;

export const Postal: Story = {
  name: '按净额结算并追溯差异',
  beforeEach: () => { saved = false; },
  play: async ({ canvas, canvasElement }) => {
    const page = within(canvasElement.ownerDocument.body);
    await userEvent.type(await canvas.findByLabelText('外部单号'), 'SYN-03');
    await userEvent.type(canvas.getByLabelText('邮发净结算额（已扣发行费）'), '234');
    await userEvent.type(canvas.getByLabelText('单据依据及分摊说明'), '邮发原单已核对');
    await userEvent.click(canvas.getByRole('checkbox', { name: /已对照原始凭证/ }));
    await userEvent.click(canvas.getByRole('button', { name: '预览结算' }));
    const modal = within(await page.findByRole('dialog'));
    await waitFor(() => expect(modal.getByText(/本单 980 份/)).toBeVisible());
    const submit = modal.getByRole('button', { name: '确认结算' });
    expect(submit).toBeDisabled();
    expect(saved).toBe(false);
    await userEvent.click(modal.getByRole('checkbox', { name: /已核对原单/ }));
    await userEvent.click(submit);
    await waitFor(() => expect(page.getByText('结算后来源发生变化，请核对原单')).toBeVisible());
    expect(page.getByText('已变化 · 970 份')).toBeVisible();
    expect(saved).toBe(true);
    expect(await canvas.findByText('已全部结算')).toBeVisible();
  },
};

export const DarkReadOnly: Story = {
  name: '深色紧凑只读', globals: { theme: 'dark', density: 'compact' },
  beforeEach: () => { saved = true; },
  parameters: { auth: { canMutate: false, isAdmin: false, isViewer: true } },
  play: async ({ canvas }) => {
    expect(await canvas.findByText('已全部结算')).toBeVisible();
    expect(canvas.getByRole('link', { name: /第 2901 期/ })).toHaveAttribute('href', '/circulation/19?tab=channels');
    expect(canvas.getByRole('link', { name: /应收 JF-17/ })).toHaveAttribute('href', '/finance?tab=settlements&settlement_id=17');
    expect(canvas.queryByRole('button', { name: '预览结算' })).not.toBeInTheDocument();
  },
};

export const Failed: Story = {
  name: '机构加载失败可重试',
  parameters: { msw: { handlers: [history, http.get(path + '/partners', () =>
    HttpResponse.json({ detail: '合成查询错误' }, { status: 503 }))] } },
  play: async ({ canvas }) => {
    expect(await canvas.findByRole('button', { name: /重\s*试/ })).toBeEnabled();
    expect(canvas.queryByText('请先维护机构渠道档案或确认渠道需求')).not.toBeInTheDocument();
  },
};
