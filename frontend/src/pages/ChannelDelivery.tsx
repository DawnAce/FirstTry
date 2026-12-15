import { useState } from 'react';
import { Link } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, App, Button, DatePicker, Empty, Form, Input, InputNumber, Modal, Select, Space, Table, Typography } from 'antd';
import type { TableColumnsType } from 'antd';
import dayjs from 'dayjs';
import type { Dayjs } from 'dayjs';

import { applyChannelDelivery, getChannelDelivery, previewChannelDelivery } from '../api/channelDelivery';
import type { DeliveryAction, DeliveryData, DeliveryEvent, DeliveryRequest, DeliveryRow } from '../api/channelDelivery';
import { getApiErrorMessage } from '../api/errorMessage';
import { appQueryKeys, invalidateCirculationQueries, invalidateReportDomain } from '../api/invalidation';
import { StatusPill } from '../components/UiPrimitives';
import { useAuth } from '../contexts/AuthContext';

const actionLabel: Record<DeliveryAction, string> = {
  deliver: '登记交付凭证',
  link: '关联中通明细',
  dispatch: '新增中通计划',
  return: '登记退报',
  billable_addition: '追加订数',
  replacement: '补损重发',
  reduction: '冲减订数',
  supplement: '登记补发实寄',
  settlement: '核对结算数量',
  void: '撤销记录',
};

type Selection = { row: DeliveryRow; original?: DeliveryEvent };
type Fields = Omit<DeliveryRequest, 'row_key' | 'event_date'> & { event_date: Dayjs };

function DeliveryModal({ issueId, data, selected, close }: {
  issueId: number;
  data: DeliveryData;
  selected: Selection;
  close: () => void;
}) {
  const { row, original } = selected;
  const { message } = App.useApp();
  const [form] = Form.useForm<Fields>();
  const action = Form.useWatch('action', form) ?? (original ? 'void' : row.actions[0]);
  const manualQuantity = !['link', 'dispatch', 'void'].includes(action);
  const qc = useQueryClient();
  const preview = useMutation({
    mutationFn: async (request: DeliveryRequest) => ({
      request,
      ...(await previewChannelDelivery(issueId, request)).data,
    }),
  });
  const apply = useMutation({
    mutationFn: async ({ request, token }: { request: DeliveryRequest; token: string }) =>
      applyChannelDelivery(issueId, request, token),
    onSuccess: async () => {
      message.success('已保存渠道记录');
      if (['dispatch', 'link', 'void'].includes(action)) {
        await invalidateReportDomain(qc, { issueId });
      } else {
        await invalidateCirculationQueries(qc);
      }
      close();
    },
  });
  const busy = preview.isPending || apply.isPending;
  const okText = preview.data ? '确认登记' : '预览影响';
  const resetPreview = () => { preview.reset(); apply.reset(); };
  const submit = ({ event_date, ...fields }: Fields) => {
    if (preview.data || busy) return;
    preview.mutate({
      ...fields, row_key: row.row_key, event_date: event_date.format('YYYY-MM-DD'),
      ...(original ? { related_id: original.id } : {}),
    });
  };
  return <Modal open title={`第 ${data.issue_number} 期 · ${row.display_name} · ${row.sub_category}`}
    onCancel={close} closable={!busy} mask={{ closable: !busy }} keyboard={!busy}
    cancelButtonProps={{ disabled: busy }} confirmLoading={busy}
    okText={okText} okButtonProps={{ 'aria-label': okText, disabled: busy }}
    onOk={() => {
      if (preview.data) apply.mutate(preview.data);
      else form.submit();
    }}>
    <p>报数去向 {row.destination}，本项 {row.quantity} 份，已有交付 {row.delivered_quantity ?? '待核对'}。</p>
    <Form<Fields> form={form} layout="vertical" disabled={busy || !!preview.data} preserve={false}
      initialValues={{ action: original ? 'void' : row.actions[0], event_date: dayjs() }}
      onFinish={submit} onValuesChange={resetPreview}>
      <Form.Item name="action" label="办理事项" hidden={!!original}>
        <Select options={row.actions.map(value => ({ value, label: actionLabel[value] }))} />
      </Form.Item>
      {original && <Alert type="warning" showIcon
        title={`撤销 #${original.id} · ${actionLabel[original.action]} · ${original.quantity} 份`}
        description={original.combined_id ? `${original.reference}，将同时解除零售与订阅的关联` : original.reference} />}
      {action === 'link' && <Form.Item name="shipping_detail_id" label="本期未关联明细"
        extra={row.category === 'guangzhou' ? '如零售与订阅合并寄出，选择已足额实寄的广州日报明细，预览时核对两项份数。' : undefined}
        rules={[{ required: true, message: '请选择已核对的中通明细' }]}>
        <Select showSearch={{ optionFilterProp: 'label' }}
          options={data.candidates.map(c => ({ value: c.id, label: c.label }))}
          notFoundContent="没有符合条件的中通明细" />
      </Form.Item>}
      {action === 'supplement' && <Form.Item name="related_id" label="补发依据"
        rules={[{ required: true, message: '请选择原调整' }]}>
        <Select options={row.events.filter(e => e.pending > 0).map(e => ({
          value: e.id, label: `#${e.id} · ${actionLabel[e.action]} · ${e.reference} · 待补 ${e.pending} 份`,
        }))} />
      </Form.Item>}
      <Form.Item name="event_date" label="业务日期" rules={[{ required: true, message: '请选择日期' }]}>
        <DatePicker />
      </Form.Item>
      {manualQuantity && <>
        <Form.Item name="quantity" label={action === 'settlement' ? '本分项结算份数' : '本次份数'}
          rules={[{ required: true, message: '请填写份数' }]}>
          <InputNumber precision={0} min={action === 'settlement' ? -10000000 : action === 'deliver' ? 0 : 1} max={10000000} />
        </Form.Item>
        <Form.Item name="reference" label={action === 'supplement' ? '运单号' : '凭证编号'}
          rules={[{ required: true, whitespace: true, message: '请填写核对依据' }]}>
          <Input maxLength={100} />
        </Form.Item>
      </>}
      <Form.Item name="reason" label={original ? '撤销原因' : '核对说明或差异原因'}
        rules={[{ required: true, whitespace: true, message: '请填写说明' }]}>
        <Input.TextArea rows={2} maxLength={500} />
      </Form.Item>
    </Form>
    {preview.data && <Alert type="info" showIcon title={preview.data.impact}
      action={<Button disabled={busy} onClick={resetPreview}>返回修改</Button>} />}
    {(preview.isError || apply.isError) && <Alert type="error" showIcon
      title={getApiErrorMessage(apply.error ?? preview.error, '渠道登记失败')} />}
  </Modal>;
}

function ChannelTable({ issueId }: { issueId: number }) {
  const { canMutate } = useAuth();
  const [selected, setSelected] = useState<Selection | null>(null);
  const query = useQuery({
    queryKey: [...appQueryKeys.circulation(issueId), 'channels'],
    queryFn: async () => (await getChannelDelivery(issueId)).data,
  });
  if (query.isError) return <Alert type="error" showIcon title="渠道交付加载失败"
    description={getApiErrorMessage(query.error, '请重新加载渠道交付')}
    action={<Button loading={query.isFetching} onClick={() => void query.refetch()}>重试</Button>} />;

  const columns: TableColumnsType<DeliveryRow> = [
    { title: '渠道分项', width: 200, render: (_, row) => <Space orientation="vertical" size={2}>
      <strong>{row.display_name} · {row.sub_category}</strong>
      {row.demand_id
        ? <Link to={`/orders/channel-demands/${row.demand_id}`}>需求 #{row.demand_id}</Link>
        : <Link to={`/report/${issueId}`}>报数分项</Link>}
      {row.source_item_ids.length > 0 && <Link to={`/report/${issueId}`}>来源凭证 #{row.source_item_ids.join('、#')}</Link>}
      {query.data?.confirmed && <Link to={`/finance?tab=billing&category=${row.category}&period=${query.data.publish_date}`}>本期渠道对账</Link>}
    </Space> },
    { title: '去向与核对', width: 220, render: (_, row) => <Space orientation="vertical" size={2}>
      {row.destination}
      {row.transport === 'pending' && <StatusPill tone="warning">交付待核对</StatusPill>}
      {row.shipping_detail_ids.map(id => <Link key={id} to={`/logistics/issues/${issueId}?section=actual&detailId=${id}`}>
        明细 #{id}
      </Link>)}
      {row.events.some(event => !!event.combined_id && !event.voided) && <StatusPill tone="info">零售与订阅合并寄送</StatusPill>}
      {row.errors.map(error => <Typography.Text key={error} type="warning">{error}</Typography.Text>)}
    </Space> },
    { title: '采用 / 报数', align: 'right', dataIndex: 'quantity' },
    { title: '计划', align: 'right', render: (_, row) => row.planned_quantity ?? '—' },
    { title: '实际交付', align: 'right', render: (_, row) => row.delivered_quantity ?? '待核对' },
    { title: '退报', align: 'right', render: (_, row) => row.is_retail ? row.return_quantity : '—' },
    { title: '实销 / 结算量', align: 'right', render: (_, row) => row.settlement_quantity ?? '—' },
    { title: '已补 / 应补', align: 'right', render: (_, row) =>
      row.category === 'chengdu' ? `${row.supplement_shipped_quantity} / ${row.supplement_quantity}` : '—' },
  ];
  if (canMutate) {
    columns.push({ title: '操作', width: 90, render: (_, row) => row.actions.length > 0 &&
      <Button size="small" onClick={() => setSelected({ row })}>办理</Button> });
  }
  return <Space orientation="vertical" style={{ width: '100%' }}>
    {query.data && !query.data.confirmed && <Alert type="info" showIcon title="报数确认后可核对本期中通计划、登记交付和退报。" />}
    <Table rowKey="row_key" dataSource={query.data?.rows ?? []} columns={columns}
      loading={query.isPending} scroll={{ x: 1060 }} pagination={false}
      locale={{ emptyText: <Empty description="本期暂无渠道分项" /> }}
      expandable={{
        rowExpandable: row => row.events.length > 0,
        expandedRowRender: row => <Space orientation="vertical">{row.events.map(event =>
          <Space key={event.id} wrap>
            <strong>#{event.id} · {actionLabel[event.action]}</strong>
            {event.event_date} · {event.quantity} 份 · {event.reference} · {event.reason}
            {event.action === 'return' && !event.voided && <Link to={`/finance?tab=billing&category=${row.category}&period=${event.event_date}`}>退报所属期对账</Link>}
            {event.pending > 0 && <StatusPill tone="warning">待补 {event.pending} 份</StatusPill>}
            {event.voided && <StatusPill tone="neutral">已撤销</StatusPill>}
            {canMutate && !event.voided && event.action !== 'void' &&
              <Button size="small" onClick={() => setSelected({ row, original: event })}>撤销</Button>}
          </Space>)}</Space>,
      }} />
    {canMutate && selected && query.data &&
      <DeliveryModal issueId={issueId} data={query.data} selected={selected} close={() => setSelected(null)} />}
  </Space>;
}

export default function ChannelDelivery({ issueId }: { issueId: number }) {
  return <ChannelTable key={issueId} issueId={issueId} />;
}
