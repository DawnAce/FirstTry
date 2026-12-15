import type { Meta, StoryObj } from '@storybook/react-vite';
import { reactRouterParameters, withRouter } from 'storybook-addon-remix-react-router';
import { http, HttpResponse } from 'msw';
import { expect, userEvent, waitFor, within } from 'storybook/test';
import type { Circulation, CirculationItem } from '../api/circulation';
import CirculationPage from './Circulation';

const base: CirculationItem = {
  key: 'print', title: '印厂实印', action: 'print', quantity: null, planned: 1020, basis: '印厂实印凭证',
  allocations: {}, excluded: 0, order_id: null, demand_id: null, token: 'a'.repeat(64),
  reason: null, recorded_at: null, operator: null, stale: false,
};
const data: Circulation = {
  issue_id: 7, issue_number: 2850, publish_date: '2026-05-04', draft: false,
  demand: 1020, reported: 1020, printing: base, planned: 1020, delivered: 1017, unaccounted: null,
  settlement: 700, unsettled_rows: 1, zto_reported: 10, zto_planned: 10, zto_shipped: 7, stopped: 0,
  deferred: 0, postal_expected: 10, postal_delivered: 10, retail_delivered: 1000, retail_returns: 300,
  retail_sales: 700, return_rate: 30, supplement: 0, supplement_shipped: 0, channel_alerts: 0,
  balances: [
    { warehouse: 'zto', version: 0, opening: null, received: 0, transferred: 3, makeup: 1, issued: 0,
      lost: 0, adjustment: 0, stocktaken: false, balance: 2 },
    { warehouse: 'office', version: 1, opening: 0, received: 0, transferred: 0, makeup: 0, issued: 0,
      lost: 0, adjustment: 0, stocktaken: false, balance: 0 },
  ],
  report_lines: [
    { key: 'retail/东部', title: '东部', destination: '北京市报刊零售公司', source: '需求 #1', reported: 1000, demand: 1000, review: null },
    { key: 'postal/本市', title: '本市', destination: '北京市报刊发行局', source: '报数分项', reported: 10, demand: 10, review: null },
    { key: 'social_use/新闻中心', title: '新闻中心', destination: '中通物流公司', source: '报数分项', reported: 10, demand: 10,
      review: { ...base, key: 'demand:1', title: '新闻中心 · 核对需求', planned: 10, action: 'demand' } },
  ],
  totals: [
    { scene: 'retail', group: '付费发行', label: '报零及广州零售', quantity: 1000 },
    { scene: 'postal', group: '付费发行', label: '北京邮发订阅', quantity: 10 },
    { scene: 'pending', group: '待核对', label: '用途待核对', quantity: 7 },
    { scene: 'event', group: '免费发行', label: '活动赠阅', quantity: 0 },
    { scene: 'inventory', group: '库存留存', label: '库房留存', quantity: 3 },
    { scene: 'makeup', group: '单列补发', label: '售后补发', quantity: 1 },
  ],
  rows: [
    { ...base, key: 'shipping:11', title: '中通 #11 · 赠阅', quantity: 7, planned: 7, action: 'classify',
      basis: '赠阅原因待核对', allocations: { pending: 7 } },
    { ...base, key: 'channel:retail', title: '北京报零 · 东部', planned: 1000, quantity: 1000,
      action: null, basis: '渠道交付凭证', demand_id: 1, allocations: { retail: 1000 } },
  ],
  reconciliation: { ...base, key: 'difference', title: '差异说明', action: 'explain' },
};
const endpoint = '/api/issues/7/circulation';
const issues = http.get('/api/issues', () => HttpResponse.json([{ id: 7, issue_number: 2850, publish_date: '2026-05-04' }]));
const success = http.get(endpoint, () => HttpResponse.json(data));
const meta = {
  title: '页面/发行工作台/单期核对', component: CirculationPage, decorators: [withRouter],
  parameters: {
    auth: { canMutate: true, isAdmin: true },
    reactRouter: reactRouterParameters({ routing: { path: '/circulation/:issueId' }, location: { pathParams: { issueId: '7' } } }),
    msw: { handlers: [issues, success] },
  },
} satisfies Meta<typeof CirculationPage>;

export default meta;
type Story = StoryObj<typeof meta>;
export const Overview: Story = {
  name: '数量核对与零售实销',
  play: async ({ canvas }) => {
    await expect(await canvas.findByText('30%')).toBeVisible();
    await expect(canvas.getAllByText('700').length).toBeGreaterThan(0);
    await expect(canvas.getByRole('link', { name: '核对发货' })).toHaveAttribute('href', '/logistics/issues/7');
  },
};

let saved = false;
export const Print: Story = {
  name: '实印登记与核对刷新',
  beforeEach: () => { saved = false; },
  parameters: { msw: { handlers: [issues, http.get(endpoint, () => HttpResponse.json(saved ? {
    ...data, printing: { ...base, quantity: 1020 }, unaccounted: 0,
  } : data)), http.post(endpoint, async ({ request }) => {
    expect(await request.json()).toEqual({ key: 'print', token: base.token, quantity: 1020, reason: '合成实印单' });
    saved = true;
    return HttpResponse.json({ record_id: 1 });
  })] } },
  play: async ({ canvas, canvasElement }) => {
    const button = await canvas.findByRole('button', { name: '登记实印' });
    button.focus();
    await userEvent.keyboard('{Enter}');
    const dialog = within(await within(canvasElement.ownerDocument.body).findByRole('dialog'));
    await userEvent.type(dialog.getByRole('spinbutton'), '1020');
    await userEvent.type(dialog.getByLabelText('凭证及差异原因'), '合成实印单');
    await userEvent.click(dialog.getByRole('button', { name: '确认保存' }));
    await waitFor(() => expect(canvas.getByText('印数已对平')).toBeVisible());
  },
};
export const ReadOnly: Story = {
  name: '紧凑暗色只读', globals: { theme: 'dark', density: 'compact' },
  parameters: { auth: { canMutate: false, isAdmin: false } },
  play: async ({ canvas }) => {
    await userEvent.click(await canvas.findByRole('tab', { name: '发行分类' }));
    await expect(await canvas.findByText('中通 #11 · 赠阅')).toBeVisible();
    await expect(canvas.queryByRole('button', { name: '核对分类' })).not.toBeInTheDocument();
    await expect(canvas.queryByRole('button', { name: '登记实印' })).not.toBeInTheDocument();
  },
};
export const Failed: Story = {
  name: '接口失败可重试',
  parameters: { msw: { handlers: [issues, http.get(endpoint, () =>
    HttpResponse.json({ detail: '合成加载错误' }, { status: 500 }))] } },
  play: async ({ canvas }) => {
    await expect(await canvas.findByText('发行工作台加载失败')).toBeVisible();
    await expect(canvas.getByRole('button', { name: /重\s*试/ })).toBeEnabled();
    await expect(canvas.queryByText('已交付')).not.toBeInTheDocument();
  },
};

export const Classify: Story = {
  name: '从实寄核对分类并查看原始明细',
  beforeEach: () => { saved = false; },
  parameters: { msw: { handlers: [issues, http.get(endpoint, () => HttpResponse.json(saved ? {
    ...data, rows: [{ ...data.rows[0], allocations: { event: 7 } }, data.rows[1]],
    totals: data.totals.map(t => ({ ...t, quantity: t.scene === 'pending' ? 0 : t.scene === 'event' ? 7 : t.quantity })),
  } : data)), http.post(endpoint, async ({ request }) => {
    expect(await request.json()).toEqual({ key: 'shipping:11', token: base.token, allocations: { event: 7 }, reason: '合成活动单' });
    saved = true;
    return HttpResponse.json({ record_id: 2 });
  })] } },
  play: async ({ canvas, canvasElement }) => {
    await userEvent.click(await canvas.findByRole('tab', { name: '发行分类' }));
    expect(await canvas.findByRole('link', { name: '中通 #11 · 赠阅' }))
      .toHaveAttribute('href', '/logistics/issues/7?section=actual&detailId=11');
    await userEvent.click(await canvas.findByRole('button', { name: '核对分类' }));
    const body = within(canvasElement.ownerDocument.body);
    const dialog = within(await body.findByRole('dialog'));
    await userEvent.click(dialog.getByRole('combobox'));
    await userEvent.click(await body.findByText('免费发行 · 活动赠阅'));
    await userEvent.type(dialog.getByLabelText('凭证及差异原因'), '合成活动单');
    await userEvent.click(dialog.getByRole('button', { name: '确认保存' }));
    await waitFor(() => expect(canvas.getByText('活动赠阅 7')).toBeVisible());
  },
};
