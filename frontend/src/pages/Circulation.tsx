import { useState } from 'react';
import { Link, Navigate, useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, Button, Card, Col, Descriptions, Empty, Flex, Row, Select, Spin, Table, Tabs, Typography } from 'antd';
import type { TableColumnsType } from 'antd';
import dayjs from 'dayjs';
import { getCirculation } from '../api/circulation';
import type { Circulation, CirculationItem, ReportLine } from '../api/circulation';
import { getApiErrorMessage } from '../api/errorMessage';
import { appQueryKeys } from '../api/invalidation';
import { warehouseLabels } from '../api/issueInventory';
import { getIssues } from '../api/issues';
import { MetricCard, PageHeader, StatusPill } from '../components/UiPrimitives';
import { useAuth } from '../contexts/AuthContext';
import ChannelDelivery from './ChannelDelivery';
import CirculationReview from './CirculationReview';
import IssueInventory from './IssueInventory';

const count = (n: number | null) => n == null ? '待核对' : n.toLocaleString('zh-CN');

function Evidence({ item }: { item: CirculationItem }) {
  if (!item.reason) return null;
  return (
    <div>
      {item.stale && <StatusPill tone="warning">来源已变更，请复核</StatusPill>}
      <Typography.Text type="secondary">
        {item.stale && '上次记录 · '}{item.operator} · {dayjs(item.recorded_at).format('YYYY-MM-DD HH:mm')} · {item.reason}
      </Typography.Text>
    </div>
  );
}

function ReportComparison({ data, review }: { data: Circulation; review?: (item: CirculationItem) => void }) {
  const columns: TableColumnsType<ReportLine> = [
    { title: '分项', dataIndex: 'title' },
    { title: '印厂去向', dataIndex: 'destination' },
    { title: '需求依据', render: (_, r) => <>{r.source}{r.review && <Evidence item={r.review} />}</> },
    { title: '需求', dataIndex: 'demand', align: 'right', render: count },
    { title: '报数', dataIndex: 'reported', align: 'right', render: count },
    { title: '报数减需求', align: 'right', render: (_, r) => r.demand == null ? '待核对' : count(r.reported - r.demand) },
  ];
  if (review) columns.push({
    title: '核对', width: 100, render: (_, { review: item }) => item &&
      <Button size="small" onClick={() => review(item)}>核对需求</Button>,
  });
  return (
    <Card size="small" title="需求与报数" extra={<Link to={`/report/${data.issue_id}`}>查看报数</Link>}>
      <Table columns={columns} dataSource={data.report_lines} rowKey="key"
        scroll={{ x: 690 }} pagination={false} size="small" />
    </Card>
  );
}

function Destinations({ data, review }: { data: Circulation; review?: (item: CirculationItem) => void }) {
  const [scene, setScene] = useState<string>();
  const labels = new Map(data.totals.map(t => [t.scene, t.label]));
  const rows = scene ? data.rows.filter(r => r.allocations[scene] > 0) : data.rows;
  const columns: TableColumnsType<CirculationItem> = [
    { title: '去向与来源', width: 208, render: (_, r) => (
      <Flex vertical align="start">
        {r.key.startsWith('shipping:') ? (
          <Link to={`/logistics/issues/${data.issue_id}?section=actual&detailId=${r.key.slice(9)}`}>{r.title}</Link>
        ) : <Typography.Text strong>{r.title}</Typography.Text>}
        {r.order_id && <Link to={`/orders/${r.order_id}`}>订单 #{r.order_id}</Link>}
        {r.demand_id && <Link to={`/orders/channel-demands/${r.demand_id}`}>需求 #{r.demand_id}</Link>}
      </Flex>
    ) },
    { title: '计划', width: 84, align: 'right', dataIndex: 'planned', render: count },
    { title: '已交付', width: 86, align: 'right', dataIndex: 'quantity', render: count },
    { title: '统计归属', width: 152, render: (_, row) => (
      <Flex vertical gap={4} align="start">
        {Object.entries(row.allocations).filter(([, qty]) => qty > 0).map(([key, qty]) => (
          <StatusPill key={key} tone={key === 'pending' ? 'warning' : 'info'}>{labels.get(key)} {count(qty)}</StatusPill>
        ))}
        {row.excluded > 0 && <StatusPill>已排除 {row.excluded}</StatusPill>}
      </Flex>
    ) },
    { title: '核对依据', render: (_, r) => <>{r.basis}<Evidence item={r} /></> },
    { title: '操作', width: 100, render: (_, row) => {
      if (review && row.action) {
        return <Button size="small" onClick={() => review(row)}>{row.action === 'deliver' ? '登记交付' : '核对分类'}</Button>;
      }
      if (row.key.startsWith('channel:') || row.key === 'postal') return <Link to="?tab=channels">渠道交付</Link>;
      return null;
    } },
  ];
  return (
    <Flex vertical gap="middle">
      <Card title="发行分类（份）" size="small">
        <Descriptions size="small" column={{ xs: 1, sm: 2, md: 3, xl: 4 }} items={data.totals.map(t => ({
          key: t.scene, label: t.label, children: <strong>{count(t.quantity)}</strong>,
        }))} />
        <Typography.Text type="secondary">
          按实际交付归类。库房转入、印厂直入和售后补发见<Link to="?tab=inventory">库存台账</Link>，
          成都补发见<Link to="?tab=channels">渠道交付</Link>。
        </Typography.Text>
      </Card>
      <Card size="small">
        <Flex vertical gap="small">
          <Flex wrap gap="small" align="center">
            <Typography.Text strong>交付明细</Typography.Text>
            <Select aria-label="按发行分类筛选交付明细" allowClear value={scene} placeholder="全部分类" style={{ width: 195 }}
              onChange={setScene} options={data.totals.map(t => ({ value: t.scene, label: t.label }))}
            />
            <Link to={`/logistics/issues/${data.issue_id}`}>中通明细</Link>
            <Link to="/post-delivery/deliveries">邮局台账</Link>
          </Flex>
          <Table key={scene} columns={columns} dataSource={rows} rowKey="key" size="small" scroll={{ x: 940 }}
            pagination={{ defaultPageSize: 20, showSizeChanger: true, showTotal: total => `共 ${total} 项` }} />
        </Flex>
      </Card>
    </Flex>
  );
}

function Overview({ data, review }: { data: Circulation; review?: (item: CirculationItem) => void }) {
  const grouped = (group: string) => data.totals.reduce((sum, t) => t.group === group ? sum + t.quantity : sum, 0);
  const gap = data.zto_reported - data.zto_planned;
  const imbalance = data.unaccounted;
  const stored = data.balances.reduce((sum, b) => sum + b.received + b.transferred, 0);
  return (
    <Flex vertical gap="middle">
      <Card title="印数去向" size="small" extra={review &&
        <Button size="small" onClick={() => review(data.reconciliation)}>记录差异说明</Button>}>
        <Flex vertical gap="small">
          <Flex wrap align="center" gap="small">
            <StatusPill tone={imbalance === 0 ? 'success' : 'warning'}>
              {imbalance == null ? '待登记实印' : imbalance === 0 ? '印数已对平'
                : imbalance > 0 ? `剩余 ${count(imbalance)} 份待核对` : `去向超出实印 ${count(-imbalance)} 份`}
            </StatusPill>
            <span>实印 {count(data.printing.quantity)} − 已交付 {count(data.delivered)} − 直接入库 {count(stored)}</span>
          </Flex>
          <Evidence item={data.printing} />
          <Evidence item={data.reconciliation} />
        </Flex>
      </Card>
      <Row gutter={[16, 16]}>
        <Col xs={24} xl={12}>
          <Card title="发行量（份）" size="small" extra={<Link to="?tab=destinations">核对去向</Link>}>
            <Descriptions size="small" column={2} items={
              ['付费发行', '免费发行', '内部使用', '库存留存', '单列补发', '待核对'].map(group => ({
                key: group, label: group, children: <strong>{count(grouped(group))}</strong>,
              }))
            } />
          </Card>
        </Col>
        <Col xs={24} xl={12}>
          <Card title="零售交付与退报" size="small" extra={<Link to="?tab=channels">渠道交付</Link>}>
            <Descriptions size="small" column={2} items={[
              { label: '付费毛发行', children: count(data.retail_delivered) },
              { label: '退报', children: count(data.retail_returns) },
              { label: '实销', children: count(data.retail_sales) },
              { label: '退报率', children: data.return_rate == null ? '—' : `${data.return_rate}%` },
              { label: '成都应补', children: count(data.supplement) },
              { label: '成都已补', children: count(data.supplement_shipped) },
            ]} />
          </Card>
        </Col>
        <Col xs={24} xl={12}>
          <Card size="small" title="中通计划与实寄" extra={<Link to={`/logistics/issues/${data.issue_id}`}>核对发货</Link>}>
            <Descriptions size="small" column={2} items={[
              { label: '中通报数', children: count(data.zto_reported) },
              { label: '有效计划', children: count(data.zto_planned) },
              { label: '报数减计划', children: <Typography.Text type={gap ? 'warning' : undefined}>{count(gap)}</Typography.Text> },
              { label: '实际寄出', children: count(data.zto_shipped) },
              { label: '停发', children: count(data.stopped) },
              { label: '待合寄', children: count(data.deferred) },
            ]} />
          </Card>
        </Col>
        <Col xs={24} xl={12}>
          <Card size="small" title="邮局与库存" extra={<Link to="?tab=inventory">库存台账</Link>}>
            <Descriptions size="small" column={2} items={[
              { label: '邮局台账应投', children: count(data.postal_expected) },
              { label: '邮发交付凭证', children: count(data.postal_delivered) },
              ...data.balances.map(b => ({ label: warehouseLabels[b.warehouse], children: (
                <Typography.Text type={b.balance < 0 ? 'danger' : undefined}>
                  {count(b.balance)}{b.opening == null && !b.stocktaken && ' · 期初待核'}
                </Typography.Text>
              ) })),
              { label: '中通转库', children: count(data.balances.reduce((n, b) => n + b.transferred, 0)) },
              { label: '补发出库', children: count(data.balances.reduce((n, b) => n + b.makeup, 0)) },
            ]} />
          </Card>
        </Col>
      </Row>
      <ReportComparison data={data} review={review} />
    </Flex>
  );
}

function Workbench({ issueId }: { issueId: number }) {
  const [params, setParams] = useSearchParams();
  const [editing, setEditing] = useState<CirculationItem>();
  const { canMutate } = useAuth();
  const qc = useQueryClient();
  const query = useQuery({ queryKey: appQueryKeys.circulation(issueId), queryFn: () => getCirculation(issueId) });
  const data = query.data;
  if (query.isError) return <Alert title="发行工作台加载失败" type="error" showIcon
    description={getApiErrorMessage(query.error, '请重新选择刊期或重试')}
    action={<Button onClick={() => void query.refetch()}>重试</Button>} />;
  if (!data) return <Spin aria-label="正在读取本期发行数据" />;
  const review = canMutate && !data.draft ? setEditing : undefined;
  const tab = params.get('tab');
  const metrics = [
    { label: '需求份数', value: data.demand, note: '渠道需求与其他报数分项' },
    { label: '实际印刷', value: data.printing.quantity, note: `报数 ${count(data.reported)} 份` },
    { label: '计划发货', value: data.planned, note: `中通计划 ${count(data.zto_planned)} 份` },
    { label: '已交付', value: data.delivered, note: `中通实寄 ${count(data.zto_shipped)} 份` },
    { label: '渠道结算份数', value: data.settlement, note: data.unsettled_rows ? `另有 ${data.unsettled_rows} 项待核对` : '按渠道明细汇总' },
  ];
  return (
    <Flex vertical gap="middle">
      <Flex align="center" justify="space-between" gap="small" wrap>
        <Flex align="center" wrap gap="small">
          <Typography.Title level={4} style={{ margin: 0 }}>第{data.issue_number}期 · {data.publish_date}</Typography.Title>
          <StatusPill tone={data.draft ? 'warning' : 'success'}>{data.draft ? '报数草稿' : '报数已确认'}</StatusPill>
        </Flex>
        <Flex align="center" gap="small" wrap>
          {!data.draft && <Link to={`/operations?issue_id=${issueId}`}>本期分析</Link>}
          <Link to={`/report/${issueId}`}>报数</Link>
          <Link to={`/logistics/issues/${issueId}`}>发货明细</Link>
          <Button loading={query.isFetching} onClick={() => void qc.invalidateQueries({ queryKey: appQueryKeys.circulation(issueId) })}>刷新</Button>
          {canMutate && <Button type="primary" disabled={data.draft} onClick={() => setEditing(data.printing)}>
            {data.printing.quantity == null ? '登记实印' : '更正实印'}
          </Button>}
        </Flex>
      </Flex>
      {data.draft && <Alert showIcon type="info" title="本期报数仍为草稿，确认后可登记实印和渠道交付。" />}
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 140px), 1fr))', gap: 12 }}>
        {metrics.map(m => <MetricCard key={m.label} label={m.label} value={count(m.value)} note={m.note} />)}
      </div>
      <Tabs activeKey={tab && ['channels', 'destinations', 'inventory'].includes(tab) ? tab : 'overview'}
        onChange={key => setParams({ tab: key })} items={[
        { key: 'overview', label: '数量核对', children: <Overview data={data} review={review} /> },
        { key: 'channels', label: data.channel_alerts ? `渠道交付（${data.channel_alerts} 项待核）` : '渠道交付',
          children: <ChannelDelivery issueId={issueId} /> },
        { key: 'destinations', label: '发行分类', children: <Destinations data={data} review={review} /> },
        { key: 'inventory', label: '库存台账', children: <IssueInventory issueId={issueId} /> },
      ]} />
      {editing && review && <CirculationReview issueId={issueId} row={editing} totals={data.totals} close={() => setEditing(undefined)} />}
    </Flex>
  );
}

export default function CirculationPage() {
  const { issueId } = useParams();
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const [search, setSearch] = useState('');
  const number = search || (issueId ? '' : params.get('number'));
  const issues = useQuery({
    queryKey: [...appQueryKeys.issues, 'circulation', number],
    queryFn: async () => (await getIssues(0, 52, number ? Number(number) : undefined)).data,
    enabled: !number || /^\d+$/.test(number),
  });
  const tab = params.get('tab');
  const url = (id: number) => `/circulation/${id}${tab ? '?tab=' + encodeURIComponent(tab) : ''}`;
  const recent = issues.data?.[0];
  if (!issueId && recent && !search) return <Navigate replace to={url(recent.id)} />;
  const valid = issueId && /^\d+$/.test(issueId) && Number(issueId) > 0;
  return (
    <Flex vertical gap="middle">
      <PageHeader title="本期发行工作台" actions={
        <Select aria-label="选择刊期" placeholder="选择或输入完整期号" style={{ width: 230 }}
          showSearch={{ filterOption: false, onSearch: setSearch }}
          loading={issues.isFetching} value={null}
          options={issues.data?.map(i => ({ value: i.id, label: `第${i.issue_number}期 · ${i.publish_date}` }))}
          onSelect={id => { setSearch(''); navigate(url(Number(id))); }}
        />
      } />
      {issues.isError && <Alert title="刊期列表加载失败" type="error" showIcon
        description={getApiErrorMessage(issues.error, '请稍后重试')} action={<Button onClick={() => void issues.refetch()}>重试</Button>} />}
      {valid ? <Workbench key={issueId} issueId={Number(issueId)} /> : issues.isLoading ? <Spin /> : !issues.isError &&
        <Empty description={number || issueId ? '未找到对应刊期' : '暂无已建刊期'}><Link to="/print">前往印数管理</Link></Empty>}
    </Flex>
  );
}
