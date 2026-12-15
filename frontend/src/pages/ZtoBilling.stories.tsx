import type { Meta, StoryObj } from '@storybook/react-vite';
import { http, HttpResponse } from 'msw';
import { reactRouterParameters, withRouter } from 'storybook-addon-remix-react-router';
import { expect, userEvent, waitFor, within } from 'storybook/test';
import type { ZtoBatch, ZtoLine, ZtoMonth } from '../api/ztoBilling';
import ZtoBilling from './ZtoBilling';

const path = '/api/zto-billing/2026-07';
const batch: ZtoBatch = {
  id: 8, version: 2, month: '2026-07', partner_id: 6, partner_name: '合成物流机构', status: 'draft',
  files: ['合成两刊.xlsx'], warnings: ['页尾标注 6 月，需核实账单月份'], warning_reason: null,
  total: 3, pending: 1, reviewed: 0, original_amount: '17.00', calculated_amount: '15.00',
  expected_amount: '15.00', exempt_amount: '7.00', final_amount: '10.00', cbj_amount: '5.00',
  bs_amount: '5.00', cbj_cost: '5.00', bs_cost: '5.00', mixed_cost: '0.00',
  cbj_settlement_id: null, bs_settlement_id: null, confirmed_at: null,
};
const pending: ZtoLine = {
  id: 13, status: 'pending', tracking_no: 'TEST-13', package_id: 7, carrier: '中通',
  source: {
    file_index: 0, sheet: '经营报', row: 4, publication: 'cbj', tracking_no: 'TEST-13', shipped_date: '2026-07-06',
    date_from_heading: false, province: '北京市', weight_g: '740', quantity: 2, issue_no: '2800', amount: '7.00',
    kind: 'freight', flags: [], publication_hint: 'cbj', billing_warning: null,
  },
  detail_ids: [90], detail_issues: { 90: 8 }, order_ids: [81], shipped_date: '2026-07-06', province: '北京市',
  contents: [{ publication: 'cbj', issue_no: '2800', quantity: 2, unit_weight_g: '370.00' }],
  cost_publication: 'cbj', responsibility: 'zto', tariff: '北京 · 首公斤 5 元，续公斤 2 元',
  expected_weight_g: '740', calculated_amount: '5.00', expected_amount: '5.00', difference: '2.00',
  exempt_amount: '7.00', flags: ['中通责任免运费，请核对扣减'], review: null, final_amount: null,
};
const normal: ZtoLine = {
  ...pending, id: 14, status: 'normal', tracking_no: 'TEST-14', package_id: 8, responsibility: null,
  source: { ...pending.source!, row: 5, tracking_no: 'TEST-14', amount: '5.00' },
  flags: [], detail_ids: [], order_ids: [], difference: '0.00', exempt_amount: null, final_amount: '5.00',
};
const bs: ZtoLine = {
  ...normal, id: 15, tracking_no: 'TEST-15', package_id: 9, cost_publication: 'bs',
  source: { ...normal.source!, sheet: '商学院', issue_no: '2026-07', publication: 'bs', tracking_no: 'TEST-15' },
  contents: [{ publication: 'bs', issue_no: '2026-07', quantity: 1, unit_weight_g: '740.00' }],
};
const data: ZtoMonth = {
  batch, rows: [pending, normal, bs], total: 3, partners: [{ id: 6, name: batch.partner_name }],
  existing: [{ id: 41, system_no: 'TEST-JS-41', amount_due: '5.00' }],
  weights: [
    { publication: 'cbj', issue_no: '2800', version: 1, unit_weight_g: '370.00' },
    { publication: 'bs', issue_no: '2026-07', version: 1, unit_weight_g: '740.00' },
  ],
};
const checked: ZtoBatch = { ...batch, version: 3, pending: 0, reviewed: 1 };
const confirmed: ZtoBatch = {
  ...checked, version: 4, status: 'confirmed', cbj_settlement_id: 41, bs_settlement_id: 42,
  confirmed_at: '2026-08-04T14:02:00', warning_reason: '对方已核实七月',
};
const reviewed: ZtoLine = {
  ...pending, status: 'reviewed', final_amount: '0.00',
  review: { decision: 'deduct', amount: '0.00', publication: 'cbj', cost_publication: 'cbj',
    reason: '中通确认免运费', reviewer: '测试管理员', reviewed_at: '2026-08-04T14:01:00' },
};
const success = http.get(path, () => HttpResponse.json(data));
const meta = {
  title: '页面/财务工作台/中通月结', component: ZtoBilling, decorators: [withRouter],
  parameters: {
    auth: { canMutate: true, isAdmin: true },
    reactRouter: reactRouterParameters({
      routing: { path: '/finance' }, location: { searchParams: { tab: 'zto-billing', month: '2026-07' } },
    }),
    msw: { handlers: [success] },
  },
} satisfies Meta<typeof ZtoBilling>;
export default meta;
type Story = StoryObj<typeof meta>;

export const Draft: Story = {
  name: '待核实与合成运单追溯',
  play: async ({ canvas, canvasElement }) => {
    await expect(await canvas.findByRole('button', { name: '确认月结' })).toBeDisabled();
    const review = canvas.getByRole('button', { name: /核\s*实$/ });
    review.focus();
    await userEvent.keyboard('{Enter}');
    const dialog = within(await within(canvasElement.ownerDocument.body).findByRole('dialog'));
    await expect(dialog.getByRole('link', { name: '发货 #90' })).toHaveAttribute('href', '/logistics/issues/8?section=actual&detailId=90');
    await expect(dialog.getByRole('link', { name: '订单 #81' })).toHaveAttribute('href', '/orders/81');
    await waitFor(() => expect(dialog.getByText('中通责任免运费 / 应扣减运费')).toBeVisible());
  },
};

let current: ZtoBatch;
export const ReviewAndSettle: Story = {
  name: '责任免单、原单复用与月份核实',
  beforeEach: () => { current = batch; },
  parameters: { msw: { handlers: [
    http.get(path, () => HttpResponse.json({ ...data, batch: current, rows: [current.pending ? pending : reviewed, normal, bs] })),
    http.post(path + '/lines/13/review', async ({ request }) => {
      expect(await request.json()).toEqual({
        version: 2, decision: 'deduct', amount: '0', publication: 'cbj', cost_publication: 'cbj', reason: '中通确认免运费',
      });
      current = checked;
      return HttpResponse.json(current);
    }),
    http.post(path + '/confirm', async ({ request }) => {
      expect(await request.json()).toEqual({ version: 3, cbj_settlement_id: 41, warning_reason: '对方已核实七月' });
      current = confirmed;
      return HttpResponse.json(current);
    }),
  ] } },
  play: async ({ canvas, canvasElement }) => {
    const page = within(canvasElement.ownerDocument.body);
    await userEvent.click(await canvas.findByRole('button', { name: /核\s*实$/ }));
    const detail = within(await page.findByRole('dialog'));
    await userEvent.click(detail.getByRole('radio', { name: '扣减运费' }));
    await userEvent.type(detail.getByLabelText('扣后应付金额（元）'), '0');
    await userEvent.type(detail.getByLabelText('与中通核实的依据'), '中通确认免运费');
    await userEvent.click(detail.getByRole('button', { name: '保存核实' }));
    await waitFor(() => expect(canvas.getByRole('button', { name: '确认月结' })).toBeEnabled());
    await userEvent.click(canvas.getByRole('button', { name: '确认月结' }));
    const confirm = within(await page.findByRole('dialog'));
    const commit = confirm.getByRole('button', { name: '确认月结' });
    await expect(commit).toBeDisabled();
    const select = confirm.getByRole('combobox', { name: '中国经营报原应付' });
    await userEvent.click(select);
    await userEvent.click(await page.findByText('TEST-JS-41', { selector: '.ant-select-item-option-content' }));
    await waitFor(() => expect(commit).toBeEnabled());
    await userEvent.click(commit);
    await waitFor(() => expect(confirm.getByText('请先与中通核实账单月份')).toBeVisible());
    await userEvent.click(confirm.getByRole('checkbox'));
    await userEvent.type(confirm.getByLabelText('月份核实说明'), '对方已核实七月');
    await userEvent.click(commit);
    await expect(await canvas.findByText('已确认月结')).toBeVisible();
    await expect(canvas.getByRole('link', { name: '结算单 #42' })).toHaveAttribute('href', '/finance?tab=settlements&settlement_id=42');
    await expect(canvas.queryByRole('button', { name: '替换账单' })).not.toBeInTheDocument();
  },
};

let loaded = false;
export const Upload: Story = {
  name: '空月份选择两份原件预览',
  beforeEach: () => { loaded = false; },
  parameters: { msw: { handlers: [
    http.get(path, () => HttpResponse.json(loaded ? data : { ...data, batch: null, rows: [], total: 0 })),
    http.post(path + '/upload', async ({ request }) => {
      const form = await request.formData();
      expect(form.get('partner_id')).toBe('6');
      expect(form.get('version')).toBe('0');
      expect(form.getAll('files')).toHaveLength(2);
      loaded = true;
      return HttpResponse.json(batch);
    }),
  ] } },
  play: async ({ canvas, canvasElement }) => {
    await expect(await canvas.findByText('2026-07 暂无中通账单')).toBeVisible();
    await userEvent.click(canvas.getByRole('button', { name: '上传中通账单' }));
    const dialog = await within(canvasElement.ownerDocument.body).findByRole('dialog');
    await userEvent.upload(dialog.querySelector<HTMLInputElement>('input[type=file]')!, [
      new File(['fixture'], '合成经营报.xlsx'), new File(['fixture'], '合成商学院.xlsx'),
    ]);
    await waitFor(() => expect(within(dialog).getByText('合成商学院.xlsx')).toBeVisible());
    await userEvent.click(within(dialog).getByRole('button', { name: '上传并预览' }));
    await expect(await canvas.findByText('核对草稿')).toBeVisible();
  },
};

let refreshed = false;
export const Weights: Story = {
  name: '合刊克重校验与刷新复算',
  beforeEach: () => { refreshed = false; },
  parameters: { msw: { handlers: [
    success,
    http.get(path + '/weights', ({ request }) => {
      const params = new URL(request.url).searchParams;
      expect(params.get('publication')).toBe('bs');
      expect(params.get('issue_no')).toBe('2026-02~03');
      return HttpResponse.json(null);
    }),
    http.put(path + '/weights', async ({ request }) => {
      const weight = { publication: 'bs', issue_no: '2026-02~03', version: 0, unit_weight_g: '231.25' };
      expect(await request.json()).toEqual(weight);
      return HttpResponse.json({ ...weight, version: 1 });
    }),
    http.post(path + '/refresh', async ({ request }) => {
      expect(await request.json()).toEqual({ version: 2 });
      refreshed = true;
      return HttpResponse.json(batch);
    }),
  ] } },
  play: async ({ canvas, canvasElement }) => {
    const page = within(canvasElement.ownerDocument.body);
    await userEvent.click(await canvas.findByRole('button', { name: '每期单份克重' }));
    const dialog = within(await page.findByRole('dialog'));
    await userEvent.click(dialog.getByRole('combobox'));
    await userEvent.click(await page.findByText('商学院', { selector: '.ant-select-item-option-content' }));
    await userEvent.type(dialog.getByLabelText('期号'), '2026-02~03');
    await userEvent.click(dialog.getByRole('button', { name: '查询或新增' }));
    const grams = await dialog.findByLabelText('单份克重（克）');
    await userEvent.type(grams, '0');
    await userEvent.click(dialog.getByRole('button', { name: '保存克重' }));
    await waitFor(() => expect(dialog.getByText('请填正数，最多两位小数')).toBeVisible());
    await userEvent.clear(grams);
    await userEvent.type(grams, '231.25');
    await userEvent.click(dialog.getByRole('button', { name: '保存克重' }));
    await expect(await canvas.findByText(/单份克重已更新/)).toBeVisible();
    await userEvent.click(canvas.getByRole('button', { name: '刷新复算' }));
    await userEvent.click(within(await page.findByRole('dialog')).getByRole('button', { name: '确认复算' }));
    await waitFor(() => expect(refreshed).toBe(true));
  },
};

export const ReadOnly: Story = {
  name: '暗色紧凑只读及导出筛选',
  globals: { theme: 'dark', density: 'compact' },
  parameters: {
    auth: { canMutate: false, isAdmin: false, isViewer: true },
    msw: { handlers: [
      http.get(path, ({ request }) => {
        const params = new URL(request.url).searchParams;
        return HttpResponse.json(params.get('status') === 'pending' ? { ...data, rows: [pending], total: 1 } : data);
      }),
      http.get(path + '/export', ({ request }) => {
        const params = new URL(request.url).searchParams;
        expect(params.get('status')).toBe('pending');
        expect(params.has('page')).toBe(false);
        return HttpResponse.json({ detail: '导出合成错误' }, { status: 409 });
      }),
    ] },
  },
  play: async ({ canvas }) => {
    await expect(await canvas.findByText('TEST-15')).toBeVisible();
    await expect(canvas.queryByText(/下载原件/)).not.toBeInTheDocument();
    await expect(canvas.queryByRole('button', { name: '确认月结' })).not.toBeInTheDocument();
    await expect(canvas.queryByRole('button', { name: /核\s*实$/ })).not.toBeInTheDocument();
    await userEvent.click(canvas.getByText('待核实 1'));
    await waitFor(() => expect(canvas.queryByText('TEST-15')).not.toBeInTheDocument());
    await userEvent.click(await canvas.findByRole('button', { name: '导出脱敏核对表' }));
    await expect(await canvas.findByText('导出合成错误')).toBeVisible();
  },
};

const mixed: ZtoLine = {
  ...pending, shipped_date: null, tracking_no: 'TEST-MIXED', responsibility: 'mixed',
  source: { ...pending.source!, date_from_heading: true, tracking_no: 'TEST-MIXED' },
  contents: [...pending.contents, ...bs.contents], cost_publication: 'mixed',
  flags: ['两刊合寄，补发责任需要核对'],
};

export const StaleReview: Story = {
  name: '分页核实混寄与版本冲突',
  parameters: { msw: { handlers: [
    http.get(path, ({ request }) => {
      const second = new URL(request.url).searchParams.get('page') === '2';
      const first = Array.from({ length: 30 }, (_, i) => ({ ...normal, id: 110 + i, tracking_no: `TEST-${110 + i}` }));
      return HttpResponse.json({ ...data, total: 31, batch: { ...batch, total: 31 }, rows: second ? [mixed] : first });
    }),
    http.post(path + '/lines/13/review', async ({ request }) => {
      expect(await request.json()).toMatchObject({ version: 2, publication: 'cbj', cost_publication: 'mixed' });
      return HttpResponse.json({ detail: '版本已变化，请刷新复算' }, { status: 409 });
    }),
  ] } },
  play: async ({ canvas, canvasElement }) => {
    await userEvent.click(await canvas.findByTitle('2'));
    await expect(await canvas.findByText(/账单分段 2026-07-06/)).toBeVisible();
    await userEvent.click(canvas.getByRole('button', { name: /核\s*实$/ }));
    const dialog = within(await within(canvasElement.ownerDocument.body).findByRole('dialog'));
    await expect(dialog.getByRole('combobox', { name: '成本归属' })).toBeDisabled();
    await userEvent.click(dialog.getByRole('radio', { name: '调整金额' }));
    await userEvent.type(dialog.getByLabelText('确认金额（元）'), '3.25');
    await userEvent.type(dialog.getByLabelText('与中通核实的依据'), '合成混寄回单');
    await userEvent.click(dialog.getByRole('button', { name: '保存核实' }));
    await waitFor(() => expect(dialog.getByText('版本已变化，请刷新复算')).toBeVisible());
    await expect(dialog.getByLabelText('确认金额（元）')).toHaveValue('3.25');
  },
};

let retry = false;
export const ErrorRetry: Story = {
  name: '接口失败保留重试',
  beforeEach: () => { retry = false; },
  parameters: { msw: { handlers: [
    http.get(path, () => {
      if (retry) return HttpResponse.json(data);
      retry = true;
      return HttpResponse.json({ detail: '合成账单错误' }, { status: 503 });
    }),
  ] } },
  play: async ({ canvas }) => {
    await expect(await canvas.findByText('合成账单错误')).toBeVisible();
    await expect(canvas.queryByText(/暂无中通账单/)).not.toBeInTheDocument();
    await userEvent.click(canvas.getByRole('button', { name: /重\s*试/ }));
    await expect(await canvas.findByText('TEST-13')).toBeVisible();
  },
};
