import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, App, Button, Card, Col, Descriptions, Flex, Form, Input, InputNumber, Modal, Radio, Row, Skeleton,
  Table, Typography } from 'antd';
import dayjs from 'dayjs';
import { Link } from 'react-router-dom';
import { getApiErrorMessage } from '../api/errorMessage';
import { invalidateCirculationQueries } from '../api/invalidation';
import { getIssueInventory, inventoryQueryKey, recordInventoryMovement, warehouseLabels } from '../api/issueInventory';
import type { InventoryEntry, InventoryMovement, MovementKind, WarehouseBalance } from '../api/issueInventory';
import { StatusPill } from '../components/UiPrimitives';
import { useAuth } from '../contexts/AuthContext';

const labels: Record<InventoryEntry['kind'], string> = {
  opening: '期初', receipt: '印厂直入', revise_receipt: '直入更正', withdrawal: '领用', loss: '损耗',
  stocktake: '盘点', transfer: '转库入库', makeup: '补发出库',
};
const manualKinds: MovementKind[] = ['opening', 'receipt', 'withdrawal', 'loss', 'stocktake'];
const signed = (value: number) => value > 0 ? `+${value}` : String(value);
type MovementFields = Omit<InventoryMovement, 'warehouse' | 'version' | 'balance_before' | 'correction_of'>;
type Editing = { warehouse: WarehouseBalance['warehouse']; original?: InventoryEntry };

function BalanceCard({ row, onEdit }: { row: WarehouseBalance; onEdit?: () => void }) {
  return (
    <Card style={{ height: '100%' }} title={warehouseLabels[row.warehouse]} extra={onEdit && (
      <Button onClick={onEdit} aria-label={`${warehouseLabels[row.warehouse]}登记变动`}>登记变动</Button>
    )}>
      <Flex vertical gap={12}>
        <Flex align="center" wrap gap={12}>
          <Typography.Text strong style={{ fontSize: 20 }}>账面结存 {row.balance} 份</Typography.Text>
          {row.balance < 0 && <StatusPill tone="danger">缺口 {-row.balance} 份，请核对期初及入库</StatusPill>}
        </Flex>
        <Descriptions size="small" column={{ xs: 2, sm: 3, lg: 2, xl: 3 }} items={[
          { key: 'opening', label: '期初', children: row.opening ?? '未登记' },
          { key: 'received', label: '印厂直入', children: row.received },
          { key: 'adjustment', label: '盘点调整', children: signed(row.adjustment) },
          { key: 'issued', label: '领用', children: row.issued },
          { key: 'lost', label: '损耗', children: row.lost },
          ...(row.warehouse === 'zto' ? [
            { key: 'transferred', label: '转库入库', children: row.transferred },
            { key: 'makeup', label: '补发出库', children: row.makeup },
          ] : []),
        ]} />
      </Flex>
    </Card>
  );
}

function MovementDialog({ issueId, issueNumber, row, original, onClose }: {
  issueId: number; issueNumber: number; row: WarehouseBalance; original?: InventoryEntry; onClose: () => void;
}) {
  const client = useQueryClient();
  const { message } = App.useApp();
  const [form] = Form.useForm<MovementFields>();
  const [snapshot, setSnapshot] = useState(row);
  const kind = Form.useWatch('kind', form);
  const quantity = Form.useWatch('quantity', form);
  const outdated = row.version !== snapshot.version || row.balance !== snapshot.balance;
  const outgoing = kind === 'withdrawal' || kind === 'loss';
  const delta = (outgoing ? -quantity : quantity) - (original?.quantity ?? 0);
  const after = kind === 'stocktake' ? quantity : snapshot.balance + delta;
  const insufficient = outgoing && quantity > snapshot.balance;
  const save = useMutation({
    mutationFn: (values: MovementFields) => recordInventoryMovement(issueId, {
      ...values, warehouse: snapshot.warehouse, version: snapshot.version, balance_before: snapshot.balance,
      correction_of: original?.id,
    }),
    onSuccess: () => {
      message.success('已登记库存变动');
      onClose();
    },
    onSettled: () => invalidateCirculationQueries(client),
  });
  const openingLocked = row.opening != null || row.stocktaken;
  return (
    <Modal open title={`第${issueNumber}期 · ${warehouseLabels[row.warehouse]}${original ? '更正印厂直入' : '登记变动'}`}
      onCancel={onClose} closable={!save.isPending} mask={{ closable: !save.isPending }}
      keyboard={!save.isPending} cancelButtonProps={{ disabled: save.isPending }}
      onOk={() => form.submit()} okText="确认登记" confirmLoading={save.isPending}
      okButtonProps={{ disabled: outdated || insufficient || (kind === 'opening' && openingLocked) }}>
      <Form form={form} layout="vertical" initialValues={{ kind: original ? 'revise_receipt' : 'receipt' }} disabled={save.isPending}
        onFinish={values => {
          if (!save.isPending && !outdated && !insufficient) save.mutate(values);
        }}>
        {original && <Alert type="info" showIcon
          title={`原流水 #${original.id} · ${original.quantity} 份`}
          description="更正差额将同步调整本期印厂直入量和账面结存。填 0 可冲销误录，已盘点的库房请复核实存。" />}
        <Form.Item name="kind" hidden={!!original} label="变动类型" rules={[{ required: true }]}>
          <Radio.Group options={manualKinds.map(key => ({
            label: labels[key], value: key, disabled: key === 'opening' && openingLocked,
          }))} />
        </Form.Item>
        <Form.Item name="quantity" label={original ? '更正后份数' : kind === 'stocktake' ? '盘点实存份数' : '份数'}
          rules={[{ required: true, message: '请填写份数' }]}
          extra={kind === 'receipt'
            ? '只登记本期印厂直接送入库房、尚未计入发货、交付或转库核销的报纸。'
            : kind === 'opening' && '期初只录一次，请扣除台账中已有的入库记录。'}>
          <InputNumber min={original || kind === 'opening' || kind === 'stocktake' ? 0 : 1}
            max={10000000} precision={0} style={{ width: '100%' }} />
        </Form.Item>
        {kind === 'withdrawal' && <Form.Item name="destination" label="领用去向" preserve={false}>
          <Input maxLength={100} placeholder="部门、活动或关联单据" />
        </Form.Item>}
        <Form.Item name="reference" label="凭据编号">
          <Input maxLength={80} placeholder="同一期同一库房的编号只能使用一次" />
        </Form.Item>
        <Form.Item name="reason" label="变动说明" rules={[{ required: true, whitespace: true, message: '请填写凭据或原因' }]}>
          <Input.TextArea rows={2} maxLength={255} placeholder="填写凭据或原因" />
        </Form.Item>
        <Flex vertical gap={8}>
          <Typography.Text strong aria-live="polite">
            当前 {snapshot.balance} 份{quantity != null && ` → 登记后 ${after} 份`}
          </Typography.Text>
          {insufficient && <Typography.Text type="danger">库存不足，请先核对期初和入库记录</Typography.Text>}
          {outdated ? (
            <Alert type="warning" showIcon title="库存已变化，请按最新余额核对后登记"
              action={<Button onClick={() => { setSnapshot(row); save.reset(); }}>更新余额</Button>} />
          ) : save.isError && <Alert showIcon type="error" title={getApiErrorMessage(save.error, '登记失败')} />}
        </Flex>
      </Form>
    </Modal>
  );
}

function Ledger({ issueId }: { issueId: number }) {
  const { canMutate } = useAuth();
  const [editing, setEditing] = useState<Editing | null>(null);
  const query = useQuery({
    queryKey: inventoryQueryKey(issueId),
    queryFn: async () => (await getIssueInventory(issueId)).data,
  });
  if (query.isPending) return <Skeleton active />;
  if (query.isError) return (
    <Alert showIcon type="error" title="库存台账加载失败" description={getApiErrorMessage(query.error, '请稍后重试')}
      action={<Button onClick={() => void query.refetch()} loading={query.isFetching}>重试</Button>} />
  );
  const { balances, entries, issue_number } = query.data;
  const current = balances.find(row => row.warehouse === editing?.warehouse);
  const corrected = new Set(entries.map(row => row.correction_of));
  return (
    <Flex vertical gap={16}>
      <Row gutter={[16, 16]}>
        {balances.map(row => (
          <Col key={row.warehouse} xs={24} lg={12}>
            <BalanceCard row={row} onEdit={canMutate ? () => setEditing({ warehouse: row.warehouse }) : undefined} />
          </Col>
        ))}
      </Row>
      <Typography.Text type="secondary">
        中通转库、投诉及退款补发按核销和实寄自动记账。已交付的留存报用期初或盘点对齐库存，避免重复计入印厂直入。
      </Typography.Text>
      <Table<InventoryEntry> rowKey={row => `${row.kind}-${row.id}`} dataSource={entries}
        scroll={{ x: 880 }} pagination={{ pageSize: 15, hideOnSinglePage: true, showSizeChanger: false }}
        locale={{ emptyText: '本期暂无库存流水' }} columns={[
          { title: '库房', width: 96, render: (_, row) => warehouseLabels[row.warehouse] },
          { title: '类型', width: 130, render: (_, row) => (
            row.kind === 'receipt' || row.kind === 'revise_receipt' ? `${labels[row.kind]} #${row.id}` : labels[row.kind]
          ) },
          { title: '变动（份）', align: 'right', width: 96, render: (_, row) => <strong>{signed(row.delta)}</strong> },
          { title: '凭据与说明', render: (_, row) => (
            <Flex vertical gap={4} style={{ overflowWrap: 'anywhere' }}>
              <span>{[row.reference, row.reason, row.destination].filter(Boolean).join(' · ')}</span>
              {row.correction_of && <span>更正流水 #{row.correction_of} 至 {row.quantity} 份</span>}
              {canMutate && (row.kind === 'receipt' || row.kind === 'revise_receipt') && !corrected.has(row.id) &&
                <Button size="small" type="link" style={{ alignSelf: 'flex-start' }}
                  onClick={() => setEditing({ warehouse: row.warehouse, original: row })}>更正直入量</Button>}
              {row.kind === 'stocktake' && <span>盘点实存 {row.quantity} 份</span>}
              {row.shipping_detail_id && (
                <Link to={`/logistics/issues/${issueId}?section=actual&detailId=${row.shipping_detail_id}`}>发货明细 #{row.shipping_detail_id}</Link>
              )}
            </Flex>
          ) },
          { title: '时间', width: 160, render: (_, row) => row.created_at ? dayjs(row.created_at).format('YYYY-MM-DD HH:mm') : '待核对' },
          { title: '登记人', width: 124, render: (_, row) => row.user_name ?? '自动记账' },
        ]} />
      {canMutate && current && <MovementDialog issueId={issueId} issueNumber={issue_number} row={current} original={editing?.original}
        onClose={() => setEditing(null)} />}
    </Flex>
  );
}

export default function IssueInventory({ issueId }: { issueId: number }) {
  return <Ledger key={issueId} issueId={issueId} />;
}
