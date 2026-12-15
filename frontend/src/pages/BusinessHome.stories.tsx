import type { Meta, StoryObj } from '@storybook/react-vite';
import { expect, userEvent } from 'storybook/test';
import { http, HttpResponse } from 'msw';
import { withRouter, reactRouterParameters } from 'storybook-addon-remix-react-router';
import { BusinessHome } from './BusinessPortal';
import { operatingHome } from './operatingFixtures';

const home = '/api/operations/home';
const reminders = http.get('/api/subscription-reminders', () => HttpResponse.json({
  as_of: operatingHome.as_of, rows: [], total: 3,
  summary: { due_30: 2, due_60: 1, outstanding_30: 2, outstanding_60: 3, pending: 3, partial: 0, renewed: 0, review: 0 },
}));
const postal = http.get('/api/postal/renewals/summary', () => HttpResponse.json({
  candidate_count: 5, pending_order_count: 2, pending_detail_count: 2, pending_copies: 3,
  covered_count: 2, needs_link_count: 1,
}));

const meta = {
  title: '页面/业务首页',
  component: BusinessHome,
  decorators: [withRouter],
  parameters: {
    reactRouter: reactRouterParameters({ routing: { path: '/' } }),
    msw: { handlers: [reminders, postal, http.get(home, () => HttpResponse.json(operatingHome))] },
  },
} satisfies Meta<typeof BusinessHome>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Default: Story = {
  name: '默认',
  play: async ({ canvas }) => {
    await expect(await canvas.findByRole('link', { name: '本期分析' })).toHaveAttribute('href', '/operations?issue_id=12');
    await expect(canvas.getByRole('link', { name: '成本及经营分析' })).toHaveAttribute('href', '/operations');
    await expect(canvas.getByText('中通异常费用待核实')).toBeVisible();
    await expect(canvas.getByText('累计待开票')).toBeVisible();
    await expect(canvas.getByText('本期中通待发货')).toBeVisible();
    await expect(canvas.getByRole('button', { name: /30 天内到期 · 待跟进/ })).toBeVisible();
    await expect(await canvas.findByText('待生成 3 份 · 另有 1 条待核对')).toBeVisible();
  },
};

export const SummaryFailed: Story = {
  name: '摘要失败重试与暂无确认期',
  globals: { theme: 'dark', density: 'compact' },
  parameters: { msw: { handlers: [reminders, postal,
    http.get(home, () => HttpResponse.json({ detail: '合成首页异常' }, { status: 500 }), { once: true }),
    http.get(home, () => HttpResponse.json({ ...operatingHome, issue: null, pending_shipping: 0 })),
  ] } },
  play: async ({ canvas }) => {
    await expect(await canvas.findByText('经营摘要加载失败')).toBeVisible();
    await expect(await canvas.findByText('待生成 3 份 · 另有 1 条待核对')).toBeVisible();
    canvas.getByRole('button', { name: /重\s*试/ }).focus();
    await userEvent.keyboard('{Enter}');
    await expect(await canvas.findByText('截至今日暂无已出刊的确认期次')).toBeVisible();
    await expect(canvas.getByText('累计待收款')).toBeVisible();
    await expect(canvas.queryByRole('link', { name: '本期分析' })).not.toBeInTheDocument();
  },
};
