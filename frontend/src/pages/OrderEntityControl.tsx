import { useState } from 'react';
import { Button, Form, Input, Modal, Select, Space, Typography, message } from 'antd';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { confirmOrderEntity } from '../api/orders';
import type { OrderOut } from '../api/orders';
import type { EntityCode } from '../api/financialEntities';
import { getApiErrorMessage } from '../api/errorMessage';
import { invalidateOrderDomain } from '../api/invalidation';
import { entityLabel, entityNames, entityOptions } from '../utils/displayDictionary';

interface Confirmation {
  entity_code: EntityCode;
  reason?: string;
}

export default function OrderEntityControl({ order, isAdmin }: { order: OrderOut; isAdmin: boolean }) {
  const client = useQueryClient();
  const [form] = Form.useForm<Confirmation>();
  const [previous, setPrevious] = useState<OrderOut | null>(null);
  const selected = Form.useWatch('entity_code', form);
  const needsReason = !!previous && selected !== previous.entity_code &&
    (Number(previous.paid_amount) > 0 || Number(previous.normal_invoiced_amount) > 0);
  const save = useMutation({
    mutationFn: ({ before, values }: { before: OrderOut; values: Confirmation }) =>
      confirmOrderEntity(before.id, {
        ...values,
        expected_code: before.entity_code ?? null,
        expected_confirmed: !!before.entity_confirmed,
      }),
    onSuccess: async () => {
      setPrevious(null);
      await invalidateOrderDomain(client, { orderId: order.id, includeFinance: true });
      message.success('我方主体已确认');
    },
    onError: error => message.error(getApiErrorMessage(error, '主体确认失败')),
  });

  return (
    <>
      <Space wrap style={{ marginBottom: 12 }}>
        <Typography.Text type="secondary">我方主体</Typography.Text>
        <Typography.Text strong title={order.entity_code ? entityNames[order.entity_code] : undefined}>
          {entityLabel(order.entity_code)}
        </Typography.Text>
        {isAdmin && <Button type="link" size="small" onClick={() => setPrevious(order)}>
          {order.entity_confirmed ? '更正主体' : '确认主体'}
        </Button>}
      </Space>
      <Modal open={!!previous} onCancel={() => setPrevious(null)} onOk={() => form.submit()}
        title="确认收款及开票主体" okText="确认" confirmLoading={save.isPending} destroyOnHidden>
        <Form form={form} layout="vertical" clearOnDestroy initialValues={{ entity_code: previous?.entity_code }}
          onFinish={values => previous && save.mutate({ before: previous, values })}>
          <Form.Item name="entity_code" label="我方主体" rules={[{ required: true, message: '请选择主体' }]}
            extra="确认后，收款与发票均按所选主体归集。">
            <Select options={entityOptions} placeholder="按对方要求选择" />
          </Form.Item>
          <Form.Item name="reason" label="确认依据或更正原因"
            rules={[{ required: needsReason, whitespace: true, message: '已收款或开票，请填写变更原因' }]}>
            <Input.TextArea rows={2} maxLength={500} />
          </Form.Item>
        </Form>
      </Modal>
    </>
  );
}
