import type { Meta, StoryObj } from '@storybook/react-vite';
import { withRouter } from 'storybook-addon-remix-react-router';
import { expect, userEvent, within, waitFor } from 'storybook/test';
import { http, HttpResponse } from 'msw';

import type { DeliveryData } from '../api/channelDelivery';
import ChannelDelivery from './ChannelDelivery';

const endpoint = '/api/issues/19/channel-delivery';
const data: DeliveryData = {
  issue_number: 2901,
  publish_date: '2026-01-05',
  confirmed: true,
  candidates: [],
  rows: [{
    row_key: 'retail/东部/0', category: 'retail', sub_category: '东部', display_name: '北京报零', demand_id: null,
    transport: 'channel', destination: '北京市报刊零售公司', quantity: 1000, planned_quantity: 1000,
    delivered_quantity: 1000, return_quantity: 0, settlement_quantity: 1000, is_retail: true,
    supplement_quantity: 0, supplement_shipped_quantity: 0, shipping_detail_ids: [], source_item_ids: [],
    events: [], errors: [], actions: ['return', 'deliver'],
  }],
};
const meta = {
  title: '页面/发行工作台/渠道交付', component: ChannelDelivery, args: { issueId: 19 },
  decorators: [withRouter],
  parameters: {
    auth: { canMutate: true, isAdmin: true },
    msw: { handlers: [http.get(endpoint, () => HttpResponse.json(data))] },
  },
} satisfies Meta<typeof ChannelDelivery>;
export default meta;
type Story = StoryObj<typeof meta>;

let saved = false;
export const RetailReturn: Story = {
  name: '退报预览与登记',
  beforeEach: () => { saved = false; },
  parameters: { msw: { handlers: [
    http.get(endpoint, () => HttpResponse.json(saved ? {
      ...data, rows: [{ ...data.rows[0], return_quantity: 300, settlement_quantity: 700 }],
    } : data)),
    http.post(`${endpoint}/preview`, async ({ request }) => {
      expect(await request.json()).toMatchObject({ action: 'return', quantity: 300, reference: 'R300' });
      return HttpResponse.json({ token: 'preview', quantity: 300, impact: '退报后实销 700 份' });
    }),
    http.post(`${endpoint}/apply`, async ({ request }) => {
      expect(await request.json()).toMatchObject({ token: 'preview', request: { action: 'return', quantity: 300 } });
      saved = true;
      return HttpResponse.json({ event_id: 111 });
    }),
  ] } },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(await canvas.findByRole('button', { name: /办\s*理/ }));
    const dialog = within(await within(canvasElement.ownerDocument.body).findByRole('dialog'));
    await userEvent.type(dialog.getByRole('spinbutton'), '300');
    await userEvent.type(dialog.getByLabelText('凭证编号'), 'R300');
    await userEvent.type(dialog.getByLabelText('核对说明或差异原因'), '合成跨期退报');
    await userEvent.click(await dialog.findByRole('button', { name: '预览影响' }));
    expect(await dialog.findByText('退报后实销 700 份')).toBeVisible();
    expect(saved).toBe(false);
    await userEvent.click(dialog.getByRole('button', { name: '返回修改' }));
    expect(dialog.queryByRole('button', { name: '确认登记' })).not.toBeInTheDocument();
    await userEvent.click(await dialog.findByRole('button', { name: '预览影响' }));
    await userEvent.click(await dialog.findByRole('button', { name: '确认登记' }));
    await waitFor(() => expect(canvas.getByText('700')).toBeVisible());
  },
};
export const DarkReadOnly: Story = {
  name: '深色紧凑只读', globals: { theme: 'dark', density: 'compact' },
  parameters: { auth: { canMutate: false, isAdmin: false, isViewer: true } },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    expect(await canvas.findByText('北京报零 · 东部')).toBeVisible();
    expect(canvas.getByRole('link', { name: '本期渠道对账' })).toHaveAttribute('href', '/finance?tab=billing&category=retail&period=2026-01-05');
    expect(canvas.queryByRole('button', { name: /办\s*理/ })).not.toBeInTheDocument();
  },
};
export const Failed: Story = {
  name: '请求失败可重试',
  parameters: { msw: { handlers: [http.get(endpoint, () => HttpResponse.json({ detail: '查询失败' }, { status: 503 }))] } },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    expect(await canvas.findByText('渠道交付加载失败')).toBeVisible();
    expect(canvas.getByRole('button', { name: /重\s*试/ })).toBeEnabled();
    expect(canvas.queryByText('本期暂无渠道分项')).not.toBeInTheDocument();
  },
};
