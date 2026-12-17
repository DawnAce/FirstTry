import { renderToStaticMarkup } from 'react-dom/server';
import type { ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { OrderListRow } from '../api/orders';
import OrderList, { OrderQuickPreview } from './OrderList';

const state = vi.hoisted(() => ({
  role: 'operator',
  listError: false,
  detailError: false,
  eventError: false,
  total: '1200.00',
  paid: '900.00',
  refunded: '0.00',
}));
const apiError = (detail: string) => ({ response: { data: { detail } } });

vi.mock('../contexts/AuthContext', async () => {
  const { capabilitiesForRole } = await import('../permissions');
  return { useAuth: () => capabilitiesForRole(state.role) };
});
vi.mock('react-router-dom', () => ({
  useNavigate: () => vi.fn(),
  useSearchParams: () => [new URLSearchParams()],
}));
vi.mock('@tanstack/react-query', () => ({
  useQueryClient: vi.fn(),
  useMutation: () => ({ isPending: false }),
  useQuery: ({ queryKey }: { queryKey: unknown[] }) => {
    const result = (data: unknown, error?: unknown) => ({ data, error, isError: Boolean(error), refetch: vi.fn() });
    if (queryKey[3] === 'events') return result([], state.eventError ? apiError('动态服务暂不可用') : undefined);
    if (queryKey[0] === 'orders' && queryKey[1] === 'detail') {
      return state.detailError ? result(undefined, apiError('详情服务暂不可用')) : result({
        id: 21, items: [], status: 'active', payer_name: '测试付款主体', total_amount: state.total,
        paid_amount: state.paid, refunded_amount: state.refunded,
      });
    }
    if (queryKey[0] === 'orders' && queryKey[1] === 'list') {
      return state.listError ? result(undefined, apiError('订单列表服务暂不可用')) : result({ rows: [], total: 0 });
    }
    return result({ rows: [], total: 0 });
  },
}));
vi.mock('antd', async (importOriginal) => {
  const actual = await importOriginal<typeof import('antd')>();
  return { ...actual, Drawer: ({ children, open }: { children: ReactNode; open: boolean }) => open ? <div>{children}</div> : null };
});

const row: OrderListRow = {
  id: 21, order_code: 'TEST-21', external_order_no: null, order_date: '2026-01-01', payer_name: '测试付款主体',
  entry_method: 'manual', source_platform: null, campaign: null, total_quantity: 0,
  total_amount: '1200.00', paid_amount: '900.00', outstanding_amount: '300.00', refunded_amount: '0.00',
  coverage_start_date: null, coverage_end_date: null, status: 'active', commercial_status: null,
  has_drift: false, synced_count: 0, fulfilled_count: 0, expected_total: 0,
};

const renderPreview = () => renderToStaticMarkup(<OrderQuickPreview row={row} onClose={vi.fn()} />);

describe('订单列表和快速预览', () => {
  beforeEach(() => Object.assign(state, { role: 'operator', listError: false, detailError: false, eventError: false, total: '1200.00', paid: '900.00', refunded: '0.00' }));

  it('操作员可录入、导入、补订期，只有管理员可排发和导出', () => {
    const header = () => renderToStaticMarkup(<OrderList />).split('</header>')[0];
    const operator = header();
    expect(operator).toContain('新建订单');
    expect(operator).toContain('电商导入');
    expect(operator).toContain('待补订期');
    expect(operator).not.toMatch(/按期排发|导\s*出/);
    state.role = 'viewer';
    expect(header()).not.toMatch(/新建订单|电商导入|待补订期|按期排发|导\s*出/);
    state.role = 'admin';
    const admin = header();
    expect(admin).toContain('按期排发');
    expect(admin).toMatch(/导\s*出/);
  });

  it('区分列表查询失败和成功空结果', () => {
    state.listError = true;
    const failed = renderToStaticMarkup(<OrderList />);
    expect(failed).toContain('订单列表服务暂不可用');
    expect(failed).toMatch(/重\s*试/);
    expect(failed).not.toContain('没有找到匹配的订单');
    state.listError = false;
    expect(renderToStaticMarkup(<OrderList />)).toContain('没有找到匹配的订单');
  });

  it('同时显示应收、实收和待收，且不拿付款主体代替收件人', () => {
    const html = renderPreview();
    expect(html).toContain('<dt>收件人</dt><dd>未分配有效收件人</dd>');
    expect(html).toContain('<dt>付款主体</dt><dd>测试付款主体</dd>');
    expect(html).toContain('<dt>应收金额</dt><dd>¥1,200.00</dd>');
    expect(html).toContain('<dt>实收金额</dt><dd>¥900.00</dd>');
    expect(html).toContain('<dt>待收金额</dt><dd>¥300.00</dd>');
    expect(html).not.toContain('付款金额');
  });

  it('多收金额不会出现负的待收值，退款则单独标注', () => {
    state.paid = '1500';
    expect(renderPreview()).toContain('<dt>待收金额</dt><dd>¥0.00</dd>');
    state.refunded = '500';
    expect(renderPreview()).toContain('<dt>已退金额</dt><dd>¥500.00</dd>');
  });

  it('在详情和动态同时失败时分别提示错误及重试', () => {
    state.detailError = true;
    state.eventError = true;
    const html = renderPreview();
    expect(html).toContain('详情服务暂不可用');
    expect(html).toContain('动态服务暂不可用');
    expect(html.match(/重\s*试/g)).toHaveLength(2);
    expect(html).not.toContain('暂无动态');
  });
});
