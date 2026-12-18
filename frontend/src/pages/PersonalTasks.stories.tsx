import type { Meta, StoryObj } from '@storybook/react-vite';
import { http, HttpResponse } from 'msw';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { expect, userEvent, waitFor, within } from 'storybook/test';
import AppLayout from '../components/AppLayout';
import type { Task } from '../api/personalTasks';
import PersonalTasks from './PersonalTasks';

const today = '2028-01-10';
const business = [
  http.get('/api/orders/portal-summary', () => HttpResponse.json({ pending_confirmation: 6 })),
  http.get('/api/analytics/overview', () => HttpResponse.json({ kpi: { pending: 0 } })),
  http.get('/api/subscription-reminders', () => HttpResponse.json({ summary: { outstanding_30: 0 } })),
];

function Destination() {
  const { pathname, search } = useLocation();
  return <output>{pathname}{search}</output>;
}

const meta = {
  title: '业务首页/我的待办',
  component: PersonalTasks,
  parameters: { layout: 'fullscreen', auth: { user: { username: 'synthetic', role: 'admin' } } },
  render: () => (
    <MemoryRouter initialEntries={['/tasks']}>
      <Routes>
        <Route element={<AppLayout />}>
          <Route path="/tasks" element={<PersonalTasks />} />
          <Route path="/orders" element={<Destination />} />
        </Route>
      </Routes>
    </MemoryRouter>
  ),
} satisfies Meta<typeof PersonalTasks>;
export default meta;
type Story = StoryObj<typeof meta>;

let tasks: Task[] = [];
const personal = [
  http.get('/api/tasks/summary', () => HttpResponse.json({
    today, pending: tasks.length, undated: tasks.filter(task => task.due === null).length, more: false,
  })),
  http.get('/api/tasks', () => HttpResponse.json({ rows: tasks, total: tasks.length })),
];

export const Recurring: Story = {
  name: '键盘添加商学院合刊提醒',
  beforeEach: () => { tasks = []; },
  parameters: { msw: { handlers: [...business, ...personal,
    http.post('/api/tasks', async ({ request }) => {
      const data = await request.json();
      expect(data).toMatchObject({ publication: 'bmr', due: '2028-02-29', frequency: 'print' });
      const task: Task = {
        id: 1, title: '确认商学院下期印数', publication: 'bmr', due: '2028-02-29',
        frequency: 'print', done: false, urgent: false, version: 1,
      };
      tasks = [task];
      return HttpResponse.json(task);
    }),
  ] } },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    expect(await canvas.findByRole('button', { name: /添\s*加/ })).toBeDisabled();
    await userEvent.click(canvas.getByRole('button', { name: '月末确认商学院印数' }));
    const title = canvas.getByRole('textbox', { name: '待办内容' });
    await userEvent.click(title);
    await userEvent.keyboard('{Enter}');
    expect(await canvas.findByText(/商学院 · 2028-02-29 · 商学院印数确认日/)).toBeVisible();
    expect(canvas.getByRole('textbox', { name: '待办内容' })).toHaveValue('');
  },
};

export const Undated: Story = {
  name: '无截止事项可以创建和回看，铃铛保持原计数',
  globals: { theme: 'dark', density: 'compact' },
  beforeEach: () => { tasks = []; },
  parameters: { msw: { handlers: [...business, ...personal,
    http.post('/api/tasks', async ({ request }) => {
      expect(await request.json()).toMatchObject({ title: '核对资料', due: null, frequency: 'once' });
      const task: Task = {
        id: 1, title: '核对资料', publication: 'general', due: null,
        frequency: 'once', done: false, urgent: false, version: 1,
      };
      tasks = [task];
      return HttpResponse.json(task);
    }),
  ] } },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const undated = await canvas.findByRole('checkbox', { name: '无截止日，免提醒' });
    await userEvent.click(undated);
    expect(canvas.getByLabelText('截止日期')).toBeDisabled();
    expect(canvas.getByLabelText('重复频率')).toBeDisabled();
    await userEvent.type(canvas.getByRole('textbox', { name: '待办内容' }), '核对资料{Enter}');
    expect(await canvas.findByText('通用 · 无截止日，免提醒')).toBeVisible();
    expect(canvas.queryByText('逾期')).not.toBeInTheDocument();
    await userEvent.click(canvas.getByRole('button', { name: /修\s*改/ }));
    expect(canvas.getByRole('checkbox', { name: '无截止日，免提醒' })).toBeChecked();
    const bell = canvas.getByRole('button', { name: '我的待办' });
    await waitFor(() => expect(bell.parentElement).toHaveTextContent('1'));
  },
};

export const ReadOnly: Story = {
  name: '只读角色从业务提醒打开待确认订单',
  beforeEach: () => { tasks = []; },
  globals: { theme: 'dark', density: 'compact' },
  parameters: { auth: { user: { username: 'synthetic-viewer', role: 'viewer' } },
    msw: { handlers: [...business, ...personal] } },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    expect(await canvas.findByText('待确认订单 · 6 单')).toBeVisible();
    expect(canvas.queryByRole('textbox', { name: '待办内容' })).not.toBeInTheDocument();
    await userEvent.click(canvas.getByRole('button', { name: '去办理' }));
    expect(await canvas.findByText('/orders?view=pending_confirmation')).toBeVisible();
  },
};

export const Retry: Story = {
  name: '列表失败后重新读取',
  beforeEach: () => { tasks = []; },
  parameters: { msw: { handlers: [
    http.get('/api/tasks', () => HttpResponse.json({ detail: '测试读取失败' }, { status: 503 }), { once: true }),
    ...personal, ...business,
  ] } },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    expect(await canvas.findByText('测试读取失败')).toBeVisible();
    expect(canvas.queryByText('当前筛选下没有待办')).not.toBeInTheDocument();
    await userEvent.click(canvas.getByRole('button', { name: /重\s*试/ }));
    await waitFor(() => expect(canvas.queryByText('测试读取失败')).not.toBeInTheDocument());
    await userEvent.click(canvas.getByText('已完成'));
    expect(await canvas.findByText('当前筛选下没有待办')).toBeVisible();
  },
};
