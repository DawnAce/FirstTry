import { useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import { Alert, Button, Card, DatePicker, Flex, Input, Select, Table, Typography } from 'antd';
import type { TableColumnsType } from 'antd';
import dayjs from 'dayjs';
import { getApiErrorMessage } from '../api/errorMessage';
import { appQueryKeys } from '../api/invalidation';
import { listSubscriptionReminders } from '../api/subscriptionReminders';
import type { ReminderFilter, ReminderWindow, RenewalStatus, SubscriptionReminder } from '../api/subscriptionReminders';
import { SubscriptionAlerts } from '../components/SubscriptionAlerts';
import { PageHeader, StatusPill } from '../components/UiPrimitives';
import { formatCoverage, publicationLabel } from './orderUtils';

const statusMeta = {
  pending: { label: '待续订', tone: 'warning' },
  partial: { label: '部分续订', tone: 'info' },
  review: { label: '需核对', tone: 'danger' },
  renewed: { label: '已续订', tone: 'success' },
} as const;

const columns: TableColumnsType<SubscriptionReminder> = [
  { title: '正式到期日', width: 136, render: (_, row) => (
    <Flex vertical align="start" gap={4}>
      <Typography.Text strong>{row.coverage_end_date}</Typography.Text>
      <StatusPill tone={row.days_remaining <= 30 ? 'warning' : 'info'}>
        {row.days_remaining === 0 ? '今天到期' : `还剩 ${row.days_remaining} 天`}
      </StatusPill>
    </Flex>
  ) },
  { title: '收件人', width: 154, render: (_, row) => (
    <Flex vertical>
      <Typography.Text strong>{row.recipient_name || '收件人待核对'}</Typography.Text>
      <Typography.Text type="secondary">{row.recipient_phone || '未登记电话'}</Typography.Text>
    </Flex>
  ) },
  { title: '原订单及订期', width: 234, render: (_, row) => (
    <Flex vertical>
      <Link to={`/orders/${row.order_id}`}>{row.order_code || `订单 #${row.order_id}`}</Link>
      <span>{publicationLabel(row.publication)} · {row.publication_format === 'paper' ? '纸刊' : '电子刊'} · {row.quantity} 份</span>
      <Typography.Text type="secondary">{formatCoverage(row.coverage_start_date, row.coverage_end_date)}</Typography.Text>
    </Flex>
  ) },
  { title: '续订进度', width: 155, render: (_, row) => (
    <Flex vertical align="start" gap={4}>
      <StatusPill tone={statusMeta[row.status].tone}>{statusMeta[row.status].label}</StatusPill>
      <span>已续 {row.renewed_quantity} 份 · 余 {row.remaining_quantity} 份</span>
    </Flex>
  ) },
  { title: '续订单及核对依据', render: (_, row) => (
    <Flex vertical gap={4}>
      {row.renewals.map(term => (
        <div key={`${term.order_item_id}-${term.target_id}`}>
          <Link to={`/orders/${term.order_id}`}>{term.order_code || `订单 #${term.order_id}`}</Link> · {term.quantity} 份
          <div>{formatCoverage(term.coverage_start_date, term.coverage_end_date)}</div>
        </div>
      ))}
      <Typography.Text type="secondary">{row.reason}</Typography.Text>
    </Flex>
  ) },
];

export default function SubscriptionReminders() {
  const [params, setParams] = useSearchParams();
  const windowParam = params.get('window');
  const window: ReminderWindow = windowParam === '0-30' || windowParam === '31-60' ? windowParam : 'all';
  const statusParam = params.get('status');
  const status: ReminderFilter | undefined = statusParam === 'all' ? undefined
    : statusParam && Object.hasOwn(statusMeta, statusParam) ? statusParam as RenewalStatus : 'outstanding';
  const [search, setSearch] = useState('');
  const [searchInput, setSearchInput] = useState('');
  const [asOf, setAsOf] = useState<string>();
  const [page, setPage] = useState(1);
  const [limit, setLimit] = useState(20);
  const filters = { as_of: asOf, window, status, search: search || undefined, limit, skip: (page - 1) * limit };
  const list = useQuery({
    queryKey: [...appQueryKeys.subscriptionReminders, filters],
    queryFn: () => listSubscriptionReminders(filters),
  });
  const changeFilter = (range: ReminderWindow, nextStatus?: ReminderFilter) => {
    setPage(1);
    setParams({ window: range, status: nextStatus || 'all' }, { replace: true });
  };
  const summary = list.isError ? undefined : list.data?.summary;
  return (
    <Flex vertical gap="middle">
      <PageHeader title="续订提醒" description="按正式订期逐个收件目标核对。已续足的记录可在“已续订”中查看。"
        actions={<Link to="/orders">返回订单</Link>} />
      <SubscriptionAlerts summary={summary} asOf={asOf ?? list.data?.as_of} loading={list.isLoading}
        onWindow={range => changeFilter(range, 'outstanding')} />
      <Card size="small">
        <Flex vertical gap="middle">
          <Flex align="center" gap="small" wrap>
            <span>基准日</span>
            <DatePicker aria-label="基准日" placeholder="今天" value={asOf ? dayjs(asOf) : null}
              onChange={value => { setAsOf(value?.format('YYYY-MM-DD')); setPage(1); }} />
            <Select<ReminderWindow> aria-label="到期范围" value={window} style={{ minWidth: 145 }}
              options={[{ value: 'all', label: '60 天内到期' }, { value: '0-30', label: '30 天内到期' }, { value: '31-60', label: '第 31–60 天到期' }]}
              onChange={range => changeFilter(range, status)} />
            <Select<ReminderFilter | 'all'> aria-label="续订状态" value={status ?? 'all'} style={{ minWidth: 144 }}
              options={[
                { value: 'outstanding', label: '全部待跟进' },
                ...Object.entries(statusMeta).map(([value, meta]) => ({ value, label: meta.label })),
                { value: 'all', label: '全部状态' },
              ]}
              onChange={value => changeFilter(window, value === 'all' ? undefined : value)} />
            <Input.Search placeholder="订单号、收件人或电话" aria-label="搜索订阅" maxLength={128}
              value={searchInput} allowClear style={{ maxWidth: 300 }} onChange={event => setSearchInput(event.target.value)}
              onSearch={value => { setSearch(value.trim()); setPage(1); }} />
          </Flex>
          {summary && <Typography.Text type="secondary">
            {list.data?.as_of} 起 60 天内{search && `含“${search}”的记录`} · 待续订 {summary.pending} · 部分续订 {summary.partial} · 需核对 {summary.review} · 已续订 {summary.renewed}
          </Typography.Text>}
          {list.isError ? (
            <Alert showIcon type="error" title="续订提醒加载失败" description={getApiErrorMessage(list.error, '请稍后重试')}
              action={<Button onClick={() => void list.refetch()}>重试</Button>} />
          ) : (
            <Table<SubscriptionReminder> columns={columns} rowKey={row => `${row.order_item_id}-${row.target_id}`}
              loading={list.isFetching} scroll={{ x: 1000 }} dataSource={list.data?.rows ?? []}
              locale={{ emptyText: '当前条件下没有到期订阅' }}
              pagination={{ current: page, pageSize: limit, total: list.data?.total, showSizeChanger: true,
                showTotal: total => `共 ${total} 条`, onChange: (p, size) => { setPage(size === limit ? p : 1); setLimit(size); } }} />
          )}
        </Flex>
      </Card>
    </Flex>
  );
}
