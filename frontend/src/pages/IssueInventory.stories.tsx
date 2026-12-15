import type { Meta, StoryObj } from '@storybook/react-vite';
import { http, HttpResponse } from 'msw';
import { withRouter } from 'storybook-addon-remix-react-router';
import { expect, userEvent, waitFor, within } from 'storybook/test';
import type { InventoryEntry, InventoryLedger, InventoryMovement, WarehouseBalance } from '../api/issueInventory';
import IssueInventory from './IssueInventory';

const path = '/api/issues/7/inventory';
const office: WarehouseBalance = {
  warehouse: 'office', version: 0, opening: null, received: 0, transferred: 0, makeup: 0,
  issued: 0, lost: 0, adjustment: 0, stocktaken: false, balance: 0,
};
const ledger: InventoryLedger = {
  issue_number: 2607,
  balances: [office, { ...office, warehouse: 'zto', balance: -3, makeup: 3 }],
  entries: [{
    id: 15, warehouse: 'zto', kind: 'makeup', quantity: 3, delta: -3, shipping_detail_id: 15,
    destination: null, user_name: null, correction_of: null, reason: '合成退款补发', reference: null, created_at: '2026-01-10T12:00:00',
  }],
};
const meta = {
  title: '页面/发行履约/库存台账',
  component: IssueInventory,
  decorators: [withRouter],
  args: { issueId: 7 },
  parameters: {
    auth: { user: { role: 'admin' } },
    msw: { handlers: [http.get(path, () => HttpResponse.json(ledger))] },
  },
} satisfies Meta<typeof IssueInventory>;

export default meta;
type Story = StoryObj<typeof meta>;

export const ReadOnly: Story = {
  name: '只读用户可核对补发缺口',
  globals: { theme: 'dark', density: 'compact' },
  parameters: { auth: { user: { role: 'operator' } } },
  play: async ({ canvas }) => {
    await expect(await canvas.findByText('缺口 3 份，请核对期初及入库')).toBeVisible();
    await expect(canvas.getByRole('link', { name: '发货明细 #15' })).toHaveAttribute('href', '/logistics/issues/7?section=actual&detailId=15');
    await expect(canvas.queryByRole('button', { name: /登记变动/ })).not.toBeInTheDocument();
  },
};

export const Stocktake: Story = {
  name: '核对盘点实存并处理并发冲突',
  parameters: { msw: { handlers: [
    http.get(path, () => HttpResponse.json(ledger)),
    http.post(path, async ({ request }) => {
      const body = await request.json() as InventoryMovement;
      const matched = body.kind === 'stocktake' && body.warehouse === 'zto' && body.version === 0 &&
        body.balance_before === -3 && body.quantity === 5 && body.reason === '清点库存';
      return HttpResponse.json({ detail: matched ? '库存有更新，请核对' : '提交字段不符' }, { status: 409 });
    }),
  ] } },
  play: async ({ canvas, canvasElement }) => {
    const button = await canvas.findByRole('button', { name: '中通库房登记变动' });
    button.focus();
    await userEvent.keyboard('{Enter}');
    const page = within(canvasElement.ownerDocument.body);
    const modal = within(await page.findByRole('dialog'));
    await waitFor(() => expect(modal.getByText(/尚未计入发货、交付或转库核销/)).toBeVisible());
    await userEvent.click(modal.getByText('领用'));
    await userEvent.type(modal.getByRole('spinbutton'), '2');
    await expect(modal.getByRole('button', { name: '确认登记' })).toBeDisabled();
    await userEvent.click(modal.getByText('盘点'));
    await userEvent.clear(modal.getByRole('spinbutton'));
    await userEvent.type(modal.getByRole('spinbutton'), '5');
    await userEvent.type(modal.getByPlaceholderText('填写凭据或原因'), '清点库存');
    await expect(await modal.findByText('当前 -3 份 → 登记后 5 份')).toBeVisible();
    await userEvent.click(modal.getByRole('button', { name: '确认登记' }));
    await expect(await modal.findByText('库存有更新，请核对')).toBeVisible();
    await userEvent.keyboard('{Escape}');
    await waitFor(() => expect(page.queryByRole('dialog')).not.toBeInTheDocument());
  },
};

export const Empty: Story = {
  name: '新刊期空台账',
  parameters: { msw: { handlers: [http.get(path, () => HttpResponse.json({
    ...ledger, balances: [office, { ...office, warehouse: 'zto' }], entries: [],
  }))] } },
  play: async ({ canvas }) => {
    await expect(await canvas.findByText('本期暂无库存流水')).toBeVisible();
    await expect(canvas.getByRole('button', { name: '报社库房登记变动' })).toBeEnabled();
  },
};

const receipt: InventoryEntry = {
  id: 9, warehouse: 'office', kind: 'receipt', quantity: 20, delta: 20, shipping_detail_id: null,
  destination: null, user_name: '合成管理员', correction_of: null, reason: '合成凭证',
  reference: 'IN-01', created_at: '2026-01-10T12:00:00',
};
let revised = false;
export const CorrectReceipt: Story = {
  name: '更正印厂直入后刷新库存并保留原流水',
  beforeEach: () => { revised = false; },
  parameters: { msw: { handlers: [
    http.get(path, () => {
      const received = revised ? 0 : 20;
      return HttpResponse.json({
        issue_number: 2607,
        balances: [{ ...office, version: revised ? 2 : 1, received, balance: received }, ledger.balances[1]],
        entries: revised ? [
          { ...receipt, kind: 'revise_receipt', id: 10, correction_of: 9, quantity: 0, delta: -20, reference: null },
          receipt,
        ] : [receipt],
      });
    }),
    http.post(path, async ({ request }) => {
      const body = await request.json() as InventoryMovement;
      revised = body.kind === 'revise_receipt' && body.correction_of === 9 && body.warehouse === 'office' &&
        body.version === 1 && body.balance_before === 20 && body.quantity === 0;
      return HttpResponse.json({ id: 10 }, { status: revised ? 200 : 422 });
    }),
  ] } },
  play: async ({ canvas, canvasElement }) => {
    await userEvent.click(await canvas.findByRole('button', { name: '更正直入量' }));
    const page = within(canvasElement.ownerDocument.body);
    const modal = within(await page.findByRole('dialog'));
    await waitFor(() => expect(modal.getByText('原流水 #9 · 20 份')).toBeVisible());
    await userEvent.type(modal.getByRole('spinbutton'), '0');
    await userEvent.type(modal.getByPlaceholderText('填写凭据或原因'), '重复登记');
    await expect(await modal.findByText('当前 20 份 → 登记后 0 份')).toBeVisible();
    await userEvent.click(modal.getByRole('button', { name: '确认登记' }));
    await expect(await canvas.findByText('更正流水 #9 至 0 份')).toBeVisible();
    await expect(canvas.getByText('印厂直入 #9')).toBeVisible();
    await expect(canvas.getByText('账面结存 0 份')).toBeVisible();
    await expect(canvas.getAllByRole('button', { name: '更正直入量' })).toHaveLength(1);
  },
};

export const Failed: Story = {
  name: '加载失败保留重试入口',
  parameters: { msw: { handlers: [http.get(path, () => HttpResponse.json({ detail: '测试错误' }, { status: 500 }))] } },
  play: async ({ canvas }) => {
    await expect(await canvas.findByText('库存台账加载失败')).toBeVisible();
    await expect(canvas.getByRole('button', { name: /重\s*试/ })).toBeEnabled();
    await expect(canvas.queryByText('本期暂无库存流水')).not.toBeInTheDocument();
  },
};
