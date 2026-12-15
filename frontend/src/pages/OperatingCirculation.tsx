import { useState } from 'react';
import { Descriptions, Empty, Flex, Select, Table, Typography } from 'antd';
import type { TableColumnsType } from 'antd';
import { Link } from 'react-router-dom';
import type { CirculationIssue, OperatingCirculation as Circulation } from '../api/operations';
import { StatusPill } from '../components/UiPrimitives';

const count = (value: number | null) => value == null ? '待核对' : value.toLocaleString('zh-CN');
const rate = (value: number | null) => value == null ? '—' : value + '%';

export default function OperatingCirculation({ data, issueUrl }: {
  data: Circulation;
  issueUrl: (id: number) => string;
}) {
  const [scene, setScene] = useState<string>();
  const selected = data.scenes.find(item => item.scene === scene);
  const { totals, issues, draft_count } = data;
  const columns: TableColumnsType<CirculationIssue> = [
    { title: '刊期 / 出版日', width: 135, render: (_, row) => <Flex vertical>
      <Link to={issueUrl(row.issue_id)}>第{row.issue_number}期分析</Link>
      <Typography.Text type="secondary">{row.publish_date}</Typography.Text>
    </Flex> },
    ...(selected ? [{
      title: selected.label, align: 'right' as const,
      render: (_: unknown, row: CirculationIssue) => count(row.scenes.find(s => s.scene === scene)?.quantity ?? 0),
    }] : []),
    { title: '实印', align: 'right', dataIndex: 'printed', render: count },
    { title: '付费', align: 'right', dataIndex: 'paid', render: count },
    { title: '免费', align: 'right', dataIndex: 'free', render: count },
    { title: '零售交付', align: 'right', dataIndex: 'retail_delivered', render: count },
    { title: '退报', align: 'right', dataIndex: 'retail_returns', render: count },
    { title: '实销', align: 'right', dataIndex: 'retail_sales', render: count },
    { title: '退报率', align: 'right', dataIndex: 'return_rate', render: rate },
    { title: '中通待发', align: 'right', dataIndex: 'pending_shipping', render: count },
    { title: '来源', width: 165, render: (_, row) => <Flex wrap gap="small">
      <Link to={`/circulation/${row.issue_id}?tab=destinations`}>分类</Link>
      <Link to={`/circulation/${row.issue_id}?tab=channels`}>交付</Link>
      <Link to={`/circulation/${row.issue_id}?tab=inventory`}>库存</Link>
    </Flex> },
  ];
  return <Flex vertical gap="middle">
    <Flex wrap gap="small" align="center">
      <Typography.Text strong>已确认 {issues.length} 期 · 单位为份</Typography.Text>
      {draft_count > 0 && <StatusPill>已排除草稿 {draft_count} 期</StatusPill>}
      {totals.missing_prints > 0 && <StatusPill tone="warning">实印待登记 {totals.missing_prints} 期</StatusPill>}
      {totals.missing_deliveries > 0 && <StatusPill tone="warning">交付待登记 {totals.missing_deliveries} 项</StatusPill>}
      {totals.missing_openings > 0 && <StatusPill tone="warning">期初待核 {totals.missing_openings} 处</StatusPill>}
      {totals.unsettled_rows > 0 && <StatusPill tone="warning">结算量待核 {totals.unsettled_rows} 项</StatusPill>}
      {totals.channel_alerts > 0 && <StatusPill tone="warning">渠道异常 {totals.channel_alerts} 项</StatusPill>}
    </Flex>
    {issues.length === 0 ? <Empty description="当前范围暂无确认期次" /> : <>
      <Descriptions column={{ xs: 2, sm: 3, lg: 4, xl: 6 }} size="small" items={[
        { label: '需求', children: count(totals.demand) },
        { label: '报数', children: count(totals.reported) },
        { label: '实际印刷', children: count(totals.printed) },
        { label: '计划发货', children: count(totals.planned) },
        { label: '实际交付', children: count(totals.delivered) },
        { label: '已知结算量', children: count(totals.settlement) },
        { label: '付费发行', children: count(totals.paid) },
        { label: '免费发行', children: count(totals.free) },
        { label: '内部使用', children: count(totals.internal) },
        { label: '库存留存', children: count(totals.inventory) },
        { label: '单列补发', children: count(totals.makeup) },
        { label: '分类待核', children: count(totals.pending) },
        { label: '零售毛发行', children: count(totals.retail_delivered) },
        { label: '退报', children: count(totals.retail_returns) },
        { label: '实销', children: count(totals.retail_sales) },
        { label: '退报率', children: rate(totals.return_rate) },
        { label: '报社库存', children: count(totals.office_balance) },
        { label: '中通库存', children: count(totals.zto_balance) },
      ]} />
      <Flex wrap gap="small" align="center">
        <Select aria-label="核对发行场景" placeholder="逐期核对发行场景" allowClear style={{ width: 270, maxWidth: '100%' }}
          options={data.scenes.map(item => ({ value: item.scene, label: `${item.group} · ${item.label}` }))}
          value={scene} onChange={setScene} />
        {selected && <Typography.Text strong>{selected.label}合计 {count(selected.quantity)} 份</Typography.Text>}
      </Flex>
      <Table<CirculationIssue> size="small" rowKey="issue_id" columns={columns} dataSource={issues}
        scroll={{ x: selected ? 1190 : 1030 }} pagination={{ hideOnSinglePage: true, pageSize: 12, showSizeChanger: false }} />
    </>}
  </Flex>;
}
