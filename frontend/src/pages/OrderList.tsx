import OrderActionReview from './OrderActionReview';
import type { EntityFilter } from '../api/financialEntities';
import { entityFilters, entityLabel } from '../utils/displayDictionary';
import { itemDeliveryLabel } from './orderDeliveryDisplay';
import { SOURCE_PLATFORM_OPTIONS as PLATFORM_OPTIONS } from '../api/salesSources';
import { useMemo, useState } from 'react';
import OrderCoverageDrawer from './OrderCoverageDrawer';
import { getApiErrorMessage } from '../api/errorMessage';
import { appQueryKeys, invalidateOrderDomain } from '../api/invalidation';
import { listOrderSources, sourceQueryKeys } from '../api/orderSources';
import { listDeliveries } from '../api/postal';
import { formatMoney, orderCommercialStatusMeta, orderStatusMeta, resolveEffectiveRecipient, salesSourceMeta } from '../utils/displayDictionary';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Alert,
  Typography,
  Button,
  DatePicker,
  Drawer,
  Dropdown,
  Empty,
  Form,
  Input,
  Modal,
  Popconfirm,
  Progress,
  Select,
  Spin,
  Table,
  Tag,
  message,
} from 'antd';
import {
  CheckOutlined,
  DeleteOutlined,
  DownloadOutlined,
  EllipsisOutlined,
  FilterOutlined,
  FileTextOutlined,
  PlusOutlined,
  ReloadOutlined,
  SearchOutlined,
  StopOutlined,
  TruckOutlined,
  UploadOutlined,
  WarningOutlined,
} from '@ant-design/icons';
import type { MenuProps, TableColumnsType, TableProps } from 'antd';
import type { Dayjs } from 'dayjs';
import {
  bulkConfirmOrders,
  bulkDeleteOrders,
  confirmOrder,
  deleteOrder,
  exportOrders,
  getOrder,
  listOrders,
  listOrderEvents,
  orderQueryKeys,
} from '../api/orders';
import type {
  ListOrdersParams,
  OrderListRow,
  OrderStatus,
} from '../api/orders';
import {
  canConfirmOrder,
  canDeleteOrder,
  canVoidOrder,
  driftColor,
  driftLabel,
  eventTypeLabel,
  formatCoverage,
  publicationLabel,
  subscriptionTermLabel,
} from './orderUtils';
import EcommerceRules from './ecommerceRules';
import { useAuth } from '../contexts/AuthContext';
import { DrawerTitle, PageHeader, StatusPill } from '../components/UiPrimitives';
import './OrderManagement.css';

const { RangePicker } = DatePicker;

type OrderView = 'all' | 'active' | 'pending_confirmation' | 'draft' | 'attention' | 'void';

const ORDER_VIEWS: Array<{ label: string; value: OrderView }> = [
  { label: '全部', value: 'all' },
  { label: orderStatusMeta.active.label, value: 'active' },
  { label: orderStatusMeta.pending_confirmation.label, value: 'pending_confirmation' },
  { label: orderStatusMeta.draft.label, value: 'draft' },
  { label: '需关注', value: 'attention' },
  { label: orderStatusMeta.void.label, value: 'void' },
];

type DriftFilter = 'all' | 'with_drift' | 'no_drift';

const DRIFT_OPTIONS: Array<{ label: string; value: DriftFilter }> = [
  { label: '全部', value: 'all' },
  { label: '含偏差', value: 'with_drift' },
  { label: '无偏差', value: 'no_drift' },
];

type PaymentFilter = 'all' | 'unpaid' | 'paid';

const PAYMENT_OPTIONS: Array<{ label: string; value: PaymentFilter }> = [
  { label: '全部', value: 'all' },
  { label: '未付清', value: 'unpaid' },
  { label: '已付清', value: 'paid' },
];

interface FilterState {
  search?: string;
  payer_name_like?: string;
  campaign?: string;
  source_platform?: string;
  entity_code?: EntityFilter;
  order_date_range?: [Dayjs, Dayjs] | null;
  coverage_range?: [Dayjs, Dayjs] | null;
  drift: DriftFilter;
  payment: PaymentFilter;
}

type SortField = NonNullable<ListOrdersParams['sort']>;

const INITIAL_FILTERS: FilterState = { drift: 'all', payment: 'all' };

const PAGE_SIZE = 20;

function buildQueryParams(filters: FilterState, page: number, view: OrderView): ListOrdersParams {
  const params: ListOrdersParams = {
    skip: (page - 1) * PAGE_SIZE,
    limit: PAGE_SIZE,
  };
  if (view !== 'all' && view !== 'attention') params.status = view;
  if (filters.search) params.search = filters.search.trim();
  if (filters.payer_name_like) params.payer_name_like = filters.payer_name_like.trim();
  if (filters.campaign) params.campaign = filters.campaign.trim();
  if (filters.entity_code) params.entity_code = filters.entity_code;
  if (filters.source_platform) params.source_platform = filters.source_platform;
  if (filters.order_date_range?.[0]) {
    params.order_date_start = filters.order_date_range[0].format('YYYY-MM-DD');
  }
  if (filters.order_date_range?.[1]) {
    params.order_date_end = filters.order_date_range[1].format('YYYY-MM-DD');
  }
  if (filters.coverage_range?.[0]) {
    params.coverage_start = filters.coverage_range[0].format('YYYY-MM-DD');
  }
  if (filters.coverage_range?.[1]) {
    params.coverage_end = filters.coverage_range[1].format('YYYY-MM-DD');
  }
  if (view === 'attention') params.needs_attention = true;
  else if (filters.drift === 'with_drift') params.has_drift = true;
  else if (filters.drift === 'no_drift') params.has_drift = false;
  if (filters.payment === 'unpaid') params.unpaid = true;
  if (filters.payment === 'paid') params.unpaid = false;
  return params;
}

function progressPercent(row: OrderListRow): number {
  if (!row.expected_total || row.expected_total <= 0) return 0;
  return Math.min(100, Math.round(((row.fulfilled_count ?? row.synced_count) / row.expected_total) * 100));
}

export default function OrderList() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { isAdmin, canEditOrders, canExportSensitive } = useAuth();
  const [form] = Form.useForm<FilterState>();
  const [filters, setFilters] = useState<FilterState>(INITIAL_FILTERS);
  const sourceSearchParams = { search: filters.search, pending: true, limit: 5 };
  const sourceMatches = useQuery({ queryKey: sourceQueryKeys.list(sourceSearchParams),
    queryFn: async () => (await listOrderSources(sourceSearchParams)).data, enabled: !!filters.search?.trim() });
  const [params] = useSearchParams();
  const [view, setView] = useState<OrderView>(() =>
    params.get('view') === 'pending_confirmation' ? 'pending_confirmation' : 'all');
  const [filterOpen, setFilterOpen] = useState(false);
  const [quickSearch, setQuickSearch] = useState('');
  const [page, setPage] = useState(1);
  const [sorter, setSorter] = useState<{ field?: SortField; order?: 'asc' | 'desc' }>({});
  const [selectedKeys, setSelectedKeys] = useState<number[]>([]);
  const [coverageScope, setCoverageScope] = useState<{ orderIds?: number[] } | null>(null);
  const [reviewOpen, setReviewOpen] = useState(false);
  const [voidableKeys, setVoidableKeys] = useState<number[]>([]);
  const [voidModalOpen, setVoidModalOpen] = useState(false);
  const [voidingRow, setVoidingRow] = useState<OrderListRow | null>(null);
  const [voidReason, setVoidReason] = useState('');
  const [bulkVoidOpen, setBulkVoidOpen] = useState(false);
  const [bulkVoidReason, setBulkVoidReason] = useState('');
  const [exporting, setExporting] = useState(false);
  const [previewRow, setPreviewRow] = useState<OrderListRow | null>(null);

  const queryParams = useMemo(() => {
    const p = buildQueryParams(filters, page, view);
    p.include_view_counts = true;
    if (sorter.field) {
      p.sort = sorter.field;
      p.order = sorter.order ?? 'desc';
    }
    return p;
  }, [filters, page, sorter, view]);

  const ordersQuery = useQuery({
    queryKey: orderQueryKeys.list(queryParams),
    queryFn: async () => {
      const res = await listOrders(queryParams);
      return res.data;
    },
  });

  const rows = useMemo(() => ordersQuery.data?.rows ?? [], [ordersQuery.data]);

  const invalidateOrderChanges = (orderId?: number) => {
    void invalidateOrderDomain(queryClient, { orderId, includeFinance: true, includePostal: true, includeLogistics: true });
  };

  // 选中项里真正可删的（草稿/作废且无发货明细）——批量删除只对这些生效。
  const deletableSelectedIds = useMemo(
    () =>
      rows
        .filter((r) => selectedKeys.includes(r.id) && canDeleteOrder(r.status, r.synced_count))
        .map((r) => r.id),
    [rows, selectedKeys],
  );

  const confirmMutation = useMutation({
    mutationFn: (id: number) => confirmOrder(id),
    onSuccess: (_data, id) => {
      message.success('订单已确认生效');
      invalidateOrderChanges(id);
    },
    onError: (error) => message.error(getApiErrorMessage(error, '确认失败')),
  });

  const reportBulk = (res: { succeeded: number[]; failed: Array<{ order_id: number; detail: string }> }, verb: string) => {
    if (res.failed.length === 0) {
      message.success(`已${verb} ${res.succeeded.length} 单`);
    } else {
      message.warning(`${verb} ${res.succeeded.length} 单成功，${res.failed.length} 单失败（如状态不符）`);
    }
    setSelectedKeys([]);
    if (res.succeeded.length > 0 && verb !== '作废') invalidateOrderChanges();
  };

  const bulkConfirmMutation = useMutation({
    mutationFn: (ids: number[]) => bulkConfirmOrders(ids).then((r) => r.data),
    onSuccess: (res) => reportBulk(res, '确认'),
    onError: (error) => message.error(getApiErrorMessage(error, '批量确认失败')),
  });

  const deleteMutation = useMutation({
    mutationFn: (id: number) => deleteOrder(id).then((r) => r.data),
    onSuccess: (_data, id) => {
      message.success('订单已删除');
      invalidateOrderChanges(id);
    },
    onError: (error) => message.error(getApiErrorMessage(error, '删除失败')),
  });

  const bulkDeleteMutation = useMutation({
    mutationFn: (ids: number[]) => bulkDeleteOrders(ids).then((r) => r.data),
    onSuccess: (res) => reportBulk(res, '删除'),
    onError: (error) => message.error(getApiErrorMessage(error, '批量删除失败')),
  });

  const handleExport = async () => {
    setExporting(true);
    try {
      // skip/limit 透传给 /export 会被后端忽略（导出取全量），无需剥离。
      const res = await exportOrders(queryParams);
      const url = URL.createObjectURL(res.data);
      const a = document.createElement('a');
      a.href = url;
      a.download = `订单导出_${new Date().toISOString().slice(0, 10)}.xlsx`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (error) {
      message.error(getApiErrorMessage(error, '导出失败'));
    } finally {
      setExporting(false);
    }
  };

  const handleTableChange: NonNullable<TableProps<OrderListRow>['onChange']> = (
    _pagination,
    _filters,
    srt,
  ) => {
    const s = Array.isArray(srt) ? srt[0] : srt;
    const keyMap: Record<string, SortField> = {
      order_date: 'order_date',
      total_amount: 'total_amount',
      outstanding_amount: 'outstanding',
    };
    if (s && s.order && typeof s.columnKey === 'string' && keyMap[s.columnKey]) {
      setPage(1);
      setSorter({ field: keyMap[s.columnKey], order: s.order === 'ascend' ? 'asc' : 'desc' });
    } else {
      setSorter({});
    }
  };

  const handleApplyFilters = (values: FilterState) => {
    setPage(1);
    setFilters({
      ...INITIAL_FILTERS,
      ...values,
      search: quickSearch.trim() || undefined,
    });
    setFilterOpen(false);
  };

  const handleResetFilters = () => {
    form.resetFields();
    setQuickSearch('');
    setPage(1);
    setFilters(INITIAL_FILTERS);
  };

  const handleQuickSearch = () => {
    setPage(1);
    setFilters((current) => ({ ...current, search: quickSearch.trim() || undefined }));
  };

  const handleViewChange = (nextView: OrderView) => {
    setView(nextView);
    setPage(1);
  };

  const removeFilter = (key: keyof FilterState) => {
    const fallback = key === 'drift' || key === 'payment' ? 'all' : undefined;
    form.setFieldValue(key, fallback);
    if (key === 'search') setQuickSearch('');
    setPage(1);
    setFilters((current) => ({ ...current, [key]: fallback }));
  };

  const handleVoidClick = (row: OrderListRow) => {
    setVoidingRow(row);
    setVoidReason('');
    setVoidModalOpen(true);
  };

  const handleVoidSubmit = () => {
    if (!voidingRow) return;
    const reason = voidReason.trim();
    if (reason.length < 2) {
      message.warning('请填写作废理由（至少 2 个字符）');
      return;
    }
    setReviewOpen(true);
  };

  const handleDeleteClick = (row: OrderListRow) => {
    Modal.confirm({
      title: `删除订单 ${row.order_code ?? `#${row.id}`}`,
      icon: <DeleteOutlined />,
      content: '将永久删除该订单及其明细和事件记录。已有收退款流水或发票的订单需保留凭证，无法删除。',
      okText: '确认删除',
      okButtonProps: { danger: true },
      cancelText: '取消',
      onOk: () => deleteMutation.mutateAsync(row.id),
    });
  };

  const activeFilters = useMemo(() => {
    const chips: Array<{ key: keyof FilterState; label: string }> = [];
    if (filters.search) chips.push({ key: 'search', label: `关键词：${filters.search}` });
    if (filters.payer_name_like) chips.push({ key: 'payer_name_like', label: `付款主体：${filters.payer_name_like}` });
    if (filters.campaign) chips.push({ key: 'campaign', label: `活动：${filters.campaign}` });
    if (filters.entity_code) {
      const code = filters.entity_code === 'pending' ? null : filters.entity_code;
      chips.push({ key: 'entity_code', label: `我方主体 · ${entityLabel(code)}` });
    }
    if (filters.source_platform) chips.push({ key: 'source_platform', label: filters.source_platform });
    if (filters.order_date_range) {
      chips.push({ key: 'order_date_range', label: `下单：${filters.order_date_range[0].format('YYYY-MM-DD')} ～ ${filters.order_date_range[1].format('YYYY-MM-DD')}` });
    }
    if (filters.coverage_range) {
      chips.push({ key: 'coverage_range', label: `覆盖：${filters.coverage_range[0].format('YYYY-MM-DD')} ～ ${filters.coverage_range[1].format('YYYY-MM-DD')}` });
    }
    if (filters.drift !== 'all') chips.push({ key: 'drift', label: filters.drift === 'with_drift' ? '含期数偏差' : '无期数偏差' });
    if (filters.payment !== 'all') chips.push({ key: 'payment', label: filters.payment === 'paid' ? '已付清' : '未付清' });
    return chips;
  }, [filters]);

  const actionMenu = (row: OrderListRow): MenuProps['items'] => {
    const items: MenuProps['items'] = [];
    if (canEditOrders && canConfirmOrder(row.status)) {
      items.push({ key: 'confirm', icon: <CheckOutlined />, label: '确认生效', onClick: () => confirmMutation.mutate(row.id) });
    }
    if (isAdmin && canVoidOrder(row.status)) {
      items.push({ key: 'void', icon: <StopOutlined />, danger: true, label: '作废订单', onClick: () => handleVoidClick(row) });
    }
    if (isAdmin && canDeleteOrder(row.status, row.synced_count)) {
      items.push({ key: 'delete', icon: <DeleteOutlined />, danger: true, label: '永久删除', onClick: () => handleDeleteClick(row) });
    }
    return items;
  };

  const columns: TableColumnsType<OrderListRow> = [
    {
      title: '订单信息',
      key: 'order_date',
      width: 330,
      sorter: true,
      render: (_: unknown, row) => {
        const source = salesSourceMeta(row.source_platform);
        return (
          <div className="order-list-order-cell">
            <div className="order-list-code-line">
              <Button type="link" onClick={() => setPreviewRow(row)}>{row.order_code ?? `草稿 #${row.id}`}</Button>
              <StatusPill tone={source.tone} dot={false}>{source.label}</StatusPill>
              {!!row.source_count && <Tag>含 {row.source_count} 笔来源</Tag>}
            </div>
            <div className="order-list-source">来源单号 {row.external_order_no ?? '—'} · {row.order_date} 下单</div>
            <div className="order-list-product">
              <span>{row.campaign || '常规订阅'}</span>
              <small>共 {row.total_quantity} 份</small>
            </div>
          </div>
        );
      },
    },
    {
      title: '客户 / 收款',
      key: 'total_amount',
      width: 220,
      sorter: true,
      render: (_: unknown, row) => {
        const paid = Number(row.outstanding_amount) <= 0;
        const closed = row.commercial_status === 'cancelled' || row.commercial_status === 'refunded' || row.status === 'void';
        return (
          <div className="order-list-customer-cell">
            <strong>{row.payer_name}</strong>
            <small>我方主体 · {entityLabel(row.entity_code)}</small>
            <div>
              <b>{formatMoney(row.total_amount)}</b>
              {!closed && <StatusPill tone={paid ? 'success' : 'danger'} dot={false}>{paid ? '已付清' : `欠 ${formatMoney(row.outstanding_amount)}`}</StatusPill>}
            </div>
          </div>
        );
      },
    },
    {
      title: '履约概况',
      key: 'fulfillment',
      width: 310,
      render: (_: unknown, row) => {
        const fulfilled = row.fulfilled_count ?? row.synced_count;
        const expected = row.expected_total;
        const drift = expected == null ? null : expected - fulfilled;
        return (
          <div className="order-list-fulfillment-cell">
            <div className="order-list-progress-line">
              <strong>{orderStatusMeta[row.status].label}</strong>
              <span>{fulfilled} / {expected ?? '—'} 期</span>
            </div>
            <Progress percent={progressPercent(row)} showInfo={false} strokeColor="var(--color-accent)" railColor="var(--color-bg-muted)" size="small" />
            <div className="order-list-coverage">{formatCoverage(row.coverage_start_date, row.coverage_end_date)}</div>
            {row.has_drift && <StatusPill tone={driftColor(drift) === 'error' ? 'danger' : 'warning'}>期数偏差 {driftLabel(drift)}</StatusPill>}
          </div>
        );
      },
    },
    {
      title: '状态',
      dataIndex: 'status',
      key: 'status',
      width: 120,
      render: (status: OrderStatus, row) => (
        <div className="order-list-status-cell">
          <StatusPill tone={orderStatusMeta[status].tone}>{orderStatusMeta[status].label}</StatusPill>
          {row.commercial_status && <StatusPill tone={orderCommercialStatusMeta[row.commercial_status].tone}>{orderCommercialStatusMeta[row.commercial_status].label}</StatusPill>}
          {row.has_drift && <small>需要核对期数</small>}
        </div>
      ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 100,
      fixed: 'right',
      render: (_: unknown, row) => {
        const menuItems = actionMenu(row);
        return (
          <div className="order-list-actions" onClick={(event) => event.stopPropagation()}>
            <Button type="link" size="small" onClick={() => setPreviewRow(row)}>查看</Button>
            {menuItems && menuItems.length > 0 && (
              <Dropdown menu={{ items: menuItems }} trigger={['click']}>
                <Button type="text" size="small" icon={<EllipsisOutlined />} aria-label="更多订单操作" />
              </Dropdown>
            )}
          </div>
        );
      },
    },
  ];

  return (
    <div className="order-list-page">
      <PageHeader
        title="订单管理"
        description="统一查看订单、履约、收款与售后状态"
        actions={<>
          <Button onClick={() => navigate('/orders/channel-demands')}>机构／渠道需求</Button>
          <Button onClick={() => navigate('/orders/reminders')}>续订提醒</Button>
          <Button onClick={() => navigate(`/orders/sources${filters.search ? `?search=${encodeURIComponent(filters.search)}` : ''}`)}>来源交易</Button>
          <Button
            icon={<ReloadOutlined />}
            onClick={() => ordersQuery.refetch()}
            loading={ordersQuery.isFetching}
          >
            刷新
          </Button>
          {canEditOrders && <Button onClick={() => setCoverageScope({})}>待补订期</Button>}
          {isAdmin && <Button onClick={() => navigate('/orders/dispatch')}>按期排发</Button>}
          {canExportSensitive && (
            <Button icon={<DownloadOutlined />} onClick={handleExport} loading={exporting}>
              导出
            </Button>
          )}
          {canEditOrders && (
            <Button
              aria-label="电商导入"
              icon={<UploadOutlined />}
              onClick={() => navigate('/orders/import')}
            >
              电商导入
            </Button>
          )}
          {canEditOrders && <Button
            type="primary"
            icon={<PlusOutlined />}
            onClick={() => navigate('/orders/new')}
          >
            新建订单
          </Button>}
        </>}
      />

      <div className="order-list-rules"><EcommerceRules /></div>
      {coverageScope && <OrderCoverageDrawer orderIds={coverageScope.orderIds} onClose={() => setCoverageScope(null)} />}

      <section className="order-list-workspace">
        <div className="order-list-views" role="tablist" aria-label="订单状态视图">
          {ORDER_VIEWS.map((item) => (
            <button
              key={item.value}
              type="button"
              role="tab"
              aria-selected={view === item.value}
              className={view === item.value ? 'is-active' : ''}
              onClick={() => handleViewChange(item.value)}
            >
              {item.label}
              <span className={item.value === 'attention' ? 'is-warning' : ''}>{ordersQuery.data?.view_counts?.[item.value] ?? '—'}</span>
            </button>
          ))}
        </div>

        <div className="order-list-search-row">
          <Input
            value={quickSearch}
            onChange={(event) => setQuickSearch(event.target.value)}
            onPressEnter={handleQuickSearch}
            allowClear
            prefix={<SearchOutlined />}
            placeholder="搜索订单编号、来源单号或付款主体"
            aria-label="搜索订单"
          />
          <Button type="primary" onClick={handleQuickSearch}>搜索</Button>
          <Button
            icon={<FilterOutlined />}
            className={filterOpen ? 'is-active' : ''}
            onClick={() => setFilterOpen((open) => !open)}
          >
            筛选{activeFilters.length > 0 && <span className="order-list-filter-count">{activeFilters.length}</span>}
          </Button>
        </div>

        {filterOpen && (
          <div className="order-list-filter-panel">
            <Form<FilterState>
              form={form}
              layout="vertical"
              initialValues={INITIAL_FILTERS}
              onFinish={handleApplyFilters}
            >
              <Form.Item name="payer_name_like" label="付款主体">
                <Input allowClear placeholder="输入名称模糊匹配" />
              </Form.Item>
              <Form.Item name="campaign" label="活动">
                <Input allowClear placeholder="如 2026-618" />
              </Form.Item>
              <Form.Item name="entity_code" label="我方主体">
                <Select allowClear placeholder="全部主体" options={entityFilters} />
              </Form.Item>
              <Form.Item name="source_platform" label="渠道 / 平台">
                <Select allowClear placeholder="全部平台" options={PLATFORM_OPTIONS} />
              </Form.Item>
              <Form.Item name="order_date_range" label="下单日期">
                <RangePicker />
              </Form.Item>
              <Form.Item name="coverage_range" label="覆盖期">
                <RangePicker />
              </Form.Item>
              <Form.Item name="drift" label="期数偏差">
                <Select options={DRIFT_OPTIONS} />
              </Form.Item>
              <Form.Item name="payment" label="付款状态">
                <Select options={PAYMENT_OPTIONS} />
              </Form.Item>
              <div className="order-list-filter-actions">
                <Button type="link" onClick={handleResetFilters}>重置全部</Button>
                <Button type="primary" htmlType="submit">应用筛选</Button>
              </div>
            </Form>
          </div>
        )}

        {!!filters.search && sourceMatches.isError && <Alert type="warning" title={getApiErrorMessage(sourceMatches.error, '原始交易搜索失败')} action={<Button size="small" loading={sourceMatches.isFetching} onClick={() => void sourceMatches.refetch()}>重试</Button>} />}
        {!!filters.search && sourceMatches.isFetching && <Typography.Text type="secondary">正在查询原始交易…</Typography.Text>}
        {!!filters.search && !!sourceMatches.data?.total && <div style={{ marginBottom: 12 }}>
          搜索同时找到 {sourceMatches.data.total} 笔待关联原始交易：
          {sourceMatches.data.rows.map(source => <Button key={source.id} type="link" onClick={() => navigate(`/orders/sources?source=${source.id}&search=${encodeURIComponent(filters.search || '')}`)}>{source.external_order_no}</Button>)}
        </div>}
        {activeFilters.length > 0 && (
          <div className="order-list-active-filters">
            {activeFilters.map((chip) => (
              <Tag key={chip.key} closable onClose={(event) => { event.preventDefault(); removeFilter(chip.key); }}>{chip.label}</Tag>
            ))}
            <Button type="link" size="small" onClick={handleResetFilters}>清空</Button>
          </div>
        )}

        {ordersQuery.isError ? (
          <div className="order-list-query-error">
            <Alert
              type="error"
              showIcon
              title="加载订单列表失败"
              description={getApiErrorMessage(ordersQuery.error, '未能取得订单列表，请重试')}
              action={<Button size="small" loading={ordersQuery.isFetching} onClick={() => void ordersQuery.refetch()}>重试</Button>}
            />
          </div>
        ) : (
          <Table<OrderListRow>
            className="order-list-table"
            rowKey="id"
            columns={columns}
            dataSource={rows}
            loading={ordersQuery.isLoading}
            scroll={{ x: 1080 }}
            onChange={handleTableChange}
            locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="没有找到匹配的订单" /> }}
            rowSelection={
              canEditOrders
                ? {
                    selectedRowKeys: selectedKeys,
                    onChange: (keys, selected) => {
                      setSelectedKeys(keys as number[]);
                      setVoidableKeys(selected.filter(row => canVoidOrder(row.status)).map(row => row.id));
                    },
                    preserveSelectedRowKeys: true,
                  }
                : undefined
            }
            pagination={{
              current: page,
              pageSize: PAGE_SIZE,
              total: ordersQuery.data?.total ?? 0,
              showSizeChanger: false,
              showTotal: (total) => `共 ${total} 条`,
              onChange: setPage,
            }}
            onRow={(row) => ({
              onClick: (event) => {
                const target = event.target as HTMLElement;
                if (target.closest('button, a, input, .ant-dropdown')) return;
                setPreviewRow(row);
              },
              style: { cursor: 'pointer' },
            })}
          />
        )}
      </section>

      {canEditOrders && !ordersQuery.isError && selectedKeys.length > 0 && (
        <div className="order-list-bulk-bar">
          <span>已选择 <strong>{selectedKeys.length}</strong> 笔订单</span>
          <Button size="small" disabled={selectedKeys.length > 500} onClick={() => setCoverageScope({ orderIds: selectedKeys })}>批量补订期</Button>
          <Button
            size="small"
            icon={<CheckOutlined />}
            loading={bulkConfirmMutation.isPending}
            onClick={() => bulkConfirmMutation.mutate(selectedKeys)}
          >
            批量确认生效
          </Button>
          {isAdmin && <Button
            size="small"
            danger
            icon={<StopOutlined />}
            disabled={!voidableKeys.length}
            onClick={() => {
              setBulkVoidReason('');
              setBulkVoidOpen(true);
            }}
          >
            批量作废
          </Button>}
          {isAdmin && <Popconfirm
            title={`批量删除 ${deletableSelectedIds.length} 单`}
            description={
              <span>
                将永久删除选中项中可删的 {deletableSelectedIds.length} 单
                {selectedKeys.length > deletableSelectedIds.length && (
                  <>（{selectedKeys.length - deletableSelectedIds.length} 单不可删，将跳过）</>
                )}
                ，不可恢复。确定？
              </span>
            }
            okText="确认删除"
            okButtonProps={{ danger: true, loading: bulkDeleteMutation.isPending }}
            cancelText="取消"
            disabled={deletableSelectedIds.length === 0}
            onConfirm={() => bulkDeleteMutation.mutate(deletableSelectedIds)}
          >
            <Button
              size="small"
              danger
              icon={<DeleteOutlined />}
              disabled={deletableSelectedIds.length === 0}
            >
              批量删除{deletableSelectedIds.length > 0 ? ` (${deletableSelectedIds.length})` : ''}
            </Button>
          </Popconfirm>}
          <Button size="small" type="link" onClick={() => setSelectedKeys([])}>
            取消选择
          </Button>
        </div>
      )}

      <OrderQuickPreview row={previewRow} search={filters.search} onClose={() => setPreviewRow(null)} />

      {isAdmin && reviewOpen && <OrderActionReview
        request={voidingRow ? {
          action: 'void', payload: { reason: voidReason.trim() },
          orderId: voidingRow.id, label: voidingRow.order_code || `订单 #${voidingRow.id}`,
        } : {
          action: 'void', payload: { reason: bulkVoidReason.trim() },
          bulkIds: voidableKeys, label: `${voidableKeys.length} 单`,
        }}
        onBack={() => setReviewOpen(false)}
        onDone={(result) => {
          if (result) {
            reportBulk(result, '作废');
            if (result.failed.length) Modal.warning({
              title: '部分订单未作废，请重新核对',
              content: result.failed.map(row => <p key={row.order_id}>订单 #{row.order_id} · {row.detail}</p>),
            });
          }
          setReviewOpen(false);
          setVoidingRow(null);
          setVoidModalOpen(false);
          setBulkVoidOpen(false);
        }}
      />}

      <Modal
        title={voidingRow ? `作废订单 ${voidingRow.order_code ?? `#${voidingRow.id}`}` : '作废订单'}
        open={voidModalOpen && !reviewOpen}
        onCancel={() => {
          setVoidModalOpen(false);
          setVoidingRow(null);
        }}
        onOk={handleVoidSubmit}
        okText="预览作废影响"
        cancelText="取消"
      >
        <p style={{ marginBottom: 8 }}>请输入作废理由，提交后订单将变为「已作废」状态：</p>
        <Input.TextArea
          value={voidReason}
          onChange={(e) => setVoidReason(e.target.value)}
          rows={3}
          maxLength={255}
          showCount
          placeholder="例如：客户取消、重复下单……"
        />
      </Modal>

      <Modal
        title={`批量作废 ${voidableKeys.length} 单`}
        open={bulkVoidOpen && !reviewOpen}
        onCancel={() => setBulkVoidOpen(false)}
        onOk={() => {
          const reason = bulkVoidReason.trim();
          if (reason.length < 2) {
            message.warning('请填写作废理由（至少 2 个字符）');
            return;
          }
          setReviewOpen(true);
        }}
        okText="预览批量作废影响"
        cancelText="取消"
      >
        <p style={{ marginBottom: 8 }}>
          选中 {selectedKeys.length} 单，其中 {voidableKeys.length} 单可作废。请填写作废理由。
        </p>
        <Input.TextArea
          value={bulkVoidReason}
          onChange={(e) => setBulkVoidReason(e.target.value)}
          rows={3}
          maxLength={255}
          showCount
          placeholder="例如：批量重复下单、活动取消……"
        />
      </Modal>
    </div>
  );
}

export function OrderQuickPreview({ row: previewRow, search, onClose }: {
  row: OrderListRow | null;
  search?: string;
  onClose: () => void;
}) {
  const navigate = useNavigate();
  const previewOrderId = previewRow?.id ?? NaN;
  const previewOrderQuery = useQuery({
    queryKey: orderQueryKeys.detail(previewOrderId),
    queryFn: async () => (await getOrder(previewOrderId)).data,
    enabled: Number.isFinite(previewOrderId),
  });
  const previewEventsQuery = useQuery({
    queryKey: orderQueryKeys.events(previewOrderId),
    queryFn: async () => (await listOrderEvents(previewOrderId)).data,
    enabled: Number.isFinite(previewOrderId),
  });

  const previewOrder = previewOrderQuery.data;
  const previewPostalQuery = useQuery({
    queryKey: [...appQueryKeys.postalDeliveries, 'order', previewOrderId],
    queryFn: async () => (await listDeliveries({ order_id: previewOrderId, page_size: 200 })).data,
    enabled: Boolean(previewRow && previewOrder),
  });

  const previewRecipient = resolveEffectiveRecipient(previewOrder, previewPostalQuery.data?.rows);
  const previewStatus = previewOrder?.status ?? previewRow?.status;
  const previewSource = salesSourceMeta(previewOrder?.source_platform ?? previewRow?.source_platform);
  const previewCommercial = previewOrder?.commercial_status ?? previewRow?.commercial_status;
  const previewClosed = previewStatus === 'void' || previewCommercial === 'cancelled' || previewCommercial === 'refunded';
  const previewRefund = Number(previewOrder?.refunded_amount ?? 0);
  const previewOutstanding = Math.max(Number(previewOrder?.total_amount ?? 0) - Number(previewOrder?.paid_amount ?? 0), 0);

  const previewProducts = useMemo(() => {
    if (!previewOrder) return '-';
    const names = [...new Set(previewOrder.items.map((item) => (
      `${publicationLabel(item.publication)}${item.subscription_term ? `（${subscriptionTermLabel(item.subscription_term)}）` : ''}`
    )))];
    return names.join('、') || '-';
  }, [previewOrder]);

  const previewDelivery = useMemo(() => {
    if (!previewOrder) return '-';
    const methods = [...new Set(previewOrder.items.map(itemDeliveryLabel))];
    return methods.join('、') || '-';
  }, [previewOrder]);

  return (
  <Drawer
    className="order-list-preview-drawer"
    size={440}
    open={Boolean(previewRow)}
    onClose={onClose}
    title={previewRow ? (
      <DrawerTitle
        icon={<FileTextOutlined />}
        title={previewRow.order_code ?? `草稿 #${previewRow.id}`}
        description="订单快速预览"
        status={previewStatus && <StatusPill tone={orderStatusMeta[previewStatus].tone}>{orderStatusMeta[previewStatus].label}</StatusPill>}
      />
    ) : null}
    footer={previewRow ? (
      <div className="order-list-preview-footer">
        <Button onClick={onClose}>关闭</Button>
        <Button type="primary" onClick={() => navigate(`/orders/${previewRow.id}${search ? `?search=${encodeURIComponent(search)}` : ''}`)}>进入完整详情</Button>
      </div>
    ) : null}
  >
    {previewRow && (
      <div className="order-list-preview-body">
        {previewOrderQuery.isError ? (
          <Alert type="error" showIcon title="加载订单详情失败"
            description={getApiErrorMessage(previewOrderQuery.error, '未能取得订单详情，请重试')}
            action={<Button size="small" loading={previewOrderQuery.isFetching} onClick={() => void previewOrderQuery.refetch()}>重试</Button>}
          />
        ) : !previewOrder ? <div className="order-list-preview-loading"><Spin /></div> : <>
          <section className="order-list-preview-progress">
            <div><span><TruckOutlined /> 履约进度</span><strong>{previewRow.fulfilled_count ?? previewRow.synced_count} / {previewRow.expected_total ?? '—'}期</strong></div>
            <Progress percent={progressPercent(previewRow)} showInfo={false} strokeColor="var(--color-accent)" railColor="var(--color-border)" />
            <small>{formatCoverage(previewRow.coverage_start_date, previewRow.coverage_end_date)}</small>
          </section>

          {(previewRow.has_drift || (previewOutstanding > 0 && !previewClosed)) ? (
            <section className="order-list-preview-attention">
              <WarningOutlined />
              <div><strong>当前需处理</strong><small>{previewRow.has_drift ? '刊期计划发生变化，请核对订单期数' : `仍有 ${formatMoney(previewOutstanding)} 待收款`}</small></div>
            </section>
          ) : (
            <section className="order-list-preview-clear"><CheckOutlined /><span>当前没有待处理异常</span></section>
          )}

          <section className="order-list-preview-section">
            <h3>订单摘要</h3>
            <dl>
              <div><dt>收件人</dt><dd>{previewPostalQuery.isError ? '收件人待核对' : previewPostalQuery.isLoading
                ? '正在核对投递信息…' : previewRecipient?.recipient_name ?? '未分配有效收件人'}</dd></div>
              <div><dt>付款主体</dt><dd>{previewOrder.payer_name}</dd></div>
              <div><dt>我方主体</dt><dd>{entityLabel(previewOrder.entity_code)}</dd></div>
              <div><dt>应收金额</dt><dd>{formatMoney(previewOrder.total_amount)}</dd></div>
              <div><dt>实收金额</dt><dd>{formatMoney(previewOrder.paid_amount)}</dd></div>
              {previewRefund > 0 ? <div><dt>已退金额</dt><dd>{formatMoney(previewRefund)}</dd></div>
                : <div><dt>待收金额</dt><dd>{formatMoney(previewOutstanding)}</dd></div>}
              <div><dt>订阅产品</dt><dd>{previewProducts}</dd></div>
              <div><dt>履约方式</dt><dd>{previewDelivery}</dd></div>
              <div><dt>来源平台</dt><dd><StatusPill tone={previewSource.tone} dot={false}>{previewSource.label}</StatusPill></dd></div>
              {previewCommercial && <div><dt>商业状态</dt><dd><StatusPill tone={orderCommercialStatusMeta[previewCommercial].tone}>{orderCommercialStatusMeta[previewCommercial].label}</StatusPill></dd></div>}
            </dl>
            {previewPostalQuery.isError && <Alert type="error" showIcon title="加载邮局投递失败"
              description={getApiErrorMessage(previewPostalQuery.error, '未能核对当前邮局投递信息')}
              action={<Button size="small" loading={previewPostalQuery.isFetching} onClick={() => void previewPostalQuery.refetch()}>重试</Button>}
            />}
          </section>
        </>}

        <section className="order-list-preview-section">
          <h3>最近动态</h3>
          {previewEventsQuery.isError ? (
            <Alert type="error" showIcon title="加载最近动态失败"
              description={getApiErrorMessage(previewEventsQuery.error, '未能取得订单动态，请重试')}
              action={<Button size="small" loading={previewEventsQuery.isFetching} onClick={() => void previewEventsQuery.refetch()}>重试</Button>}
            />
          ) : previewEventsQuery.isLoading ? <Spin size="small" /> : previewEventsQuery.data?.length ? (
            <ol className="order-list-preview-timeline">
              {previewEventsQuery.data.slice(0, 3).map((event) => (
                <li key={event.stream_id ?? event.id}><i /><div><strong>{eventTypeLabel(event.event_type)}</strong><small>{new Date(event.created_at).toLocaleString('zh-CN', { hour12: false })}</small></div></li>
              ))}
            </ol>
          ) : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无动态" />}
        </section>
      </div>
    )}
  </Drawer>
  );
}
