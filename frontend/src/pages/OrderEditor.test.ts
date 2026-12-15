import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import dayjs from 'dayjs';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { OrderStatus } from '../api/orders';
import OrderEditor from './OrderEditor';
import { extractFormValidation } from './OrderEditor.validation';

const editor = vi.hoisted(() => ({
  role: 'admin',
  status: 'active' as OrderStatus,
  save: undefined as (() => Promise<void>) | undefined,
  values: {} as Record<string, unknown>,
  updateOrder: vi.fn(),
  invalidateQueries: vi.fn(),
}));
vi.mock('../contexts/AuthContext', async () => {
  const { capabilitiesForRole } = await import('../permissions');
  return { useAuth: () => capabilitiesForRole(editor.role) };
});
vi.mock('react-router-dom', () => ({ useNavigate: () => vi.fn(), useParams: () => ({ id: '21' }) }));
vi.mock('@tanstack/react-query', () => ({
  useQueryClient: () => ({ invalidateQueries: editor.invalidateQueries }),
  useMutation: ({ mutationFn }: { mutationFn: (variables: unknown) => unknown }) => ({ mutateAsync: mutationFn }),
  useQuery: () => ({ data: { id: 21, status: editor.status, paid_amount: '1250' } }),
}));
vi.mock('../api/orders', async (importOriginal) => ({
  ...await importOriginal<typeof import('../api/orders')>(), updateOrder: editor.updateOrder,
}));
vi.mock('antd', async (importOriginal) => {
  const actual = await importOriginal<typeof import('antd')>();
  const Form = Object.assign((props: Parameters<typeof actual.Form>[0]) => createElement(actual.Form, props), actual.Form, {
    useForm() {
      const [form] = actual.Form.useForm();
      return [{ ...form, validateFields: async () => undefined, getFieldsValue: () => editor.values }];
    },
    List: () => null,
  });
  return {
    ...actual,
    Form,
    message: { ...actual.message, success: vi.fn() },
    Button: (props: Parameters<typeof actual.Button>[0]) => {
      if (props.children === '保存变更' || props.children === '保存草稿') {
        editor.save = () => Promise.resolve(props.onClick?.({} as Parameters<NonNullable<typeof props.onClick>>[0]));
      }
      return createElement(actual.Button, props);
    },
  };
});

describe('extractFormValidation', () => {
  it('keeps the concrete message and field path returned by Ant Design', () => {
    expect(
      extractFormValidation({
        errorFields: [
          {
            name: ['items'],
            errors: ['至少添加 1 条订单明细'],
          },
        ],
      }),
    ).toEqual({
      fields: [{ name: ['items'], errors: ['至少添加 1 条订单明细'] }],
      messages: ['至少添加 1 条订单明细'],
    });
  });
});

describe('已付金额编辑权限', () => {
  beforeEach(() => {
    editor.role = 'admin';
    editor.status = 'active';
    editor.save = undefined;
    editor.values = {
      order_date: dayjs('2026-01-01'), total_amount: 1500, paid_amount: 999, items: [], notes: '测试备注',
    };
    editor.updateOrder.mockReset().mockResolvedValue({ data: { id: 21 } });
    editor.invalidateQueries.mockReset().mockResolvedValue(undefined);
  });

  it('生效订单仅展示服务端已付金额，即使表单带有历史值也不提交', async () => {
    const html = renderToStaticMarkup(createElement(OrderEditor));
    expect(html.match(/<input[^>]*id="order-paid-amount"[^>]*>/)?.[0]).toMatch(/readonly/i);
    expect(html).toContain('¥1,250.00');
    expect(html).toContain('生效订单请通过详情页「记收款 / 记退款」流水调整');
    expect(html).toContain('原订阅投递方式');
    expect(editor.save).toBeTypeOf('function');
    await editor.save?.();
    expect(editor.updateOrder).toHaveBeenCalledExactlyOnceWith(21, expect.objectContaining({ notes: '测试备注' }));
    expect(editor.updateOrder.mock.calls[0][1]).not.toHaveProperty('paid_amount');
    expect(editor.invalidateQueries).toHaveBeenCalledWith({ queryKey: ['orders', 'detail', 21] });
    expect(editor.invalidateQueries).toHaveBeenCalledWith({ queryKey: ['postalDeliveries'] });
    expect(editor.invalidateQueries).toHaveBeenCalledWith({ queryKey: ['logistics-overview'] });
  });

  it('管理员可随草稿保存已付金额', async () => {
    editor.status = 'draft';
    const html = renderToStaticMarkup(createElement(OrderEditor));
    expect(html).not.toContain('生效订单请通过详情页「记收款 / 记退款」流水调整');
    expect(editor.save).toBeTypeOf('function');
    await editor.save?.();
    expect(editor.updateOrder).toHaveBeenCalledExactlyOnceWith(21, expect.objectContaining({ paid_amount: 999 }));
  });

  it.each(['active', 'draft'] as const)('操作员编辑 %s 订单仅显示已付金额，忽略表单残留金额', async status => {
    editor.role = 'operator';
    editor.status = status;
    const html = renderToStaticMarkup(createElement(OrderEditor));
    expect(html.match(/<input[^>]*id="order-paid-amount"[^>]*>/)?.[0]).toMatch(/readonly/i);
    expect(html).toContain('¥1,250.00');
    expect(html).toContain('收退款由管理员登记');
    await editor.save?.();
    expect(editor.updateOrder).toHaveBeenCalledExactlyOnceWith(21, expect.objectContaining({ notes: '测试备注' }));
    expect(editor.updateOrder.mock.calls[0][1]).not.toHaveProperty('paid_amount');
  });
});
