import { useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { Alert, App, Button, Flex, Form, Input, InputNumber, Modal, Select, Typography } from 'antd';
import { recordCirculation } from '../api/circulation';
import type { CirculationInput, CirculationItem, SceneTotal } from '../api/circulation';
import { getApiErrorMessage } from '../api/errorMessage';
import { invalidateCirculationQueries } from '../api/invalidation';

interface ReviewFields {
  quantity?: number;
  reason: string;
  split?: { scene: string; count: number }[];
}

export default function CirculationReview({ issueId, row, totals, close }: {
  issueId: number;
  row: CirculationItem;
  totals: SceneTotal[];
  close: () => void;
}) {
  const qc = useQueryClient();
  const { message } = App.useApp();
  const [form] = Form.useForm<ReviewFields>();
  const [error, setError] = useState('');
  const enterQuantity = row.action === 'print' || row.action === 'deliver' || row.action === 'demand';
  const label = row.action === 'demand' ? '原始需求份数' : row.action === 'print' ? '实际印刷份数' : '实际交付份数';
  const allocate = row.action === 'classify' || row.action === 'deliver';
  const choices = totals.filter(t => !['pending', 'makeup'].includes(t.scene))
    .map(t => ({ value: t.scene, label: `${t.group} · ${t.label}` }));
  const split = Object.entries(row.allocations).filter(([scene, count]) => scene !== 'pending' && count > 0)
    .map(([scene, count]) => ({ scene, count }));
  if (!split.length && allocate && row.quantity !== 0) {
    split.push({ scene: '', count: (row.quantity ?? row.planned ?? 0) - row.excluded });
  }
  const save = useMutation({
    mutationFn: (values: CirculationInput) => recordCirculation(issueId, values),
    onSuccess: async () => {
      await invalidateCirculationQueries(qc);
      message.success('已保存本期核对记录');
      close();
    },
    onError: cause => {
      setError(getApiErrorMessage(cause, '保存失败，请刷新后重试'));
      void invalidateCirculationQueries(qc);
    },
  });
  const submit = (values: ReviewFields) => {
    const body: CirculationInput = { key: row.key, token: row.token, reason: values.reason.trim() };
    if (enterQuantity) body.quantity = values.quantity;
    if (allocate) {
      const parts = values.split ?? [];
      const actual = (values.quantity ?? row.quantity ?? 0) - row.excluded;
      if (new Set(parts.map(p => p.scene)).size !== parts.length) {
        setError('分类重复，请合并相同类别的份数');
        return;
      }
      if (parts.reduce((total, p) => total + p.count, 0) !== actual) {
        setError(`已分配份数应合计 ${actual} 份`);
        return;
      }
      body.allocations = Object.fromEntries(parts.map(p => [p.scene, p.count]));
    }
    save.mutate(body);
  };
  return (
    <Modal open title={row.title} okText="确认保存" cancelText="取消" onOk={() => form.submit()}
      confirmLoading={save.isPending} onCancel={() => { if (!save.isPending) close(); }}>
      <Form form={form} layout="vertical" disabled={save.isPending}
        initialValues={{ quantity: enterQuantity ? row.quantity : undefined, split }}
        onFinish={submit} onValuesChange={() => setError('')}>
        <Typography.Paragraph type="secondary">{row.basis}</Typography.Paragraph>
        {row.planned != null && <Typography.Paragraph>
          {row.action === 'print' || row.action === 'demand' ? '报数' : '计划'} {row.planned} 份
          {row.quantity != null && ` · 当前记录 ${row.quantity} 份`}
          {row.excluded > 0 && ` · 已排除 ${row.excluded} 份`}
        </Typography.Paragraph>}
        {enterQuantity && (
          <Form.Item name="quantity" label={label}
            rules={[{ required: true, message: '请填写凭证上的实际份数' }]}>
            <InputNumber min={0} max={100000000} precision={0} style={{ width: '100%' }} />
          </Form.Item>
        )}
        {allocate && (
          <Form.List name="split">
            {(fields, { add, remove }) => (
              <>
                {fields.map(field => (
                  <Flex key={field.key} gap="small" align="start">
                    <Form.Item name={[field.name, 'scene']} style={{ flex: 1, minWidth: 0 }}
                      rules={[{ required: true, message: '请选择分类' }]}>
                      <Select aria-label="发行分类" placeholder="选择分类" options={choices} />
                    </Form.Item>
                    <Form.Item name={[field.name, 'count']} rules={[{ required: true, message: '请填份数' }]}>
                      <InputNumber aria-label="分类份数" min={1} precision={0} />
                    </Form.Item>
                    <Button onClick={() => remove(field.name)}>移除</Button>
                  </Flex>
                ))}
                <Form.Item>
                  <Button type="dashed" onClick={() => add()} disabled={fields.length >= choices.length}>拆分去向</Button>
                </Form.Item>
              </>
            )}
          </Form.List>
        )}
        <Form.Item label="凭证及差异原因" name="reason" rules={[{ required: true, whitespace: true, message: '请填写核对依据' }]}>
          <Input.TextArea maxLength={500} rows={3} showCount />
        </Form.Item>
        {error && <Alert type="error" showIcon title={error} />}
      </Form>
    </Modal>
  );
}
