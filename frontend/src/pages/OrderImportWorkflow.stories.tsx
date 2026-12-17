import type { Meta, StoryObj } from '@storybook/react-vite';
import { delay, http, HttpResponse } from 'msw';
import { expect, fn, userEvent, waitFor, within } from 'storybook/test';
import OrderImport from './OrderImport';
import type { ImportPreviewOut, ImportPreviewRow } from '../api/orderImport';

const normal: ImportPreviewRow = {
  external_order_no: 'SYNTHETIC-SUB', recipient_name: '合成订户', paid_amount: '120.00', status_raw: '卖家已发货', commercial_status: 'shipped',
  decision: 'import', reason: null, status_unknown: false, delivery_overridden_to_zto: false, warnings: [], unresolved_product: null,
  source_snapshot: { recipient_name: '合成订户', recipient_phone: '', recipient_address: '合成测试地址', order_date: '2026-01-26',
    product_lines: [{ name: '合成邮局半年订阅', is_shipping: false, quantity: 1, unit_price: '120.00' }] },
  reviews: [], money: { paid: '120.00', shipping: '0', excluded: '0', items: '120.00' },
  items: [{ publication: 'cbj', fulfillment_type: 'subscription', billing_type: 'paid', subscription_term: 'half_year', delivery_method: 'post_office',
    issue_label: null, issue_number: null, total_quantity: 1, unit_price: '120.00', subtotal: '120.00', coverage_start_date: '2026-02-01', coverage_end_date: '2026-07-31' }],
};
const transfer: ImportPreviewRow = { ...normal, delivery_overridden_to_zto: true, reviews: [{ id: 'delivery:0', kind: 'delivery', item_index: 0,
  title: '投递方式待核对', reason: '同单运费注明中通，请核对本条明细是否转投', original: 'post_office', suggested: 'zto_mf', value: 'post_office', status: 'pending' }] };
const fee: ImportPreviewRow = { ...normal, external_order_no: 'SYNTHETIC-FEE', paid_amount: '30.00', decision: 'retain', items: [],
  is_shipping_fee: true, fee_link_count: 0, reason: '纯运费记录：仅保存交易，不新增订阅或发货' };
let data: ImportPreviewOut;
let emptyCandidates = false;
let rejectReview = false;
const committed = fn();
const reviewed = fn();
const meta = {
  title: '页面/营销与交易/导入核对与运费关联', component: OrderImport,
  parameters: { layout: 'fullscreen', auth: { user: { id: 1, username: 'synthetic-admin', role: 'admin' }, isAdmin: true, canMutate: true, isLoggedIn: true, setAuth: fn(), logout: fn() },
    msw: { handlers: [
      http.post('/api/order-import/preview', () => HttpResponse.json(data)),
      http.get('/api/order-import/sessions/synthetic-workflow', () => HttpResponse.json(data)),
      http.get('/api/products', () => HttpResponse.json([{ id: 99, display_name: '合成半年商品', code: 'SYNTHETIC-6M' }])),
      http.post('/api/order-import/sessions/synthetic-workflow/review', async ({ request }) => {
        const body = await request.json() as { kind: string; value: string; amounts?: string[]; reason: string; expected_version: number };
        expect(body.expected_version).toBe(data.version);
        expect(body.reason.trim()).not.toBe('');
        reviewed(body);
        if (rejectReview) {
          rejectReview = false; data = { ...data, version: (data.version ?? 1) + 1 };
          return HttpResponse.json({ detail: '导入草稿已变化，请刷新核对内容后重试' }, { status: 409 });
        }
        const amounts = [...(body.amounts ?? [])];
        data = { ...data, version: (data.version ?? 1) + 1, can_commit: true, pending_review_count: 0, rows: data.rows.map((row, rowIndex) => rowIndex > 0 ? row : { ...row, delivery_overridden_to_zto: false,
          ...(body.kind === 'status' ? { commercial_status: body.value } : {}),
          ...(body.kind === 'date' ? { order_date: body.value } : {}),
          reviews: row.reviews?.map(review => ({ ...review, value: body.value, status: 'confirmed' })),
          items: row.items.map(item => ({ ...item,
            ...(body.kind === 'delivery' ? { delivery_method: body.value, coverage_start_date: '2026-03-01' } : {}),
            ...(body.kind === 'amount' && item.billing_type !== 'free_gift' ? { subtotal: amounts.shift()! } : {}),
          })) }) };
        return HttpResponse.json(data);
      }),
      http.get('/api/order-import/sessions/synthetic-workflow/fee-candidates', () => HttpResponse.json({ rows: emptyCandidates ? [] : [{
        draft_key: 'SYNTHETIC-SUB#0', order_id: null, order_item_id: null, target_id: null, order_code: null, external_order_no: 'SYNTHETIC-SUB',
        recipient_name: '合成订户', recipient_phone: '', recipient_address: '合成测试地址', publication: 'cbj', order_date: '2026-01-26',
        coverage_start_date: '2026-02-01', coverage_end_date: '2026-07-31', confidence: 'possible', evidence: ['本批待导入订阅', '姓名一致', '电话未填'],
        expected_target_version: 'a'.repeat(64),
      }], truncated: false, allocations: [] })),
      http.post('/api/order-import/sessions/synthetic-workflow/fee-links', async ({ request }) => {
        const body = await request.json() as { allocations: { draft_key: string; amount: string }[]; expected_version: number };
        expect(body.expected_version).toBe(1);
        if (body.allocations.length) expect(body.allocations[0]).toMatchObject({ draft_key: 'SYNTHETIC-SUB#0', amount: '30.00' });
        data = { ...data, version: 2, rows: data.rows.map(row => row.is_shipping_fee ? { ...row, fee_link_count: body.allocations.length } : row) };
        return HttpResponse.json(data);
      }),
      http.post('/api/order-import/commit', async ({ request }) => {
        const body = await request.json() as { expected_version: number };
        expect(body.expected_version).toBe(data.version); committed();
        return HttpResponse.json({ created: 1, order_ids: [701], skipped_duplicates: 0, retained_sources: data.rows.some(row => row.is_shipping_fee) ? 1 : 0,
          fee_sources: data.rows.filter(row => row.is_shipping_fee).map(row => ({ id: 702, external_order_no: row.external_order_no, linked: !!row.fee_link_count })) });
      }),
      http.all('/api/*', () => HttpResponse.json({ detail: '合成测试未配置此接口' }, { status: 501 })),
    ] } },
  beforeEach: () => { committed.mockClear(); reviewed.mockClear(); rejectReview = false; emptyCandidates = false; data = { session_id: 'synthetic-workflow', version: 1, counts: { import: 1 }, can_commit: false, pending_review_count: 1, rows: structuredClone([transfer]) }; },
} satisfies Meta<typeof OrderImport>;
export default meta;
type Story = StoryObj<typeof meta>;

async function upload(canvasElement: HTMLElement) {
  const canvas = within(canvasElement);
  await userEvent.upload(canvasElement.querySelector('input[type="file"]') as HTMLInputElement, new File(['synthetic'], 'synthetic.xlsx'));
  await userEvent.click(canvas.getByRole('button', { name: /预览导入/ }));
  await canvas.findByText('当前显示 ' + data.rows.length + ' 笔 / 全部 ' + data.rows.length + ' 笔');
}

export const DecemberPostalSubscription: Story = {
  name: '12 月中通周寄与次年邮局共用一笔报款',
  beforeEach: () => {
    const base = { ...normal.items[0], subscription_term: 'custom' };
    data = { ...data, can_commit: true, pending_review_count: 0, rows: [{
      ...normal, december_splits: [{ postal_index: 0, zto_index: 1, subtotal: '120.00' }],
      items: [
        { ...base, coverage_start_date: '2027-01-01', coverage_end_date: '2027-05-31', unit_price: '100.00', subtotal: '100.00' },
        { ...base, delivery_method: 'zto_mf', coverage_start_date: '2026-12-01', coverage_end_date: '2026-12-31', unit_price: '20.00', subtotal: '20.00' },
      ],
    }] };
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const body = within(canvasElement.ownerDocument.body);
    await upload(canvasElement);
    await expect(canvas.getByText(/12 月中通周寄.*免收额外快递费/)).toBeVisible();
    await userEvent.click(canvas.getByRole('button', { name: '核对／修改识别' }));
    await userEvent.click(await body.findByRole('button', { name: '核对金额分摊' }));
    await expect(body.getByLabelText(/明细 1 ·/)).toHaveDisplayValue('120.00');
    await expect(body.queryByLabelText(/明细 2 ·/)).not.toBeInTheDocument();
  },
};

function mixedReviewPreview() {
  data = { ...data, counts: { import: 1, retain: 1 },
    issue_review_options: [{ issue_number: 2638, publish_date: '2026-01-26' }],
    rows: [{ ...structuredClone(transfer), items: [{ ...normal.items[0], fulfillment_type: 'single_issue', issue_number: 2638,
      issue_review: { suggested_issue_number: 2638, suggested_publish_date: '2026-01-26', reason: '合成付款时间接近翻期点，请核对期号' } }] }, structuredClone(fee)] };
}

export const FixedPreviewFilters: Story = {
  name: '固定六类入口、合并核对提示与独立运费工具',
  beforeEach: mixedReviewPreview,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await upload(canvasElement);
    const filters = within(canvas.getByRole('group', { name: '按识别结果筛选' }));
    await expect(filters.getAllByRole('button').map(button => button.textContent?.trim())).toEqual([
      '全部 2', '待确认 0', '来源更新 0', '重复 0', '可导入 2', '跳过 0',
    ]);
    const review = within(canvas.getByRole('region', { name: '导入前核对' }));
    await expect(review.getAllByRole('alert')).toHaveLength(1);
    await expect(review.getByRole('button', { name: '期号 1 条' })).toBeVisible();
    await expect(review.getByRole('button', { name: '识别 1 项' })).toBeVisible();
    filters.getByRole('button', { name: '待确认 0' }).focus();
    await userEvent.keyboard('{Enter}');
    await expect(canvas.getByText('当前没有“待确认”记录')).toBeVisible();
    await expect(filters.getAllByRole('button')).toHaveLength(6);
    const tools = within(canvas.getByRole('group', { name: '批次工具' }));
    await userEvent.click(tools.getByRole('button', { name: '运费关联 1' }));
    await expect(canvas.getByText('当前显示 1 笔 / 全部 2 笔')).toBeVisible();
    await expect(canvas.queryByText('SYNTHETIC-SUB')).not.toBeInTheDocument();
    await userEvent.click(canvas.getByRole('button', { name: '返回全部' }));
    await userEvent.click(review.getByRole('button', { name: '期号 1 条' }));
    await expect(canvas.queryByText('SYNTHETIC-FEE')).not.toBeInTheDocument();
    await userEvent.click(canvas.getByRole('button', { name: '确认第 2638 期' }));
    await expect(review.queryByRole('button', { name: '期号 1 条' })).not.toBeInTheDocument();
    await expect(review.getByRole('button', { name: '识别 1 项' })).toBeVisible();
    await expect(canvas.getByRole('button', { name: /确认导入/ })).toBeDisabled();
    await userEvent.click(review.getByRole('button', { name: '识别 1 项' }));
    await expect(canvas.getByText('SYNTHETIC-SUB')).toBeVisible();
    await expect(canvas.getByRole('button', { name: '处理下一条' })).toBeEnabled();
  },
};

export const DarkFixedPreviewFilters: Story = {
  ...FixedPreviewFilters,
  name: '暗色紧凑的固定六类预览', globals: { theme: 'dark', density: 'compact' },
};

export const FixedPreviewVisual: Story = {
  ...FixedPreviewFilters,
  name: '固定分类与单条核对提示展示',
  play: async ({ canvasElement }) => { await upload(canvasElement); },
};

export const PreviewToolsReadOnly: Story = {
  name: '只读用户可筛选但不能刷新或核对草稿',
  beforeEach: mixedReviewPreview,
  parameters: { auth: { ...meta.parameters.auth, user: { role: 'viewer' }, isAdmin: false, canMutate: false } },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await upload(canvasElement);
    const tools = within(canvas.getByRole('group', { name: '批次工具' }));
    await expect(tools.queryByRole('button', { name: '刷新草稿' })).not.toBeInTheDocument();
    await expect(tools.queryByRole('button', { name: '批量补订期' })).not.toBeInTheDocument();
    await userEvent.click(canvas.getByRole('button', { name: '识别 1 项' }));
    await expect(canvas.getByRole('button', { name: '处理下一条' })).toBeDisabled();
    await expect(canvas.getByRole('button', { name: '核对／修改识别' })).toBeDisabled();
  },
};

export const PreviewToolsRefreshing: Story = {
  name: '刷新草稿时禁用分类与核对入口',
  beforeEach: mixedReviewPreview,
  parameters: { msw: { handlers: [http.get('/api/order-import/sessions/synthetic-workflow', async () => {
    await delay(500);
    return HttpResponse.json(data);
  }), ...meta.parameters.msw.handlers] } },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await upload(canvasElement);
    await userEvent.click(canvas.getByRole('button', { name: '刷新草稿' }));
    const filters = within(canvas.getByRole('group', { name: '按识别结果筛选' }));
    for (const button of filters.getAllByRole('button')) await expect(button).toBeDisabled();
    await expect(canvas.getByRole('button', { name: '识别 1 项' })).toBeDisabled();
    await expect(canvas.getByRole('button', { name: '运费关联 1' })).toBeDisabled();
    await waitFor(() => expect(canvas.getByRole('button', { name: '全部 2' })).toBeEnabled());
  },
};

export const DeliveryReview: Story = {
  name: '投递核对入口与提交阻断',
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement); const body = within(canvasElement.ownerDocument.body);
    await upload(canvasElement);
    await expect(canvas.getByRole('button', { name: /确认导入/ })).toBeDisabled();
    await userEvent.click(canvas.getByRole('button', { name: '识别 1 项' }));
    await userEvent.click(canvas.getByRole('button', { name: '处理下一条' }));
    await userEvent.click(await body.findByRole('button', { name: '核对并处理' }));
    await userEvent.type(body.getByLabelText('核对依据'), '合成客服记录确认');
    await userEvent.click(body.getByRole('button', { name: '应用并确认核对' }));
    await expect(await body.findByText('已核对')).toBeVisible();
    await userEvent.click(body.getByRole('dialog').querySelector('.ant-modal-close') as HTMLElement);
    await expect(canvas.queryByRole('region', { name: '导入前核对' })).not.toBeInTheDocument();
    await expect(canvas.getByText('当前没有“识别待核对”记录')).toBeVisible();
    await userEvent.click(canvas.getByRole('button', { name: '返回全部' }));
    await expect(canvas.getByText(/2026-03-01 至/)).toBeVisible();
    await expect(canvas.getByRole('button', { name: /确认导入/ })).toBeEnabled();
    await userEvent.click(canvas.getByRole('button', { name: /预览导入/ }));
    await waitFor(() => expect(body.getByText(/识别核对及运费关联草稿尚未正式入库/)).toBeVisible());
    await userEvent.click(body.getByRole('button', { name: '保留当前预览' }));
    await userEvent.click(canvas.getByRole('button', { name: /确认导入/ }));
    await expect(await canvas.findByText('本次已导入 1 单')).toBeVisible();
    await expect(committed).toHaveBeenCalledTimes(1);
  },
};

export const FeeSameBatch: Story = {
  name: '同批运费选择订阅并衔接转投核对',
  beforeEach: () => { data = { ...data, can_commit: true, pending_review_count: 0, counts: { import: 1, retain: 1 }, rows: structuredClone([normal, fee]) }; },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement); const body = within(canvasElement.ownerDocument.body);
    await upload(canvasElement);
    await userEvent.click(canvas.getByRole('button', { name: '查找关联订阅' }));
    await body.findByText('本批待导入');
    await userEvent.click(within(body.getByRole('dialog')).getByRole('checkbox'));
    await userEvent.type(body.getByLabelText('运费关联依据'), '合成补费记录对应本批订阅');
    await userEvent.click(body.getByRole('button', { name: '确认关联到导入草稿' }));
    await expect(await canvas.findByText('已选 1 个订阅，待导入保存')).toBeVisible();
    await userEvent.click(canvas.getByRole('button', { name: /确认导入/ }));
    await expect(await canvas.findByRole('link', { name: '查看关联并核对投递' })).toHaveAttribute('href', '/orders/sources?source=702');
  },
};

export const FeeDeferred: Story = {
  name: '找不到订阅时留存并保留待关联入口',
  beforeEach: () => { emptyCandidates = true; data = { ...data, can_commit: true, pending_review_count: 0, counts: { import: 1, retain: 1 }, rows: structuredClone([normal, fee]) }; },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement); const body = within(canvasElement.ownerDocument.body);
    await upload(canvasElement);
    await userEvent.click(canvas.getByRole('button', { name: '查找关联订阅' }));
    await waitFor(() => expect(body.getByText(/未找到候选，可补充搜索词/)).toBeVisible());
    await userEvent.click(body.getByRole('button', { name: '暂不关联，留存后处理' }));
    await waitFor(() => expect(body.queryByRole('dialog')).not.toBeInTheDocument());
    await userEvent.click(canvas.getByRole('button', { name: /确认导入/ }));
    await expect(await canvas.findByRole('link', { name: '继续关联此笔运费' })).toHaveAttribute('href', '/orders/sources?source=702&action=link');
  },
};

export const ReadOnly: Story = {
  name: '只读账号可查看提示但不能修改核对',
  parameters: { auth: { user: { id: 2, username: 'synthetic-viewer', role: 'viewer' }, isAdmin: false, canMutate: false, isLoggedIn: true, setAuth: fn(), logout: fn() } },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await upload(canvasElement);
    await expect(canvas.getByRole('button', { name: '核对／修改识别' })).toBeDisabled();
    await expect(canvas.getByText('只读账号不能确认导入')).toBeVisible();
  },
};

export const OperatorImport: Story = {
  name: '操作员可确认导入，运费后续由管理员关联',
  globals: { theme: 'dark', density: 'compact' },
  parameters: { auth: { user: { role: 'operator' }, isAdmin: false, canMutate: false } },
  beforeEach: () => {
    data = { ...data, rows: [normal, fee], counts: { import: 1, retain: 1 }, can_commit: true, pending_review_count: 0 };
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await upload(canvasElement);
    await expect(canvas.getByRole('button', { name: '核对／修改识别' })).toBeEnabled();
    await expect(canvas.getByRole('button', { name: '查找关联订阅' })).toBeDisabled();
    await userEvent.click(canvas.getByRole('button', { name: '确认导入 2 笔' }));
    await expect(await canvas.findByRole('link', { name: '查看运费记录' })).toHaveAttribute('href', '/orders/sources?source=702');
    await expect(committed).toHaveBeenCalledTimes(1);
  },
};

export const AmountCorrection: Story = {
  name: '套餐负金额可更正并恢复提交',
  beforeEach: () => { data.rows = [{ ...structuredClone(normal), paid_amount: '200.00',
    money: { paid: '200.00', shipping: '0', excluded: '0', items: '200.00' },
    reviews: [{ id: 'amount', kind: 'amount', title: '金额分摊待核对', reason: '明细不能为负', status: 'pending' }],
    items: [{ ...normal.items[0], subtotal: '240.00' }, { ...normal.items[0], publication: 'business_school', subtotal: '-40.00' }] }]; },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement); const body = within(canvasElement.ownerDocument.body);
    await upload(canvasElement);
    await userEvent.click(canvas.getByRole('button', { name: '识别 1 项' }));
    await userEvent.click(canvas.getByRole('button', { name: '处理下一条' }));
    await userEvent.click(await body.findByRole('button', { name: '核对并处理' }));
    const first = body.getByLabelText(/明细 1 ·/); const second = body.getByLabelText(/明细 2 ·/);
    await expect(body.queryByRole('button', { name: /报纸 192 元/ })).not.toBeInTheDocument();
    await userEvent.clear(first); await userEvent.type(first, '120.00');
    await userEvent.clear(second); await userEvent.type(second, '80.00');
    await userEvent.type(body.getByLabelText('核对依据'), '合成套餐优惠分摊');
    await userEvent.click(body.getByRole('button', { name: '应用并确认核对' }));
    await body.findByText('已核对');
    await expect(reviewed).toHaveBeenLastCalledWith(expect.objectContaining({ kind: 'amount' }));
    await expect(reviewed.mock.lastCall![0].amounts.map(Number)).toEqual([120, 80]);
    await userEvent.click(body.getByRole('dialog').querySelector('.ant-modal-close') as HTMLElement);
    await expect(canvas.getByRole('button', { name: /确认导入/ })).toBeEnabled();
  },
};

export const DigitalOnly: Story = {
  name: '仅电子刊归入可导入，保留交易',
  beforeEach: () => {
    data = { ...data, can_commit: true, pending_review_count: 0, counts: { import: 0, retain: 1 }, rows: [{
      ...normal, decision: 'retain', reason: '购买电子刊，仅保存交易原件', items: [], is_shipping_fee: false,
    }] };
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await upload(canvasElement);
    await userEvent.click(canvas.getByRole('button', { name: '可导入 1' }));
    await expect(canvas.getByText(/新建 0 单 · 仅保存交易 1 笔/)).toBeVisible();
    await expect(canvas.getByText(/购买电子刊/)).toBeVisible();
    await expect(canvas.queryByText(/查看或关联订阅/)).not.toBeInTheDocument();
    await expect(canvas.queryByRole('button', { name: /运费关联|查找关联订阅/ })).not.toBeInTheDocument();
    await expect(canvas.getByRole('button', { name: '确认导入 1 笔' })).toBeEnabled();
  },
};

export const DualSubscriptionSplit: Story = {
  name: '混购双刊按套分摊，仅改对应明细并保留手工核对',
  beforeEach: () => {
    const annual = { ...normal.items[0], subscription_term: 'one_year', total_quantity: 2 };
    const single = { ...normal.items[0], fulfillment_type: 'single_issue', publication: 'business_school', subtotal: '40.00', unit_price: '40.00' };
    data.can_commit = true;
    data.pending_review_count = 0;
    data.rows = [{
      ...normal,
      paid_amount: '1450.00',
      money: { paid: '1450.00', shipping: '0', excluded: '218.00', items: '1232.00' },
      dual_subscription_splits: [{ cbj_index: 3, business_school_index: 2, quantity: 2 }],
      items: [
        { ...single, issue_label: '2026-01' },
        { ...single, fulfillment_type: 'gift', billing_type: 'free_gift', subtotal: '0.00', unit_price: '0.00' },
        { ...annual, publication: 'business_school', subtotal: '672.00', unit_price: '336.00', delivery_method: 'zto_mf' },
        { ...annual, subtotal: '480.00', unit_price: '240.00' },
        { ...single, issue_label: '2026-04' },
      ],
    }];
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const body = within(canvasElement.ownerDocument.body);
    await upload(canvasElement);
    await userEvent.click(canvas.getByRole('button', { name: '核对／修改识别' }));
    await userEvent.click(await body.findByRole('button', { name: '核对金额分摊' }));
    const submit = body.getByRole('button', { name: '应用并确认核对' });
    const options = within(body.getByRole('group', { name: /报纸明细 4、商学院明细 3/ }));
    const alternative = options.getByRole('button', { name: /报纸 192 元/ });
    const magazine = body.getByLabelText(/明细 3 ·/);
    const paper = body.getByLabelText(/明细 4 ·/);
    const first = body.getByLabelText(/明细 1 ·/);
    const last = body.getByLabelText(/明细 5 ·/);
    await userEvent.clear(first);
    await userEvent.type(first, '35.00');
    await userEvent.clear(last);
    await userEvent.type(last, '45.00');
    await userEvent.click(alternative);
    await expect(paper).toHaveDisplayValue('384.00');
    await expect(magazine).toHaveDisplayValue('768.00');
    await userEvent.click(submit);
    await body.findByText('请填写核对依据');
    await expect(reviewed).not.toHaveBeenCalled();
    options.getByRole('button', { name: /报纸 240 元/ }).focus();
    await userEvent.keyboard('{Enter}');
    await expect(paper).toHaveDisplayValue('480.00');
    await expect(magazine).toHaveDisplayValue('672.00');
    await userEvent.click(alternative);
    await userEvent.type(body.getByLabelText('核对依据'), '核对合成开票明细');
    await userEvent.click(submit);
    await waitFor(() => expect(reviewed).toHaveBeenCalledTimes(1));
    await expect(reviewed.mock.lastCall![0].amounts.map(Number)).toEqual([35, 768, 384, 45]);
  },
};

export const StatusDateProduct: Story = {
  name: '状态日期和本单商品可分别更正',
  beforeEach: () => { data = { ...data, can_commit: true, pending_review_count: 0, rows: structuredClone([normal]) }; },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement); const body = within(canvasElement.ownerDocument.body);
    await upload(canvasElement);
    await userEvent.click(canvas.getByRole('button', { name: '核对／修改识别' }));
    await userEvent.click(await body.findByRole('button', { name: '更正交易状态' }));
    await userEvent.click(within(body.getByRole('dialog')).getByRole('combobox'));
    await userEvent.click(await body.findByText('已付款／待发货'));
    await userEvent.type(body.getByLabelText('核对依据'), '合成状态依据');
    await userEvent.click(body.getByRole('button', { name: '应用并确认核对' }));
    await body.findByRole('button', { name: '补充或更正下单日期' });
    await expect(reviewed).toHaveBeenLastCalledWith(expect.objectContaining({ kind: 'status', value: 'paid' }));
    await userEvent.click(body.getByRole('button', { name: '补充或更正下单日期' }));
    await userEvent.clear(body.getByLabelText('下单日期')); await userEvent.type(body.getByLabelText('下单日期'), '2026-01-25');
    await userEvent.type(body.getByLabelText('核对依据'), '合成日期依据');
    await userEvent.click(body.getByRole('button', { name: '应用并确认核对' }));
    await body.findByRole('button', { name: '更正本单商品' });
    await expect(reviewed).toHaveBeenLastCalledWith(expect.objectContaining({ kind: 'date', value: '2026-01-25', expected_version: 2 }));
    await userEvent.click(body.getByRole('button', { name: '更正本单商品' }));
    await userEvent.click(body.getByLabelText('原始商品行'));
    await userEvent.click(await body.findByText('合成邮局半年订阅'));
    await userEvent.click(body.getByLabelText('本单应使用的商品'));
    await userEvent.click(await body.findByText('合成半年商品 · SYNTHETIC-6M'));
    await userEvent.type(body.getByLabelText('核对依据'), '合成商品依据');
    await userEvent.click(body.getByRole('button', { name: '应用并确认核对' }));
    await body.findByRole('button', { name: '更正本单商品' });
    await expect(reviewed).toHaveBeenLastCalledWith(expect.objectContaining({ kind: 'product', product_id: 99, item_index: 0, expected_version: 3 }));
  },
};

export const StaleDraftRecovery: Story = {
  name: '过期草稿提示可刷新并重新核对',
  beforeEach: () => { rejectReview = true; },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement); const body = within(canvasElement.ownerDocument.body);
    await upload(canvasElement);
    await userEvent.click(canvas.getByRole('button', { name: '识别 1 项' }));
    await userEvent.click(canvas.getByRole('button', { name: '处理下一条' }));
    await userEvent.click(await body.findByRole('button', { name: '核对并处理' }));
    await userEvent.type(body.getByLabelText('核对依据'), '合成原始依据');
    await userEvent.click(body.getByRole('button', { name: '应用并确认核对' }));
    await expect(await body.findByText('导入草稿已变化，请刷新核对内容后重试')).toBeVisible();
    await expect(canvas.getByRole('button', { name: /确认导入/ })).toBeDisabled();
    await userEvent.click(body.getByRole('button', { name: '刷新核对内容' }));
    await body.findByRole('button', { name: '更正交易状态' });
    await userEvent.click(body.getByRole('button', { name: '核对并处理' }));
    await userEvent.type(body.getByLabelText('核对依据'), '合成重新核对依据');
    await userEvent.click(body.getByRole('button', { name: '应用并确认核对' }));
    await body.findByText('已核对');
    await expect(reviewed).toHaveBeenLastCalledWith(expect.objectContaining({ expected_version: 2 }));
  },
};

export const ReviewVisual: Story = {
  name: '核对窗口展示',
  play: async ({ canvasElement }) => {
    await upload(canvasElement);
    await userEvent.click(within(canvasElement).getByRole('button', { name: '识别 1 项' }));
    await userEvent.click(within(canvasElement).getByRole('button', { name: '处理下一条' }));
    await within(canvasElement.ownerDocument.body).findByRole('button', { name: '核对并处理' });
  },
};

export const FeeVisual: Story = {
  name: '运费候选窗口展示',
  beforeEach: FeeSameBatch.beforeEach,
  play: async ({ canvasElement }) => {
    await upload(canvasElement);
    await userEvent.click(within(canvasElement).getByRole('button', { name: '查找关联订阅' }));
    await within(canvasElement.ownerDocument.body).findByText('本批待导入');
  },
};
