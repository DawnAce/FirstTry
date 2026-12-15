import { useId } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, Button, Descriptions, Flex, Modal, Spin, Table, Typography, message } from 'antd';
import { bulkVoidOrders, cancelOrder, previewOrderAction, refundOrder, voidOrder } from '../api/orders';
import type { BulkOpResult, OrderAction, OrderActionPreview } from '../api/orders';
import { invalidateOrderDomain } from '../api/invalidation';
import { sourceQueryKeys } from '../api/orderSources';
import { getApiErrorMessage } from '../api/errorMessage';
import { formatMoney, invoiceStatusMeta } from '../utils/displayDictionary';

type ReviewRequest = OrderAction & { orderId: number; label: string; bulkIds?: never }
  | { action: 'void'; payload: { reason: string }; bulkIds: number[]; label: string; orderId?: never };

async function loadPreview(request: ReviewRequest, signal: AbortSignal) {
  const ids = request.bulkIds ?? [request.orderId];
  const rows: OrderActionPreview[] = [];
  for (let start = 0; start < ids.length; start += 4) {
    const batch = await Promise.all(ids.slice(start, start + 4).map(async (id) => {
      const { data } = await previewOrderAction(id, request, signal);
      if (data.order_id !== id || data.action !== request.action || !data.preview_token) {
        throw new Error('预览结果与订单不一致，请重新核对');
      }
      return data;
    }));
    rows.push(...batch);
  }
  return rows;
}

async function submit(request: ReviewRequest, rows: OrderActionPreview[]): Promise<BulkOpResult | undefined> {
  if (request.bulkIds) {
    const tokens = Object.fromEntries(rows.map(row => [row.order_id, row.preview_token]));
    return (await bulkVoidOrders(request.bulkIds, request.payload.reason, tokens)).data;
  }
  const token = rows[0].preview_token;
  switch (request.action) {
    case 'refund':
      await refundOrder(request.orderId, { ...request.payload, preview_token: token });
      break;
    case 'cancel':
      await cancelOrder(request.orderId, request.payload.reason, token);
      break;
    case 'void':
      await voidOrder(request.orderId, request.payload.reason, token);
      break;
  }
}

function ImpactDetails({ row }: { row: OrderActionPreview }) {
  const selected = row.stop_scope === 'selected';
  const scope = selected ? `明细 #${row.item_ids.join('、#')}` : '整单';
  const start = row.stop_from_issue ? `第 ${row.stop_from_issue} 期起` : '全部未寄部分';
  return (
    <Flex vertical gap="small">
      <Alert showIcon type={row.stop_scope === 'none' ? 'info' : 'warning'}
        title={row.stop_scope === 'none' ? '继续按原计划投递' : `${scope} · ${start}停发`} />
      <Descriptions bordered size="small" column={{ xs: 1, sm: 2 }}>
        <Descriptions.Item label="本次退款">{formatMoney(row.refund_amount)}</Descriptions.Item>
        <Descriptions.Item label="累计退款">{formatMoney(row.refunded_amount_after)}</Descriptions.Item>
        <Descriptions.Item label="操作后净收">{formatMoney(row.net_paid_after)}</Descriptions.Item>
        <Descriptions.Item label="正票上限">{formatMoney(row.effective_invoicable_amount)}</Descriptions.Item>
        <Descriptions.Item label="剩余可开">{formatMoney(row.remaining_invoice_amount)}</Descriptions.Item>
        <Descriptions.Item label="发票状态">{invoiceStatusMeta[row.invoice_state].label}</Descriptions.Item>
        {row.stop_scope !== 'none' && <Descriptions.Item label="中通停发">{row.stopped_shipping_details} 条 · {row.stopped_quantity} 份</Descriptions.Item>}
        {row.stop_scope !== 'none' && <Descriptions.Item label="范围内已寄">{row.retained_shipped_quantity} 份</Descriptions.Item>}
        <Descriptions.Item label="取消待合寄">{row.cancelled_deferrals} 条</Descriptions.Item>
        <Descriptions.Item label="邮局待顶替">{row.vacated_postal_delivery_ids.length} 条</Descriptions.Item>
      </Descriptions>
      {Number(row.required_red_reversal_amount) > 0 &&
        <Alert type="error" showIcon title={`需冲红 ${formatMoney(row.required_red_reversal_amount)}，请到财务管理登记`} />}
      {row.vacated_postal_delivery_ids.length > 0 && <Typography.Text>
        邮局记录 #{row.vacated_postal_delivery_ids.join('、#')} 待顶替。无人接替时，原读者按赠阅收完当年剩余期数。
      </Typography.Text>}
      {row.makeup_quantity > 0 && <Alert type="info" showIcon title={`中通库存补发 ${row.makeup_quantity} 份`}
        description={row.freight_exempt ? '中通责任，免运费并核对扣减' : '非中通责任，正常计入运费'} />}
      {row.warnings.map(warning => <Alert key={warning} type="warning" title={warning} />)}
    </Flex>
  );
}

export default function OrderActionReview({ request, onBack, onDone }: {
  request: ReviewRequest;
  onBack: () => void;
  onDone: (result?: BulkOpResult) => void;
}) {
  const id = useId();
  const qc = useQueryClient();
  const title = request.action === 'refund' ? '退款' : request.action === 'cancel' ? '取消订单' : '作废';
  const preview = useQuery({
    // 每次打开从服务器重新读取。确认期间固定快照，防止后台刷新替换已核对的结果。
    queryKey: ['order-action-preview', id],
    queryFn: ({ signal }) => loadPreview(request, signal),
    staleTime: Infinity,
    gcTime: 0,
    retry: false,
  });
  const refresh = () => {
    void invalidateOrderDomain(qc, {
      orderId: request.orderId, includeFinance: true, includePostal: true, includeLogistics: true,
    });
    void qc.invalidateQueries({ queryKey: sourceQueryKeys.all });
  };
  const save = useMutation({
    mutationFn: (rows: OrderActionPreview[]) => submit(request, rows),
    retry: false,
    onSuccess: (result) => {
      refresh();
      if (!result) message.success(`${title}已完成`);
      onDone(result);
    },
    onError: refresh,
  });
  const rows = preview.data ?? [];
  const canSave = rows.length > 0 && !preview.isFetching && !preview.isError && save.isIdle;
  const makeup = request.action === 'refund' ? request.payload.makeup : null;
  return (
    <Modal open title={`${title}影响预览 · ${request.label}`} width={request.bulkIds ? 880 : 660}
      closable={!save.isPending} keyboard={!save.isPending} mask={{ closable: false }}
      onCancel={() => { if (!save.isPending) onBack(); }}
      cancelText="返回修改" cancelButtonProps={{ disabled: save.isPending }}
      okText={`确认${request.bulkIds ? '批量' : ''}${title}${makeup ? '并补发' : ''}`}
      confirmLoading={save.isPending} okButtonProps={{ danger: true, disabled: !canSave }}
      onOk={() => { if (canSave) save.mutate(rows); }}>
      <Flex vertical gap="middle">
        {request.payload.reason && <Typography.Text>原因 {request.payload.reason}</Typography.Text>}
        {preview.isFetching ? <Spin /> : preview.isError ? (
          <Alert showIcon type="error" title="影响预览失败" description={getApiErrorMessage(preview.error, '请核对订单状态')}
            action={<Button onClick={() => void preview.refetch()}>重试</Button>} />
        ) : request.bulkIds ? (
          <Table<OrderActionPreview> rowKey="order_id" size="small" dataSource={rows}
            pagination={{ pageSize: 8, hideOnSinglePage: true }} scroll={{ x: 620 }}
            expandable={{ expandedRowRender: row => <ImpactDetails row={row} /> }}
            columns={[
              { title: '订单', render: (_, row) => `#${row.order_id}` },
              { title: '净收', render: (_, row) => formatMoney(row.net_paid_after) },
              { title: '需冲红', render: (_, row) => formatMoney(row.required_red_reversal_amount) },
              { title: '停发份数', dataIndex: 'stopped_quantity' },
              { title: '取消合寄', dataIndex: 'cancelled_deferrals' },
              { title: '邮局待顶替', render: (_, row) => row.vacated_postal_delivery_ids.length },
              { title: '提示', render: (_, row) => row.warnings.join('、') || '—' },
            ]} />
        ) : rows[0] && <ImpactDetails row={rows[0]} />}
        {makeup && <Typography.Text>
          第 {makeup.issue_numbers.join('、')} 期，每期 {makeup.copies} 份 · {makeup.recipient_name} {makeup.recipient_phone} · {makeup.recipient_address}
        </Typography.Text>}
        {save.isError && <Alert type="error" showIcon title={getApiErrorMessage(save.error, '提交失败，请重新核对订单记录')}
          description="请先核对最新记录，返回修改后重新预览。" />}
      </Flex>
    </Modal>
  );
}
