import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { ReloadOutlined } from '@ant-design/icons';
import { Alert, Button, Col, DatePicker, Flex, Input, Row, Select, Space, Table, Typography } from 'antd';
import type { TableColumnsType } from 'antd';
import dayjs from 'dayjs';
import { Link, useSearchParams } from 'react-router-dom';
import { getApiErrorMessage } from '../api/errorMessage';
import { getFinanceOverview } from '../api/financeOverview';
import type { FinanceFilters, FinanceKind, FinanceRow, FinanceSummary, FinanceTask } from '../api/financeOverview';
import { appQueryKeys } from '../api/invalidation';
import { channelOptions, operatingDimensions } from '../api/operations';
import { MetricCard, StatusPill } from '../components/UiPrimitives';
import {
  entityFilters, entityLabel, formatMoney, invoiceStatusMeta, orderCommercialStatusMeta, orderStatusMeta,
} from '../utils/displayDictionary';
import './FinanceManagement.css';

const { Text } = Typography;
const kinds: Record<FinanceKind, string> = {
  order: '订单', settlement: '渠道结算', channel_return: '退报款', shipping_fee: '独立运费',
};
const tasks: Record<FinanceTask, string> = {
  receivable: '待收款', payable: '待付款', invoice: '待开票', receive_invoice: '待收票',
  reversal: '需冲红', review: '待核对', carry: '负数结转', collected: '已收款', paid: '已付款', refunded: '已退款',
};
const initialFilters: FinanceFilters = { page: 1, page_size: 20 };

function sourceUrl(row: FinanceRow) {
  switch (row.kind) {
    case 'order': return `/orders/${row.source_id}`;
    case 'settlement': return `/finance?tab=settlements&settlement_id=${row.source_id}`;
    case 'channel_return': return `/finance?tab=channel-returns&receipt_id=${row.source_id}`;
    case 'shipping_fee': return `/orders/sources?source=${row.source_id}`;
  }
}

function InvoiceProgress({ row }: { row: FinanceRow }) {
  const state = row.invoice_state;
  if (state === 'review') return <StatusPill tone="warning">待核票据</StatusPill>;
  const { label, tone } = invoiceStatusMeta[state];
  const payable = row.direction === 'payable';
  const title = payable && state === 'pending' ? '待收票' : payable && state === 'issued' ? '已收票' : label;
  return <Flex vertical align="start" gap={4}>
    <StatusPill tone={tone}>{title}</StatusPill>
    {state === 'pending' && formatMoney(row.invoice_balance)}
    {state === 'needs_red_reversal' && formatMoney(row.reversal_balance)}
  </Flex>;
}

const columns: TableColumnsType<FinanceRow> = [
  {
    title: '业务单据 / 追溯', width: 200,
    render: (_, row) => <Flex vertical>
      <Space wrap>
        <Link to={sourceUrl(row)}>{row.document_no || `#${row.source_id}`}</Link>
        {row.kind === 'order' && row.invoice_state !== 'not_required'
          && (!row.order_voided || row.invoice_state === 'needs_red_reversal') && (
          <Link to={`/finance?tab=invoices&invoice_order_id=${row.source_id}`}>订单发票</Link>
        )}
        {row.related_settlement_id && (
          <Link to={`/finance?tab=settlements&settlement_id=${row.related_settlement_id}`}>关联结算</Link>
        )}
      </Space>
      <Text type="secondary">{kinds[row.kind]} · {row.business_date || row.period || '日期待补'}</Text>
      {row.external_no && row.external_no !== row.document_no && <Text type="secondary">{row.external_no}</Text>}
    </Flex>,
  },
  {
    title: '对方 / 我方主体', width: 185,
    render: (_, row) => {
      const status = row.commercial_status && orderCommercialStatusMeta[row.commercial_status];
      return <Flex vertical align="start" gap={4}>
        <Text>{row.counterparty}</Text>
        <Space wrap size={4}>
          <StatusPill tone={row.entity_code ? 'info' : 'warning'}>{entityLabel(row.entity_code)}</StatusPill>
          {row.order_voided && <StatusPill tone={orderStatusMeta.void.tone}>{orderStatusMeta.void.label}</StatusPill>}
          {status && <StatusPill tone={status.tone}>{status.label}</StatusPill>}
        </Space>
        {row.review_reason && <Text type="warning">{row.review_reason}</Text>}
      </Flex>;
    },
  },
  {
    title: '应收 / 应付', width: 135, align: 'right',
    render: (_, row) => {
      if (row.direction === 'receipt') return '仅实收';
      const carry = Number(row.amount_due) < 0;
      return <Flex vertical>
        <Text type="secondary">{carry ? '负数结转' : row.direction === 'payable' ? '应付' : '应收'}</Text>
        {formatMoney(row.amount_due, '待核对')}
      </Flex>;
    },
  },
  {
    title: '累计收付 / 退款', width: 160, align: 'right',
    render: (_, row) => <Flex vertical>
      <Text>{row.direction === 'payable' ? '已付' : '已收'} {formatMoney(row.cash_amount)}</Text>
      {Number(row.refunded_amount) > 0 && <Text type="secondary">退款 {formatMoney(row.refunded_amount)}</Text>}
      {row.net_amount === null && <Text type="warning">未计入合计</Text>}
      {row.net_amount !== null && Number(row.refunded_amount) > 0 && <Text>净收 {formatMoney(row.net_amount)}</Text>}
    </Flex>,
  },
  {
    title: '未结余额', width: 135, align: 'right',
    render: (_, row) => {
      if (row.direction === 'receipt' || Number(row.amount_due) < 0) return '—';
      if (row.outstanding === null) return '待核对';
      if (Number(row.outstanding) === 0) return <StatusPill tone="success">无欠款</StatusPill>;
      return <Flex vertical>
        <Text type="secondary">{row.direction === 'receivable' ? '待收款' : '待付款'}</Text>
        <Text strong>{formatMoney(row.outstanding)}</Text>
      </Flex>;
    },
  },
  { title: '票据进度', width: 135, render: (_, row) => <InvoiceProgress row={row} /> },
];

function FinanceTotals({ summary, filter }: {
  summary?: FinanceSummary;
  filter: (params: Partial<FinanceFilters>) => void;
}) {
  return <Flex vertical gap={10}>
    <Row gutter={[12, 12]}>
      <Col xs={24} sm={12} lg={6}>
        <MetricCard label="待收款" value={formatMoney(summary?.outstanding_receivable, '—')} tone="info"
          note={`应收 ${formatMoney(summary?.receivable, '—')}`} loading={!summary}
          onClick={() => filter({ task: 'receivable' })} />
      </Col>
      <Col xs={24} sm={12} lg={6}>
        <MetricCard label="待付款" value={formatMoney(summary?.outstanding_payable, '—')} tone="warning"
          note={`应付 ${formatMoney(summary?.payable, '—')} · 已付 ${formatMoney(summary?.paid, '—')}`}
          loading={!summary} onClick={() => filter({ task: 'payable' })} />
      </Col>
      <Col xs={24} sm={12} lg={6}>
        <MetricCard label="净收款" value={formatMoney(summary?.net_collected, '—')} tone="success"
          note={`实收 ${formatMoney(summary?.collected, '—')} · 退款 ${formatMoney(summary?.refunded, '—')}`}
          loading={!summary} onClick={() => filter({ task: 'collected' })} />
      </Col>
      <Col xs={24} sm={12} lg={6}>
        <MetricCard label="待核对" value={summary?.review_count} suffix="笔" tone="warning"
          note={`其中主体待确认 ${summary?.entity_pending_count ?? '—'} 笔`}
          loading={!summary} onClick={() => filter({ task: 'review' })} />
      </Col>
    </Row>
    {summary && <Flex wrap gap={8} align="center">
      <Button size="small" onClick={() => filter({ task: 'invoice' })}>待开票 {formatMoney(summary.invoice)}</Button>
      <Button size="small" onClick={() => filter({ task: 'receive_invoice' })}>待收票 {formatMoney(summary.receive_invoice)}</Button>
      <Button size="small" onClick={() => filter({ task: 'reversal' })}>需冲红 {formatMoney(summary.reversal)}</Button>
      <Button size="small" onClick={() => filter({ task: 'carry' })}>负数结转 {formatMoney(summary.carry)}</Button>
      <Button size="small" onClick={() => filter({ kind: 'channel_return' })}>退报款实收 {formatMoney(summary.return_amount)}</Button>
      <Button size="small" onClick={() => filter({ kind: 'shipping_fee' })}>运费净收 {formatMoney(summary.shipping_fee_net)}</Button>
    </Flex>}
  </Flex>;
}

export default function FinanceOverview() {
  const [params, setParams] = useSearchParams();
  const issue = Number(params.get('issue_id'));
  const from = params.get('date_from');
  const to = params.get('date_to');
  const initial: FinanceFilters = { ...initialFilters, ...operatingDimensions(params) };
  const task = params.get('task');
  if (task && Object.hasOwn(tasks, task)) initial.task = task as FinanceTask;
  if (Number.isSafeInteger(issue) && issue > 0) {
    initial.issue_id = issue;
    if (params.get('allocation_pending') === 'true') initial.allocation_pending = true;
  } else if (from && to && dayjs(from).isValid() && dayjs(to).isValid()) {
    initial.date_from = from;
    initial.date_to = to;
  }
  return <FinanceResults key={params.toString()} initial={initial}
    clearSource={() => setParams({ tab: 'overview' }, { replace: true })} />;
}

function FinanceResults({ initial, clearSource }: { initial: FinanceFilters; clearSource: () => void }) {
  const [filters, setFilters] = useState(initial);
  const [search, setSearch] = useState('');
  const query = useQuery({
    queryKey: [...appQueryKeys.financeOverview, filters],
    queryFn: async () => (await getFinanceOverview(filters)).data,
  });
  const update = (patch: Partial<FinanceFilters>) => setFilters(prev => ({ ...prev, ...patch, page: 1 }));
  const drill = (patch: Partial<FinanceFilters>) => {
    if (patch.task && filters.task === patch.task) return update({ task: undefined });
    if (patch.kind && filters.kind === patch.kind) return update({ kind: undefined });
    update(patch);
  };

  return <Flex vertical gap={14}>
    {filters.issue_id && <Alert type="info" showIcon title={
      <Space wrap>
        {filters.allocation_pending ? '本期待分摊的整笔单据' : '已归入本期的单据'}
        <Link to={`/circulation/${filters.issue_id}`}>查看刊期</Link>
        <Button size="small" onClick={clearSource}>清除刊期筛选</Button>
      </Space>
    } />}
    <div className="finance-toolbar-filters">
      <Select aria-label="我方主体" className="finance-filter-status" placeholder="全部主体" allowClear
        value={filters.entity_code} options={entityFilters} onChange={entity_code => update({ entity_code })} />
      <Select aria-label="经营渠道" className="finance-filter-status" placeholder="全部渠道" allowClear
        value={filters.channel} options={channelOptions} onChange={channel => update({ channel })} />
      <Select aria-label="业务来源" className="finance-filter-status" placeholder="全部来源" allowClear
        value={filters.kind} options={Object.entries(kinds).map(([value, label]) => ({ value, label }))}
        onChange={kind => update({ kind })} />
      <Select aria-label="票款进度" className="finance-filter-status" placeholder="全部进度" allowClear
        value={filters.task} options={Object.entries(tasks).map(([value, label]) => ({ value, label }))}
        onChange={task => update({ task })} />
      {!filters.issue_id && <DatePicker.RangePicker aria-label="业务日期" placeholder={['业务起日', '业务止日']}
        value={filters.date_from && filters.date_to ? [dayjs(filters.date_from), dayjs(filters.date_to)] : null}
        onChange={(_, [from, to]) => update({ date_from: from || undefined, date_to: to || undefined })} />}
      <Input.Search aria-label="搜索财务单据" placeholder="单号、对方、票号、流水" className="finance-filter-search"
        value={search} onChange={e => setSearch(e.target.value)} allowClear maxLength={128}
        onSearch={q => update({ q: q.trim() || undefined })} />
      <Flex gap={8}>
        <Button onClick={() => { setSearch(''); setFilters(initialFilters); clearSource(); }}>重置</Button>
        <Button icon={<ReloadOutlined />} loading={query.isFetching} onClick={() => void query.refetch()}>刷新</Button>
      </Flex>
    </div>
    {query.isError ? <Alert type="error" showIcon title="应收应付加载失败"
      description={getApiErrorMessage(query.error, '请稍后重试')}
      action={<Button loading={query.isFetching} onClick={() => void query.refetch()}>重试</Button>} />
      : <>
        <FinanceTotals summary={query.data?.summary} filter={drill} />
        <Flex justify="space-between" wrap gap={8}>
          <Text type="secondary">{filters.allocation_pending ? '待分摊单据显示整笔金额，单独核对。'
            : filters.issue_id ? '按刊期关联单据。独立运费按已核实的本期分摊额计入。'
            : '按下单日、结算截止日、退报款到账日筛选，汇总所选单据的当前累计额。'}</Text>
          <Link to="/finance?tab=postal-receipts">邮局收款历史台账（单独查询）</Link>
        </Flex>
        <Table<FinanceRow> className="finance-data-table" size="small" columns={columns}
          rowKey={row => `${row.kind}-${row.source_id}`} scroll={{ x: 950 }}
          dataSource={query.data?.rows ?? []} loading={query.isLoading}
          locale={{ emptyText: query.isLoading ? '正在加载' : '没有符合当前条件的财务单据' }}
          pagination={{
            current: filters.page, pageSize: filters.page_size, total: query.data?.total,
            showSizeChanger: true, pageSizeOptions: [20, 50, 100], showTotal: count => `共 ${count} 笔`,
            onChange: (page, page_size) => setFilters(prev => ({
              ...prev, page_size, page: page_size === prev.page_size ? page : 1,
            })),
          }} />
      </>}
  </Flex>;
}
