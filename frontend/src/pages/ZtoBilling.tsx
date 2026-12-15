import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { DownloadOutlined, ReloadOutlined, UploadOutlined } from '@ant-design/icons';
import {
  Alert, App, Button, Checkbox, Col, DatePicker, Descriptions, Empty, Flex, Form, Input,
  Modal, Radio, Row, Select, Space, Spin, Table, Typography, Upload,
} from 'antd';
import type { TableColumnsType, UploadFile } from 'antd';
import dayjs from 'dayjs';
import { Link, useSearchParams } from 'react-router-dom';
import { getApiErrorMessage } from '../api/errorMessage';
import { appQueryKeys, invalidateZtoBillingDomain } from '../api/invalidation';
import {
  confirmZtoBill, downloadZtoBill, getZtoMonth, getZtoWeight, refreshZtoBill,
  reviewZtoLine, saveZtoWeight, uploadZtoBill,
} from '../api/ztoBilling';
import type {
  ZtoBatch, ZtoConfirmation, ZtoCost, ZtoFilters, ZtoIssue, ZtoLine, ZtoMonth,
  ZtoPublication, ZtoReview, ZtoStatus, ZtoWeight,
} from '../api/ztoBilling';
import { MetricCard, StatusPill } from '../components/UiPrimitives';
import { useAuth } from '../contexts/AuthContext';
import { entityLabel, formatMoney } from '../utils/displayDictionary';
import { MAX_ATTACHMENT_BYTES } from '../utils/financeAttachments';
import { publicationLabel } from './orderUtils';
import './FinanceManagement.css';

const { Text } = Typography;
const publications: ZtoPublication[] = ['cbj', 'bs'];
const labels: Record<ZtoCost, string> = {
  cbj: publicationLabel('cbj'), bs: publicationLabel('business_school'), mixed: '混寄',
};
const publicationOptions = publications.map(value => ({ value, label: labels[value] }));
const costOptions = [...publicationOptions, { value: 'mixed', label: labels.mixed }];
const decisions = { accept: '认可原值', adjust: '调整金额', deduct: '扣减运费' };
const statuses = { pending: '待核实', reviewed: '已核实', normal: '正常' };
const billKinds = { freight: '运费', special: '特殊送货', return: '退回到付', other: '其他费用', deduction: '账单扣减' };
const responsibilities = { zto: '中通责任免运费 / 应扣减运费', non_zto: '非中通责任', mixed: '混合责任，核对减免' };
const money = (amount: string | null | undefined) => formatMoney(amount, '—');
const grams = (amount: string | null | undefined) => amount == null ? '—' : `${amount} 克`;
const issueLabel = (item: ZtoIssue) => `${labels[item.publication]} · ${item.issue_no || '期号待核'}`;
const settlementUrl = (id: number) => `/finance?tab=settlements&settlement_id=${id}`;
const reasonRules = [{ required: true, whitespace: true, message: '请填写实际核对依据' }];
const decimalPattern = /^-?\d+(?:\.\d{1,2})?$/;

function dispatchDate(line: ZtoLine) {
  if (line.shipped_date) return `实发 ${line.shipped_date}`;
  if (!line.source?.shipped_date) return '实发日期待核';
  const origin = line.source.date_from_heading ? '账单分段' : '账单日期';
  return `${origin} ${line.source.shipped_date}`;
}

function ErrorNotice({ error, retry }: { error: unknown; retry?: () => void }) {
  if (!error) return null;
  return <Alert type="error" showIcon title={getApiErrorMessage(error, '中通账单操作失败，请重试')}
    action={retry && <Button onClick={retry}>重试</Button>} />;
}

function useSave<T>(save: (values: T) => Promise<ZtoBatch | ZtoWeight>, success: string, done: () => void) {
  const client = useQueryClient();
  const { message } = App.useApp();
  return useMutation({
    mutationFn: save,
    onSuccess: async () => {
      await invalidateZtoBillingDomain(client);
      message.success(success);
      done();
    },
  });
}

interface DialogProps {
  close: () => void;
  done: () => void;
}

interface UploadFields {
  partner_id: number;
  reason?: string;
  files: UploadFile[];
}

function BillUpload({ data, month, close, done }: DialogProps & { data: ZtoMonth; month: string }) {
  const { batch, partners } = data;
  const [form] = Form.useForm<UploadFields>();
  const save = useSave(
    (fields: UploadFields) => uploadZtoBill(month, {
      partner_id: fields.partner_id, version: batch?.version ?? 0, reason: fields.reason?.trim(),
      files: fields.files.map(item => item.originFileObj!),
    }),
    '已生成核对预览', done,
  );
  return <Modal open title={`${month} · ${batch ? '替换' : '上传'}中通账单`} onCancel={close}
    okText={batch ? '替换并预览' : '上传并预览'} onOk={() => form.submit()} confirmLoading={save.isPending}
    cancelButtonProps={{ disabled: save.isPending }} closable={!save.isPending} keyboard={!save.isPending} mask={{ closable: false }}>
    <Form form={form} layout="vertical" disabled={save.isPending} onFinish={fields => save.mutate(fields)}
      initialValues={{ partner_id: batch?.partner_id ?? (partners.length === 1 ? partners[0].id : undefined) }}>
      {batch && <Alert type="warning" showIcon title="替换将归档本月旧稿，并清空当前核实结果。请重新上传本月全部原件。" />}
      <Form.Item name="partner_id" label="中通合作机构" rules={[{ required: true, message: '请选择合作机构' }]}>
        <Select options={partners.map(p => ({ value: p.id, label: p.name }))} />
      </Form.Item>
      <Form.Item name="files" label="中通原始账单" valuePropName="fileList"
        getValueFromEvent={event => event.fileList} extra="一次选择 1 至 2 份 .xlsx，每份不超过 20 MB，可将两刊放在同一文件中。"
        rules={[{ required: true, message: '请选择账单文件' }, {
          validator: async (_, files?: UploadFile[]) => {
            if (files && files.length > 2) throw new Error('最多上传 2 份账单，请移除多余文件');
            if (files?.some(file => !/\.xlsx$/i.test(file.name))) throw new Error('请使用 .xlsx 格式');
            if (files?.some(file => !file.size || file.size > MAX_ATTACHMENT_BYTES)) throw new Error('请核对文件是否为空或超过 20 MB');
          },
        }]}>
        <Upload multiple accept=".xlsx" beforeUpload={() => false}>
          <Button icon={<UploadOutlined aria-hidden />}>选择 Excel</Button>
        </Upload>
      </Form.Item>
      {batch && <Form.Item name="reason" label="替换原因" rules={reasonRules}>
        <Input.TextArea maxLength={500} rows={2} showCount />
      </Form.Item>}
      <ErrorNotice error={save.error} />
    </Form>
  </Modal>;
}

function Weights({ month, weights, close, done }: DialogProps & { month: string; weights: ZtoWeight[] }) {
  const { isAdmin } = useAuth();
  const [selected, setSelected] = useState<ZtoWeight>();
  const lookup = useMutation({
    mutationFn: async (issue: ZtoIssue) => {
      const params = { publication: issue.publication, issue_no: issue.issue_no.trim() };
      return await getZtoWeight(month, params) ?? { ...params, version: 0, unit_weight_g: null };
    },
    onSuccess: weight => setSelected(weight),
  });
  const save = useSave(
    (weight: ZtoWeight) => saveZtoWeight(month, weight),
    '单份克重已保存，请在受影响的草稿中刷新复算', done,
  );
  const busy = lookup.isPending || save.isPending;
  const select = (weight?: ZtoWeight) => {
    lookup.reset();
    save.reset();
    setSelected(weight);
  };
  return <Modal open title="每期单份克重" width={720} footer={null} onCancel={close}
    closable={!busy} mask={{ closable: !busy }} keyboard={!busy}>
    <Flex vertical gap="middle">
      <Text type="secondary">按刊期维护，跨月共用。修改后需刷新复算相关草稿，已确认账单保留原始快照。</Text>
      {selected ? <>
        <Text strong>{issueLabel(selected)} · {selected.version ? `当前 ${grams(selected.unit_weight_g)}` : '尚未录入'}</Text>
        {isAdmin && <Form layout="vertical" disabled={busy} initialValues={{ weight: selected.unit_weight_g }}
          onFinish={({ weight }) => save.mutate({ ...selected, unit_weight_g: weight })}>
          <Form.Item name="weight" label="单份克重（克）" rules={[{
            validator: async (_, value) => {
              if (!decimalPattern.test(value) || Number(value) <= 0) throw new Error('请填正数，最多两位小数');
            },
          }]}>
            <Input inputMode="decimal" />
          </Form.Item>
          <Button htmlType="submit" type="primary" loading={save.isPending}>保存克重</Button>
        </Form>}
        <ErrorNotice error={save.error} />
        <Button onClick={() => select()} disabled={busy}>返回期号列表</Button>
      </> : <>
        <Form layout="inline" initialValues={{ publication: 'cbj' }} disabled={busy}
          onFinish={(issue: ZtoIssue) => lookup.mutate(issue)}>
          <Form.Item name="publication" label="刊物">
            <Select options={publicationOptions} className="finance-filter-status" />
          </Form.Item>
          <Form.Item name="issue_no" label="期号" rules={[{ required: true, whitespace: true, message: '请填期号' }]}>
            <Input placeholder="如 2638、2026-02~03" maxLength={32} />
          </Form.Item>
          <Button htmlType="submit" loading={lookup.isPending}>{isAdmin ? '查询或新增' : '查询'}</Button>
        </Form>
        <ErrorNotice error={lookup.error} />
        <Table<ZtoWeight> size="small" className="finance-data-table" rowKey={issueLabel}
          dataSource={weights} pagination={{ pageSize: 8, showSizeChanger: false }}
          locale={{ emptyText: '本月及近期暂无克重记录' }} columns={[
            { title: '刊物 / 期号', render: (_, item) => issueLabel(item) },
            { title: '单份克重', render: (_, item) => item.unit_weight_g ? grams(item.unit_weight_g) : '待录入' },
            ...(isAdmin ? [{ title: '操作', render: (_: unknown, item: ZtoWeight) => (
              <Button size="small" disabled={busy} onClick={() => select(item)}>{item.version ? '修改克重' : '录入克重'}</Button>
            ) }] : []),
          ]} />
      </>}
    </Flex>
  </Modal>;
}

function LineEvidence({ line }: { line: ZtoLine }) {
  const { source, review, responsibility } = line;
  return <Flex vertical gap="small">
    {line.flags.length > 0 && <Alert showIcon type={review ? 'info' : 'warning'} title={line.flags.join(' · ')} />}
    <Descriptions bordered size="small" column={{ xs: 1, md: 2 }} items={[
      { key: 'source', label: '账单位置', children: source
        ? `文件 ${source.file_index + 1} · ${source.sheet} 第 ${source.row} 行 · ${billKinds[source.kind]}` : '账单缺行' },
      { key: 'invoice', label: '账单刊物', children: source ? labels[source.publication] : '待核实' },
      { key: 'bill', label: '原账单', children: source
        ? <Flex vertical>
          <span>{source.shipped_date || '日期缺失'}{source.date_from_heading && '（分段表头）'} · {source.province || '省份缺失'}</span>
          <span>{source.issue_no || '期号缺失'} · {source.quantity ?? '—'} 份 · {grams(source.weight_g)}</span>
          {source.publication_hint && <span>刊物提示 · {labels[source.publication_hint]}</span>}
          {source.billing_warning && <Text type="warning">{source.billing_warning}</Text>}
        </Flex> : '—' },
      { key: 'package', label: '实际包裹', children: <Flex vertical>
        <span>{line.shipped_date || '实发日期待核'} · {line.province || '省份待核'} · {grams(line.expected_weight_g)}</span>
        {line.contents.map((item, i) => <span key={i}>{issueLabel(item)} · {item.quantity} 份 × {grams(item.unit_weight_g)}</span>)}
      </Flex> },
      { key: 'price', label: '计费规则', children: line.tariff || '待核实' },
      { key: 'liability', label: '补发责任', children: responsibility ? responsibilities[responsibility] : '—' },
      { key: 'before', label: '原值 / 复算', children: `${money(source?.amount)} / ${money(line.calculated_amount)}` },
      { key: 'delta', label: '原值减复算', children: money(line.difference) },
      { key: 'net', label: '应扣 / 刊重估算', children: `${money(line.exempt_amount)} / ${money(line.expected_amount)}` },
      { key: 'paid', label: '确认金额', children: money(line.final_amount) },
      { key: 'links', label: '业务来源', span: 'filled', children: <Space wrap>
        {line.package_id && <span>{line.carrier}包裹 #{line.package_id}</span>}
        {line.detail_ids.map(id => line.detail_issues[id]
          ? <Link key={id} to={`/logistics/issues/${line.detail_issues[id]}?section=actual&detailId=${id}`}>发货 #{id}</Link>
          : <span key={id}>发货 #{id}</span>)}
        {line.order_ids.map(id => <Link key={id} to={`/orders/${id}`}>订单 #{id}</Link>)}
        {!line.package_id && !line.detail_ids.length && !line.order_ids.length && '暂无关联发货'}
      </Space> },
    ]} />
    {review && <Alert type="info" title={`${decisions[review.decision]} · ${money(review.amount)} · ${labels[review.publication]}开票 · ${labels[review.cost_publication]}成本`}
      description={`${review.reason}（${review.reviewer} · ${dayjs(review.reviewed_at).format('YYYY-MM-DD HH:mm')}）`} />}
  </Flex>;
}

function ReviewLine({ batch, line, close, done }: DialogProps & { batch: ZtoBatch; line: ZtoLine }) {
  const { isAdmin } = useAuth();
  const editable = isAdmin && batch.status === 'draft';
  const [form] = Form.useForm<ZtoReview>();
  const decision = Form.useWatch('decision', form);
  const { source, review } = line;
  const original = source ? Number(source.amount) : null;
  const otherMonth = (!source || source.kind === 'freight') && !!line.shipped_date && !line.shipped_date.startsWith(batch.month);
  const save = useSave(
    (values: ZtoReview) => reviewZtoLine(batch.month, line.id, {
      ...values, version: batch.version, reason: values.reason.trim(),
      amount: values.decision === 'accept' && source ? source.amount : values.amount,
    }),
    '已保存核实结果', done,
  );
  const validateAmount = async (_: unknown, value: string) => {
    if (!decimalPattern.test(value)) throw new Error('请填写核实后的应付金额，最多两位小数');
    const amount = Number(value);
    if (original != null && original < 0) {
      if (amount < original || amount > 0) throw new Error('负数扣减行只能在原金额与零之间调整');
    } else if (amount < 0) throw new Error('确认金额不能为负数');
    if (decision === 'deduct' && (original == null || amount >= original)) throw new Error('扣后金额应低于原值');
    if (otherMonth && amount > 0) throw new Error('实际发货不在本月，本月运费应核实为零');
  };
  return <Modal open width={880} title={`${editable ? '核实运费' : '运费明细'} · ${line.tracking_no || '缺运单号'}`}
    onCancel={close} onOk={() => form.submit()} okText="保存核实" confirmLoading={save.isPending}
    cancelButtonProps={{ disabled: save.isPending }} closable={!save.isPending} keyboard={!save.isPending} mask={{ closable: false }}
    footer={editable ? undefined : null}>
    <LineEvidence line={line} />
    {editable && <Form<ZtoReview> layout="vertical" form={form} disabled={save.isPending}
      initialValues={{
        decision: review?.decision, amount: review?.amount,
        publication: source?.publication ?? review?.publication,
        cost_publication: review?.cost_publication ?? line.cost_publication, reason: review?.reason,
      }}
      onFinish={values => save.mutate(values)}>
      <Row gutter={12}>
        <Col xs={24} sm={14}>
          <Form.Item label="核实结论" name="decision" rules={[{ required: true, message: '请选择核实结论' }]}>
            <Radio.Group onChange={() => form.setFieldValue('amount', undefined)}>
              <Radio value="accept" disabled={!source || (otherMonth && Number(original) > 0) || save.isPending}>{decisions.accept}</Radio>
              <Radio value="adjust">{decisions.adjust}</Radio>
              <Radio value="deduct" disabled={original == null || original <= 0 || save.isPending}>{decisions.deduct}</Radio>
            </Radio.Group>
          </Form.Item>
        </Col>
        <Col xs={24} sm={10}>
          {decision === 'accept' ? <Form.Item label="确认金额">{money(source?.amount)}</Form.Item>
            : <Form.Item label={decision === 'deduct' ? '扣后应付金额（元）' : '确认金额（元）'}
              name="amount" rules={[{ validator: validateAmount }]} required>
              <Input inputMode="decimal" />
            </Form.Item>}
        </Col>
        <Col xs={24} sm={12}>
          <Form.Item label="开票刊物" name="publication" rules={[{ required: true, message: '请核实开票刊物' }]}>
            <Select options={publicationOptions} disabled={!!source || save.isPending} />
          </Form.Item>
        </Col>
        <Col xs={24} sm={12}>
          <Form.Item label="成本归属" name="cost_publication" rules={[{ required: true, message: '请选择成本归属' }]}>
            <Select options={costOptions} disabled={line.cost_publication === 'mixed' || save.isPending} />
          </Form.Item>
        </Col>
      </Row>
      <Form.Item label="与中通核实的依据" name="reason" rules={reasonRules}>
        <Input.TextArea rows={2} maxLength={500} showCount />
      </Form.Item>
      <ErrorNotice error={save.error} />
    </Form>}
  </Modal>;
}

function MonthWarnings({ batch }: { batch: ZtoBatch }) {
  if (batch.warnings.length === 0) return null;
  return <Alert type={batch.warning_reason ? 'info' : 'warning'} showIcon
    title={batch.warnings.join(' · ')} description={batch.warning_reason && `核实说明 · ${batch.warning_reason}`} />;
}

function ConfirmMonth({ batch, existing, close, done }: DialogProps & { batch: ZtoBatch; existing: ZtoMonth['existing'] }) {
  const [form] = Form.useForm<ZtoConfirmation>();
  const [matched, setMatched] = useState<Partial<Record<ZtoPublication, number>>>({});
  const allSelected = existing.every(item => Object.values(matched).includes(item.id));
  const save = useSave((fields: ZtoConfirmation) => confirmZtoBill(batch.month, {
    version: batch.version, cbj_settlement_id: matched.cbj, bs_settlement_id: matched.bs,
    warning_reason: fields.warning_reason?.trim(),
  }), '本月结算已确认', done);
  return <Modal open title={`${batch.month} · 确认中通月结`} width={660} onCancel={close}
    okText="确认月结" onOk={() => form.submit()} okButtonProps={{ disabled: !allSelected }}
    confirmLoading={save.isPending} cancelButtonProps={{ disabled: save.isPending }}
    closable={!save.isPending} keyboard={!save.isPending} mask={{ closable: false }}>
    <Form form={form} layout="vertical" disabled={save.isPending} onFinish={values => save.mutate(values)}>
      <Flex vertical gap="small">
        <Text strong>{batch.partner_name} · {entityLabel('press')}应付 {money(batch.final_amount)}</Text>
        <Text>确认后将锁定本月核对结果，按开票刊物关联已有应付或新建结算单。</Text>
        {existing.length > 0 && <Alert type={allSelected ? 'success' : 'warning'} showIcon
          title="请逐一关联报社本月的同额应付。若无法匹配，请打开原单核对结算期间、主体和金额。"
          description={<Space wrap>{existing.map(item => <Link key={item.id} to={settlementUrl(item.id)}>
            {item.system_no} · {money(item.amount_due)}
          </Link>)}</Space>} />}
        {publications.map(pub => {
          const amount = batch[`${pub}_amount`];
          const otherId = matched[pub === 'cbj' ? 'bs' : 'cbj'];
          const options = existing.filter(item => item.amount_due !== null && Number(item.amount_due) === Number(amount))
            .map(item => ({ value: item.id, label: item.system_no, disabled: item.id === otherId }));
          return <Flex key={pub} justify="space-between" align="center" wrap gap={8}>
            <Text>{labels[pub]} · {money(amount)}</Text>
            {Number(amount) === 0 ? <Text type="secondary">零元无需建单</Text>
              : options.length > 0
                ? <Select className="finance-filter-partner" aria-label={`${labels[pub]}原应付`} allowClear
                  value={matched[pub]} placeholder="新建或匹配原单" options={options}
                  onChange={id => setMatched(prev => ({ ...prev, [pub]: id }))} />
                : <Text>新建应付</Text>}
          </Flex>;
        })}
        <MonthWarnings batch={batch} />
        {batch.warnings.length > 0 && <>
          <Form.Item name="checked" valuePropName="checked" rules={[{
            validator: async (_, checked) => { if (!checked) throw new Error('请先与中通核实账单月份'); },
          }]}>
            <Checkbox>已与中通核实账单月份</Checkbox>
          </Form.Item>
          <Form.Item name="warning_reason" label="月份核实说明" rules={reasonRules}>
            <Input.TextArea rows={2} maxLength={500} showCount />
          </Form.Item>
        </>}
        <ErrorNotice error={save.error} />
      </Flex>
    </Form>
  </Modal>;
}

function Recalculate({ batch, close, done }: DialogProps & { batch: ZtoBatch }) {
  const save = useSave(() => refreshZtoBill(batch.month, batch.version), '已按最新实发和期刊克重复算', done);
  return <Modal open title={`${batch.month} · 刷新复算`} onCancel={close} okText="确认复算"
    onOk={() => save.mutate(undefined)} confirmLoading={save.isPending}
    cancelButtonProps={{ disabled: save.isPending }} closable={!save.isPending} keyboard={!save.isPending} mask={{ closable: false }}>
    <Typography.Paragraph>
      将用本月原账单重新匹配实发包裹，按最新刊重和运费规则复算。已核实记录仅在核对依据完全一致时保留。
    </Typography.Paragraph>
    <ErrorNotice error={save.error} />
  </Modal>;
}

function BatchFigures({ batch }: { batch: ZtoBatch }) {
  return <Flex vertical gap="small">
    <Row gutter={[12, 12]}>
      <Col xs={24} sm={12} lg={6}>
        <MetricCard label="中通账单原值" value={money(batch.original_amount)} note={`本月共 ${batch.total} 行`} />
      </Col>
      <Col xs={24} sm={12} lg={6}>
        <MetricCard label="按账单重量复算" value={money(batch.calculated_amount)}
          note={`刊重估算 ${money(batch.expected_amount)} · 仅统计可算项`} />
      </Col>
      <Col xs={24} sm={12} lg={6}>
        <MetricCard label="中通责任应扣运费" tone="warning" value={money(batch.exempt_amount)}
          note="同运单已扣金额只抵扣一次" />
      </Col>
      <Col xs={24} sm={12} lg={6}>
        <MetricCard label={batch.pending ? '当前应付小计' : '核实后应付'} value={money(batch.final_amount)}
          tone={batch.pending ? 'warning' : 'success'}
          note={batch.pending ? `待核实 ${batch.pending} 行，暂未计入` : `${entityLabel('press')} · ${batch.partner_name}`} />
      </Col>
    </Row>
    <Descriptions size="small" bordered column={{ xs: 1, md: 2 }} items={[
      ...publications.map(pub => {
        const settlement = batch[`${pub}_settlement_id`];
        return {
          key: pub, label: `${labels[pub]}应付`,
          children: <Space wrap>
            <Text strong>{money(batch[`${pub}_amount`])}</Text>
            {settlement && <Link to={settlementUrl(settlement)}>结算单 #{settlement}</Link>}
          </Space>,
        };
      }),
      { key: 'cost', label: '成本归属', span: 'filled', children: <Space wrap size="large">
        <span>{labels.cbj} {money(batch.cbj_cost)}</span>
        <span>{labels.bs} {money(batch.bs_cost)}</span>
        <span>混寄 {money(batch.mixed_cost)}</span>
      </Space> },
    ]} />
    <MonthWarnings batch={batch} />
  </Flex>;
}

function lineColumns(editable: boolean, open: (line: ZtoLine) => void): TableColumnsType<ZtoLine> {
  return [
    {
      title: '运单 / 来源', width: 211,
      render: (_, line) => <Flex vertical>
        <Text strong>{line.tracking_no || '缺运单号'}</Text>
        <Text type="secondary">{line.source
          ? `文件 ${line.source.file_index + 1} · ${line.source.sheet} 第 ${line.source.row} 行` : '实发未匹配到账单'}</Text>
        <Text type="secondary">{dispatchDate(line)} {line.province || line.source?.province}</Text>
      </Flex>,
    },
    {
      title: '开票 / 成本', width: 152,
      render: (_, line) => {
        const pub = line.review?.publication ?? line.source?.publication;
        const cost = line.review?.cost_publication ?? line.cost_publication;
        return <Flex vertical>
          <span>{pub ? labels[pub] : '待核实'}</span>
          <Text type="secondary">成本 · {cost ? labels[cost] : '待核实'}</Text>
        </Flex>;
      },
    },
    {
      title: '账单重 / 预计重', width: 115, align: 'right',
      render: (_, line) => <Flex vertical>
        <span>{grams(line.source?.weight_g)}</span>
        <Text type="secondary">{grams(line.expected_weight_g)}</Text>
      </Flex>,
    },
    {
      title: '原值 / 复算', width: 101, align: 'right',
      render: (_, line) => <Flex vertical>
        <span>{money(line.source?.amount)}</span>
        <Text type="secondary">{money(line.calculated_amount)}</Text>
      </Flex>,
    },
    {
      title: '差额 / 应扣', width: 101, align: 'right',
      render: (_, line) => <Flex vertical>
        <Text type={Number(line.difference) ? 'warning' : undefined}>{money(line.difference)}</Text>
        <Text type="secondary">{money(line.exempt_amount)}</Text>
      </Flex>,
    },
    { title: '确认金额', width: 102, align: 'right', render: (_, line) => <Text strong>{money(line.final_amount)}</Text> },
    {
      title: '核对结果', width: 236,
      render: (_, line) => <Flex vertical align="start" gap={4}>
        <StatusPill tone={line.status === 'pending' ? 'warning' : 'success'}>{statuses[line.status]}</StatusPill>
        {line.flags.length > 0 && <Text>{line.flags.join(' · ')}</Text>}
        {line.review && <Text type="secondary">{decisions[line.review.decision]} · {line.review.reason}</Text>}
      </Flex>,
    },
    { title: '操作', width: 86, fixed: 'right', render: (_, line) => (
      <Button size="small" onClick={() => open(line)}>
        {editable && line.status === 'pending' ? '核实' : '明细'}
      </Button>
    ) },
  ];
}

type Dialog =
  | { kind: 'upload' | 'weights'; data: ZtoMonth }
  | { kind: 'refresh'; batch: ZtoBatch }
  | { kind: 'confirm'; batch: ZtoBatch; existing: ZtoMonth['existing'] }
  | { kind: 'line'; batch: ZtoBatch; line: ZtoLine };

function MonthlyBilling({ month, onMonth }: { month: string; onMonth: (month: string) => void }) {
  const { isAdmin } = useAuth();
  const [filters, setFilters] = useState<ZtoFilters>({ status: 'all' });
  const [page, setPage] = useState(1);
  const [search, setSearch] = useState('');
  // 核实弹窗携带打开时看到的批次版本，后台刷新不能替换操作者已核对的依据。
  const [dialog, open] = useState<Dialog>();
  const [weightChanged, setWeightChanged] = useState(false);
  const params = { ...filters, page, page_size: 30 };
  const query = useQuery({
    queryKey: [...appQueryKeys.ztoBilling, month, params],
    queryFn: () => getZtoMonth(month, params),
  });
  const download = useMutation({
    mutationFn: (target: ZtoFilters | { name: string; index: number }) => downloadZtoBill(month, target),
  });
  const data = query.data;
  const batch = data?.batch;
  const editable = isAdmin && batch?.status === 'draft';
  const changeFilters = (patch: Partial<ZtoFilters>) => {
    setPage(1);
    setFilters(current => ({ ...current, ...patch }));
  };
  const reset = () => {
    setSearch('');
    setFilters({ status: 'all' });
    setPage(1);
  };
  const close = () => open(undefined);
  const done = () => {
    if (dialog?.kind === 'weights') setWeightChanged(true);
    if (dialog?.kind === 'upload' || dialog?.kind === 'refresh') {
      setWeightChanged(false);
      reset();
    }
    if (dialog?.kind === 'line' && filters.status === 'pending' && data?.rows.length === 1 && page > 1) {
      setPage(page - 1);
    }
    close();
  };
  const totals = batch && {
    normal: batch.total - batch.reviewed - batch.pending, reviewed: batch.reviewed, pending: batch.pending,
  };
  return <Flex vertical gap="middle">
    <Flex justify="space-between" align="center" wrap gap={10}>
      <Space wrap>
        <Text strong>实际发货月</Text>
        <DatePicker picker="month" aria-label="实际发货月" value={dayjs(month + '-01')} allowClear={false}
          onChange={date => date && onMonth(date.format('YYYY-MM'))} />
        <Button icon={<ReloadOutlined aria-hidden />} loading={query.isFetching} onClick={() => void query.refetch()}>刷新</Button>
        {batch && <StatusPill tone={batch.status === 'draft' ? 'info' : 'success'}>
          {batch.status === 'draft' ? '核对草稿' : '已确认月结'}
        </StatusPill>}
      </Space>
      {data && !query.isError && <Space wrap>
        <Button onClick={() => open({ kind: 'weights', data })}>每期单份克重</Button>
        {batch && <Button icon={<DownloadOutlined aria-hidden />} loading={download.isPending}
          onClick={() => download.mutate(filters)}>导出脱敏核对表</Button>}
        {isAdmin && (!batch || editable) && <Button icon={<UploadOutlined aria-hidden />} type={batch ? 'default' : 'primary'}
          disabled={!data.partners.length} onClick={() => open({ kind: 'upload', data })}>
          {batch ? '替换账单' : '上传中通账单'}
        </Button>}
        {editable && <Button onClick={() => open({ kind: 'refresh', batch })}>刷新复算</Button>}
        {editable && <Button type="primary" disabled={batch.pending > 0 || batch.total === 0}
          onClick={() => open({ kind: 'confirm', batch, existing: data.existing })}>确认月结</Button>}
      </Space>}
    </Flex>
    <ErrorNotice error={download.error} />
    {query.isError ? <ErrorNotice error={query.error} retry={() => void query.refetch()} />
      : !data ? <Spin aria-label="加载中通账单" />
        : !batch ? <Empty description={!data.partners.length && isAdmin
          ? '请先在合作机构中维护中通物流机构' : `${month} 暂无中通账单`} />
          : <>
            <Flex gap={10} wrap align="center">
              <Text>{batch.partner_name}</Text>
              {isAdmin && batch.files.map((name, index) => <Button key={index} size="small" type="link"
                title={name} disabled={download.isPending} onClick={() => download.mutate({ name, index })}>
                下载原件 {index + 1} · {name.length > 20 ? `${name.slice(0, 15)}…xlsx` : name}
              </Button>)}
              {batch.confirmed_at && <Text type="secondary">确认于 {dayjs(batch.confirmed_at).format('YYYY-MM-DD HH:mm')}</Text>}
            </Flex>
            {weightChanged && editable && <Alert type="warning" showIcon title="单份克重已更新，若涉及本月，请刷新复算后再核实。" />}
            <BatchFigures batch={batch} />
            <div className="finance-toolbar-filters">
              <Radio.Group aria-label="核实状态" value={filters.status} optionType="button"
                onChange={event => changeFilters({ status: event.target.value })}
                options={[
                  { value: 'all', label: `全部 ${batch.total}` },
                  ...(['pending', 'reviewed', 'normal'] as ZtoStatus[]).map(value => ({
                    value, label: `${statuses[value]} ${totals?.[value]}`,
                  })),
                ]} />
              <Select allowClear aria-label="开票刊物筛选" className="finance-filter-status" placeholder="全部刊物"
                value={filters.publication} options={publicationOptions} onChange={publication => changeFilters({ publication })} />
              <Input.Search aria-label="搜索运单号" className="finance-filter-search" placeholder="搜索运单号" allowClear
                maxLength={100} value={search} onChange={event => setSearch(event.target.value)}
                onSearch={value => changeFilters({ tracking_no: value.trim() || undefined })} />
              <Button onClick={reset}>重置</Button>
            </div>
            <Table<ZtoLine> rowKey="id" size="small" className="finance-data-table" scroll={{ x: 1104 }}
              columns={lineColumns(editable, line => open({ kind: 'line', batch, line }))}
              dataSource={data.rows} locale={{ emptyText: '没有符合筛选条件的运费明细' }}
              pagination={{ current: page, pageSize: params.page_size, total: data.total,
                showTotal: n => `共 ${n} 行`, showSizeChanger: false, onChange: setPage }} />
          </>}
    {isAdmin && dialog?.kind === 'upload' && <BillUpload month={month} data={dialog.data} close={close} done={done} />}
    {dialog?.kind === 'weights' && <Weights month={month} weights={dialog.data.weights} close={close} done={done} />}
    {dialog?.kind === 'line' && <ReviewLine batch={dialog.batch} line={dialog.line} close={close} done={done} />}
    {isAdmin && dialog?.kind === 'refresh' && <Recalculate batch={dialog.batch} close={close} done={done} />}
    {isAdmin && dialog?.kind === 'confirm' && <ConfirmMonth batch={dialog.batch} existing={dialog.existing} close={close} done={done} />}
  </Flex>;
}

export default function ZtoBilling() {
  const [params, setParams] = useSearchParams();
  const raw = params.get('month') ?? '';
  const month = /^[1-9]\d{3}-(0[1-9]|1[0-2])$/.test(raw) ? raw : dayjs().format('YYYY-MM');
  return <MonthlyBilling key={month} month={month}
    onMonth={value => setParams({ tab: 'zto-billing', month: value })} />;
}
