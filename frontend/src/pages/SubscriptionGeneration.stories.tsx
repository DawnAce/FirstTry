import type { Meta, StoryObj } from '@storybook/react-vite';
import { http, HttpResponse } from 'msw';
import { expect, userEvent, waitFor, within } from 'storybook/test';
import SubscriptionGeneration from './SubscriptionGeneration';

let activated = false;
const batch = () => ({ id: 9901, year: 2026, start_month: 10, make_date: null, unit_price: null,
  status: activated ? 'ready' : 'pending_validation', active_version_id: activated ? 91 : null,
  notes: null, created_at: null, updated_at: null });
const version = () => ({ id: 91, batch_id: 9901, version_no: 1, status: activated ? 'active' : 'validation_passed',
  reason: '合成测试版本', summary_json: { total_count: 2, total_copies: 3, total_amount: '140', region_count: 1,
    monthly_copies: [0, 0, 0, 0, 0, 0, 0, 0, 0, 3, 2, 2], copy_months: 7, existing_copies: 1,
    review_notes: ['同址分订，请确认两行份数相加'],
    renewals: [{ target_id: 7, source_row: 3, order_code: '合成单号', order_start: '2026-10-02',
      order_end: '2027-09-30', start: '2026-10-01', end: '2026-12-31', copies: 2 }],
    terms: [
      { source_start: '2026-10-01', source_end: '2026-10-31', postal_end: '2026-10-31', copies: 1 },
      { source_start: '2026-10-01', source_end: '2027-09-30', postal_end: '2026-12-31', copies: 2 },
    ],
  },
  uploaded_at: null, source_files: [] });
const meta = {
  title: '页面/邮局投递/订报转投', component: SubscriptionGeneration,
  parameters: { layout: 'fullscreen',
    auth: { user: { username: 'test_admin', role: 'admin' }, isAdmin: true, isLoggedIn: true, setAuth: () => {}, logout: () => {} },
    msw: { handlers: [
      http.get('/api/subscription/batches', () => HttpResponse.json([batch()])),
      http.get('/api/subscription/batches/9901', () => HttpResponse.json({ ...batch(), versions: [version()] })),
      http.get('/api/subscription/batches/9901/artifacts', () => HttpResponse.json(activated ? [
        { id: 301, version_id: 91, artifact_type: 'zip', filename: '合成测试.zip', is_historical: false },
      ] : [])),
      http.get('/api/subscription/artifacts/301/download', () => HttpResponse.json({
        detail: '已生成的订报名单中有已转投的同批台账，请修正后重新生成。',
      }, { status: 409 })),
      http.post('/api/subscription/imports/91/activate', () => {
        activated = true;
        return HttpResponse.json({ version: version(), postal_sync: { created: 0, updated: 0, archived: 0, replaced: 0, skipped_sent: 0 } });
      }),
      http.get('/api/subscription/batches/9901/distribution-units', () => HttpResponse.json({ active_version_id: 91, snapshot: 'c'.repeat(64), total: 0, rows: [], units: [], unit_counts: [] })),
    ] },
  },
  beforeEach: () => { activated = false; },
} satisfies Meta<typeof SubscriptionGeneration>;
export default meta;
type Story = StoryObj<typeof meta>;

export const CheckBeforeDownload: Story = {
  name: '下载遇到停投时显示台账核对提示',
  globals: { theme: 'dark', density: 'compact' },
  beforeEach: () => { activated = true; },
  play: async () => {
    const body = within(document.body);
    await userEvent.click(await body.findByRole('button', { name: /下\s*载/ }));
    await waitFor(() => expect(body.getByText('已生成的订报名单中有已转投的同批台账，请修正后重新生成。')).toBeVisible());
  },
};

export const ActivateThenReview: Story = {
  name: '设为有效后自动核对并保留入口',
  play: async () => {
    const body = within(document.body);
    await userEvent.click(await body.findByRole('button', { name: '设为有效' }));
    await waitFor(() => expect(body.getByText(/共 7 份月/)).toBeVisible());
    await expect(body.getByText('2026-10-02 至 2027-09-30')).toBeVisible();
    await expect(body.getAllByText('2026-10-01 至 2026-12-31')).toHaveLength(2);
    await expect(body.getByText(/同址分订/)).toBeVisible();
    await expect(body.getByText(/1 份已有投递记录/)).toBeVisible();
    await expect(body.getByText('12 月 2 份')).toBeVisible();
    await userEvent.click(await body.findByRole('button', { name: /确\s*定|OK/ }));
    await waitFor(() => expect(body.getByText('本批次暂无有效投递记录')).toBeVisible());
    await userEvent.click(body.getByRole('button', { name: '保留当前分配' }));
    await userEvent.click(await body.findByRole('button', { name: '投递单位' }));
    await waitFor(() => expect(body.getByText('本批次暂无有效投递记录')).toBeVisible());
  },
};
