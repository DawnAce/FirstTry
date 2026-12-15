import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, Button, Card, Col, Descriptions, Form, Input, Modal, Row, Skeleton, message } from 'antd';
import { entityQueryKey, getFinancialEntities, updateFinancialEntity } from '../api/financialEntities';
import type { FinancialEntity } from '../api/financialEntities';
import { getApiErrorMessage } from '../api/errorMessage';

const fields = [
  { key: 'tax_no', label: '纳税人识别号', maxLength: 64 },
  { key: 'registered_address', label: '注册地址', maxLength: 255 },
  { key: 'phone', label: '联系电话', maxLength: 64 },
  { key: 'bank_name', label: '开户银行', maxLength: 128 },
  { key: 'bank_account', label: '银行账号', maxLength: 64 },
] as const;

type ProfileValues = Pick<FinancialEntity, (typeof fields)[number]['key']>;

export default function FinancialEntities() {
  const client = useQueryClient();
  const [editing, setEditing] = useState<FinancialEntity | null>(null);
  const [form] = Form.useForm<ProfileValues>();
  const query = useQuery({
    queryKey: entityQueryKey,
    queryFn: async () => (await getFinancialEntities()).data,
    gcTime: 0,
  });
  const save = useMutation({
    mutationFn: ({ entity, values }: { entity: FinancialEntity; values: ProfileValues }) =>
      updateFinancialEntity(entity.code, { ...values, version: entity.version }),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: entityQueryKey });
      setEditing(null);
      message.success('主体资料已保存');
    },
    onError: error => message.error(getApiErrorMessage(error, '保存失败')),
  });

  if (query.isPending) return <Skeleton active />;
  if (query.isError || query.data.length !== 2) {
    return <Alert type="error" showIcon title="主体档案加载不完整"
      description={query.isError && getApiErrorMessage(query.error, '加载失败')}
      action={<Button onClick={() => void query.refetch()} loading={query.isFetching}>重试</Button>} />;
  }
  return (
    <Row gutter={[16, 16]}>
      {query.data.map(entity => (
        <Col key={entity.code} xs={24} xl={12}>
          <Card
            title={<span style={{ whiteSpace: 'normal' }}>{entity.name}</span>}
            extra={<Button type="link" onClick={() => setEditing(entity)}>编辑资料</Button>}
          >
            <Descriptions column={1} size="small" items={fields.map(({ key, label }) => ({
              key, label, children: entity[key] || '待补充',
            }))} />
          </Card>
        </Col>
      ))}
      <Modal open={!!editing} title={editing?.name} onCancel={() => setEditing(null)}
        onOk={() => form.submit()} okText="保存" confirmLoading={save.isPending} destroyOnHidden>
        <Form form={form} initialValues={editing ?? {}} layout="vertical" clearOnDestroy
          onFinish={values => editing && save.mutate({ entity: editing, values })}>
          {fields.map(({ key, label, maxLength }) => (
            <Form.Item key={key} name={key} label={label}>
              <Input maxLength={maxLength} />
            </Form.Item>
          ))}
        </Form>
      </Modal>
    </Row>
  );
}
