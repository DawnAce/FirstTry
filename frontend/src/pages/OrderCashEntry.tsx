import { useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { Alert, Button, Form, Input, InputNumber, Modal, Space, message } from 'antd';
import { getApiErrorMessage } from '../api/errorMessage';
import { invalidateOrderDomain } from '../api/invalidation';
import { adjustOrderCash } from '../api/orders';
import type { PaymentOut, RefundOut } from '../api/orders';
import { effectiveCash, formatMoney } from '../utils/displayDictionary';
import dayjs from 'dayjs';

interface Props {
  orderId: number;
  entry: PaymentOut | RefundOut;
  canAdjust: boolean;
}

interface Fields {
  amount: number;
  reason: string;
}

export default function OrderCashEntry({ orderId, entry, canAdjust }: Props) {
  const queryClient = useQueryClient();
  const [form] = Form.useForm<Fields>();
  const [editing, setEditing] = useState<{ version: number; amount: string; voiding: boolean }>();
  const payment = 'collected_at' in entry;
  const current = effectiveCash(entry);
  const update = useMutation({
    mutationFn: (values: Fields) => adjustOrderCash(orderId, {
      kind: payment ? 'payment' : 'refund', entry_id: entry.id, expected_version: editing!.version,
      amount: editing!.voiding ? 0 : values.amount, reason: values.reason.trim(),
    }),
    onSuccess: async () => {
      setEditing(undefined);
      message.success('已更新流水和订单金额');
      await invalidateOrderDomain(queryClient, { orderId, includeFinance: true, includePostal: true });
    },
  });
  const open = (voiding: boolean) => {
    update.reset();
    setEditing({ version: entry.adjustments?.at(-1)?.version ?? 0, amount: current, voiding });
  };

  return <>
    {entry.adjustments?.map(row => (
      <p key={row.version}>
        {dayjs(row.created_at).format('YYYY-MM-DD HH:mm')} · 操作人 #{row.operator_id} · {formatMoney(row.amount_before)} → {formatMoney(row.amount_after)} · {row.reason}
      </p>
    ))}
    {canAdjust && Number(current) > 0 && <Space size="small">
      <Button type="link" size="small" onClick={() => open(false)}>更正金额</Button>
      <Button type="link" size="small" danger onClick={() => open(true)}>作废流水</Button>
    </Space>}
    {editing && <Modal open destroyOnHidden title={`${editing.voiding ? '作废' : '更正'}${payment ? '收款' : '退款'}流水 #${entry.id}`}
      onCancel={() => { if (!update.isPending) setEditing(undefined); }}
      okText={editing.voiding ? '确认作废' : '确认更正'} okButtonProps={{ danger: editing.voiding }}
      confirmLoading={update.isPending} onOk={() => form.submit()}>
      <p>原金额 {formatMoney(editing.amount)}。{payment ? '确认后重新计算累计实收。' : '确认后重算开票额度和冲红差额，原停发和补发安排继续生效。'}</p>
      <Form<Fields> form={form} layout="vertical" preserve={false} disabled={update.isPending}
        onFinish={values => { if (!update.isPending) update.mutate(values); }}>
        {!editing.voiding && <Form.Item name="amount" label="更正后金额"
          rules={[{ required: true, type: 'number', min: 0.01, message: '请填写更正后该笔流水的金额' }]}>
          <InputNumber precision={2} prefix="¥" style={{ width: '100%' }} />
        </Form.Item>}
        <Form.Item name="reason" label={editing.voiding ? '作废原因' : '更正原因'}
          rules={[{ required: true, whitespace: true, message: '请填写原因' }]}>
          <Input.TextArea rows={2} maxLength={500} />
        </Form.Item>
        {update.isError && <Alert type="error" title={getApiErrorMessage(update.error, '保存失败，请核对后重试')} />}
      </Form>
    </Modal>}
  </>;
}
