import type { Meta, StoryObj } from '@storybook/react-vite';
import { withRouter, reactRouterParameters } from 'storybook-addon-remix-react-router';
import { http, HttpResponse } from 'msw';
import { expect, userEvent, within } from 'storybook/test';
import SubscriptionReminders from './SubscriptionReminders';

const postal = http.get('/api/postal/renewals/summary', () => HttpResponse.json({
  candidate_count: 5, pending_order_count: 2, pending_detail_count: 2, pending_copies: 3,
  covered_count: 2, needs_link_count: 1,
}));
const success = http.get('/api/subscription-reminders', ({ request }) => {
  const query = new URL(request.url).searchParams;
  const row = {
    order_id: 5, order_code: 'TEST-005', order_item_id: 17, target_id: 100,
    publication: 'cbj', publication_format: 'paper', recipient_name: '合成订户',
    coverage_start_date: '2026-01-01', coverage_end_date: '2026-12-31', days_remaining: 17,
    status: 'partial', reason: '仍有 1 份待续订', quantity: 2, remaining_quantity: 1, renewed_quantity: 1,
    renewals: [{ order_id: 6, order_code: 'TEST-006', order_item_id: 18, target_id: 101,
      coverage_start_date: '2027-01-01', coverage_end_date: '2027-12-31', quantity: 1 }],
  };
  const rows = query.get('window') === '31-60' || query.get('search') === 'empty' ? [] : [row];
  return HttpResponse.json({
    as_of: '2026-12-14', rows, total: rows.length,
    summary: { due_30: 1, due_60: 0, outstanding_30: 1, outstanding_60: 1, pending: 0, partial: 1, renewed: 0, review: 0 },
  });
});

const meta = {
  title: '页面/营销与交易/续订提醒',
  component: SubscriptionReminders,
  decorators: [withRouter],
  parameters: {
    reactRouter: reactRouterParameters({ routing: { path: '/orders/reminders' } }),
    msw: { handlers: [postal, success] },
  },
} satisfies Meta<typeof SubscriptionReminders>;

export default meta;
type Story = StoryObj<typeof meta>;

export const Partial: Story = {
  name: '部分续订与独立邮局提醒',
  globals: { theme: 'dark', density: 'compact' },
  play: async ({ canvas }) => {
    await expect(await canvas.findByText('已续 1 份 · 余 1 份')).toBeVisible();
    await expect(canvas.getByRole('link', { name: 'TEST-006' })).toHaveAttribute('href', '/orders/6');
    await expect(await canvas.findByText('待生成 3 份 · 另有 1 条待核对')).toBeVisible();
    const urgent = canvas.getByRole('button', { name: /30 天内到期 · 待跟进/ });
    urgent.focus();
    await userEvent.keyboard('{Enter}');
    await expect(await canvas.findByText('30 天内到期')).toBeVisible();
    const input = canvas.getByPlaceholderText('订单号、收件人或电话');
    await userEvent.type(input, 'empty{Enter}');
    await expect(await canvas.findByText('当前条件下没有到期订阅')).toBeVisible();
  },
};

export const Failed: Story = {
  name: '提醒失败时保留邮局缺口',
  parameters: { msw: { handlers: [postal, http.get('/api/subscription-reminders',
    () => HttpResponse.json({ detail: '测试加载失败' }, { status: 500 }))] } },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByText('续订提醒加载失败')).toBeVisible();
    await expect(canvas.getByRole('button', { name: /重\s*试/ })).toBeEnabled();
    await expect(canvas.queryByText('当前条件下没有到期订阅')).not.toBeInTheDocument();
    await expect(await canvas.findByText('待生成 3 份 · 另有 1 条待核对')).toBeVisible();
  },
};
