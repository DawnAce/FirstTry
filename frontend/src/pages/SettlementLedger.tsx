import { useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { Alert, Button, DatePicker, Divider, Form, Input, InputNumber, Modal, Select, Space, Typography, Upload, message } from 'antd';
import { UploadOutlined } from '@ant-design/icons';
import dayjs from 'dayjs';
import type { Dayjs } from 'dayjs';
import { getApiErrorMessage } from '../api/errorMessage';
import { downloadSettlementAttachment, settlementQueryKeys, submitSettlementEntry, voidSettlementEntry } from '../api/finance';
import type { SettlementDetail, SettlementLedgerEntry } from '../api/finance';
import { invalidateSettlementDomain } from '../api/invalidation';
import { StatusPill } from '../components/UiPrimitives';
import { entityLabel, formatMoney } from '../utils/displayDictionary';
import { INVOICE_ATTACHMENT_ACCEPT, validateInvoiceAttachment } from '../utils/financeAttachments';
import { createRequestId } from '../utils/requestId';

const { Text } = Typography;

interface EntryForm {
  amount: number;
  date: Dayjs;
  reference?: string;
  on_time?: boolean;
  notes?: string;
  invoice_title?: string;
  invoice_tax_no?: string;
  invoice_type?: string;
  invoice_item_name?: string;
  invoice_quantity?: number;
  invoice_unit_price?: number;
  reason?: string;
}

interface Action {
  snapshot: SettlementDetail;
  kind: SettlementLedgerEntry['kind'];
  original?: SettlementLedgerEntry;
  voiding?: boolean;
  requestId: string;
}

function EntryDialog({ action, close }: { action: Action; close: () => void }) {
  const client = useQueryClient();
  const [form] = Form.useForm<EntryForm>();
  const [file, setFile] = useState<File>();
  const { snapshot: detail, kind, original, voiding } = action;
  const invoice = kind === 'invoice';
  const receiving = detail.direction === 'receivable';
  const label = invoice ? (receiving ? '我方开票' : '收到发票') : (receiving ? '收款' : '付款');
  const title = (voiding ? '作废' : original ? '更正' : '登记') + label;
  const due = Number(detail.amount_due);
  const available = Math.round((due - Number(detail.paid_amount) + Number(original?.amount ?? 0)) * 100) / 100;
  const oldFile = original ? original.attachment_id : invoice && detail.attachments.find(item => item.category === 'invoice');
  const needsFile = invoice && !oldFile;
  const save = useMutation({
    mutationFn: async (values: EntryForm) => {
      const reason = values.reason?.trim();
      if (voiding && original) return voidSettlementEntry(detail.id, original.id, reason!);
      const common = {
        request_id: action.requestId, notes: values.notes?.trim() || null,
        expected_paid_amount: detail.paid_amount ?? '0', expected_amount_due: detail.amount_due,
        expected_entity_code: detail.entity_code, expected_direction: detail.direction,
        replaces_id: original?.id, reason,
      };
      const date = values.date.format('YYYY-MM-DD');
      if (invoice) {
        return submitSettlementEntry(detail.id, {
          ...common, invoice_no: values.reference?.trim(), invoice_amount: due, invoice_date: date,
          invoice_title: values.invoice_title?.trim() || null, invoice_tax_no: values.invoice_tax_no?.trim() || null,
          invoice_type: values.invoice_type ?? null, invoice_item_name: values.invoice_item_name?.trim() || null,
          invoice_quantity: values.invoice_quantity ?? null, invoice_unit_price: values.invoice_unit_price ?? null,
        }, file);
      }
      return submitSettlementEntry(detail.id, {
        ...common, amount: values.amount, paid_date: date,
        reference: values.reference?.trim() || null, on_time: values.on_time ?? null,
      }, file);
    },
    onSuccess: async ({ data }) => {
      client.setQueryData(settlementQueryKeys.detail(detail.id), data);
      message.success(`${title}成功`);
      close();
      await invalidateSettlementDomain(client);
    },
  });

  return (
    <Modal open title={`${title} · ${detail.system_no}`} okText={voiding ? '确认作废' : '确认保存'}
      okButtonProps={{ danger: voiding }} confirmLoading={save.isPending} cancelButtonProps={{ disabled: save.isPending }}
      onCancel={() => { if (!save.isPending) close(); }} onOk={() => form.submit()}>
      <Form<EntryForm> layout="vertical" form={form} disabled={save.isPending}
        initialValues={{
          amount: invoice ? due : Number(original?.amount ?? available),
          date: original?.event_date ? dayjs(original.event_date) : dayjs(),
          reference: original?.reference ?? (invoice ? detail.invoice_no : null),
          on_time: original?.on_time, notes: original?.notes,
          invoice_title: detail.invoice_title, invoice_tax_no: detail.invoice_tax_no,
          invoice_type: detail.invoice_type, invoice_item_name: detail.invoice_item_name,
          invoice_quantity: detail.invoice_quantity == null ? undefined : Number(detail.invoice_quantity),
          invoice_unit_price: detail.invoice_unit_price == null ? undefined : Number(detail.invoice_unit_price),
        }}
        onFinish={values => {
          if (save.isPending) return;
          if (!voiding && needsFile && !file) return message.error('请选择发票文件');
          save.mutate(values);
        }}>
        <p>{detail.partner_name} · {entityLabel(detail.entity_code)} · 应结 {formatMoney(detail.amount_due)}</p>
        {original && <p>原流水 #{original.id} · {original.event_date ?? '日期未记录'} · {formatMoney(original.amount)} · {original.reference ?? '无编号'}</p>}
        {!voiding && <>
          <div className="finance-settlement-form-grid">
            <Form.Item name="date" label={invoice ? '开票日期' : `${label}日期`} rules={[{ required: true }]}>
              <DatePicker style={{ width: '100%' }} />
            </Form.Item>
            <Form.Item name="amount" label={invoice ? '开票金额' : '本次金额'} rules={[
              { required: true, type: 'number', min: 0.01, max: invoice ? due : available,
                message: `金额应大于零且不超过 ${formatMoney(invoice ? due : available)}` },
            ]}>
              <InputNumber disabled={invoice || save.isPending} precision={2} prefix="¥" style={{ width: '100%' }} />
            </Form.Item>
            <Form.Item name="reference" label={invoice ? '发票号' : '收付款流水号'}
              rules={invoice ? [{ required: true, whitespace: true, message: '请填写发票号' }] : []}>
              <Input maxLength={invoice ? 64 : 128} />
            </Form.Item>
            {invoice ? <>
              <Form.Item name="invoice_type" label="发票类型"><Select allowClear options={[
                { label: '增值税普通发票', value: 'vat_normal' }, { label: '增值税专用发票', value: 'vat_special' },
              ]} /></Form.Item>
              <Form.Item name="invoice_title" label="发票抬头"><Input maxLength={255} /></Form.Item>
              <Form.Item name="invoice_tax_no" label="纳税人识别号"><Input maxLength={64} /></Form.Item>
              <Form.Item name="invoice_item_name" label="发票内容"><Input maxLength={255} /></Form.Item>
              <Form.Item name="invoice_quantity" label="票面数量"><InputNumber min={0} precision={2} style={{ width: '100%' }} /></Form.Item>
              <Form.Item name="invoice_unit_price" label="票面单价"><InputNumber min={0} precision={4} style={{ width: '100%' }} /></Form.Item>
            </> : <Form.Item name="on_time" label="是否按时"><Select allowClear options={[
              { label: '按时', value: true }, { label: '逾期', value: false },
            ]} /></Form.Item>}
          </div>
          <Form.Item label={invoice ? '发票文件' : '收付款凭证'} required={needsFile}
            extra={oldFile ? '默认沿用原凭证' : 'PDF、JPG 或 PNG，最大 20 MB'}>
            {(!oldFile || original) && <Upload accept={INVOICE_ATTACHMENT_ACCEPT} showUploadList={false}
              beforeUpload={selected => {
                if (validateInvoiceAttachment(selected, invoice ? '发票' : '凭证')) setFile(selected);
                return Upload.LIST_IGNORE;
              }}>
              <Button icon={<UploadOutlined />}>{invoice ? '选择发票文件' : '选择凭证'}</Button>
            </Upload>}
            {file && <div><Text>{file.name}</Text><Button type="link" onClick={() => setFile(undefined)}>移除</Button></div>}
          </Form.Item>
          <Form.Item name="notes" label="备注"><Input.TextArea rows={2} maxLength={500} /></Form.Item>
        </>}
        {original && <Form.Item name="reason" label={voiding ? '作废原因' : '更正原因'}
          rules={[{ required: true, whitespace: true, message: '请填写原因' }]}>
          <Input.TextArea rows={2} maxLength={500} />
        </Form.Item>}
        {save.isError && <Alert type="error" showIcon title={getApiErrorMessage(save.error, '保存失败，请核对后重试')} />}
      </Form>
    </Modal>
  );
}

export default function SettlementLedger({ detail, isAdmin }: { detail: SettlementDetail; isAdmin: boolean }) {
  const [action, setAction] = useState<Action>();
  const receiving = detail.direction === 'receivable';
  const payment = receiving ? '收款' : '付款';
  const invoice = receiving ? '我方开票' : '收到发票';
  const issued = detail.ledger.some(entry => entry.kind === 'invoice' && !entry.voided_at);
  const due = Number(detail.amount_due);
  const remaining = Math.round((due - Number(detail.paid_amount)) * 100) / 100;
  const editable = isAdmin && detail.status !== 'archived';
  const canRegister = editable && !!detail.entity_code && due > 0;
  const open = (kind: Action['kind'], original?: SettlementLedgerEntry, voiding = false) =>
    setAction({ snapshot: detail, kind, original, voiding, requestId: createRequestId() });

  return (
    <section>
      <Divider titlePlacement="start" plain>开票</Divider>
      <Space wrap>
        <StatusPill tone={issued ? 'success' : 'neutral'}>{issued ? invoice : detail.invoice_status === 'issued' ? '待补登记' : '未开票'}</StatusPill>
        {detail.invoice_no && <Text>{detail.invoice_no}</Text>}
        {detail.invoice_date && <Text>{detail.invoice_date}</Text>}
        {canRegister && !issued && <Button onClick={() => open('invoice')}>登记{invoice}</Button>}
      </Space>
      <Divider titlePlacement="start" plain>{payment}</Divider>
      <Space wrap>
        <Text>累计已结 {formatMoney(detail.paid_amount ?? 0)}</Text>
        {due > 0 && <Text strong>待{payment} {formatMoney(remaining)}</Text>}
        {canRegister && remaining > 0 && <Button type="primary" onClick={() => open('payment')}>登记{payment}</Button>}
      </Space>
      {editable && !detail.entity_code && <Alert type="warning" showIcon title="请先在基础信息中确认我方主体，再登记票款。" />}
      {due <= 0 && <Alert type="info" showIcon title={due < 0 ? '负数结转，保留结算差额。' : '应结金额须大于零才能登记票款。'} />}
      <Divider titlePlacement="start" plain>票款流水</Divider>
      {!detail.ledger.length && <Text type="secondary">暂无票款流水</Text>}
      {detail.ledger.map(entry => {
        const attachment = detail.attachments.find(item => item.id === entry.attachment_id);
        return <div className="finance-settlement-history-row" key={entry.id}>
          <Space orientation="vertical" size={2} style={{ minWidth: 0, overflowWrap: 'anywhere' }}>
            <Space wrap>
              <Text strong>#{entry.id} {entry.kind === 'invoice' ? invoice : payment} {formatMoney(entry.amount)}</Text>
              <Text>{entry.event_date ?? '日期未记录'}</Text>
              {entry.legacy && <StatusPill>历史结转</StatusPill>}
              {entry.replaces_id && <Text>更正自 #{entry.replaces_id}</Text>}
              {entry.voided_at && <StatusPill tone="warning">已作废</StatusPill>}
            </Space>
            <Text type="secondary">{entityLabel(entry.entity_code)} · {entry.created_by ? `经办人 #${entry.created_by}` : '历史导入'}
              {entry.reference && ` · ${entry.reference}`}{entry.on_time != null && (entry.on_time ? ' · 按时' : ' · 逾期')}
            </Text>
            {entry.notes && <Text>{entry.notes}</Text>}
            {entry.voided_at && <Text>#{entry.voided_by} 于 {dayjs(entry.voided_at).format('YYYY-MM-DD HH:mm')} 作废 · {entry.void_reason}</Text>}
            <Space wrap size={4}>
              {attachment && <Button type="link" size="small" onClick={() => downloadSettlementAttachment(detail, attachment)
                .catch(error => message.error(getApiErrorMessage(error, '下载凭证失败')))}>下载凭证</Button>}
              {editable && !entry.voided_at && <>
                {canRegister && <Button type="link" size="small" onClick={() => open(entry.kind, entry)}>更正</Button>}
                <Button type="link" size="small" danger onClick={() => open(entry.kind, entry, true)}>作废</Button>
              </>}
            </Space>
          </Space>
        </div>;
      })}
      {action && <EntryDialog action={action} close={() => setAction(undefined)} />}
    </section>
  );
}
