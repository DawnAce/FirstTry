import { useEffect, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link, useSearchParams } from 'react-router-dom';
import {
  Button,
  Alert,
  Col,
  DatePicker,
  Descriptions,
  Divider,
  Drawer,
  Form,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Row,
  Select,
  Space,
  Table,
  Tabs,
  Tag,
  Tooltip,
  Typography,
  Upload,
  message,
} from 'antd';
import {
  BankOutlined,
  CalendarOutlined,
  CheckCircleOutlined,
  DeleteOutlined,
  DownloadOutlined,
  EyeOutlined,
  FileTextOutlined,
  InfoCircleOutlined,
  PaperClipOutlined,
  PlusOutlined,
  ReloadOutlined,
  RollbackOutlined,
  UploadOutlined,
} from '@ant-design/icons';
import type { TableColumnsType, UploadFile } from 'antd';
import dayjs from 'dayjs';
import type { Dayjs } from 'dayjs';
import {
  channelReturnQueryKeys,
  createChannelReturnReceipt,
  createInvoice,
  createSettlement,
  createSettlementWithAttachments,
  deleteChannelReturnReceipt,
  deleteInvoice,
  deleteInvoiceAttachment,
  deleteSettlement,
  deleteSettlementAttachment,
  downloadInvoiceAttachment,
  downloadSettlementAttachment,
  getInvoiceOrders,
  getInvoiceAttachment,
  getSettlementHistory,
  invoiceQueryKeys,
  listChannelReturnReceipts,
  listSettlements,
  previewSettlementExcel,
  registerSettlementInvoice,
  registerSettlementPayment,
  settlementQueryKeys,
  updateInvoice,
  updateSettlement,
  updateSettlementAttachment,
  uploadInvoiceAttachment,
  uploadSettlementAttachment,
} from '../api/finance';
import { getApiErrorMessage } from '../api/errorMessage';
import { invalidateInvoiceDomain } from '../api/invalidation';
import type {
  ChannelReturnReceipt,
  ChannelReturnReceiptListParams,
  ChannelReturnReceiptPayload,
  Invoice,
  InvoiceOrderRow,
  InvoiceState,
  InvoiceType,
  Settlement,
  SettlementAttachmentCategory,
  SettlementDirection,
  SettlementInvoiceStatus,
  SettlementListParams,
  SettlementPartyType,
  SettlementPaymentStatus,
  SettlementPayload,
  SettlementStatus,
  SettlementType,
  SettlementExcelPreview,
  SettlementHistory,
  SettlementInvoiceRegisterPayload,
  SettlementPaymentRegisterPayload,
} from '../api/finance';
import { contractQueryKeys, listContracts, listPartners, partnerQueryKeys } from '../api/contracts';
import { getMakeupFreightReconciliation, makeupFreightQueryKeys } from '../api/shippingDetails';
import type { MakeupFreightReconciliationParams, MakeupFreightRow, MakeupResponsibility } from '../api/shippingDetails';
import { useAuth } from '../contexts/AuthContext';
import OrderSources from './OrderSources';
import PostalReceiptsPanel from './PostalReceipts';
import { MetricCard, PageHeader, StatusPill } from '../components/UiPrimitives';
import { computeInvoiceReversalMetrics, formatMoney, invoiceStatusMeta, invoiceTypeMeta, orderStatusMeta } from '../utils/displayDictionary';
import './FinanceManagement.css';

const { Text } = Typography;
const { RangePicker } = DatePicker;

// 与后端 MAX_ATTACHMENT_BYTES 对齐，前端先行拦截超大文件。
const MAX_ATTACHMENT_BYTES = 20 * 1024 * 1024;
const INVOICE_ATTACHMENT_ACCEPT = '.pdf,.jpg,.jpeg,.png';

const INVOICE_TYPE_OPTIONS = Object.entries(invoiceTypeMeta).map(([value, { label }]) => ({ value, label }));
const INVOICE_STATUS_OPTIONS = (['pending', 'needs_red_reversal', 'issued'] as const)
  .map(value => ({ value, label: invoiceStatusMeta[value].label }));
const SETTLEMENT_STATUS_OPTIONS: Array<{ label: string; value: SettlementStatus }> = [
  { label: '待结算', value: 'pending' },
  { label: '已结款', value: 'paid' },
  { label: '已开票', value: 'invoiced' },
  { label: '已归档', value: 'archived' },
];
const SETTLEMENT_DIRECTION_OPTIONS: Array<{ label: string; value: SettlementDirection }> = [
  { label: '应收', value: 'receivable' },
  { label: '应付', value: 'payable' },
];
const SETTLEMENT_DIRECTION_LABELS: Record<SettlementDirection, string> = {
  receivable: '应收',
  payable: '应付',
};
const SETTLEMENT_PARTY_TYPE_OPTIONS: Array<{ label: string; value: SettlementPartyType }> = [
  { label: '渠道', value: 'channel' },
  { label: '个人', value: 'individual' },
];
const SETTLEMENT_PARTY_TYPE_LABELS: Record<SettlementPartyType, string> = {
  channel: '渠道',
  individual: '个人',
};
const SETTLEMENT_TYPE_OPTIONS: Array<{ label: string; value: SettlementType }> = [
  { label: '代销', value: 'consignment' },
  { label: '包销', value: 'buyout' },
];
const SETTLEMENT_TYPE_LABELS: Record<SettlementType, string> = {
  consignment: '代销',
  buyout: '包销',
};
const SETTLEMENT_PAYMENT_STATUS_LABELS: Record<SettlementPaymentStatus, string> = {
  unpaid: '未收付',
  partial: '部分收付',
  paid: '已收付',
};
const ATTACHMENT_CATEGORY_OPTIONS: Array<{ label: string; value: SettlementAttachmentCategory }> = [
  { label: '结算单', value: 'settlement_sheet' },
  { label: '开票申请', value: 'invoice_application' },
  { label: '发票', value: 'invoice' },
  { label: '其他凭证', value: 'other' },
];
const ATTACHMENT_CATEGORY_LABELS: Record<SettlementAttachmentCategory, string> = {
  settlement_sheet: '结算单',
  invoice_application: '开票申请',
  invoice: '发票',
  other: '其他',
};

function apiError(err: unknown, fallback: string) {
  return getApiErrorMessage(err, fallback);
}
const money = (v: string | null) => formatMoney(v, '—');

function FinanceListError({ title, error, retry, retrying }: {
  title: string;
  error: unknown;
  retry: () => void;
  retrying: boolean;
}) {
  return <Alert
    type="error" showIcon title={title}
    description={getApiErrorMessage(error, '请重试加载；若仍失败，请联系系统管理员')}
    action={<Button size="small" icon={<ReloadOutlined />} onClick={retry} loading={retrying}>重试</Button>}
  />;
}

function validateInvoiceAttachment(file: File, label = '电子发票'): boolean {
  const suffix = file.name.includes('.') ? `.${file.name.split('.').pop()?.toLowerCase()}` : '';
  if (!['.pdf', '.jpg', '.jpeg', '.png'].includes(suffix)) {
    message.error(`${label}仅支持 PDF / JPG / PNG`);
    return false;
  }
  if (file.size > MAX_ATTACHMENT_BYTES) {
    message.error(`${label}不能超过 20MB`);
    return false;
  }
  return true;
}

// =========================================================================== //
// 订单发票 Tab（以订单为中心的工作台）
// =========================================================================== //
interface InvoiceFormValues {
  invoice_type: InvoiceType;
  invoice_no?: string;
  amount?: number | null;
  issued_date?: Dayjs | null;
  buyer_title?: string;
  tax_no?: string;
  notes?: string;
}

function InvoiceTypePill({ type, invoiceNo }: { type: InvoiceType; invoiceNo?: string | null }) {
  const { label, tone } = invoiceTypeMeta[type];
  return <StatusPill tone={tone}>{label}{invoiceNo ? ` ${invoiceNo}` : ''}</StatusPill>;
}

function InvoiceAmountSummary({ metrics }: { metrics: ReturnType<typeof computeInvoiceReversalMetrics> }) {
  return <div className="finance-record-summary">
    <div>
      <Text type="secondary">有效可开上限</Text>
      <strong>{formatMoney(metrics.effectiveInvoicable)}</strong>
      <Text type="secondary" className="finance-cell-secondary">剩余待开 {formatMoney(metrics.remainingNormal)}</Text>
    </div>
    <div>
      <Text type="secondary">已开正票</Text>
      <strong>{formatMoney(metrics.normalInvoiced)}</strong>
      <Text type="secondary" className="finance-cell-secondary">已冲红 {formatMoney(metrics.redReversed)}</Text>
      <Text type="secondary" className="finance-cell-secondary">净已开 {formatMoney(metrics.netInvoiced)}</Text>
    </div>
    <div>
      <Text type="secondary">需冲红差额</Text>
      <strong className={metrics.requiredRedReversal > 0 ? 'ui-tone-text-danger' : undefined}>
        {formatMoney(metrics.requiredRedReversal)}
      </strong>
    </div>
  </div>;
}

function InvoicesPanel({ isAdmin }: { isAdmin: boolean }) {
  const queryClient = useQueryClient();
  const [searchParams, setSearchParams] = useSearchParams();
  const [form] = Form.useForm<InvoiceFormValues>();
  const selectedInvoiceType = Form.useWatch('invoice_type', form);
  const [status, setStatus] = useState<string | undefined>(undefined);
  const [search, setSearch] = useState('');
  const [target, setTarget] = useState<InvoiceOrderRow | null>(null);
  const [editingInvoice, setEditingInvoice] = useState<Invoice | null>(null);
  const [viewingOverride, setViewing] = useState<InvoiceOrderRow | null>(null);
  const [pendingInvoiceFile, setPendingInvoiceFile] = useState<File | null>(null);
  const [preview, setPreview] = useState<{
    invoice: Invoice;
    filename: string;
    url: string;
    kind: 'pdf' | 'image';
  } | null>(null);

  useEffect(() => () => {
    if (preview) URL.revokeObjectURL(preview.url);
  }, [preview]);

  const params = { status, q: search || undefined };
  const ordersQuery = useQuery({
    queryKey: invoiceQueryKeys.orders(params),
    queryFn: async () => (await getInvoiceOrders(params)).data,
  });
  const requestedOrderId = Number(searchParams.get('invoice_order_id')) || null;
  const deepLinkedViewing = requestedOrderId == null
    ? null
    : ordersQuery.data?.rows.find((row) => row.order_id === requestedOrderId && row.invoices.length > 0) ?? null;
  const viewing = viewingOverride ?? deepLinkedViewing;
  const targetMetrics = target ? computeInvoiceReversalMetrics(target) : null;

  const openInvoiceRecords = (row: InvoiceOrderRow) => {
    const next = new URLSearchParams(searchParams);
    next.set('invoice_order_id', String(row.order_id));
    setSearchParams(next, { replace: true });
    setViewing(row);
  };

  const closeInvoiceRecords = () => {
    const next = new URLSearchParams(searchParams);
    next.delete('invoice_order_id');
    setSearchParams(next, { replace: true });
    setViewing(null);
  };

  const closeInvoiceForm = () => {
    setTarget(null);
    setEditingInvoice(null);
    setPendingInvoiceFile(null);
  };
  const invalidate = () => invalidateInvoiceDomain(queryClient);

  const createMutation = useMutation({
    mutationFn: async ({ body, file }: {
      body: Parameters<typeof createInvoice>[0];
      file: File | null;
    }) => {
      const invoice = (await createInvoice(body)).data;
      if (!file) return { attachmentError: null };
      try {
        await uploadInvoiceAttachment(invoice.id, file);
        return { attachmentError: null };
      } catch (attachmentError) {
        return { attachmentError };
      }
    },
    onSuccess: ({ attachmentError }, { file }) => {
      if (attachmentError) {
        message.warning(`发票已登记，但电子发票上传失败：${apiError(attachmentError, '请稍后在发票记录中补传')}`);
      } else {
        message.success(file ? '发票和电子发票已保存' : '发票已登记');
      }
      closeInvoiceForm();
      return invalidate();
    },
    onError: (err) => message.error(apiError(err, '登记失败')),
  });
  const updateMutation = useMutation({
    mutationFn: ({ id, body }: { id: number; body: Parameters<typeof updateInvoice>[1] }) => updateInvoice(id, body),
    onSuccess: () => {
      message.success('发票记录已更新');
      closeInvoiceForm();
      closeInvoiceRecords();
      return invalidate();
    },
    onError: (err) => message.error(apiError(err, '修改发票失败')),
  });
  const deleteMutation = useMutation({
    mutationFn: (id: number) => deleteInvoice(id),
    onSuccess: () => { message.success('已删除发票登记'); closeInvoiceRecords(); return invalidate(); },
    onError: (err) => message.error(apiError(err, '删除失败')),
  });
  const replaceViewedInvoice = (updated: Invoice) => {
    setViewing((current) => {
      const source = current ?? viewing;
      return source ? {
        ...source,
        invoices: source.invoices.map((invoice) => invoice.id === updated.id ? updated : invoice),
      } : current;
    });
  };
  const attachmentUploadMutation = useMutation({
    mutationFn: ({ invoice, file }: { invoice: Invoice; file: File }) =>
      uploadInvoiceAttachment(invoice.id, file),
    onSuccess: (response) => {
      replaceViewedInvoice(response.data);
      message.success('电子发票已保存');
      return invalidate();
    },
    onError: (err) => message.error(apiError(err, '电子发票上传失败')),
  });
  const attachmentDeleteMutation = useMutation({
    mutationFn: (invoice: Invoice) => deleteInvoiceAttachment(invoice.id),
    onSuccess: (response) => {
      replaceViewedInvoice(response.data);
      message.success('电子发票附件已删除');
      return invalidate();
    },
    onError: (err) => message.error(apiError(err, '删除电子发票失败')),
  });
  const attachmentPreviewMutation = useMutation({
    mutationFn: async (invoice: Invoice) => ({ invoice, blob: (await getInvoiceAttachment(invoice.id)).data }),
    onSuccess: ({ invoice, blob }) => {
      const filename = invoice.attachment_filename ?? `invoice-${invoice.id}`;
      const kind = filename.toLowerCase().endsWith('.pdf') || blob.type === 'application/pdf' ? 'pdf' : 'image';
      setPreview({ invoice, filename, url: URL.createObjectURL(blob), kind });
    },
    onError: (err) => message.error(apiError(err, '电子发票预览失败')),
  });
  const attachmentDownloadMutation = useMutation({
    mutationFn: (invoice: Invoice) => downloadInvoiceAttachment(invoice),
    onError: (err) => message.error(apiError(err, '电子发票下载失败')),
  });

  const openRegister = (row: InvoiceOrderRow, type: InvoiceType) => {
    const { requiredRedReversal, remainingNormal } = computeInvoiceReversalMetrics(row);
    setTarget(row);
    setEditingInvoice(null);
    setPendingInvoiceFile(null);
    form.resetFields();
    form.setFieldsValue({
      invoice_type: type,
      amount: type === 'red_reversal' ? requiredRedReversal : remainingNormal,
      buyer_title: row.invoice_title ?? undefined,
      tax_no: row.invoice_tax_no ?? undefined,
      issued_date: dayjs(),
    });
  };

  const openInvoiceEdit = (row: InvoiceOrderRow, invoice: Invoice) => {
    setTarget(row);
    setEditingInvoice(invoice);
    setPendingInvoiceFile(null);
    form.resetFields();
    form.setFieldsValue({
      invoice_type: invoice.invoice_type,
      invoice_no: invoice.invoice_no ?? undefined,
      amount: invoice.amount == null ? null : Number(invoice.amount),
      issued_date: invoice.issued_date ? dayjs(invoice.issued_date) : null,
      buyer_title: invoice.buyer_title ?? undefined,
      tax_no: invoice.tax_no ?? undefined,
      notes: invoice.notes ?? undefined,
    });
  };

  const submit = (v: InvoiceFormValues) => {
    if (!target || createMutation.isPending || updateMutation.isPending) return;
    const body = {
      invoice_type: v.invoice_type,
      invoice_no: v.invoice_no || null,
      amount: v.amount ?? null,
      issued_date: v.issued_date ? v.issued_date.format('YYYY-MM-DD') : null,
      buyer_title: v.buyer_title || null,
      tax_no: v.tax_no || null,
      notes: v.notes || null,
    };
    if (editingInvoice) updateMutation.mutate({ id: editingInvoice.id, body });
    else createMutation.mutate({ file: pendingInvoiceFile, body: { ...body, order_id: target.order_id } });
  };

  const uploadRecordAttachment = (invoice: Invoice, file: File) => {
    if (validateInvoiceAttachment(file)) {
      attachmentUploadMutation.mutate({ invoice, file });
    }
    return Upload.LIST_IGNORE;
  };

  const columns: TableColumnsType<InvoiceOrderRow> = [
    {
      title: '订单 / 付款方', key: 'order', width: 185,
      render: (_: unknown, r) => (
        <Space orientation="vertical" size={0}>
          <Space size={4}>
            <Text strong className="finance-order-code">{r.order_code || `#${r.order_id}`}</Text>
            {r.order_voided && <StatusPill tone={orderStatusMeta.void.tone}>{orderStatusMeta.void.label}</StatusPill>}
          </Space>
          <Text type="secondary" className="finance-cell-secondary">{r.payer_name}</Text>
        </Space>
      ),
    },
    { title: '下单日', dataIndex: 'order_date', key: 'order_date', width: 110 },
    {
      title: '应收 / 退款', key: 'amount', width: 140,
      render: (_: unknown, r) => (
        <Space orientation="vertical" size={0}>
          <Text strong>{formatMoney(r.total_amount)}</Text>
          <Text type={Number(r.refunded_amount) > 0 ? 'danger' : 'secondary'} className="finance-cell-secondary">
            已退款 {formatMoney(r.refunded_amount)}
          </Text>
        </Space>
      ),
    },
    {
      title: '开票进度', key: 'invoice_progress', width: 200,
      render: (_: unknown, row) => {
        const { effectiveInvoicable, normalInvoiced, requiredRedReversal } = computeInvoiceReversalMetrics(row);
        return <Space orientation="vertical" size={0}>
          <Text>有效可开上限 {formatMoney(effectiveInvoicable)}</Text>
          <Text type="secondary" className="finance-cell-secondary">已开正票 {formatMoney(normalInvoiced)}</Text>
          <Text type={requiredRedReversal > 0 ? 'danger' : 'secondary'} className="finance-cell-secondary">
            需冲红差额 {formatMoney(requiredRedReversal)}
          </Text>
        </Space>;
      },
    },
    {
      title: '开票信息', key: 'invoice_info',
      render: (_: unknown, r) => (
        <Space orientation="vertical" size={2} className="finance-invoice-info">
          <Text>{r.invoice_title || '未填写开票抬头'}</Text>
          <Text type="secondary" className="finance-cell-secondary">{r.invoice_recipient_email || '未填写接收邮箱'}</Text>
          {r.invoices.length > 0 && (
            <Space size={4} wrap>
              {r.invoices.map((inv) => <InvoiceTypePill key={inv.id} type={inv.invoice_type} invoiceNo={inv.invoice_no} />)}
            </Space>
          )}
        </Space>
      ),
    },
    {
      title: '状态', dataIndex: 'invoice_state', key: 'invoice_state', width: 105,
      render: (v: InvoiceState) => <StatusPill tone={invoiceStatusMeta[v].tone}>{invoiceStatusMeta[v].label}</StatusPill>,
    },
    {
      title: '操作', key: 'actions', width: isAdmin ? 205 : 105, fixed: 'right' as const,
      render: (_: unknown, row) => {
        const { remainingNormal, normalInvoiced, requiredRedReversal } = computeInvoiceReversalMetrics(row);
        return <Space size={4}>
          {isAdmin && remainingNormal > 0 && (
            <Button type="link" size="small" onClick={() => openRegister(row, 'normal')}>
              {normalInvoiced > 0 ? '继续开票' : '登记发票'}
            </Button>
          )}
          {isAdmin && row.needs_red_reversal && requiredRedReversal > 0 && (
            <Button type="link" size="small" danger onClick={() => openRegister(row, 'red_reversal')}>登记红冲</Button>
          )}
          {row.invoices.length > 0 && (
            <Button type="link" size="small" icon={<EyeOutlined />} onClick={() => openInvoiceRecords(row)}>查看记录</Button>
          )}
          {!isAdmin && row.invoices.length === 0 && <Text type="secondary">—</Text>}
        </Space>;
      },
    },
  ];

  return (
    <div className="finance-invoice-panel">
      {!ordersQuery.isError && <section className="finance-overview" aria-label="发票概览">
        <div className="finance-overview-item finance-overview-item-info">
          <span className="finance-overview-icon"><FileTextOutlined /></span>
          <div><Text type="secondary">{invoiceStatusMeta.pending.label}</Text><strong>{ordersQuery.data?.pending_count ?? '—'}</strong></div>
        </div>
        <div className="finance-overview-item finance-overview-item-warning">
          <span className="finance-overview-icon"><RollbackOutlined /></span>
          <div><Text type="secondary">{invoiceStatusMeta.needs_red_reversal.label}</Text><strong>{ordersQuery.data?.needs_red_reversal_count ?? '—'}</strong></div>
        </div>
        <div className="finance-overview-item finance-overview-item-success">
          <span className="finance-overview-icon"><CheckCircleOutlined /></span>
          <div><Text type="secondary">{invoiceStatusMeta.issued.label}订单</Text><strong>{ordersQuery.data?.issued_count ?? '—'}</strong></div>
        </div>
      </section>}

      <div className="finance-context-banner">
        <InfoCircleOutlined />
        <Text><Text strong>开票规则：</Text>支持先票后款及分次开票；退款会扣减有效可开上限，净已开超出上限的部分需冲红。</Text>
      </div>

      <div className="finance-toolbar">
        <div className="finance-toolbar-filters">
          <Select
            allowClear placeholder="全部状态" className="finance-filter-status"
            value={status}
            onChange={(v) => setStatus(v)}
            options={INVOICE_STATUS_OPTIONS}
          />
          <Input.Search placeholder="搜索订单号 / 付款方" allowClear className="finance-filter-search" onSearch={setSearch} />
          {!ordersQuery.isError && ordersQuery.data && <Text type="secondary">共 {ordersQuery.data.total} 条订单</Text>}
        </div>
        <Button icon={<ReloadOutlined />} onClick={() => ordersQuery.refetch()} loading={ordersQuery.isFetching}>刷新</Button>
      </div>

      {ordersQuery.isError ? <FinanceListError
        title="发票工作台未能加载" error={ordersQuery.error}
        retry={() => void ordersQuery.refetch()} retrying={ordersQuery.isFetching}
      /> : <Table<InvoiceOrderRow>
        className="finance-data-table"
        rowKey="order_id"
        size="small"
        loading={ordersQuery.isLoading}
        columns={columns}
        dataSource={ordersQuery.data?.rows ?? []}
        pagination={false}
        scroll={{ x: 1120 }}
        locale={{ emptyText: '暂无需处理的发票（需开票订单 / 已登记发票的订单会出现在此）' }}
      />}

      <Modal
        className="finance-form-modal"
        title={target ? `${editingInvoice ? '修改发票登记' : '登记发票'} · ${target.order_code || `#${target.order_id}`}（${target.payer_name}）` : ''}
        open={target !== null}
        onCancel={() => { if (!createMutation.isPending && !updateMutation.isPending) closeInvoiceForm(); }}
        onOk={() => form.submit()}
        okText="保存"
        confirmLoading={createMutation.isPending || updateMutation.isPending}
        destroyOnHidden
      >
        {targetMetrics && <InvoiceAmountSummary metrics={targetMetrics} />}
        <Form<InvoiceFormValues> form={form} layout="vertical" onFinish={submit}>
          <Space style={{ display: 'flex' }} align="start" wrap>
            <Form.Item name="invoice_type" label="发票类型" style={{ width: 140 }}>
              <Select
                options={INVOICE_TYPE_OPTIONS}
                disabled={!!editingInvoice}
                onChange={(type: InvoiceType) => {
                  if (targetMetrics) form.setFieldValue('amount', type === 'red_reversal'
                    ? targetMetrics.requiredRedReversal : targetMetrics.remainingNormal);
                }}
              />
            </Form.Item>
            <Form.Item name="invoice_no" label="发票号" style={{ width: 220 }}>
              <Input placeholder="可空" />
            </Form.Item>
          </Space>
          <Space style={{ display: 'flex' }} align="start" wrap>
            <Form.Item
              name="amount"
              label={selectedInvoiceType === 'red_reversal' ? '冲红金额' : '开票金额'}
              style={{ width: 160 }}
              dependencies={['invoice_type']}
              rules={editingInvoice?.invoice_type === 'red_reversal' ? undefined : [
                { required: true, message: '请输入金额' },
                { type: 'number', min: 0.01, message: '金额必须大于 0' },
                ({ getFieldValue }) => ({
                  validator: (_, value: number | null | undefined) => !editingInvoice && getFieldValue('invoice_type') === 'normal'
                    && targetMetrics && value != null && value > targetMetrics.remainingNormal
                    ? Promise.reject(new Error(`超过待开金额 ${formatMoney(targetMetrics.remainingNormal)}`))
                    : Promise.resolve(),
                }),
              ]}
              extra={!editingInvoice && targetMetrics ? (selectedInvoiceType === 'red_reversal'
                ? `当前需冲红 ${formatMoney(targetMetrics.requiredRedReversal)}`
                : `本次最多可开 ${formatMoney(targetMetrics.remainingNormal)}`) : undefined}
            >
              <InputNumber
                prefix="¥"
                min={editingInvoice?.invoice_type === 'red_reversal' ? undefined : 0.01}
                max={!editingInvoice && selectedInvoiceType === 'normal' && targetMetrics && targetMetrics.remainingNormal > 0
                  ? targetMetrics.remainingNormal : undefined}
                precision={2}
                style={{ width: '100%' }}
              />
            </Form.Item>
            <Form.Item name="issued_date" label="开票日期" style={{ width: 180 }}>
              <DatePicker style={{ width: '100%' }} />
            </Form.Item>
          </Space>
          <Form.Item name="buyer_title" label="开票抬头">
            <Input.TextArea rows={2} />
          </Form.Item>
          <Form.Item name="tax_no" label="税号">
            <Input />
          </Form.Item>
          <Form.Item label="发票接收邮箱">
            <Input
              value={target?.invoice_recipient_email ?? ''}
              placeholder="订单中未填写发票接收邮箱"
              readOnly
            />
          </Form.Item>
          {!editingInvoice && <Form.Item
            label="电子发票（选填）"
            extra="支持 PDF、JPG、PNG，最大 20MB；不上传也可以正常保存，之后可在发票记录中补传。"
          >
            <Upload
              accept={INVOICE_ATTACHMENT_ACCEPT}
              maxCount={1}
              beforeUpload={(file) => {
                if (!validateInvoiceAttachment(file)) return Upload.LIST_IGNORE;
                setPendingInvoiceFile(file);
                return false;
              }}
              onRemove={() => { setPendingInvoiceFile(null); }}
              fileList={pendingInvoiceFile ? [{
                uid: 'invoice-attachment',
                name: pendingInvoiceFile.name,
                status: 'done',
              } as UploadFile] : []}
            >
              <Button icon={<UploadOutlined />}>选择电子发票</Button>
            </Upload>
          </Form.Item>}
          <Form.Item name="notes" label="备注">
            <Input.TextArea rows={2} />
          </Form.Item>
        </Form>
      </Modal>

      <Modal
        title={viewing ? `发票记录 · ${viewing.order_code || `#${viewing.order_id}`}（${viewing.payer_name}）` : '发票记录'}
        open={viewing !== null && !editingInvoice}
        onCancel={closeInvoiceRecords}
        footer={<Button onClick={closeInvoiceRecords}>关闭</Button>}
        width={1000}
        destroyOnHidden
      >
        {viewing && <InvoiceAmountSummary metrics={computeInvoiceReversalMetrics(viewing)} />}
        <div className="finance-record-list">
          {viewing?.invoices.map((inv) => (
            <div className="finance-record-item" key={inv.id}>
              <InvoiceTypePill type={inv.invoice_type} />
              <div className="finance-record-main">
                <Text strong>{formatMoney(inv.amount, '金额未填写')}</Text>
                <Text type="secondary">
                  {inv.invoice_no ? `发票号 ${inv.invoice_no}` : '未填写发票号'} · {inv.issued_date || '未填写开票日期'}
                </Text>
                <div className="finance-record-attachment">
                  {inv.has_attachment ? (
                    <>
                      <span className="finance-record-file">
                        <FileTextOutlined />
                        <Text ellipsis={{ tooltip: inv.attachment_filename }}>
                          {inv.attachment_filename || '电子发票'}
                        </Text>
                      </span>
                      <Space size={0} wrap>
                        <Button
                          type="link"
                          size="small"
                          icon={<EyeOutlined />}
                          loading={attachmentPreviewMutation.isPending && attachmentPreviewMutation.variables?.id === inv.id}
                          onClick={() => attachmentPreviewMutation.mutate(inv)}
                        >预览</Button>
                        <Button
                          type="link"
                          size="small"
                          icon={<DownloadOutlined />}
                          loading={attachmentDownloadMutation.isPending && attachmentDownloadMutation.variables?.id === inv.id}
                          onClick={() => attachmentDownloadMutation.mutate(inv)}
                        >下载</Button>
                        {isAdmin && (
                          <Upload
                            accept={INVOICE_ATTACHMENT_ACCEPT}
                            showUploadList={false}
                            beforeUpload={(file) => uploadRecordAttachment(inv, file)}
                          >
                            <Button
                              type="link"
                              size="small"
                              icon={<UploadOutlined />}
                              loading={attachmentUploadMutation.isPending && attachmentUploadMutation.variables?.invoice.id === inv.id}
                            >替换</Button>
                          </Upload>
                        )}
                        {isAdmin && (
                          <Popconfirm
                            title="删除电子发票附件？"
                            description="只删除文件，不会删除这条开票记录。"
                            okText="删除附件"
                            cancelText="取消"
                            okButtonProps={{ danger: true }}
                            onConfirm={() => attachmentDeleteMutation.mutate(inv)}
                          >
                            <Button
                              type="link"
                              size="small"
                              danger
                              loading={attachmentDeleteMutation.isPending && attachmentDeleteMutation.variables?.id === inv.id}
                            >删除附件</Button>
                          </Popconfirm>
                        )}
                      </Space>
                    </>
                  ) : (
                    <>
                      <Text type="secondary" className="finance-record-no-file">未上传电子发票</Text>
                      {isAdmin && (
                        <Upload
                          accept={INVOICE_ATTACHMENT_ACCEPT}
                          showUploadList={false}
                          beforeUpload={(file) => uploadRecordAttachment(inv, file)}
                        >
                          <Button
                            type="link"
                            size="small"
                            icon={<UploadOutlined />}
                            loading={attachmentUploadMutation.isPending && attachmentUploadMutation.variables?.invoice.id === inv.id}
                          >补传</Button>
                        </Upload>
                      )}
                    </>
                  )}
                </div>
              </div>
              {isAdmin && <Space size={0} wrap>
                <Button type="link" size="small" onClick={() => viewing && openInvoiceEdit(viewing, inv)}>修改登记</Button>
                <Popconfirm
                  title="删除该发票登记？"
                  description="删除后会重新计算订单开票进度。"
                  okText="删除"
                  cancelText="取消"
                  okButtonProps={{ danger: true }}
                  onConfirm={() => deleteMutation.mutate(inv.id)}
                >
                  <Button danger type="link" size="small" icon={<DeleteOutlined />} loading={deleteMutation.isPending}>删除记录</Button>
                </Popconfirm>
              </Space>}
            </div>
          ))}
        </div>
      </Modal>

      <Modal
        title={preview ? `电子发票预览 · ${preview.filename}` : '电子发票预览'}
        open={preview !== null}
        onCancel={() => setPreview(null)}
        width={920}
        destroyOnHidden
        footer={preview ? (
          <Space>
            <Button
              icon={<DownloadOutlined />}
              loading={attachmentDownloadMutation.isPending}
              onClick={() => attachmentDownloadMutation.mutate(preview.invoice)}
            >下载保存</Button>
            <Button type="primary" onClick={() => setPreview(null)}>关闭</Button>
          </Space>
        ) : null}
      >
        <div className="finance-invoice-preview">
          {preview?.kind === 'pdf' ? (
            <iframe src={preview.url} title={preview.filename} />
          ) : preview ? (
            <img src={preview.url} alt={preview.filename} />
          ) : null}
        </div>
      </Modal>
    </div>
  );
}

// =========================================================================== //
// 渠道结算 Tab
// =========================================================================== //
interface SettlementFormValues {
  partner_id: number;
  contract_id?: number;
  direction: SettlementDirection;
  party_type: SettlementPartyType;
  settlement_type?: SettlementType;
  external_no?: string;
  settlement_period?: [Dayjs, Dayjs];
  return_period?: [Dayjs, Dayjs];
  gross_amount?: number | null;
  return_deduction_amount?: number | null;
  amount_due?: number | null;
  notes?: string;
}

function buildSettlementPayload(v: SettlementFormValues): SettlementPayload {
  return {
    partner_id: v.partner_id,
    contract_id: v.contract_id ?? null,
    direction: v.direction,
    party_type: v.party_type,
    settlement_type: v.settlement_type ?? null,
    external_no: v.external_no || null,
    period: null,
    settlement_start_date: v.settlement_period?.[0].format('YYYY-MM-DD') ?? null,
    settlement_end_date: v.settlement_period?.[1].format('YYYY-MM-DD') ?? null,
    return_start_date: v.return_period?.[0].format('YYYY-MM-DD') ?? null,
    return_end_date: v.return_period?.[1].format('YYYY-MM-DD') ?? null,
    gross_amount: v.gross_amount ?? null,
    return_deduction_amount: v.return_deduction_amount ?? 0,
    amount_due: v.amount_due ?? null,
    notes: v.notes || null,
  };
}

interface PendingSettlementAttachment {
  uid: string;
  category: SettlementAttachmentCategory;
  file: File;
  isPrimary: boolean;
  previewState: 'idle' | 'loading' | 'success' | 'error';
  preview?: SettlementExcelPreview;
  previewError?: string;
  appliedFields?: string[];
  preservedFields?: string[];
}

type RecognizedSettlementField =
  | 'external_no'
  | 'settlement_period'
  | 'return_period'
  | 'gross_amount'
  | 'return_deduction_amount';

const RECOGNIZED_SETTLEMENT_FIELD_LABELS: Record<RecognizedSettlementField, string> = {
  external_no: '外部平台单号',
  settlement_period: '结算周期',
  return_period: '退报周期',
  gross_amount: '报款/结算总额',
  return_deduction_amount: '退报扣款',
};

interface SettlementInvoiceFormValues {
  invoice_no?: string;
  invoice_date: Dayjs;
  invoice_title?: string;
  invoice_tax_no?: string;
  invoice_type?: string;
  invoice_item_name?: string;
  invoice_amount?: number;
  notes?: string;
}

interface SettlementPaymentFormValues {
  amount: number;
  paid_date: Dayjs;
  on_time?: boolean;
  notes?: string;
}

function SettlementInvoicePill({ status }: { status: SettlementInvoiceStatus }) {
  const issued = invoiceStatusMeta.issued;
  return status === 'issued' ? <StatusPill tone={issued.tone}>{issued.label}</StatusPill> : <StatusPill>未开票</StatusPill>;
}

// 覆盖更宽断点的默认列数，始终保持小屏一列、其余屏宽两列。
const SETTLEMENT_DETAIL_COLUMNS = { xs: 1, sm: 2, md: 2, lg: 2, xl: 2, xxl: 2, xxxl: 2 };

function SettlementsPanel({ isAdmin }: { isAdmin: boolean }) {
  const queryClient = useQueryClient();
  const [form] = Form.useForm<SettlementFormValues>();
  const [invoiceForm] = Form.useForm<SettlementInvoiceFormValues>();
  const [paymentForm] = Form.useForm<SettlementPaymentFormValues>();
  const [filters, setFilters] = useState<SettlementListParams>({});
  const [modalOpen, setModalOpen] = useState(false);
  const [editing, setEditing] = useState<Settlement | null>(null);
  const [pendingAttachments, setPendingAttachments] = useState<PendingSettlementAttachment[]>([]);
  const [detail, setDetail] = useState<Settlement | null>(null);
  const [invoiceModalOpen, setInvoiceModalOpen] = useState(false);
  const [paymentModalOpen, setPaymentModalOpen] = useState(false);
  const [pendingInvoiceFile, setPendingInvoiceFile] = useState<File | null>(null);
  const [pendingPaymentFile, setPendingPaymentFile] = useState<File | null>(null);
  const recognitionFilledFields = useRef(new Set<RecognizedSettlementField>());
  const selectedPartnerId = Form.useWatch('partner_id', form);
  const selectedDirection = Form.useWatch('direction', form) ?? 'payable';

  const partnersQuery = useQuery({
    queryKey: partnerQueryKeys.list(),
    queryFn: async () => (await listPartners()).data,
    retry: false,
  });
  const partnerOptions = (partnersQuery.data ?? []).map((p) => ({ label: p.name, value: p.id }));
  const selectedPartner = (partnersQuery.data ?? []).find((p) => p.id === selectedPartnerId);
  const contractsQuery = useQuery({
    queryKey: contractQueryKeys.list({ partner_id: selectedPartnerId }),
    queryFn: async () => (await listContracts({ partner_id: selectedPartnerId })).data,
    enabled: !!selectedPartnerId,
  });
  const contractOptions = (contractsQuery.data ?? []).map((c) => ({
    label: `${c.contract_no ? `${c.contract_no} · ` : ''}${c.title}`,
    value: c.id,
  }));

  const listQuery = useQuery({
    queryKey: settlementQueryKeys.list(filters),
    queryFn: async () => (await listSettlements(filters)).data,
  });
  const historyQuery = useQuery({
    queryKey: ['settlements', detail?.id, 'history'],
    queryFn: async () => (await getSettlementHistory(detail!.id)).data,
    enabled: !!detail,
  });
  const invalidate = () => queryClient.invalidateQueries({ queryKey: settlementQueryKeys.all });
  const invalidateHistory = (id: number) => queryClient.invalidateQueries({ queryKey: ['settlements', id, 'history'] });

  const saveMutation = useMutation({
    mutationFn: async (values: SettlementFormValues) => {
      const payload = buildSettlementPayload(values);
      if (editing) return updateSettlement(editing.id, payload);
      if (pendingAttachments.length) {
        return createSettlementWithAttachments(payload, pendingAttachments);
      }
      return createSettlement(payload);
    },
    onSuccess: (response) => {
      message.success(editing ? '结算已更新' : '结算已新增');
      invalidate();
      if (detail?.id === response.data.id) setDetail(response.data);
      setModalOpen(false);
      setEditing(null);
      setPendingAttachments([]);
    },
    onError: (err) => message.error(apiError(err, '保存失败')),
  });
  const deleteMutation = useMutation({
    mutationFn: (id: number) => deleteSettlement(id),
    onSuccess: () => { message.success('已删除'); invalidate(); },
    onError: (err) => message.error(apiError(err, '删除失败')),
  });
  const uploadMutation = useMutation({
    mutationFn: ({ id, category, file, isPrimary = false }: { id: number; category: SettlementAttachmentCategory; file: File; isPrimary?: boolean }) =>
      uploadSettlementAttachment(id, category, file, isPrimary),
    onSuccess: (response) => { message.success('附件已上传'); setDetail(response.data); invalidate(); invalidateHistory(response.data.id); },
    onError: (err) => message.error(apiError(err, '上传失败')),
  });
  const delAttachMutation = useMutation({
    mutationFn: ({ id, attachmentId }: { id: number; attachmentId: number }) =>
      deleteSettlementAttachment(id, attachmentId),
    onSuccess: (response) => { message.success('附件已删除'); setDetail(response.data); invalidate(); invalidateHistory(response.data.id); },
    onError: (err) => message.error(apiError(err, '删除附件失败')),
  });
  const updateAttachMutation = useMutation({
    mutationFn: ({ id, attachmentId, category, isPrimary }: { id: number; attachmentId: number; category?: SettlementAttachmentCategory; isPrimary?: boolean }) =>
      updateSettlementAttachment(id, attachmentId, { category, is_primary: isPrimary }),
    onSuccess: (response) => { message.success('附件设置已更新'); setDetail(response.data); invalidate(); invalidateHistory(response.data.id); },
    onError: (err) => message.error(apiError(err, '更新附件失败')),
  });

  const applySettlementPreview = (preview: SettlementExcelPreview) => {
    if (!preview.recognized) return { appliedFields: [], preservedFields: [] };
    const recognizedValues: Partial<Record<RecognizedSettlementField, SettlementFormValues[RecognizedSettlementField]>> = {
      external_no: preview.external_no ?? undefined,
      settlement_period: preview.settlement_start_date && preview.settlement_end_date
        ? [dayjs(preview.settlement_start_date), dayjs(preview.settlement_end_date)]
        : undefined,
      return_period: preview.return_start_date && preview.return_end_date
        ? [dayjs(preview.return_start_date), dayjs(preview.return_end_date)]
        : undefined,
      gross_amount: preview.gross_amount == null ? undefined : Number(preview.gross_amount),
      return_deduction_amount: Number(preview.return_deduction_amount ?? 0),
    };
    const currentValues = form.getFieldsValue();
    const patch: Partial<SettlementFormValues> = {};
    const appliedFields: string[] = [];
    const preservedFields: string[] = [];

    (Object.entries(recognizedValues) as Array<[RecognizedSettlementField, SettlementFormValues[RecognizedSettlementField]]>)
      .forEach(([field, value]) => {
        if (value == null) return;
        const currentValue = currentValues[field];
        const isEmpty = currentValue == null || currentValue === '';
        const isUntouchedDefault = field === 'return_deduction_amount'
          && currentValue === 0
          && !form.isFieldTouched(field);
        if (isEmpty || isUntouchedDefault || recognitionFilledFields.current.has(field)) {
          Object.assign(patch, { [field]: value });
          recognitionFilledFields.current.add(field);
          appliedFields.push(RECOGNIZED_SETTLEMENT_FIELD_LABELS[field]);
        } else {
          preservedFields.push(RECOGNIZED_SETTLEMENT_FIELD_LABELS[field]);
        }
      });

    const resultingGross = patch.gross_amount ?? currentValues.gross_amount;
    const resultingReturn = patch.return_deduction_amount ?? currentValues.return_deduction_amount ?? 0;
    if (resultingGross != null) patch.amount_due = Number(resultingGross) - Number(resultingReturn);
    form.setFieldsValue(patch);
    return { appliedFields, preservedFields };
  };
  const previewMutation = useMutation({
    mutationFn: ({ file }: { uid: string; file: File; apply: boolean }) => previewSettlementExcel(file),
    onSuccess: (response, variables) => {
      const preview = response.data;
      const applyResult = variables.apply
        ? applySettlementPreview(preview)
        : { appliedFields: [], preservedFields: [] };
      setPendingAttachments((items) => items.map((item) => item.uid === variables.uid
        ? {
          ...item,
          preview,
          previewState: preview.recognized ? 'success' : 'error',
          previewError: preview.warnings.join('；'),
          ...applyResult,
        }
        : item));
    },
    onError: (err, variables) => setPendingAttachments((items) => items.map((item) => item.uid === variables.uid
      ? { ...item, previewState: 'error', previewError: apiError(err, '表格识别失败，文件仍可保存') }
      : item)),
  });

  const invoiceMutation = useMutation({
    mutationFn: async (values: SettlementInvoiceFormValues) => {
      if (!detail || !pendingInvoiceFile) throw new Error('请上传发票文件');
      await uploadSettlementAttachment(detail.id, 'invoice', pendingInvoiceFile);
      const payload: SettlementInvoiceRegisterPayload = {
        invoice_no: values.invoice_no || null,
        invoice_date: values.invoice_date.format('YYYY-MM-DD'),
        invoice_title: values.invoice_title || null,
        invoice_tax_no: values.invoice_tax_no || null,
        invoice_type: values.invoice_type || null,
        invoice_item_name: values.invoice_item_name || null,
        invoice_amount: values.invoice_amount ?? null,
        notes: values.notes || null,
      };
      return registerSettlementInvoice(detail.id, payload);
    },
    onSuccess: (response) => {
      message.success('发票已登记并留存'); setDetail(response.data); setInvoiceModalOpen(false);
      setPendingInvoiceFile(null); invalidate(); historyQuery.refetch();
    },
    onError: (err) => message.error(apiError(err, err instanceof Error ? err.message : '发票登记失败')),
  });
  const paymentMutation = useMutation({
    mutationFn: async (values: SettlementPaymentFormValues) => {
      if (!detail) throw new Error('未选择结算单');
      const payload: SettlementPaymentRegisterPayload = {
        amount: values.amount,
        paid_date: values.paid_date.format('YYYY-MM-DD'),
        on_time: values.on_time ?? null,
        notes: values.notes || null,
      };
      if (pendingPaymentFile) await uploadSettlementAttachment(detail.id, 'other', pendingPaymentFile);
      return registerSettlementPayment(detail.id, payload);
    },
    onSuccess: (response) => {
      message.success(detail?.direction === 'receivable' ? '收款已登记' : '付款已登记');
      setDetail(response.data); setPaymentModalOpen(false); setPendingPaymentFile(null);
      invalidate(); historyQuery.refetch();
    },
    onError: (err) => message.error(apiError(err, err instanceof Error ? err.message : '收付款登记失败')),
  });

  const openCreate = () => {
    setEditing(null);
    form.resetFields();
    form.setFieldsValue({
      direction: 'payable',
      party_type: 'channel',
      return_deduction_amount: 0,
    });
    setPendingAttachments([]);
    recognitionFilledFields.current.clear();
    setModalOpen(true);
  };
  const openEdit = (s: Settlement) => {
    setEditing(s);
    form.resetFields();
    form.setFieldsValue({
      partner_id: s.partner_id,
      contract_id: s.contract_id ?? undefined,
      direction: s.direction,
      party_type: s.party_type,
      settlement_type: s.settlement_type ?? undefined,
      external_no: s.external_no ?? s.settlement_no ?? undefined,
      settlement_period: s.settlement_start_date && s.settlement_end_date
        ? [dayjs(s.settlement_start_date), dayjs(s.settlement_end_date)]
        : undefined,
      return_period: s.return_start_date && s.return_end_date
        ? [dayjs(s.return_start_date), dayjs(s.return_end_date)]
        : undefined,
      gross_amount: s.gross_amount == null ? undefined : Number(s.gross_amount),
      return_deduction_amount: Number(s.return_deduction_amount ?? 0),
      amount_due: s.amount_due == null ? undefined : Number(s.amount_due),
      notes: s.notes ?? undefined,
    });
    setPendingAttachments([]);
    recognitionFilledFields.current.clear();
    setModalOpen(true);
  };

  const formatPeriod = (start: string | null, end: string | null, legacy?: string | null) => {
    if (!start || !end) return legacy || <Text type="secondary">—</Text>;
    return start === end ? start : `${start} ～ ${end}`;
  };

  const handlePartnerChange = () => {
    form.setFieldsValue({
      contract_id: undefined,
      settlement_type: undefined,
    });
  };

  const syncCalculatedAmounts = (_changed: Partial<SettlementFormValues>, all: SettlementFormValues) => {
    const patch: Partial<SettlementFormValues> = {};
    if (all.gross_amount != null) {
      patch.amount_due = all.gross_amount - (all.return_deduction_amount ?? 0);
    }
    if (Object.keys(patch).length) form.setFieldsValue(patch);
  };

  const handleSettlementValuesChange = (changed: Partial<SettlementFormValues>, all: SettlementFormValues) => {
    (Object.keys(changed) as RecognizedSettlementField[]).forEach((field) => {
      recognitionFilledFields.current.delete(field);
    });
    syncCalculatedAmounts(changed, all);
  };

  const validateSettlementAttachment = (file: File) => {
    const suffix = file.name.includes('.') ? `.${file.name.split('.').pop()?.toLowerCase()}` : '';
    if (!['.pdf', '.jpg', '.jpeg', '.png', '.xls', '.xlsx'].includes(suffix)) {
      message.error('结算附件仅支持 PDF / JPG / PNG / XLS / XLSX');
      return false;
    }
    if (file.size > MAX_ATTACHMENT_BYTES) {
      message.error('附件不能超过 20 MB');
      return false;
    }
    return true;
  };

  const recommendAttachmentCategory = (file: File): SettlementAttachmentCategory => {
    const name = file.name.toLowerCase();
    if (name.includes('开票申请')) return 'invoice_application';
    if (name.includes('发票')) return 'invoice';
    if (name.endsWith('.xls') || name.endsWith('.xlsx') || name.includes('结算')) return 'settlement_sheet';
    return 'other';
  };

  const handleSettlementAttachment = (file: File) => {
    if (!validateSettlementAttachment(file)) return Upload.LIST_IGNORE;
    const duplicate = pendingAttachments.some(
      (item) => item.file.name === file.name && item.file.size === file.size,
    );
    if (duplicate) {
      message.warning(`${file.name} 已在待保存附件中`);
      return Upload.LIST_IGNORE;
    }
    const category = recommendAttachmentCategory(file);
    const uid = `${Date.now()}-${file.name}-${file.size}`;
    const isPrimary = category === 'settlement_sheet' && !pendingAttachments.some((item) => item.isPrimary);
    setPendingAttachments((items) => [...items, {
      uid, category, file, isPrimary,
      previewState: isPrimary && file.name.toLowerCase().endsWith('.xlsx') ? 'loading' : 'idle',
    }]);
    if (isPrimary && file.name.toLowerCase().endsWith('.xlsx')) {
      previewMutation.mutate({ uid, file, apply: true });
    }
    return Upload.LIST_IGNORE;
  };

  const updatePendingCategory = (uid: string, category: SettlementAttachmentCategory) => {
    const target = pendingAttachments.find((item) => item.uid === uid);
    if (!target) return;
    const canBecomePrimary = category === 'settlement_sheet' && !pendingAttachments.some((item) => item.isPrimary && item.uid !== uid);
    const isPrimary = target.isPrimary ? category === 'settlement_sheet' : canBecomePrimary;
    setPendingAttachments((items) => items.map((item) => item.uid === uid
      ? { ...item, category, isPrimary, previewState: category === 'settlement_sheet' ? item.previewState : 'idle', preview: category === 'settlement_sheet' ? item.preview : undefined }
      : item));
    if (isPrimary && target.file.name.toLowerCase().endsWith('.xlsx') && !target.preview) {
      setPendingAttachments((items) => items.map((item) => item.uid === uid ? { ...item, previewState: 'loading' } : item));
      previewMutation.mutate({ uid, file: target.file, apply: true });
    }
  };

  const setPrimaryPending = (uid: string) => {
    const target = pendingAttachments.find((item) => item.uid === uid);
    if (!target || target.category !== 'settlement_sheet') return;
    if (target.preview) {
      const applyResult = applySettlementPreview(target.preview);
      setPendingAttachments((items) => items.map((item) => item.uid === uid
        ? { ...item, isPrimary: true, ...applyResult }
        : { ...item, isPrimary: false }));
    } else if (target.file.name.toLowerCase().endsWith('.xlsx')) {
      setPendingAttachments((items) => items.map((item) => ({ ...item, isPrimary: item.uid === uid })));
      setPendingAttachments((items) => items.map((item) => item.uid === uid ? { ...item, previewState: 'loading' } : item));
      previewMutation.mutate({ uid, file: target.file, apply: true });
    } else {
      setPendingAttachments((items) => items.map((item) => ({ ...item, isPrimary: item.uid === uid })));
    }
  };

  const handleSavedAttachment = (file: File) => {
    if (!detail || !validateSettlementAttachment(file)) return Upload.LIST_IGNORE;
    const category = recommendAttachmentCategory(file);
    const isPrimary = category === 'settlement_sheet' && !detail.attachments.some((item) => item.is_primary);
    uploadMutation.mutate({ id: detail.id, category, file, isPrimary });
    return Upload.LIST_IGNORE;
  };

  const openInvoiceRegister = () => {
    if (!detail) return;
    invoiceForm.setFieldsValue({
      invoice_no: detail.invoice_no ?? undefined,
      invoice_date: detail.invoice_date ? dayjs(detail.invoice_date) : dayjs(),
      invoice_title: detail.invoice_title ?? undefined,
      invoice_tax_no: detail.invoice_tax_no ?? undefined,
      invoice_type: detail.invoice_type ?? undefined,
      invoice_item_name: detail.invoice_item_name ?? undefined,
      invoice_amount: detail.invoice_amount == null ? (detail.amount_due == null ? undefined : Number(detail.amount_due)) : Number(detail.invoice_amount),
      notes: undefined,
    });
    setPendingInvoiceFile(null);
    setInvoiceModalOpen(true);
  };

  const openPaymentRegister = () => {
    if (!detail) return;
    const remaining = Math.max(0, Number(detail.amount_due ?? 0) - Number(detail.paid_amount ?? 0));
    paymentForm.setFieldsValue({ amount: remaining || undefined, paid_date: dayjs(), on_time: undefined, notes: undefined });
    setPendingPaymentFile(null);
    setPaymentModalOpen(true);
  };

  const columns: TableColumnsType<Settlement> = [
    { title: '结算对象', dataIndex: 'partner_name', key: 'partner_name', render: (v) => <Text strong>{v}</Text> },
    { title: '对象类型', dataIndex: 'party_type', key: 'party_type', width: 82, render: (v: SettlementPartyType) => <Tag>{SETTLEMENT_PARTY_TYPE_LABELS[v]}</Tag> },
    { title: '方向', dataIndex: 'direction', key: 'direction', width: 72, render: (v: SettlementDirection) => <Tag color={v === 'receivable' ? 'green' : 'blue'}>{SETTLEMENT_DIRECTION_LABELS[v]}</Tag> },
    { title: '系统结算单号', dataIndex: 'system_no', key: 'system_no', width: 205, render: (v) => <Text copyable>{v}</Text> },
    { title: '外部平台单号', dataIndex: 'external_no', key: 'external_no', width: 185, render: (v, r) => v || r.settlement_no || <Text type="secondary">—</Text> },
    { title: '销售模式', dataIndex: 'settlement_type', key: 'settlement_type', width: 85, render: (v: SettlementType | null) => v ? <Tag color={v === 'consignment' ? 'cyan' : 'purple'}>{SETTLEMENT_TYPE_LABELS[v]}</Tag> : <Text type="secondary">—</Text> },
    { title: '结算周期', key: 'settlement_period', width: 210, render: (_v, r) => formatPeriod(r.settlement_start_date, r.settlement_end_date, r.period) },
    { title: '退报周期', key: 'return_period', width: 210, render: (_v, r) => r.return_start_date ? formatPeriod(r.return_start_date, r.return_end_date) : <Text type="secondary">无退报</Text> },
    { title: '报款/结算总额', dataIndex: 'gross_amount', key: 'gross_amount', width: 130, align: 'right', render: (v: string | null) => money(v) },
    { title: '退报扣款', dataIndex: 'return_deduction_amount', key: 'return_deduction_amount', width: 110, align: 'right', render: (v: string | null) => money(v) },
    { title: '应结', dataIndex: 'amount_due', key: 'amount_due', width: 110, align: 'right', render: (v: string | null) => money(v) },
    { title: '已结款', dataIndex: 'paid_amount', key: 'paid_amount', width: 110, align: 'right', render: (v: string | null) => money(v) },
    { title: '结款日', dataIndex: 'paid_date', key: 'paid_date', width: 110, render: (v) => v || <Text type="secondary">—</Text> },
    {
      title: '按时', dataIndex: 'on_time', key: 'on_time', width: 80,
      render: (v: boolean | null) => (v == null ? <Text type="secondary">—</Text> : v ? <Tag color="green">按时</Tag> : <Tag color="red">逾期</Tag>),
    },
    {
      title: '开票状态', key: 'invoice_status', width: 100,
      render: (_: unknown, r) => <SettlementInvoicePill status={r.invoice_status} />,
    },
    { title: '收付状态', dataIndex: 'payment_status', key: 'payment_status', width: 100, render: (v: SettlementPaymentStatus) => <Tag color={v === 'paid' ? 'blue' : v === 'partial' ? 'gold' : 'default'}>{SETTLEMENT_PAYMENT_STATUS_LABELS[v]}</Tag> },
    {
      title: '附件', key: 'attachment', width: 180,
      render: (_: unknown, r) =>
        r.attachments.length ? (
          <Space orientation="vertical" size={0}>
            {r.attachments.slice(0, 2).map((attachment) => (
              <Button key={attachment.id} type="link" size="small" icon={<DownloadOutlined />} onClick={() => downloadSettlementAttachment(r, attachment)}>
                {ATTACHMENT_CATEGORY_LABELS[attachment.category]}
              </Button>
            ))}
            {r.attachments.length > 2 && <Text type="secondary">另 {r.attachments.length - 2} 份</Text>}
          </Space>
        ) : <Text type="secondary">无</Text>,
    },
    ...[{
          title: '操作', key: 'actions', width: 150, fixed: 'right' as const,
          render: (_: unknown, r: Settlement) => (
            <Space size={4}>
              <Button type="link" size="small" onClick={() => setDetail(r)}>查看详情</Button>
              {isAdmin && <>
              <Popconfirm title="删除该结算记录？" description="附件一并删除。" okText="删除" okButtonProps={{ danger: true }} cancelText="取消" onConfirm={() => deleteMutation.mutate(r.id)}>
                <Button type="link" size="small" danger>删除</Button>
              </Popconfirm>
              </>}
            </Space>
          ),
        } as TableColumnsType<Settlement>[number]],
  ];

  return (
    <div className="finance-settlement-panel">
      <div className="finance-context-banner">
        <InfoCircleOutlined />
        <Text><Text strong>结算归档：</Text>按渠道记录应收/应付、结构化结算与退报周期、结款、开票和多份凭证。</Text>
      </div>
      <div className="finance-toolbar">
        <div className="finance-toolbar-filters">
          <Select
            allowClear placeholder="按结算对象筛选" className="finance-filter-partner"
            options={partnerOptions}
            value={filters.partner_id}
            onChange={(v) => setFilters((f) => ({ ...f, partner_id: v }))}
          />
          <Select
            allowClear placeholder="个人/渠道" style={{ width: 115 }}
            options={SETTLEMENT_PARTY_TYPE_OPTIONS}
            value={filters.party_type}
            onChange={(v) => setFilters((f) => ({ ...f, party_type: v }))}
          />
          <Select
            allowClear placeholder="代销/包销" style={{ width: 115 }}
            options={SETTLEMENT_TYPE_OPTIONS}
            value={filters.settlement_type}
            onChange={(v) => setFilters((f) => ({ ...f, settlement_type: v }))}
          />
          <Select
            allowClear placeholder="按方向筛选" style={{ width: 110 }}
            options={SETTLEMENT_DIRECTION_OPTIONS}
            value={filters.direction}
            onChange={(v) => setFilters((f) => ({ ...f, direction: v }))}
          />
          <Select
            allowClear placeholder="按状态筛选" className="finance-filter-status"
            options={SETTLEMENT_STATUS_OPTIONS}
            value={filters.status}
            onChange={(v) => setFilters((f) => ({ ...f, status: v }))}
          />
          <RangePicker
            onChange={(value) => setFilters((f) => ({
              ...f,
              settlement_from: value?.[0]?.format('YYYY-MM-DD'),
              settlement_to: value?.[1]?.format('YYYY-MM-DD'),
            }))}
          />
          <Input.Search placeholder="搜索系统/外部单号 / 发票号" allowClear className="finance-filter-search" onSearch={(v) => setFilters((f) => ({ ...f, q: v || undefined }))} />
          {!listQuery.isError && listQuery.data && <Text type="secondary">共 {listQuery.data.length} 条记录</Text>}
        </div>
        <Space>
          <Button icon={<ReloadOutlined />} onClick={() => listQuery.refetch()} loading={listQuery.isFetching}>刷新</Button>
          {isAdmin && <Button type="primary" icon={<PlusOutlined />} onClick={openCreate}>新增结算</Button>}
        </Space>
      </div>

      {listQuery.isError ? <FinanceListError
        title="渠道结算未能加载" error={listQuery.error}
        retry={() => void listQuery.refetch()} retrying={listQuery.isFetching}
      /> : <Table<Settlement>
        className="finance-data-table"
        rowKey="id"
        size="small"
        loading={listQuery.isLoading}
        columns={columns}
        dataSource={listQuery.data ?? []}
        pagination={false}
        scroll={{ x: 2500 }}
        locale={{ emptyText: '暂无结算记录（点「新增结算」登记渠道结算与退报周期）' }}
      />}

      <Modal
        title={(
          <div className="finance-settlement-modal-title">
            <span className="finance-settlement-modal-title-icon" aria-hidden><FileTextOutlined /></span>
            <div className="finance-settlement-modal-title-copy">
              <strong>{editing ? '编辑结算' : '新增结算'}</strong>
              <div className="finance-settlement-modal-meta">
                <span>{editing ? editing.system_no : '渠道结算'}</span>
                <i>·</i>
                <span>{editing ? '仅修改基础信息' : '系统编号保存后自动生成'}</span>
                {!editing && <><i>·</i><span>附件与信息一次保存</span></>}
              </div>
            </div>
            <span className="finance-settlement-modal-status">{editing ? '编辑中' : '待保存'}</span>
          </div>
        )}
        open={modalOpen}
        onCancel={() => { setModalOpen(false); setEditing(null); setPendingAttachments([]); }}
        width={900}
        centered
        destroyOnHidden
        className="finance-settlement-modal"
        rootClassName="finance-settlement-modal-root"
        footer={(
          <div className="finance-settlement-modal-footer">
            <span className="finance-settlement-modal-save-tip"><CheckCircleOutlined />{editing ? '修改内容会同步到结算记录' : '保存后附件与结算记录会一并归档'}</span>
            <Button onClick={() => { setModalOpen(false); setEditing(null); setPendingAttachments([]); }}>取消</Button>
            <Button type="primary" loading={saveMutation.isPending} onClick={() => form.submit()}>{editing ? '保存修改' : '保存结算'}</Button>
          </div>
        )}
      >
        <Form<SettlementFormValues> className="finance-settlement-form" form={form} layout="vertical" onFinish={(v) => saveMutation.mutate(v)} onValuesChange={handleSettlementValuesChange}>
          {!editing && <section className="finance-settlement-section finance-settlement-upload-first">
            <h3><span aria-hidden><PaperClipOutlined /></span>结算凭证</h3>
            <Alert
              className="finance-settlement-upload-note"
              type="info"
              showIcon
              message="有结算单时先上传，系统会识别外部单号、结算/退报周期和金额；已有人工内容会保留。没有附件也可以直接填写。"
            />
            <div className="finance-settlement-attachment-list">
              {pendingAttachments.length ? pendingAttachments.map((attachment) => (
                <div key={attachment.uid} className="finance-settlement-attachment-row">
                  <div className="finance-settlement-attachment-head">
                    <Select aria-label={`${attachment.file.name}的附件类型`} value={attachment.category} options={ATTACHMENT_CATEGORY_OPTIONS} onChange={(value) => updatePendingCategory(attachment.uid, value)} />
                    <div className="finance-settlement-attachment-name">
                      <Text>{attachment.file.name}</Text>
                      <Text type="secondary">{(attachment.file.size / 1024).toFixed(1)} KB</Text>
                    </div>
                    <div className="finance-settlement-attachment-actions">
                      {!attachment.isPrimary && attachment.category === 'settlement_sheet' && <Button type="link" size="small" onClick={() => setPrimaryPending(attachment.uid)}>改用此表识别</Button>}
                      <Button type="link" size="small" danger onClick={() => setPendingAttachments((items) => items.filter((item) => item.uid !== attachment.uid))}>移除</Button>
                    </div>
                  </div>
                  {attachment.previewState === 'loading' && <Alert className="finance-settlement-recognition" type="info" showIcon message="正在识别此结算单…" />}
                  {attachment.previewState === 'success' && attachment.preview && <Alert
                    className="finance-settlement-recognition"
                    type={attachment.preview.warnings.length ? 'warning' : 'success'}
                    showIcon
                    message={`此结算单识别结果 · ${attachment.preview.detail_count} 条明细（退报 ${attachment.preview.return_detail_count} 条）`}
                    description={<Space orientation="vertical" size={2}>
                      {attachment.preview.warnings.length > 0 && <Text>{attachment.preview.warnings.join('；')}</Text>}
                      {!!attachment.appliedFields?.length && <Text>已自动填入：{attachment.appliedFields.join('、')}</Text>}
                      {!!attachment.preservedFields?.length && <Text type="warning">已保留人工填写：{attachment.preservedFields.join('、')}</Text>}
                      {!attachment.appliedFields?.length && !attachment.preservedFields?.length && <Text>已完成识别，请核对下方信息。</Text>}
                    </Space>}
                  />}
                  {attachment.previewState === 'error' && <Alert className="finance-settlement-recognition" type="warning" showIcon message="此结算单未能自动识别，原文件仍会保存" description={attachment.previewError} />}
                </div>
              )) : <Text type="secondary">尚未选择附件。可以先上传，也可以跳过后直接填写。</Text>}
            </div>
            <div className="finance-settlement-upload-actions">
              <Upload showUploadList={false} accept=".pdf,.jpg,.jpeg,.png,.xls,.xlsx" beforeUpload={handleSettlementAttachment}>
                <Button icon={<UploadOutlined />}>{pendingAttachments.length ? '继续选择附件' : '选择并识别附件'}</Button>
              </Upload>
              <Text type="secondary">支持 PDF、JPG、PNG、XLS、XLSX，单个不超过 20 MB</Text>
            </div>
          </section>}

          <section className="finance-settlement-section">
            <h3><span aria-hidden><BankOutlined /></span>结算基础信息</h3>
            {partnersQuery.isError && <Alert
              className="finance-settlement-partner-alert"
              type="error"
              showIcon
              message="合作渠道加载失败，当前无法选择结算对象"
              description={<Space orientation="vertical" size={8}>
                <Text>请先重试；若系统刚完成升级，请确认数据库迁移已执行后再继续。</Text>
                <Button size="small" onClick={() => partnersQuery.refetch()} loading={partnersQuery.isFetching}>重试</Button>
              </Space>}
            />}
            {!partnersQuery.isLoading && !partnersQuery.isError && partnerOptions.length === 0 && <Alert
              className="finance-settlement-partner-alert"
              type="warning"
              showIcon
              message="尚未维护可用的合作渠道"
              description="请先到“合作渠道”维护结算对象，保存后再回来新增结算。"
            />}
            <div className="finance-settlement-form-grid">
            <Form.Item className="finance-settlement-span-2" name="partner_id" label="结算对象" rules={[{ required: true, message: '请选择结算对象' }]}>
              <Select
                options={partnerOptions}
                placeholder={partnersQuery.isError ? '合作渠道加载失败' : partnerOptions.length ? '选择合作方' : '暂无可用合作渠道'}
                showSearch
                optionFilterProp="label"
                onChange={handlePartnerChange}
                loading={partnersQuery.isLoading || partnersQuery.isFetching}
                disabled={partnersQuery.isError || (!partnersQuery.isLoading && partnerOptions.length === 0)}
                notFoundContent={partnersQuery.isError ? '加载失败，请重试' : partnersQuery.isLoading ? '正在加载合作渠道…' : '暂无可用合作渠道'}
              />
            </Form.Item>
            <Form.Item name="contract_id" label="关联合同">
              <Select allowClear options={contractOptions} loading={contractsQuery.isFetching} placeholder="选填" />
            </Form.Item>
            <Form.Item name="direction" label="收付方向" rules={[{ required: true }]}>
              <Select options={SETTLEMENT_DIRECTION_OPTIONS} />
            </Form.Item>
            <Form.Item name="party_type" label="结算对象类型" rules={[{ required: true }]}>
              <Select options={SETTLEMENT_PARTY_TYPE_OPTIONS} disabled={!!editing} />
            </Form.Item>
            {(selectedPartner?.sales_mode_policy ?? 'not_applicable') !== 'not_applicable' && <Form.Item
              name="settlement_type"
              label="销售模式"
              rules={[{ required: selectedPartner?.sales_mode_policy === 'required', message: '请选择代销或包销' }]}
            >
              <Select allowClear={selectedPartner?.sales_mode_policy !== 'required'} options={SETTLEMENT_TYPE_OPTIONS} placeholder="代销 / 包销" />
            </Form.Item>}
            <Form.Item label="系统结算单号">
              <Input disabled value={editing?.system_no} placeholder="保存后自动生成" />
            </Form.Item>
            <Form.Item className={(selectedPartner?.sales_mode_policy ?? 'not_applicable') === 'not_applicable' ? 'finance-settlement-wide' : 'finance-settlement-span-2'} name="external_no" label="外部平台单号">
              <Input placeholder="选填，格式不限" />
            </Form.Item>
            </div>
          </section>

          <section className="finance-settlement-section">
            <h3><span aria-hidden><CalendarOutlined /></span>周期与金额</h3>
            <div className="finance-settlement-period-grid">
            <Form.Item className="finance-settlement-period-half" name="settlement_period" label="结算周期" rules={[{ required: true, message: '请选择结算周期' }]}>
              <RangePicker style={{ width: '100%' }} />
            </Form.Item>
            <Form.Item className="finance-settlement-period-half" name="return_period" label="退报周期" dependencies={['return_deduction_amount']} rules={[({ getFieldValue }) => ({
              validator: (_rule, value) => getFieldValue('return_deduction_amount') > 0 && !value
                ? Promise.reject(new Error('有退报扣款时必须选择退报周期'))
                : Promise.resolve(),
            })]}>
              <RangePicker style={{ width: '100%' }} placeholder={['无退报可不填', '结束日期']} />
            </Form.Item>
            <Form.Item className="finance-settlement-period-third" name="gross_amount" label={selectedDirection === 'receivable' ? '报款金额' : '结算总额'} rules={[{ required: true, message: '请填写总额' }]}>
              <InputNumber min={0} precision={2} prefix="¥" style={{ width: '100%' }} />
            </Form.Item>
            <Form.Item className="finance-settlement-period-third" name="return_deduction_amount" label="退报扣款">
              <InputNumber min={0} precision={2} prefix="¥" style={{ width: '100%' }} />
            </Form.Item>
            <Form.Item className="finance-settlement-period-third" name="amount_due" label={selectedDirection === 'receivable' ? '应收金额' : '应付金额'}>
              <InputNumber precision={2} prefix="¥" disabled style={{ width: '100%' }} />
            </Form.Item>
            <Form.Item className="finance-settlement-period-wide" name="notes" label="备注">
              <Input placeholder="补充说明（选填）" />
            </Form.Item>
            </div>
          </section>
        </Form>
      </Modal>

      <Drawer
        title={detail ? `结算详情 · ${detail.system_no}` : '结算详情'}
        open={!!detail}
        onClose={() => setDetail(null)}
        size={760}
        extra={detail && isAdmin ? <Button onClick={() => openEdit(detail)}>编辑基础信息</Button> : null}
      >
        {detail && <Space orientation="vertical" size="large" style={{ width: '100%' }}>
          <section>
            <Divider titlePlacement="start" plain>结算信息</Divider>
            <Descriptions
              column={SETTLEMENT_DETAIL_COLUMNS} size="small" bordered
              styles={{ content: { wordBreak: 'break-word', overflowWrap: 'anywhere' } }}
              items={[
                { key: 'partner', label: '结算对象', children: detail.partner_name },
                { key: 'direction', label: '收付方向', children: SETTLEMENT_DIRECTION_LABELS[detail.direction] },
                { key: 'type', label: '销售模式', children: detail.settlement_type ? SETTLEMENT_TYPE_LABELS[detail.settlement_type] : '不适用' },
                { key: 'due', label: '应结金额', children: money(detail.amount_due) },
                { key: 'settlement-period', label: '结算周期', children: formatPeriod(detail.settlement_start_date, detail.settlement_end_date, detail.period) },
                { key: 'return-period', label: '退报周期', children: detail.return_start_date ? formatPeriod(detail.return_start_date, detail.return_end_date) : '无退报' },
                { key: 'gross', label: '结算总额', children: money(detail.gross_amount) },
                { key: 'deduction', label: '退报扣款', children: money(detail.return_deduction_amount) },
                { key: 'external-no', label: '外部单号', span: { xs: 1, sm: 2 }, children: detail.external_no || '—' },
                { key: 'notes', label: '备注', span: { xs: 1, sm: 2 }, children: detail.notes || '—' },
              ]}
            />
          </section>

          <section>
            <Divider titlePlacement="start" plain>附件</Divider>
            <Space orientation="vertical" style={{ width: '100%' }}>
              {detail.attachments.length ? detail.attachments.map((attachment) => (
                <Space key={attachment.id} wrap>
                  <Select disabled={!isAdmin} value={attachment.category} options={ATTACHMENT_CATEGORY_OPTIONS} onChange={(category) => updateAttachMutation.mutate({ id: detail.id, attachmentId: attachment.id, category })} style={{ width: 130 }} />
                  <Tooltip title={attachment.filename} trigger={['hover', 'focus']} styles={{ container: { overflowWrap: 'anywhere' } }}>
                    <Button type="link" icon={<DownloadOutlined />} onClick={() => downloadSettlementAttachment(detail, attachment)}>
                      <span style={{ maxWidth: 'min(240px, 60vw)', minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                        {attachment.filename}
                      </span>
                    </Button>
                  </Tooltip>
                  {attachment.is_primary ? <Tag color="blue">主结算单</Tag> : isAdmin && attachment.category === 'settlement_sheet' && <Button type="link" size="small" onClick={() => updateAttachMutation.mutate({ id: detail.id, attachmentId: attachment.id, isPrimary: true })}>设为主结算单</Button>}
                  {attachment.recognized === true && <Tag color="green">已识别</Tag>}
                  {attachment.recognized === false && <Tag color="orange">未识别</Tag>}
                  {isAdmin && <Popconfirm title="删除该附件？" onConfirm={() => delAttachMutation.mutate({ id: detail.id, attachmentId: attachment.id })}><Button type="link" danger size="small">删除</Button></Popconfirm>}
                </Space>
              )) : <Text type="secondary">暂无附件</Text>}
              {isAdmin && <Upload showUploadList={false} accept=".pdf,.jpg,.jpeg,.png,.xls,.xlsx" beforeUpload={handleSavedAttachment}>
                <Button icon={<UploadOutlined />} loading={uploadMutation.isPending}>上传附件（自动推荐分类）</Button>
              </Upload>}
            </Space>
          </section>

          <section>
            <Divider titlePlacement="start" plain>开票</Divider>
            <Space wrap>
              <SettlementInvoicePill status={detail.invoice_status} />
              {detail.invoice_no && <Text>发票号：{detail.invoice_no}</Text>}
              {detail.invoice_date && <Text>开票日期：{detail.invoice_date}</Text>}
              {isAdmin && <Button type="primary" onClick={openInvoiceRegister}>{detail.direction === 'receivable' ? '登记我方开票' : '登记收到发票'}</Button>}
            </Space>
          </section>

          <section>
            <Divider titlePlacement="start" plain>{detail.direction === 'receivable' ? '收款' : '付款'}</Divider>
            <Space wrap>
              <Tag color={detail.payment_status === 'paid' ? 'blue' : detail.payment_status === 'partial' ? 'gold' : 'default'}>{SETTLEMENT_PAYMENT_STATUS_LABELS[detail.payment_status]}</Tag>
              <Text>累计已结：{money(detail.paid_amount)}</Text>
              {detail.paid_date && <Text>最近日期：{detail.paid_date}</Text>}
              {isAdmin && detail.payment_status !== 'paid' && <Button type="primary" onClick={openPaymentRegister}>{detail.direction === 'receivable' ? '登记收款' : '登记付款'}</Button>}
            </Space>
          </section>

          <section>
            <Divider titlePlacement="start" plain>操作记录</Divider>
            {historyQuery.isLoading ? <Text type="secondary">加载中…</Text> : (historyQuery.data?.length ? historyQuery.data.map((item: SettlementHistory) => (
              <div key={item.id} className="finance-settlement-history-row">
                <Text>{item.action}</Text><Text type="secondary">{item.username || '系统'} · {dayjs(item.created_at).format('YYYY-MM-DD HH:mm')}</Text>
              </div>
            )) : <Text type="secondary">暂无操作记录</Text>)}
          </section>
        </Space>}
      </Drawer>

      <Modal title={detail?.direction === 'receivable' ? '登记我方开票' : '登记收到发票'} open={invoiceModalOpen} onCancel={() => setInvoiceModalOpen(false)} onOk={() => invoiceForm.submit()} confirmLoading={invoiceMutation.isPending} destroyOnHidden>
        <Form form={invoiceForm} layout="vertical" onFinish={(values) => invoiceMutation.mutate(values)}>
          <div className="finance-settlement-form-grid">
            <Form.Item name="invoice_date" label="开票日期" rules={[{ required: true }]}><DatePicker style={{ width: '100%' }} /></Form.Item>
            <Form.Item name="invoice_no" label="发票号"><Input /></Form.Item>
            <Form.Item name="invoice_title" label="发票抬头"><Input /></Form.Item>
            <Form.Item name="invoice_tax_no" label="纳税人识别号"><Input /></Form.Item>
            <Form.Item name="invoice_type" label="发票类型"><Select allowClear options={[{ label: '增值税普通发票', value: 'vat_normal' }, { label: '增值税专用发票', value: 'vat_special' }]} /></Form.Item>
            <Form.Item name="invoice_amount" label="开票金额"><InputNumber min={0} precision={2} prefix="¥" style={{ width: '100%' }} /></Form.Item>
          </div>
          <Form.Item name="invoice_item_name" label="发票内容"><Input /></Form.Item>
          <Form.Item label="发票文件" required extra="上传成功后自动把开票状态更新为已开票">
            <Upload showUploadList={false} accept=".pdf,.jpg,.jpeg,.png" beforeUpload={(file) => { if (validateInvoiceAttachment(file)) setPendingInvoiceFile(file); return Upload.LIST_IGNORE; }}>
              <Button icon={<UploadOutlined />}>{pendingInvoiceFile?.name || '选择发票文件'}</Button>
            </Upload>
          </Form.Item>
          <Form.Item name="notes" label="备注"><Input.TextArea rows={2} /></Form.Item>
        </Form>
      </Modal>

      <Modal title={detail?.direction === 'receivable' ? '登记收款' : '登记付款'} open={paymentModalOpen} onCancel={() => setPaymentModalOpen(false)} onOk={() => paymentForm.submit()} confirmLoading={paymentMutation.isPending} destroyOnHidden>
        <Form form={paymentForm} layout="vertical" onFinish={(values) => paymentMutation.mutate(values)}>
          <Form.Item name="amount" label="本次金额" rules={[{ required: true, message: '请输入本次金额' }]}><InputNumber min={0.01} precision={2} prefix="¥" style={{ width: '100%' }} /></Form.Item>
          <Form.Item name="paid_date" label={detail?.direction === 'receivable' ? '收款日期' : '付款日期'} rules={[{ required: true }]}><DatePicker style={{ width: '100%' }} /></Form.Item>
          <Form.Item name="on_time" label="是否按时"><Select allowClear options={[{ label: '按时', value: true }, { label: '逾期', value: false }]} /></Form.Item>
          <Form.Item label="收付款凭证（选填）"><Upload showUploadList={false} accept=".pdf,.jpg,.jpeg,.png" beforeUpload={(file) => { if (validateInvoiceAttachment(file, '收付款凭证')) setPendingPaymentFile(file); return Upload.LIST_IGNORE; }}><Button icon={<UploadOutlined />}>{pendingPaymentFile?.name || '选择凭证'}</Button></Upload></Form.Item>
          <Form.Item name="notes" label="备注"><Input.TextArea rows={2} /></Form.Item>
        </Form>
      </Modal>
    </div>
  );
}

// =========================================================================== //
// 退报款实收账：独立于订单发票与渠道结算，不刷新开票或结算查询。
// =========================================================================== //
const FINANCE_DETAIL_PAGE_SIZE = 20;
const DATE_FORMAT = 'YYYY-MM-DD';

interface ChannelReturnFormValues {
  partner_id: number;
  settlement_id?: number;
  period?: string;
  return_dates?: [Dayjs | null, Dayjs | null] | null;
  amount: string;
  received_date: Dayjs;
  reference_no?: string;
  notes?: string;
}

function ChannelReturnsPanel({ isAdmin }: { isAdmin: boolean }) {
  const queryClient = useQueryClient();
  const [form] = Form.useForm<ChannelReturnFormValues>();
  const [modalOpen, setModalOpen] = useState(false);
  const [filters, setFilters] = useState<ChannelReturnReceiptListParams>({});
  const [page, setPage] = useState(1);
  const params = { ...filters, page, page_size: FINANCE_DETAIL_PAGE_SIZE };
  const selectedPartnerId = Form.useWatch('partner_id', form);

  const partnersQuery = useQuery({
    queryKey: partnerQueryKeys.list(),
    queryFn: async () => (await listPartners()).data,
  });
  const partners = partnersQuery.data ?? [];
  const partnerOptions = partners.map(partner => ({ label: partner.name, value: partner.id }));
  const returnPartnerOptions = partners.filter(partner => partner.has_return_business === true)
    .map(partner => ({ label: partner.name, value: partner.id }));
  const canRegister = !partnersQuery.isError && returnPartnerOptions.length > 0;
  const selectedPartnerEligible = canRegister && returnPartnerOptions.some(({ value }) => value === selectedPartnerId);
  const settlementParams = { partner_id: selectedPartnerId };
  const settlementsQuery = useQuery({
    queryKey: settlementQueryKeys.list(settlementParams),
    queryFn: async () => (await listSettlements(settlementParams)).data,
    enabled: isAdmin && modalOpen && selectedPartnerEligible,
  });
  const receiptsQuery = useQuery({
    queryKey: channelReturnQueryKeys.list(params),
    queryFn: async () => (await listChannelReturnReceipts(params)).data,
  });
  const receipts = receiptsQuery.data;

  const createMutation = useMutation({
    mutationFn: createChannelReturnReceipt,
    onSuccess: async () => {
      message.success('已登记退报款实收');
      setModalOpen(false);
      setPage(1);
      await queryClient.invalidateQueries({ queryKey: channelReturnQueryKeys.all });
    },
    onError: error => message.error(getApiErrorMessage(error, '登记退报款失败')),
  });
  const deleteMutation = useMutation({
    mutationFn: deleteChannelReturnReceipt,
    onSuccess: async (_response, id) => {
      message.success('已删除误录的退报款');
      if (page > 1 && receipts?.rows.length === 1 && receipts.rows[0].id === id) setPage(page - 1);
      await queryClient.invalidateQueries({ queryKey: channelReturnQueryKeys.all });
    },
    onError: error => message.error(getApiErrorMessage(error, '删除退报款失败')),
  });

  const updateFilters = (patch: ChannelReturnReceiptListParams) => {
    setFilters(current => ({ ...current, ...patch }));
    setPage(1);
  };
  const openCreate = () => {
    form.resetFields();
    form.setFieldsValue({
      partner_id: returnPartnerOptions.some(option => option.value === filters.partner_id) ? filters.partner_id : undefined,
      received_date: dayjs(),
    });
    setModalOpen(true);
  };
  const submitReceipt = (values: ChannelReturnFormValues) => {
    if (createMutation.isPending || !canRegister) return;
    if (!returnPartnerOptions.some(option => option.value === values.partner_id)) {
      form.setFields([{ name: 'partner_id', errors: ['请选择已开启退报款业务的机构'] }]);
      return;
    }
    const payload: ChannelReturnReceiptPayload = {
      partner_id: values.partner_id,
      settlement_id: values.settlement_id ?? null,
      period: values.period?.trim() || null,
      return_start_date: values.return_dates?.[0]?.format(DATE_FORMAT) ?? null,
      return_end_date: values.return_dates?.[1]?.format(DATE_FORMAT) ?? null,
      amount: values.amount,
      received_date: values.received_date.format(DATE_FORMAT),
      reference_no: values.reference_no?.trim() || null,
      notes: values.notes?.trim() || null,
    };
    createMutation.mutate(payload);
  };

  const columns: TableColumnsType<ChannelReturnReceipt> = [
    { title: '收款日期', dataIndex: 'received_date', width: 110 },
    {
      title: '机构', dataIndex: 'partner_id', width: 170,
      render: (id: number) => <Text strong>{partners.find(partner => partner.id === id)?.name ?? `机构 #${id}`}</Text>,
    },
    { title: '实收金额', dataIndex: 'amount', width: 130, align: 'right', render: (amount: string) => <Text strong>{formatMoney(amount)}</Text> },
    { title: '退报期间', key: 'return_period', width: 200, render: (_, row) => (
      <Space orientation="vertical" size={0}>
        <Text>{row.period || '—'}</Text>
        {(row.return_start_date || row.return_end_date) && <Text type="secondary" className="finance-cell-secondary">
          {row.return_start_date ?? '未填起始日'} 至 {row.return_end_date ?? '未填截止日'}
        </Text>}
      </Space>
    ) },
    { title: '关联结算', dataIndex: 'settlement_id', width: 100, render: (id: number | null) => id == null ? '—' : `#${id}` },
    { title: '收款凭证号', dataIndex: 'reference_no', width: 145, ellipsis: true, render: (value: string | null) => value || '—' },
    { title: '备注', dataIndex: 'notes', width: 180, ellipsis: true, render: (value: string | null) => value || '—' },
    ...(isAdmin ? [{
      title: '操作', key: 'actions', width: 90,
      render: (_: unknown, row: ChannelReturnReceipt) => (
        <Popconfirm title="删除这笔退报款实收记录？" description="仅删除误录实收记录，不影响结算与开票。"
          okText="删除" okButtonProps={{ danger: true }} cancelText="取消"
          onConfirm={() => { if (!deleteMutation.isPending) deleteMutation.mutate(row.id); }}
        >
          <Button type="link" size="small" danger disabled={deleteMutation.isPending}>删除</Button>
        </Popconfirm>
      ),
    } as TableColumnsType<ChannelReturnReceipt>[number]] : []),
  ];
  const partnerError = partnersQuery.isError && <FinanceListError
    title="合作机构未能加载" error={partnersQuery.error}
    retry={() => void partnersQuery.refetch()} retrying={partnersQuery.isFetching}
  />;

  return (
    <Space orientation="vertical" size="middle" style={{ width: '100%' }}>
      <Alert type="info" showIcon title="退报款只入公司实收账，不开具发票，不计入可开票额度，不触发开票/冲红待办。" />
      <Row gutter={[12, 12]}>
        <Col xs={24} sm={12}><MetricCard label="退报实收笔数" value={receiptsQuery.isError ? '—' : receipts?.total ?? '—'} suffix="笔" loading={receiptsQuery.isLoading} /></Col>
        <Col xs={24} sm={12}><MetricCard label="累计退报实收金额" value={receiptsQuery.isError ? '—' : formatMoney(receipts?.total_amount, '—')} tone="success" loading={receiptsQuery.isLoading} /></Col>
      </Row>
      <div className="finance-toolbar-filters">
        <Select<number> aria-label="按机构筛选退报款" allowClear showSearch optionFilterProp="label"
          className="finance-filter-partner" placeholder="全部机构" options={partnerOptions} value={filters.partner_id}
          disabled={partnersQuery.isError} loading={partnersQuery.isFetching}
          onChange={partner_id => updateFilters({ partner_id })}
        />
        <RangePicker placeholder={['收款起始日期', '收款截止日期']} allowEmpty={[true, true]}
          onChange={dates => updateFilters({ date_from: dates?.[0]?.format(DATE_FORMAT), date_to: dates?.[1]?.format(DATE_FORMAT) })}
        />
        {isAdmin && <Button type="primary" icon={<PlusOutlined />} onClick={openCreate}>登记退报款</Button>}
      </div>
      {partnerError}
      {receiptsQuery.isError ? <FinanceListError
        title="退报款实收账未能加载" error={receiptsQuery.error}
        retry={() => void receiptsQuery.refetch()} retrying={receiptsQuery.isFetching}
      /> : <Table<ChannelReturnReceipt>
        className="finance-data-table" rowKey="id" size="small" columns={columns} dataSource={receipts?.rows ?? []}
        loading={receiptsQuery.isFetching} scroll={{ x: isAdmin ? 1125 : 1035 }}
        pagination={{ current: page, total: receipts?.total, pageSize: FINANCE_DETAIL_PAGE_SIZE, onChange: setPage, showSizeChanger: false }}
        locale={{ emptyText: '没有符合当前筛选条件的退报款实收记录' }}
      />}
      {isAdmin && <Modal title="登记退报款" open={modalOpen} destroyOnHidden
        okText="登记" onOk={() => form.submit()} confirmLoading={createMutation.isPending}
        okButtonProps={{ disabled: !canRegister }} cancelButtonProps={{ disabled: createMutation.isPending }}
        onCancel={() => { if (!createMutation.isPending) setModalOpen(false); }}
      >
        <Form<ChannelReturnFormValues> name="channel-return" form={form} layout="vertical" onFinish={submitReceipt} disabled={createMutation.isPending}>
          {partnerError}
          {!partnersQuery.isFetching && !partnersQuery.isError && !returnPartnerOptions.length && (
            <Alert type="warning" showIcon title="暂无开启退报款业务的机构" style={{ marginBottom: 12 }} />
          )}
          <Form.Item name="partner_id" label="机构" rules={[{ required: true, message: '请选择机构' }]}
            extra={<>仅列出已开启退报款业务的机构，可在 <Link to="/contracts">「合同与机构」</Link> 的「合作渠道」中配置。</>}
          >
            <Select showSearch optionFilterProp="label" options={returnPartnerOptions} placeholder="选择机构"
              loading={partnersQuery.isFetching} disabled={!canRegister || createMutation.isPending}
              onChange={() => form.setFieldValue('settlement_id', undefined)}
            />
          </Form.Item>
          {selectedPartnerEligible && settlementsQuery.isError && <FinanceListError
            title="可关联的结算记录未能加载" error={settlementsQuery.error}
            retry={() => void settlementsQuery.refetch()} retrying={settlementsQuery.isFetching}
          />}
          <Form.Item name="settlement_id" label="关联结算（可选）" extra="仅建立关联，不改变结算金额或状态。">
            <Select allowClear showSearch optionFilterProp="label" placeholder="选择该机构的结算记录"
              loading={selectedPartnerEligible && settlementsQuery.isFetching}
              disabled={!selectedPartnerEligible || settlementsQuery.isError || createMutation.isPending}
              options={(settlementsQuery.data ?? []).map(row => ({
                value: row.id,
                label: [row.system_no, row.period, row.settlement_no].filter(Boolean).join(' · '),
              }))}
            />
          </Form.Item>
          <Row gutter={12}>
            <Col xs={24} sm={12}>
              <Form.Item name="amount" label="实收金额（元）" rules={[
                { required: true, message: '请输入实收金额' },
                { validator: async (_, value?: string) => {
                  if (value != null && (!/^\d{1,10}(\.\d{1,2})?$/.test(value) || Number(value) <= 0)) {
                    throw new Error('请输入大于零的金额，最多 10 位整数和 2 位小数');
                  }
                } },
              ]}>
                <InputNumber stringMode min="0.01" max="9999999999.99" precision={2} style={{ width: '100%' }} />
              </Form.Item>
            </Col>
            <Col xs={24} sm={12}>
              <Form.Item name="received_date" label="收款日期" rules={[{ required: true, message: '请选择收款日期' }]}>
                <DatePicker style={{ width: '100%' }} />
              </Form.Item>
            </Col>
          </Row>
          <Form.Item name="period" label="退报期间（可选）"><Input maxLength={32} placeholder="例如 2026 年 8 月" /></Form.Item>
          <Form.Item name="return_dates" label="退报日期范围（可选）">
            <RangePicker allowEmpty={[true, true]} placeholder={['退报起始日期', '退报截止日期']} style={{ width: '100%' }} />
          </Form.Item>
          <Form.Item name="reference_no" label="收款凭证号（可选）"><Input maxLength={64} /></Form.Item>
          <Form.Item name="notes" label="备注（可选）"><Input.TextArea rows={2} /></Form.Item>
        </Form>
      </Modal>}
    </Space>
  );
}

// =========================================================================== //
// 中通库存补发运费对账
// =========================================================================== //
const MAKEUP_RESPONSIBILITY_OPTIONS = [
  { value: 'all', label: '全部责任归属' },
  { value: 'zto', label: '中通责任免运费' },
  { value: 'non_zto', label: '非中通责任正常计费' },
];

const makeupFreightColumns: TableColumnsType<MakeupFreightRow> = [
  { title: '期号', dataIndex: 'issue_number', width: 80 },
  { title: '订单号', key: 'order_no', width: 180,
    render: (_, row) => row.order_id != null
      ? <Link to={`/orders/${row.order_id}`}>{row.order_no || `#${row.order_id}`}</Link>
      : (row.order_no || '—'),
  },
  { title: '收件人', dataIndex: 'recipient_name', width: 110 },
  { title: '份数', key: 'copies', width: 90, align: 'right', render: (_, row) => (
    <Space orientation="vertical" size={0}>
      <Text>{row.copies}</Text>
      {row.shipped_quantity != null && row.shipped_quantity !== row.copies && <Text type="secondary" className="finance-cell-secondary">实发 {row.shipped_quantity}</Text>}
    </Space>
  ) },
  { title: '运单号', dataIndex: 'tracking_no', width: 175, render: (value: string | null) => value || <Text type="secondary">未关联运单</Text> },
  { title: '对账日期', key: 'reconciliation_date', width: 125, render: (_, row) => {
    const date = row.shipped_at || row.created_at;
    return date ? `${dayjs(date).format(DATE_FORMAT)} · ${row.shipped_at ? '实发' : '登记'}` : '—';
  } },
  { title: '责任归属', dataIndex: 'responsibility', width: 105, render: (value: MakeupResponsibility) => value === 'zto' ? '中通责任' : '非中通责任' },
  { title: '运费结算标识', key: 'settlement_label', width: 230, render: (_, row) => (
    <StatusPill tone={row.freight_exempt ? 'warning' : 'success'}>{row.settlement_label}</StatusPill>
  ) },
];

function MakeupFreightPanel() {
  const [filters, setFilters] = useState<MakeupFreightReconciliationParams>({});
  const [page, setPage] = useState(1);
  const params = { ...filters, page, page_size: FINANCE_DETAIL_PAGE_SIZE };
  const query = useQuery({
    queryKey: makeupFreightQueryKeys.list(params),
    queryFn: async () => (await getMakeupFreightReconciliation(params)).data,
  });
  const summary = query.isError ? undefined : query.data?.summary;
  const updateFilters = (patch: MakeupFreightReconciliationParams) => {
    setFilters(current => ({ ...current, ...patch }));
    setPage(1);
  };

  return (
    <Space orientation="vertical" size="middle" style={{ width: '100%' }}>
      <Row gutter={[12, 12]}>
        <Col xs={24} sm={12} md={8}><MetricCard label="补发总笔数" value={summary?.total_rows ?? '—'} suffix="笔"
          note={summary && `合计 ${summary.total_copies} 份`} loading={query.isLoading} /></Col>
        <Col xs={24} sm={12} md={8}><MetricCard label="中通责任免运费 / 应扣减运费" value={summary?.freight_exempt_rows ?? '—'} suffix="笔"
          note={summary && `合计 ${summary.freight_exempt_copies} 份`} tone="warning" loading={query.isLoading} /></Col>
        <Col xs={24} sm={12} md={8}><MetricCard label="正常计入中通运费" value={summary?.billable_rows ?? '—'} suffix="笔"
          note={summary && `合计 ${summary.billable_copies} 份`} tone="success" loading={query.isLoading} /></Col>
      </Row>
      <Text type="secondary">按实际出库日期筛选；未发记录按登记日期列示。未关联运单的记录仅供核对，结算时以已关联的运单为准。</Text>
      <div className="finance-toolbar-filters">
        <Select<MakeupResponsibility | 'all'> aria-label="按补发责任归属筛选" style={{ minWidth: 200 }}
          options={MAKEUP_RESPONSIBILITY_OPTIONS} value={filters.responsibility ?? 'all'}
          onChange={value => updateFilters({ responsibility: value === 'all' ? undefined : value })}
        />
        <RangePicker placeholder={['对账起始日期', '对账截止日期']} allowEmpty={[true, true]}
          onChange={dates => updateFilters({ start_date: dates?.[0]?.format(DATE_FORMAT), end_date: dates?.[1]?.format(DATE_FORMAT) })}
        />
      </div>
      {query.isError ? <FinanceListError
        title="中通补发运费对账未能加载" error={query.error}
        retry={() => void query.refetch()} retrying={query.isFetching}
      /> : <Table<MakeupFreightRow>
        className="finance-data-table" rowKey="id" size="small" columns={makeupFreightColumns} dataSource={query.data?.rows ?? []}
        loading={query.isFetching} scroll={{ x: 1095 }}
        pagination={{ current: page, total: query.data?.total, pageSize: FINANCE_DETAIL_PAGE_SIZE, onChange: setPage, showSizeChanger: false }}
        locale={{ emptyText: '没有符合当前筛选条件的中通补发记录' }}
      />}
    </Space>
  );
}

// =========================================================================== //
export default function FinanceManagement() {
  const { isAdmin } = useAuth();
  return (
    <div className="finance-page">
      <PageHeader
        title="财务工作台"
        description="集中处理订单发票、渠道结算、邮局回款、退报款实收与补发运费对账"
        actions={<Text type="secondary">{isAdmin ? '管理员 · 可登记与维护' : '只读模式'}</Text>}
      />
      <section className="finance-workspace">
        <Tabs
          className="finance-workspace-tabs"
          items={[
            { key: 'invoices', label: '订单发票', children: <InvoicesPanel isAdmin={isAdmin} /> },
            { key: 'settlements', label: '渠道结算', children: <SettlementsPanel isAdmin={isAdmin} /> },
            { key: 'postal-receipts', label: '邮局收款', children: <PostalReceiptsPanel /> },
            { key: 'channel-returns', label: '退报款实收账', children: <ChannelReturnsPanel isAdmin={isAdmin} /> },
            { key: 'makeup-freight', label: '中通补发运费对账', children: <MakeupFreightPanel /> },
            { key: 'source-fees', label: '运费来源核对', children: <OrderSources financeView /> },
          ]}
        />
      </section>
    </div>
  );
}
