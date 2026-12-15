import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { ReloadOutlined } from '@ant-design/icons';
import {
  Alert, Button, Card, DatePicker, Descriptions, Empty, Flex, Radio, Select, Skeleton, Table, Tabs, Typography,
} from 'antd';
import type { TableColumnsType } from 'antd';
import dayjs from 'dayjs';
import { Link, useSearchParams } from 'react-router-dom';
import { getApiErrorMessage } from '../api/errorMessage';
import { appQueryKeys } from '../api/invalidation';
import { getIssues } from '../api/issues';
import { channelOptions, getOperatingReport, operatingDimensions } from '../api/operations';
import type {
  CostSource, MonthlyFinance, OperatingCost, OperatingFilters, OperatingGroup, OperatingReport, OperatingTotals,
} from '../api/operations';
import { MetricCard, PageHeader, StatusPill } from '../components/UiPrimitives';
import { entityFilters, entityLabel, formatMoney, formatUnitCost } from '../utils/displayDictionary';
import OperatingCirculation from './OperatingCirculation';

const { Text } = Typography;
const costValue = (value: string | null) => formatMoney(value, '—');
type Period = 'month' | 'year' | 'issue_id';

function dimensionParams(filters: OperatingFilters) {
  const params = new URLSearchParams();
  if (filters.entity_code) params.set('entity_code', filters.entity_code);
  if (filters.channel) params.set('channel', filters.channel);
  return params;
}

function financeUrl(report: OperatingReport, filters: OperatingFilters, pending = false) {
  const params = new URLSearchParams({ tab: 'overview' });
  if (report.issue_id) {
    params.set('issue_id', String(report.issue_id));
    if (pending) params.set('allocation_pending', 'true');
  } else {
    params.set('date_from', report.date_from);
    params.set('date_to', report.date_to);
  }
  dimensionParams(filters).forEach((value, key) => params.set(key, value));
  return '/finance?' + params;
}

function IssuePicker({ id, report, select }: { id?: number; report?: OperatingReport; select: (id: string) => void }) {
  const [search, setSearch] = useState('');
  const valid = /^\d*$/.test(search);
  const issues = useQuery({
    queryKey: [...appQueryKeys.issues, 'operations', search],
    queryFn: async () => (await getIssues(0, 52, search ? Number(search) : undefined)).data,
    enabled: valid,
  });
  const choices = issues.data?.map(i => ({
    value: i.id, label: `第${i.issue_number}期 · ${i.publish_date}${i.status === 'draft' ? '（草稿）' : ''}`,
    disabled: i.status === 'draft',
  })) ?? [];
  if (report?.issue_id && !choices.some(item => item.value === report.issue_id) && !search) {
    choices.unshift({ value: report.issue_id, label: `第${report.issue_number}期 · ${report.date_from}`, disabled: false });
  }
  return <>
    <Select<number> aria-label="分析刊期" placeholder="选择或输入完整期号" style={{ width: 235, maxWidth: '100%' }}
      showSearch={{ filterOption: false, onSearch: setSearch }} loading={issues.isFetching} options={choices}
      value={id} onSelect={value => { setSearch(''); select(String(value)); }}
      notFoundContent={!valid ? '请输入数字期号' : issues.isError ? '读取失败' : issues.isFetching ? '正在加载' : '没有匹配刊期'} />
    {issues.isError && <Alert type="error" showIcon title="刊期列表读取失败"
      description={getApiErrorMessage(issues.error, '请稍后重试')}
      action={<Button onClick={() => void issues.refetch()}>重试</Button>} />}
  </>;
}

function CostBreakdown({ cost }: { cost: OperatingCost }) {
  const columns: TableColumnsType<CostSource> = [
    {
      title: '费用来源', width: 180, render: (_, row) => row.kind === 'zto'
        ? <Link to={`/finance?tab=zto-billing&month=${row.period}`}>{row.period} 中通月结</Link>
        : `${row.period} 广州上摊服务费`,
    },
    { title: '核实进度', render: (_, row) => row.status === 'draft'
      ? <StatusPill tone="warning">草稿 · 待核实 {row.pending_lines} 条</StatusPill>
      : <StatusPill tone="success">已确认</StatusPill> },
    { title: '计入成本', align: 'right', dataIndex: 'amount', render: costValue },
    { title: '共用待分摊', align: 'right', render: (_, row) => row.shared_count
      ? `${costValue(row.shared_amount)}（${row.shared_count} 笔）` : '—' },
    { title: '追溯应付单', render: (_, row) => <Flex gap="small" wrap>
      {row.settlement_ids.map(id => <Link key={id} to={`/finance?tab=settlements&settlement_id=${id}`}>结算单 #{id}</Link>)}
    </Flex> },
  ];
  return <Flex vertical gap="middle">
    <Descriptions size="small" column={{ xs: 1, sm: 2, lg: 3 }} items={[
      { label: '中通已核实', children: costValue(cost.zto_amount) },
      { label: '广州上摊服务费', children: costValue(cost.guangzhou_amount) },
      { label: '共用待分摊', children: `${costValue(cost.shared_amount)} · ${cost.shared_count} 笔` },
      { label: '经营报运费', children: costValue(cost.cbj_amount) },
      { label: '商学院运费', children: costValue(cost.bs_amount) },
      { label: '混寄运费', children: costValue(cost.mixed_amount) },
      { label: '单刊每份运费', children: formatUnitCost(cost.freight_per_copy) },
      { label: '对应净运费', children: costValue(cost.matched_amount) },
      { label: '对应实寄', children: `${cost.matched_copies} 份` },
    ]} />
    <Text type="secondary">中通按实发月归集，广州上摊服务费按结算截止月归集。每份运费按单刊单期包裹的净运费除以对应实寄份数计算，排除额外费用。</Text>
    <Table rowKey={row => [row.kind, row.period, ...row.settlement_ids].join('-')}
      columns={columns} dataSource={cost.sources} size="small" scroll={{ x: 810 }}
      pagination={false} locale={{ emptyText: '当前范围暂无费用凭证' }} />
  </Flex>;
}

function amountColumns<T extends OperatingTotals>(): TableColumnsType<T> {
  return [
    { title: '单据数', dataIndex: 'total', align: 'right' },
    { title: '应收', dataIndex: 'receivable', align: 'right', render: value => formatMoney(value) },
    { title: '应付', dataIndex: 'payable', align: 'right', render: value => formatMoney(value) },
    { title: '净收款', dataIndex: 'net_collected', align: 'right', render: value => formatMoney(value) },
    { title: '待收款', dataIndex: 'outstanding_receivable', align: 'right', render: value => formatMoney(value) },
    { title: '待付款', dataIndex: 'outstanding_payable', align: 'right', render: value => formatMoney(value) },
    { title: '待开票', dataIndex: 'invoice', align: 'right', render: value => formatMoney(value) },
  ];
}

function FinanceBreakdown({ report, filters }: { report: OperatingReport; filters: OperatingFilters }) {
  const { summary, groups, unallocated } = report.finance;
  const columns: TableColumnsType<OperatingGroup> = [
    { title: '经营渠道', render: (_, row) =>
      <Link to={financeUrl(report, { channel: row.channel, entity_code: row.entity_code ?? 'pending' })}>
        {row.channel_label}明细
      </Link> },
    { title: '我方主体', render: (_, row) => entityLabel(row.entity_code) },
    ...amountColumns<OperatingGroup>(),
  ];
  return <Flex vertical gap="middle">
    <Flex justify="space-between" wrap gap="small">
      <Text type="secondary">{report.issue_id ? '按能明确归入本期的单据汇总。'
        : '按下单日、结算截止日、退报款到账日筛选，显示所选单据的累计金额。'}</Text>
      <Link to={financeUrl(report, filters)}>追溯全部 {summary.total} 笔单据</Link>
    </Flex>
    {unallocated.total > 0 && <Alert type="warning" showIcon
      title={`另有 ${unallocated.total} 笔整单待分摊，未计入本期`}
      description={`整单应收 ${formatMoney(unallocated.receivable)} · 整单应付 ${formatMoney(unallocated.payable)}`}
      action={<Link to={financeUrl(report, filters, true)}>核对待分摊单据</Link>} />}
    <Descriptions size="small" column={{ xs: 1, sm: 2, lg: 3 }} items={[
      { label: `订单应收（${summary.order_count} 单）`, children: formatMoney(summary.order_receivable) },
      { label: '渠道应收', children: formatMoney(summary.channel_receivable) },
      { label: '已付款', children: formatMoney(summary.paid) },
      { label: '实收', children: formatMoney(summary.collected) },
      { label: '退款', children: formatMoney(summary.refunded) },
      { label: '退报款实收', children: formatMoney(summary.return_amount) },
      { label: '独立运费净收', children: formatMoney(summary.shipping_fee_net) },
      { label: '需冲红', children: formatMoney(summary.reversal) },
      { label: '负数结转', children: formatMoney(summary.carry) },
    ]} />
    <Table<OperatingGroup> size="small" rowKey={row => row.channel + '-' + row.entity_code} columns={columns}
      dataSource={groups} scroll={{ x: 990 }} pagination={false} locale={{ emptyText: '当前范围暂无财务单据' }} />
  </Flex>;
}

function Analysis({ report, filters }: { report: OperatingReport; filters: OperatingFilters }) {
  const [params, setParams] = useSearchParams();
  const { cost, finance, circulation } = report;
  const { summary, monthly } = finance;
  const activeTab = params.get('view');
  const periodUrl = (key: Period, value: string | number) => {
    const params = dimensionParams(filters);
    params.set(key, String(value));
    return '/operations?' + params;
  };
  return <>
    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 175px), 1fr))', gap: 12 }}>
      <MetricCard label="已核实费用" value={costValue(cost.verified_amount)} tone="warning"
        note={cost.pending_lines ? `中通待核实 ${cost.pending_lines} 条` : `已确认 ${cost.sources.filter(s => s.status === 'confirmed').length} 个批次`} />
      <MetricCard label="应收" value={formatMoney(summary.receivable)} note={`待收 ${formatMoney(summary.outstanding_receivable)}`} />
      <MetricCard label="应付" value={formatMoney(summary.payable)} note={`待付 ${formatMoney(summary.outstanding_payable)}`} />
      <MetricCard label="净收款" value={formatMoney(summary.net_collected)} tone="success"
        note={`账款待核对 ${summary.review_count} 笔`} />
      <MetricCard label="待开票" value={formatMoney(summary.invoice)} note={`待收票 ${formatMoney(summary.receive_invoice)}`} />
    </div>
    {circulation.issues.length > 0 && <Flex wrap gap="middle">
      <Text strong>发行共 {circulation.issues.length} 期</Text>
      <span>付费发行 {circulation.totals.paid} 份</span>
      <span>免费发行 {circulation.totals.free} 份</span>
      <span>零售实销 {circulation.totals.retail_sales} 份</span>
      <span>退报 {circulation.totals.retail_returns} 份</span>
    </Flex>}
    {cost.missing.length > 0 && <Alert showIcon type="warning" title="成本缺项"
      description={<Flex vertical>{cost.missing.map(item => <span key={item}>{item}</span>)}</Flex>} />}
    <Card size="small">
      <Tabs activeKey={activeTab === 'finance' || activeTab === 'circulation' || (activeTab === 'months' && monthly.length)
        ? activeTab : 'cost'} onChange={key => {
        const next = new URLSearchParams(params);
        next.set('view', key);
        setParams(next, { replace: true });
      }} items={[
        { key: 'cost', label: '费用明细', children: <CostBreakdown cost={cost} /> },
        { key: 'finance', label: '渠道与主体', children: <FinanceBreakdown report={report} filters={filters} /> },
        { key: 'circulation', label: '发行与退报', children:
          <OperatingCirculation data={circulation} issueUrl={id => periodUrl('issue_id', id)} /> },
        ...(monthly.length ? [{ key: 'months', label: '月度对比', children:
          <Table<MonthlyFinance> size="small" rowKey="month" pagination={false} scroll={{ x: 890 }}
            columns={[
              { title: '月份', render: (_, row) => <Link to={periodUrl('month', row.month)}>{row.month}</Link> },
              ...amountColumns<MonthlyFinance>(),
            ]} dataSource={monthly} /> }] : []),
      ]} />
    </Card>
  </>;
}

export default function OperatingAnalysis() {
  const [params, setParams] = useSearchParams();
  const periods = (['issue_id', 'year', 'month'] as const).filter(key => params.has(key));
  const period = periods[0] ?? 'month';
  const value = params.get(period);
  const filters: OperatingFilters = operatingDimensions(params);
  if (value !== null) {
    if (period === 'month') filters.month = value;
    else filters[period] = Number(value);
  }
  const choosing = period === 'issue_id' && !value;
  const conflict = periods.length > 1;
  const query = useQuery({
    queryKey: [...appQueryKeys.operations, 'analysis', filters],
    queryFn: () => getOperatingReport(filters),
    enabled: !choosing && !conflict,
  });
  const setPeriod = (key: Period, nextValue: string) => {
    const next = dimensionParams(filters);
    next.set(key, nextValue);
    setParams(next);
  };
  const changeFilter = (key: 'entity_code' | 'channel', selected?: string) => {
    const next = new URLSearchParams(params);
    if (selected) next.set(key, selected);
    else next.delete(key);
    setParams(next);
  };
  const date = dayjs(period === 'issue_id' ? query.data?.date_from : value ?? query.data?.date_from);
  const changePeriod = (key: Period) => {
    const base = date.isValid() ? date : dayjs();
    setPeriod(key, key === 'issue_id' ? '' : base.format(key === 'year' ? 'YYYY' : 'YYYY-MM'));
  };
  return <>
    <PageHeader title="成本及经营分析" description="渠道与主体筛选影响财务及费用，发行与退报始终按整期统计。"
      actions={<Button icon={<ReloadOutlined />} loading={query.isFetching} disabled={choosing || conflict}
        onClick={() => void query.refetch()}>刷新</Button>} />
    <Flex vertical gap="middle" style={{ overflowWrap: 'anywhere' }}>
      <Flex align="center" wrap gap="small">
        <Radio.Group optionType="button" aria-label="统计周期" value={period} onChange={event => changePeriod(event.target.value)}
          options={[{ label: '按期', value: 'issue_id' }, { label: '按月', value: 'month' }, { label: '按年', value: 'year' }]} />
        {period === 'issue_id' ? <IssuePicker id={filters.issue_id || undefined} report={query.data} select={id => setPeriod('issue_id', id)} />
          : <DatePicker aria-label={period === 'year' ? '统计年份' : '统计月份'} picker={period}
            value={date.isValid() ? date : null} allowClear={false}
            onChange={picked => { if (picked) setPeriod(period, picked.format(period === 'month' ? 'YYYY-MM' : 'YYYY')); }} />}
        <Select aria-label="经营渠道" placeholder="全部渠道" style={{ width: 150 }} allowClear options={channelOptions}
          value={filters.channel} onChange={selected => changeFilter('channel', selected)} />
        <Select aria-label="我方主体" placeholder="全部主体" style={{ width: 135 }} allowClear options={entityFilters}
          value={filters.entity_code} onChange={selected => changeFilter('entity_code', selected)} />
        <Button onClick={() => setParams({})}>重置</Button>
      </Flex>
      {conflict ? <Alert type="error" showIcon title="统计周期冲突，请重置或重新选择刊期、月份或年度" />
        : choosing ? <Empty description="选择已确认刊期查看发行、成本和账款" />
        : query.isError ? <Alert showIcon type="error" title="经营分析加载失败"
          description={getApiErrorMessage(query.error, '请稍后重试')}
          action={<Button loading={query.isFetching} onClick={() => void query.refetch()}>重试</Button>} />
          : query.data ? <Analysis report={query.data} filters={filters} />
            : <div role="status" aria-label="正在读取经营分析"><Skeleton active /></div>}
    </Flex>
  </>;
}
