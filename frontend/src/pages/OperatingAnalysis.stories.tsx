import type { Meta, StoryObj } from '@storybook/react-vite';
import { expect, userEvent, within } from 'storybook/test';
import { delay, http, HttpResponse } from 'msw';
import { reactRouterParameters, withRouter } from 'storybook-addon-remix-react-router';
import OperatingAnalysis from './OperatingAnalysis';
import { emptyFinance, freight, operatingIssue, operatingReport, sales } from './operatingFixtures';

const endpoint = '/api/operations';
const issues = http.get('/api/issues', () => HttpResponse.json([
  { id: 12, issue_number: 9001, publish_date: '2026-12-14', status: 'confirmed' },
  { id: 13, issue_number: 9002, publish_date: '2026-12-21', status: 'draft' },
]));
const report = http.get(endpoint, ({ request }) => {
  const params = new URL(request.url).searchParams;
  const data = structuredClone(operatingReport);
  if (params.get('issue_id') === '12') {
    data.date_from = data.date_to = operatingIssue.publish_date;
    data.issue_id = 12;
    data.issue_number = operatingIssue.issue_number;
    data.circulation.draft_count = 0;
    data.finance.summary = sales;
    data.finance.groups = data.finance.groups.slice(0, 1);
    data.finance.unallocated = freight;
    data.cost.verified_amount = data.cost.zto_amount = data.cost.sources[0].amount = '87';
    data.cost.bs_amount = data.cost.mixed_amount = null;
    data.cost.shared_count = data.cost.sources[0].shared_count = 1;
    data.cost.shared_amount = data.cost.sources[0].shared_amount = '15';
    data.cost.matched_copies = 16;
    data.cost.matched_amount = '87';
    data.cost.freight_per_copy = '5.4375';
    data.cost.missing.push('跨期合寄、混寄、归属不明的费用及多期服务费单列待分摊，未加入本期成本');
  }
  if (params.get('channel') === 'zto' && params.get('entity_code') === 'press') {
    data.finance.summary = freight;
    data.finance.groups = data.finance.groups.filter(group => group.channel === 'zto');
  }
  if (params.get('year') === '2026') {
    data.date_from = '2026-01-01';
    data.finance.monthly = Array.from({ length: 12 }, (_, i) => ({
      ...(i === 11 ? data.finance.summary : emptyFinance), month: '2026-' + String(i + 1).padStart(2, '0'),
    }));
  }
  return HttpResponse.json(data);
});
const location = (searchParams: Record<string, string>) => reactRouterParameters({
  routing: { path: '/operations' }, location: { searchParams },
});
const meta = {
  title: '页面/经营分析/成本及经营分析', component: OperatingAnalysis, decorators: [withRouter],
  parameters: {
    reactRouter: location({}),
    msw: { handlers: [report, issues] },
  },
} satisfies Meta<typeof OperatingAnalysis>;
export default meta;
type Story = StoryObj<typeof meta>;

export const MonthlyCosts: Story = {
  name: '已核实费用及成本缺项',
  play: async ({ canvas }) => {
    await expect(await canvas.findByText('印刷费待补充，完整单份发行成本暂缺')).toBeVisible();
    await expect(canvas.getByText('¥4.6458')).toBeVisible();
    await expect(canvas.getByRole('link', { name: '2026-12 中通月结' })).toHaveAttribute('href', '/finance?tab=zto-billing&month=2026-12');
    await expect(canvas.getByRole('link', { name: '结算单 #81' })).toHaveAttribute('href', '/finance?tab=settlements&settlement_id=81');
    await userEvent.click(canvas.getByRole('tab', { name: '渠道与主体' }));
    await expect(await canvas.findByRole('link', { name: '北京报零明细' })).toHaveAttribute('href',
      '/finance?tab=overview&date_from=2026-12-01&date_to=2026-12-31&entity_code=media&channel=retail');
  },
};

export const SingleIssue: Story = {
  name: '单期成本与跨期整单分列',
  globals: { theme: 'dark', density: 'compact' },
  parameters: { reactRouter: location({ issue_id: '12' }) },
  play: async ({ canvas }) => {
    await expect(await canvas.findByText(/跨期合寄、混寄/)).toBeVisible();
    await expect(canvas.getByText('¥5.4375')).toBeVisible();
    await userEvent.click(canvas.getByRole('tab', { name: '渠道与主体' }));
    await expect(await canvas.findByRole('link', { name: '核对待分摊单据' }))
      .toHaveAttribute('href', '/finance?tab=overview&issue_id=12&allocation_pending=true');
    await expect(canvas.getByRole('link', { name: '追溯全部 1 笔单据' })).toHaveAttribute('href', '/finance?tab=overview&issue_id=12');
  },
};

export const Circulation: Story = {
  name: '按场景核对交付和实销',
  play: async ({ canvas }) => {
    await userEvent.click(await canvas.findByRole('tab', { name: '发行与退报' }));
    await expect(await canvas.findByRole('link', { name: '第9001期分析' })).toHaveAttribute('href', '/operations?issue_id=12');
    await expect(canvas.getByRole('link', { name: '库存' })).toHaveAttribute('href', '/circulation/12?tab=inventory');
    await userEvent.click(canvas.getByLabelText('核对发行场景'));
    await userEvent.click(await within(document.body).findByText('付费发行 · 报零发行', { selector: '.ant-select-item-option-content' }));
    await expect(await canvas.findByText('报零发行合计 1,000 份')).toBeVisible();
    await expect(canvas.getAllByText('30%').length).toBeGreaterThan(0);
  },
};

export const Annual: Story = {
  name: '按年对比及渠道主体筛选',
  parameters: { reactRouter: location({ month: '2026-12', channel: 'zto', entity_code: 'press' }) },
  play: async ({ canvas }) => {
    await userEvent.click(await canvas.findByText('按年'));
    await userEvent.click(await canvas.findByRole('tab', { name: '月度对比' }));
    await expect(await canvas.findByRole('link', { name: '2026-12' }))
      .toHaveAttribute('href', '/operations?entity_code=press&channel=zto&month=2026-12');
    await userEvent.click(canvas.getByRole('tab', { name: '渠道与主体' }));
    await expect(await canvas.findByRole('link', { name: '追溯全部 2 笔单据' }))
      .toHaveAttribute('href', '/finance?tab=overview&date_from=2026-01-01&date_to=2026-12-31&entity_code=press&channel=zto');
    await expect(canvas.queryByRole('link', { name: '北京报零明细' })).not.toBeInTheDocument();
    await expect(canvas.getByText('付费发行 1100 份')).toBeVisible();
  },
};

export const SelectingIssue: Story = {
  name: '按期选择与禁用草稿',
  play: async ({ canvas }) => {
    await userEvent.click(await canvas.findByText('按期'));
    await expect(await canvas.findByText('选择已确认刊期查看发行、成本和账款')).toBeVisible();
    await expect(canvas.getByRole('button', { name: /刷\s*新/ })).toBeDisabled();
    await userEvent.click(canvas.getByLabelText('分析刊期'));
    const body = within(document.body);
    const draft = await body.findByText(/9002期.*草稿/, { selector: '.ant-select-item-option-content' });
    await expect(draft.closest('.ant-select-item-option')).toHaveAttribute('aria-disabled', 'true');
    await userEvent.click(await body.findByText(/9001期/, { selector: '.ant-select-item-option-content' }));
    await expect(await canvas.findByText('¥5.4375')).toBeVisible();
  },
};

export const NoSources: Story = {
  name: '空账期费用留空',
  parameters: { msw: { handlers: [http.get(endpoint, () => HttpResponse.json({
    ...operatingReport, circulation: {
      issues: [], draft_count: 1, scenes: [],
      totals: {
        demand: null, reported: 0, printed: null, planned: 0, delivered: 0, settlement: null,
        paid: 0, free: 0, internal: 0, inventory: 0, makeup: 0, pending: 0, excluded: 0,
        retail_delivered: 0, retail_returns: 0, retail_sales: 0, return_rate: null, unaccounted: null,
        missing_prints: 0, missing_deliveries: 0, unsettled_rows: 0, channel_alerts: 0,
        office_balance: 0, zto_balance: 0, inventory_used: 0, missing_openings: 0,
        zto_planned: 0, zto_shipped: 0, pending_shipping: 0, stopped: 0, deferred: 0,
        postal_expected: 0, postal_delivered: null,
      },
    },
    finance: { ...operatingReport.finance, groups: [], summary: emptyFinance },
    cost: {
      verified_amount: null, zto_amount: null, guangzhou_amount: null, cbj_amount: null, bs_amount: null,
      mixed_amount: null, shared_amount: null, shared_count: 0, pending_lines: 0, matched_copies: 0,
      matched_amount: null, freight_per_copy: null, missing: ['印刷费待补充'], sources: [],
    },
  }))] } },
  play: async ({ canvas }) => {
    await expect(await canvas.findByText('当前范围暂无费用凭证')).toBeVisible();
    await expect(canvas.getAllByText('—').length).toBeGreaterThan(1);
    await userEvent.click(canvas.getByRole('tab', { name: '发行与退报' }));
    await expect(await canvas.findByText('当前范围暂无确认期次')).toBeVisible();
    await expect(canvas.queryByText(/期初待核/)).not.toBeInTheDocument();
  },
};

export const Loading: Story = {
  name: '统计加载中',
  parameters: { msw: { handlers: [http.get(endpoint, async () => { await delay('infinite'); })] } },
  play: async ({ canvas }) => {
    await expect(await canvas.findByRole('status', { name: '正在读取经营分析' })).toBeVisible();
  },
};

export const PeriodConflict: Story = {
  name: '冲突周期重新选择',
  parameters: { reactRouter: location({ year: '2026', month: '2026-12' }) },
  play: async ({ canvas }) => {
    await expect(await canvas.findByText(/统计周期冲突/)).toBeVisible();
    await expect(canvas.queryByText('已核实费用')).not.toBeInTheDocument();
    await expect(canvas.getByRole('button', { name: /刷\s*新/ })).toBeDisabled();
    await userEvent.click(canvas.getByRole('button', { name: /重\s*置/ }));
    await expect(await canvas.findByText('¥4.6458')).toBeVisible();
  },
};

export const Failed: Story = {
  name: '经营分析加载失败可重试',
  parameters: { msw: { handlers: [
    http.get(endpoint, () => HttpResponse.json({ detail: '合成查询异常' }, { status: 500 }), { once: true }), report,
  ] } },
  play: async ({ canvas }) => {
    await expect(await canvas.findByText('经营分析加载失败')).toBeVisible();
    await expect(canvas.queryByText('当前范围暂无费用凭证')).not.toBeInTheDocument();
    canvas.getByRole('button', { name: /重\s*试/ }).focus();
    await userEvent.keyboard('{Enter}');
    await expect(await canvas.findByText('¥4.6458')).toBeVisible();
  },
};
