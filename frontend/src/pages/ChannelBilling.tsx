import { useState } from 'react';
import { AuditOutlined } from '@ant-design/icons';
import { Link, useSearchParams } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Alert, App, Button, Card, Checkbox, Col, DatePicker, Descriptions, Drawer, Empty, Flex,
  Form, Input, InputNumber, Modal, Row, Select, Space, Spin, Table, Typography,
} from 'antd';
import type { TableColumnsType } from 'antd';
import dayjs from 'dayjs';
import {
  applyBilling, getBillingDetail, getBillingHistory, getBillingPartners, getBillingSources, previewBilling,
} from '../api/channelBilling';
import type {
  BillingCandidate, BillingDetail, BillingPartner, BillingRequest, BillingScope, BillingSource,
  BillingSources, BillingSummary, ExistingSettlement,
} from '../api/channelBilling';
import { contractQueryKeys, listContracts } from '../api/contracts';
import { SETTLEMENT_TYPE_LABELS, SETTLEMENT_TYPE_OPTIONS } from '../api/finance';
import type { SettlementType } from '../api/finance';
import type { EntityCode } from '../api/financialEntities';
import { getApiErrorMessage } from '../api/errorMessage';
import { appQueryKeys, invalidateSettlementDomain } from '../api/invalidation';
import { DrawerTitle, StatusPill } from '../components/UiPrimitives';
import { useAuth } from '../contexts/AuthContext';
import { entityLabel, entityOptions, formatMoney } from '../utils/displayDictionary';
import { categoryLabel } from './reportCategories';

const key = appQueryKeys.channelBilling;
const batchUrl = (id: number) => `/finance?tab=billing&batch_id=${id}`;
const settlementUrl = (id: number) => `/finance?tab=settlements&settlement_id=${id}`;
const partnerKey = (p: BillingPartner) => `${p.category}/${p.partner_id}`;

function QueryError({ error, refetch, isFetching }: { error: unknown; refetch: () => unknown; isFetching: boolean }) {
  return <Alert type="error" showIcon title={getApiErrorMessage(error, '渠道对账加载失败')}
    action={<Button loading={isFetching} onClick={() => void refetch()}>重试</Button>} />;
}

function SourceLink({ row }: { row: BillingSource }) {
  return <Flex vertical gap={2}>
    <Link to={`/circulation/${row.issue_id}?tab=channels`}>第 {row.issue_number} 期 · {row.sub_category}</Link>
    {row.return_id && <Typography.Text>退报 #{row.return_id} · {row.event_date}</Typography.Text>}
    {row.demand_id ? <Link to={`/orders/channel-demands/${row.demand_id}`}>需求 #{row.demand_id}</Link>
      : <Link to={`/report/${row.issue_id}`}>历史报数{row.source_ids.length ? ' #' + row.source_ids.join('、#') : ''}</Link>}
    {row.contract_id && <Typography.Text>合同 #{row.contract_id}</Typography.Text>}
    {row.detail_ids.map(id => <Link key={id} to={`/logistics/issues/${row.issue_id}?section=actual&detailId=${id}`}>中通 #{id}</Link>)}
  </Flex>;
}

function SettlementLinks({ batch }: { batch: BillingSummary }) {
  return <Flex vertical>
    <Link to={settlementUrl(batch.settlement_id)}>应收 {batch.system_no} · {formatMoney(batch.amount_due)}</Link>
    {batch.fee_settlement_id && <Link to={settlementUrl(batch.fee_settlement_id)}>
      应付 {batch.fee_system_no} · {formatMoney(batch.fee_amount)}
    </Link>}
  </Flex>;
}

function BatchTrace({ batchId }: { batchId: number }) {
  const query = useQuery({ queryKey: [...key, 'batch', batchId], queryFn: () => getBillingDetail(batchId) });
  if (query.isError) return <QueryError {...query} />;
  if (query.isPending) return <Spin />;
  const batch = query.data;
  return <Flex vertical gap="middle">
    <Descriptions bordered size="small" column={{ xs: 1, md: 2 }} items={[
      { key: 'partner', label: '机构', children: batch.partner_name },
      { key: 'entity', label: '我方主体', children: entityLabel(batch.entity_code) },
      { key: 'period', label: '期间', children: `${batch.period_start} 至 ${batch.period_end}` },
      { key: 'mode', label: '销售模式', children: batch.settlement_type ? SETTLEMENT_TYPE_LABELS[batch.settlement_type] : '—' },
      { key: 'external', label: '外部单号', children: batch.external_no || '—' },
      { key: 'total', label: '核对数量', children: batch.quantity + ' 份' },
      { key: 'gross', label: batch.category === 'postal' ? '邮发净额' : '报款总额', children: formatMoney(batch.gross_amount) },
      { key: 'deduction', label: '退报扣款', children: formatMoney(batch.return_deduction_amount) },
      { key: 'bills', label: '结算单', children: <SettlementLinks batch={batch} />, span: 'filled' },
      { key: 'reason', label: '核对依据', children: `${batch.operator} · ${batch.reason}`, span: 'filled' },
    ]} />
    {(batch.lines.some(line => line.changed) || batch.new_sources.length > 0) &&
      <Alert type="warning" showIcon title="结算后来源发生变化，请核对原单" />}
    <Table<BillingDetail['lines'][number]> size="small" rowKey={r => r.source.source_key} dataSource={batch.lines}
      pagination={false} scroll={{ x: 680 }} columns={[
        { title: '原始业务', render: (_, r) => <SourceLink row={r.source} /> },
        { title: '凭证编号', render: (_, r) => r.source.event_ids.map(id => '#' + id).join('、') || '—' },
        { title: '交付 / 退报', render: (_, r) => <Flex vertical>
          <span>原 {r.source.delivered ?? '—'} / {r.source.returned}</span>
          {r.changed && r.current && <span>现 {r.current.delivered ?? '—'} / {r.current.returned}</span>}
          {batch.category === 'chengdu' && <>
            <span>原已补 / 应补 {r.source.supplement_shipped} / {r.source.supplement}</span>
            {r.changed && r.current && <span>现已补 / 应补 {r.current.supplement_shipped} / {r.current.supplement}</span>}
          </>}
        </Flex> },
        { title: '原依据数量', render: (_, r) => r.source.quantity },
        { title: '本单分摊', dataIndex: 'quantity' },
        { title: '当前依据', render: (_, r) => r.changed
          ? <StatusPill tone="warning">{r.current?.blocked || (r.current ? `已变化 · ${r.current.quantity} 份` : '已失效')}</StatusPill>
          : r.current?.quantity },
      ]} />
    {batch.new_sources.map(row => <Alert key={row.source_key} type="warning"
      title={`期间新增来源 · ${row.quantity ?? '待核对'} 份`} description={<SourceLink row={row} />} />)}
  </Flex>;
}

type AmountFields = Omit<BillingRequest, 'scope' | 'lines'>;

function AmountInputs({ data, scope, onDone }: {
  data: BillingSources;
  scope: BillingScope;
  onDone: (id: number) => void;
}) {
  const { isAdmin } = useAuth();
  const { message } = App.useApp();
  const client = useQueryClient();
  const [form] = Form.useForm<AmountFields>();
  const [quantities, setQuantities] = useState<Record<string, number | null>>({});
  const [checked, setChecked] = useState(false);
  const full = scope.category === 'chengdu' || scope.category === 'guangzhou';
  const lines = data.rows.filter(r => !r.blocked && r.available != null).flatMap(r => {
    const quantity = r.source_key in quantities ? quantities[r.source_key] : r.available;
    return quantity == null || (quantity === 0 && r.available !== 0) ? [] : [{ source_key: r.source_key, quantity }];
  });
  const preview = useMutation({
    mutationFn: async (fields: AmountFields) => {
      const request = { scope, lines, ...fields, return_deduction_amount: fields.return_deduction_amount ?? '0' };
      return { request, checked: await previewBilling(request) };
    },
    onSuccess: () => setChecked(false),
  });
  const apply = useMutation({
    mutationFn: async () => applyBilling(preview.data!.request, preview.data!.checked.token),
    onSuccess: async result => {
      message.success('本批结算已登记');
      preview.reset();
      form.resetFields();
      setQuantities({});
      await invalidateSettlementDomain(client);
      onDone(result.id);
    },
  });
  const busy = preview.isPending || apply.isPending;
  const canApply = isAdmin && !data.settled_batch_id;
  const columns: TableColumnsType<BillingCandidate> = [
    { title: '刊期 / 凭证', render: (_, r) => <SourceLink row={r} /> },
    { title: '报数', dataIndex: 'reported', align: 'right' },
    { title: '实交', align: 'right', render: (_, r) => r.delivered ?? '—' },
    { title: '退报', dataIndex: 'returned', align: 'right' },
    ...(scope.category === 'chengdu' ? [{ title: '已补 / 应补', render: (_: unknown, r: BillingCandidate) =>
      `${r.supplement_shipped} / ${r.supplement}` }] : []),
    { title: '结算依据', align: 'right', render: (_, r) => r.quantity ?? '—' },
    { title: '已分摊', align: 'right', dataIndex: 'allocated' },
    { title: '本单份数', align: 'right', render: (_, r) => {
      if (r.blocked || r.available == null) return '—';
      if (full || !canApply) return r.available;
      return <InputNumber aria-label={`第${r.issue_number}期${r.sub_category}分摊份数`}
        min={Math.min(r.available, 0)} max={Math.max(r.available, 0)} precision={0}
        value={r.source_key in quantities ? quantities[r.source_key] : r.available}
        onChange={value => setQuantities(prev => ({ ...prev, [r.source_key]: value }))} />;
    } },
    { title: '核对', width: 165, render: (_, r) => <Flex vertical gap={2}>
      {r.blocked && <Typography.Text type="warning">{r.blocked}</Typography.Text>}
      {r.warnings.map(w => <Typography.Text key={w} type="secondary">{w}</Typography.Text>)}
      {r.batch_ids.map(id => <Link key={id} to={batchUrl(id)}>批次 #{id}</Link>)}
    </Flex> },
  ];

  const originalSelector = (fee: boolean) => {
    const options = data.existing.filter(r => r.direction === (fee ? 'payable' : 'receivable'));
    if (!options.length) return null;
    const label = (r: ExistingSettlement) =>
      `${r.system_no} · ${r.settlement_start_date ?? '日期待核对'} · ${entityLabel(r.entity_code)} · ${formatMoney(r.amount_due, '待核对')}`;
    return <Form.Item name={fee ? 'fee_settlement_id' : 'settlement_id'} label={fee ? '关联原上摊费单' : '关联原报款单'}>
      <Select allowClear placeholder="核对旧单后选择" options={options.map(r => ({ value: r.id, label: label(r) }))}
        onChange={id => {
          const s = options.find(row => row.id === id);
          if (fee) form.setFieldValue('fee_amount', s?.amount_due ?? undefined);
          else form.setFieldsValue({ external_no: s?.external_no ?? undefined, gross_amount: s?.gross_amount ?? s?.amount_due ?? undefined,
            return_deduction_amount: s?.return_deduction_amount ?? '0' });
        }} />
    </Form.Item>;
  };
  const info = preview.data?.checked;
  const request = preview.data?.request;
  const originalNumber = (id?: number) => data.existing.find(s => s.id === id)?.system_no || '新建';
  return <Flex vertical gap="middle">
    <Typography.Text strong>{data.period_start} 至 {data.period_end} · {data.partner_name} · 默认主体 {entityLabel(data.entity_code)}</Typography.Text>
    {data.settled_batch_id && <Alert type="info" showIcon title="该期间已结算"
      action={<Link to={batchUrl(data.settled_batch_id)}>查看批次 #{data.settled_batch_id}</Link>} />}
    {!full && canApply && <Typography.Text type="secondary">按本张结算单分摊份数，填 0 可跳过该项。跨期退报按业务日期归属，以负数列示。</Typography.Text>}
    <Table<BillingCandidate> size="small" dataSource={data.rows} columns={columns} rowKey="source_key"
      pagination={false} scroll={{ x: 850 }} locale={{ emptyText: <Empty description="本期间暂无渠道交付记录" /> }} />
    {canApply && data.rows.length > 0 && <Form<AmountFields> layout="vertical" form={form}
      disabled={busy || !!info} initialValues={{ return_deduction_amount: '0' }} onFinish={values => preview.mutate(values)}>
      {data.existing.length > 0 && <>
        <Alert type="warning" showIcon title="先核对已有结算单，已登记的单据可直接关联"
          description={<Space wrap>{data.existing.map(s => <Link key={s.id} to={settlementUrl(s.id)}>{s.system_no}</Link>)}</Space>} />
        {originalSelector(false)}{originalSelector(true)}
        <Form.Item name="confirmed_existing" valuePropName="checked"><Checkbox>已核对以上单据，新增部分与原单无重复</Checkbox></Form.Item>
      </>}
      <Row gutter={12}>
        <Col xs={24} md={8}><Form.Item name="external_no" label="外部单号"><Input maxLength={128} /></Form.Item></Col>
        <Col xs={24} md={8}><Form.Item name="gross_amount" label={scope.category === 'postal' ? '邮发净结算额（已扣发行费）' : '报款总额'}
          rules={[{ required: true, message: '请按原单填写金额' }]}>
          <InputNumber stringMode precision={2} min="0" style={{ width: '100%' }} suffix="元" />
        </Form.Item></Col>
        {(scope.category === 'retail' || scope.category === 'guangzhou') &&
          <Col xs={24} md={8}><Form.Item name="return_deduction_amount" label="结算单退报扣款">
            <InputNumber stringMode precision={2} min="0" style={{ width: '100%' }} suffix="元" />
          </Form.Item></Col>}
        {scope.category === 'guangzhou' && <Col xs={24} md={8}><Form.Item name="fee_amount" label="应付上摊服务费"
          rules={[{ required: true, message: '请单独核对服务费' }]}>
          <InputNumber stringMode precision={2} min="0" style={{ width: '100%' }} suffix="元" />
        </Form.Item></Col>}
      </Row>
      <Form.Item name="reason" label="单据依据及分摊说明" rules={[{ required: true, whitespace: true, message: '请填写核对依据' }]}>
        <Input.TextArea rows={2} maxLength={500} />
      </Form.Item>
      {data.rows.some(r => !r.demand_id && !r.blocked) && <Form.Item name="confirmed_legacy" valuePropName="checked">
        <Checkbox>已对照原始凭证，确认选中的历史报数属于本机构</Checkbox>
      </Form.Item>}
      {preview.isError && <Alert showIcon type="error" title={getApiErrorMessage(preview.error, '预览失败')} />}
      <Button type="primary" htmlType="submit" loading={preview.isPending} disabled={!lines.length}>预览结算</Button>
    </Form>}
    <Modal title="确认渠道结算" open={!!info} onCancel={() => { if (!busy) { preview.reset(); apply.reset(); } }}
      onOk={() => apply.mutate()} okButtonProps={{ disabled: !checked || busy }} okText="确认结算"
      cancelText="返回修改" confirmLoading={apply.isPending} width={780}>
      {info && request && <>
        <p>{info.partner_name} · {entityLabel(info.entity_code)} · {info.period_start} 至 {info.period_end}
          {info.contract_id && ` · 合同 #${info.contract_id}`}</p>
        <p>报款单 {originalNumber(request.settlement_id)} · 外部单号 {request.external_no || '—'}
          {scope.settlement_type && ` · ${SETTLEMENT_TYPE_LABELS[scope.settlement_type]}`}
          {info.fee_amount != null && ` · 上摊费单 ${originalNumber(request.fee_settlement_id)}`}</p>
        <p>{scope.category === 'postal' ? '邮发净额' : '报款总额'} {formatMoney(request.gross_amount)}
          {['retail', 'guangzhou'].includes(scope.category) && ` · 退报扣款 ${formatMoney(request.return_deduction_amount)}`}</p>
        <p>核对依据 · {request.reason}</p>
        <p>本单 {info.quantity} 份 · 应收 {formatMoney(info.amount_due)}{info.fee_amount != null && ` · 应付上摊费 ${formatMoney(info.fee_amount)}`}</p>
        <Table rowKey="source_key" dataSource={info.rows} size="small" pagination={false} scroll={{ x: 520, y: 310 }} columns={[
          { title: '来源', render: (_, r) => <SourceLink row={r} /> },
          { title: '实交', render: (_, r) => r.delivered ?? '—' }, { title: '退报', dataIndex: 'returned' },
          { title: '本单分摊', render: (_, r) => preview.data?.request.lines.find(l => l.source_key === r.source_key)?.quantity },
        ]} />
        <Checkbox checked={checked} onChange={e => setChecked(e.target.checked)}>已核对原单、金额、主体和逐期分摊</Checkbox>
      </>}
      {apply.isError && <Alert showIcon type="error" title={getApiErrorMessage(apply.error, '结算失败')} />}
    </Modal>
  </Flex>;
}

function PeriodCheck({ onDone }: { onDone: (id: number) => void }) {
  const [params] = useSearchParams();
  const initialPeriod = params.get('period');
  const [period, setPeriod] = useState(() => dayjs(initialPeriod && dayjs(initialPeriod).isValid() ? initialPeriod : undefined));
  const [selected, setSelected] = useState<string>();
  const [mode, setMode] = useState<SettlementType>();
  const [contractId, setContractId] = useState<number>();
  const [entityCode, setEntityCode] = useState<EntityCode>();
  const partners = useQuery({ queryKey: [...key, 'partners'], queryFn: getBillingPartners });
  const matching = partners.data?.filter(p => p.category === params.get('category'));
  const partner = selected
    ? partners.data?.find(p => partnerKey(p) === selected)
    : matching?.length === 1 ? matching[0] : undefined;
  const contractParams = { partner_id: partner?.partner_id };
  const contracts = useQuery({ queryKey: contractQueryKeys.list(contractParams), enabled: !!partner,
    queryFn: async () => (await listContracts(contractParams)).data });
  const scope: BillingScope | null = partner && (partner.category !== 'retail' || mode)
    ? { partner_id: partner.partner_id, category: partner.category, period: period.startOf('month').format('YYYY-MM-DD'),
      settlement_type: mode, contract_id: contractId, entity_code: entityCode }
    : null;
  const query = useQuery({ queryKey: [...key, 'sources', scope], enabled: !!scope,
    queryFn: () => getBillingSources(scope!) });
  if (partners.isError) return <QueryError {...partners} />;
  if (partners.isPending) return <Spin />;
  if (!partners.data.length) return <Empty description="请先维护机构渠道档案或确认渠道需求" />;
  return <Card size="small" title="核对本期结算">
    <Flex vertical gap="middle">
      <Flex wrap gap="small">
        <Select aria-label="结算机构" placeholder="选择机构" style={{ minWidth: 220, maxWidth: '100%' }}
          value={partner && partnerKey(partner)} onChange={value => {
            setSelected(value); setMode(undefined); setContractId(undefined); setEntityCode(undefined);
          }} options={partners.data.map(p => ({ value: partnerKey(p), label: `${categoryLabel(p.category)} · ${p.name}` }))} />
        <DatePicker aria-label="结算所在月份" picker="month" value={period} allowClear={false}
          onChange={value => { if (value) setPeriod(value); }} />
        {partner?.category === 'retail' && <Select aria-label="销售模式" value={mode} placeholder="选择销售模式"
          style={{ minWidth: 135 }} options={SETTLEMENT_TYPE_OPTIONS} onChange={setMode} />}
        {partner && <Select aria-label="关联合同" allowClear style={{ minWidth: 155, maxWidth: '100%' }}
          loading={contracts.isFetching} disabled={contracts.isError}
          placeholder="关联合同（可选）" value={contractId} onChange={setContractId}
          options={contracts.data?.filter(c => c.status !== 'void').map(c => ({ value: c.id, label: c.contract_no || c.title }))} />}
        {partner && <Select aria-label="我方主体" allowClear style={{ minWidth: 190, maxWidth: '100%' }}
          placeholder="依合同或机构归属" value={entityCode} onChange={setEntityCode} options={entityOptions} />}
      </Flex>
      {contracts.isError && <QueryError {...contracts} />}
      {scope && (query.isError ? <QueryError {...query} /> : query.isPending ? <Spin /> :
        <AmountInputs key={JSON.stringify(scope)} data={query.data} scope={scope} onDone={onDone} />)}
    </Flex>
  </Card>;
}

export default function ChannelBilling() {
  const [params, setParams] = useSearchParams();
  const [page, setPage] = useState(1);
  const pageSize = 15;
  const batchId = Number(params.get('batch_id'));
  const history = useQuery({ queryKey: [...key, 'history', page], queryFn: () => getBillingHistory((page - 1) * pageSize, pageSize) });
  const setBatch = (id?: number) => {
    const next = new URLSearchParams(params);
    if (id) next.set('batch_id', String(id));
    else next.delete('batch_id');
    setParams(next);
  };
  return <Flex vertical gap="middle">
    <PeriodCheck onDone={id => { setPage(1); setBatch(id); }} />
    <Card size="small" title="已核对批次">
      {history.isError ? <QueryError {...history} /> :
        <Table<BillingSummary> rowKey="id" size="small" loading={history.isPending} dataSource={history.data?.items ?? []}
          scroll={{ x: 970 }} pagination={{ current: page, pageSize, total: history.data?.total, showSizeChanger: false, onChange: setPage }}
          locale={{ emptyText: '暂无结算批次' }} columns={[
            { title: '批次', render: (_, b) => <Link to={batchUrl(b.id)}>#{b.id} 查看来源</Link> },
            { title: '机构', render: (_, b) => <Flex vertical>{b.partner_name}
              {b.settlement_type && <Typography.Text type="secondary">{SETTLEMENT_TYPE_LABELS[b.settlement_type]}</Typography.Text>}
            </Flex> },
            { title: '主体', render: (_, b) => entityLabel(b.entity_code) },
            { title: '期间', render: (_, b) => `${b.period_start} 至 ${b.period_end}` },
            { title: '结算份数', align: 'right', dataIndex: 'quantity' },
            { title: '单据与金额', render: (_, b) => <SettlementLinks batch={b} /> },
          ]} />}
    </Card>
    <Drawer rootClassName="app-drawer-root" open={batchId > 0} size={900} destroyOnHidden onClose={() => setBatch()}
      footer={<Flex justify="end"><Button onClick={() => setBatch()}>关闭</Button></Flex>}
      title={<DrawerTitle icon={<AuditOutlined />} title={`渠道结算来源 #${batchId}`} />}>
      {batchId > 0 && <BatchTrace batchId={batchId} />}
    </Drawer>
  </Flex>;
}
