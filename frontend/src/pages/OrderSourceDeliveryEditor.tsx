import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, Button, Checkbox, Input, Modal, Radio, Select, Space, Spin, Table, message } from 'antd';
import {
  getSourceDeliveryOptions, previewSourceDelivery, saveSourceDelivery, previewSourceDeliveryUndo,
  saveSourceDeliveryUndo, previewSourceDeliveryHistory, saveSourceDeliveryHistory,
} from '../api/orderSources';
import type {
  OrderSource, SourceDeliveryHistoryPayload, SourceDeliveryPayload, SourceDeliveryReview, SourceDeliveryUndoPayload,
} from '../api/orderSources';
import { getApiErrorMessage } from '../api/errorMessage';
import { invalidateOrderDomain } from '../api/invalidation';

export default function OrderSourceDeliveryEditor({ source, linkId, changeId, onClose }: { source: OrderSource; linkId?: number; changeId?: number; onClose: () => void }) {
  const qc = useQueryClient();
  const [issue, setIssue] = useState<number>();
  const [scope, setScope] = useState<'full_period' | 'from_issue' | 'history'>('from_issue');
  const [reason, setReason] = useState('');
  const [selected, setSelected] = useState<number[]>([]);
  const [confirmed, setConfirmed] = useState(false);
  const [review, setReview] = useState<{ body: SourceDeliveryPayload; value: SourceDeliveryReview } | null>(null);
  const [undoReview, setUndoReview] = useState<SourceDeliveryUndoPayload | null>(null);
  const options = useQuery({ queryKey: ['order-sources', source.id, 'delivery-options', linkId, source.version], enabled: !!linkId,
    queryFn: async () => (await getSourceDeliveryOptions(source.id, linkId!)).data });
  const onError = (error: unknown) => message.error(getApiErrorMessage(error, '投递核对失败，请重试'));
  const done = () => {
    void invalidateOrderDomain(qc, { includePostal: true, includeLogistics: true, includeFinance: true });
    message.success(scope === 'history' ? '已补录自首期中通周寄' : '投递安排已更新，历史记录已保留');
    onClose();
  };
  const preview = useMutation({ mutationFn: async (body: SourceDeliveryPayload) => ({ body, value: (await previewSourceDelivery(source.id, body)).data }), onSuccess: setReview, onError });
  const save = useMutation({ mutationFn: (body: SourceDeliveryPayload) => saveSourceDelivery(source.id, body), onSuccess: done, onError });
  const undoPreview = useMutation({ mutationFn: async (body: SourceDeliveryUndoPayload) => ({ ...body, expected_state: (await previewSourceDeliveryUndo(source.id, body)).data.expected_state }), onSuccess: setUndoReview, onError });
  const undoSave = useMutation({ mutationFn: (body: SourceDeliveryUndoPayload) => saveSourceDeliveryUndo(source.id, body), onSuccess: done, onError });
  const historyPreview = useMutation({
    mutationFn: async (body: SourceDeliveryHistoryPayload) => (await previewSourceDeliveryHistory(source.id, body)).data,
  });
  const historySave = useMutation({
    mutationFn: (body: SourceDeliveryHistoryPayload) => saveSourceDeliveryHistory(source.id, body),
    onSuccess: done,
    onError: () => { historyPreview.reset(); setConfirmed(false); },
  });
  const history = historyPreview.data;
  const historyError = historyPreview.error || historySave.error;
  const busy = preview.isPending || save.isPending || undoPreview.isPending || undoSave.isPending
    || historyPreview.isPending || historySave.isPending;
  const channel = options.data?.shipping_channel === 'post_office' ? 'zto_outsource' : 'post_office';
  const resetReview = () => {
    setReview(null);
    setUndoReview(null);
    historyPreview.reset();
    historySave.reset();
    setConfirmed(false);
  };
  return <Modal open title={changeId ? '撤回尚未执行的转投' : '确认或更正投递安排'} width={850}
    onCancel={onClose} footer={null} closable={!historySave.isPending} keyboard={!historySave.isPending}
    mask={{ closable: !historySave.isPending }}>
    <Space orientation="vertical" style={{ width: '100%' }}>
      {linkId && options.isLoading && <Spin aria-label="正在加载投递安排" />}
      {linkId && options.isError && <Alert type="error" title={getApiErrorMessage(options.error, '刊期加载失败')} action={<Button onClick={() => options.refetch()}>重试</Button>} />}
      {linkId && options.isSuccess && <>
        <span>{options.data.recipient_name} · {channel === 'zto_outsource' ? '原订阅为邮局投递' : '当前为中通，后续改为邮局'}</span>
        {channel === 'zto_outsource' && <Radio.Group aria-label="转投范围" value={scope} disabled={busy}
          options={[
            { value: 'full_period', label: '整个订期走中通', disabled: !options.data.full_period_available },
            { value: 'from_issue', label: '中途改走中通' },
            ...(options.data.history_start_date ? [{ value: 'history', label: '补录自首期中通周寄' }] : []),
          ]}
          onChange={event => {
            setScope(event.target.value);
            setIssue(event.target.value === 'full_period' ? options.data.full_period_issue : undefined);
            setSelected([]);
            setReason('');
            resetReview();
          }} />}
        {scope !== 'history' && (options.data.issues.length
          ? <Select aria-label="转投生效刊期" placeholder="选择正式生效刊期" style={{ width: '100%' }} value={issue} disabled={busy}
              options={options.data.issues.map(row => ({ value: row.issue_number, label: `第 ${row.issue_number} 期 · ${row.publish_date}` }))}
              onChange={value => { setIssue(value); setScope('from_issue'); setSelected([]); resetReview(); }} />
          : <Alert type="info" title="订期内没有可转投的后续刊期" />)}
      </>}
      {scope === 'history' && linkId && options.isSuccess && options.data.history_start_date && <>
        <Alert type="info" title={`从订阅首期第 ${options.data.full_period_issue} 期（${options.data.history_start_date}）开始`}
          description="仅适用于从首期就按周寄中通的订阅。历史期次保留原发货和报数记录，系统不会补建运单或增加实寄份数。" />
        <Input.TextArea aria-label="历史寄送依据" placeholder="填写已核对的周寄清单、期号范围等原始依据"
          value={reason} maxLength={1000} disabled={busy} onChange={e => { setReason(e.target.value); resetReview(); }} />
        <Button disabled={busy || !reason.trim()} loading={historyPreview.isPending} onClick={() => {
          resetReview();
          historyPreview.mutate({ version: source.version, link_id: linkId, reason });
        }}>预览历史履约</Button>
        {historyError && <Alert type="error" title={getApiErrorMessage(historyError, '补录核对失败，请重新预览')} />}
        {history && <>
          <Alert type="warning" title={`${history.recipient_name} · 每期 ${history.quantity} 份 · 中通周寄至 ${history.delivery_end}`}
            description={<>
              <div>{history.recipient_address} {history.recipient_phone}</div>
              <div>第 {history.effective_from_issue} 至 {history.history_through_issue} 期 · 历史 {history.history_count} 期，系统已关联实寄 {history.recorded_shipped_count} 期</div>
              <div>{history.next_issue ? `第 ${history.next_issue} 期（${history.next_date}）起可按原流程同步排发。` : '订期内暂无后续正式刊期。'}</div>
            </>} />
          <Checkbox checked={confirmed} disabled={busy} onChange={e => setConfirmed(e.target.checked)}>
            已核对原始寄送依据，确认从订阅首期即为中通周寄，历史补录后只能向后更正
          </Checkbox>
          <Button type="primary" disabled={busy || !confirmed} loading={historySave.isPending}
            onClick={() => historySave.mutate({ version: source.version, link_id: linkId, reason,
              expected_state: history.expected_state, history_confirmed: true })}>确认补录</Button>
        </>}
      </>}
      {scope !== 'history' && (changeId || options.isSuccess) && <>
      <Input.TextArea aria-label="投递变更依据" placeholder="填写转投、邮局手续或更正依据" maxLength={1000} disabled={busy} value={reason}
        onChange={e => { setReason(e.target.value); resetReview(); }} />
      <Button disabled={busy || !reason.trim() || (!!linkId && !issue)} loading={preview.isPending || undoPreview.isPending} onClick={() => {
        if (changeId) undoPreview.mutate({ version: source.version, change_id: changeId, reason });
        else preview.mutate({ version: source.version, reason, link_id: linkId!, effective_from_issue: issue!, shipping_channel: channel, scope, postal_delivery_ids: selected, postal_confirmed: false });
      }}>{changeId ? '预览撤回' : '预览投递变更'}</Button>
      {review && <>
        <Alert type="warning" title={`${review.value.recipient_name}：${review.value.effective_date} 起${channel === 'zto_outsource' ? '改用中通，邮局截止 ' + review.value.postal_until_date : '恢复邮局投递'}`}
          description={<>
            {review.value.recipient_address && <div>生效日收件信息 · {review.value.recipient_address} {review.value.recipient_phone}</div>}
            {review.value.warnings.join(' ')}
          </>} />
        {!!review.value.postal_records.length && <Table size="small" rowKey="id" pagination={false} dataSource={review.value.postal_records}
          rowSelection={{ selectedRowKeys: review.value.postal_records.filter(row => row.required || selected.includes(row.id)).map(row => row.id),
            getCheckboxProps: row => ({ disabled: busy || row.required }), onChange: ids => { setSelected(ids.map(Number)); setReview(null); setConfirmed(false); } }}
          columns={[{ title: '核对停投记录', dataIndex: 'delivery_no' }, { title: '收件资料', render: (_, row) => <div style={{ whiteSpace: 'normal' }}>{row.recipient_name} · {row.recipient_phone}<br />{row.recipient_address}</div> },
            { title: '现覆盖期', render: (_, row) => `${row.start || '未填'} 至 ${row.end || '未填'}` }]} />}
        <Checkbox checked={confirmed} disabled={busy} onChange={e => setConfirmed(e.target.checked)}>已核对选中邮局记录与实际停投/起投手续，确认生效边界</Checkbox>
        <Button type="primary" loading={save.isPending} disabled={!confirmed || busy} onClick={() => save.mutate({ ...review.body, expected_state: review.value.expected_state, postal_confirmed: true })}>确认投递变更</Button>
      </>}
      {undoReview && <Alert type="warning" title="恢复转投前的目标及邮局截止，撤回记录保留" description="如邮局手续已办理，请先确认恢复安排。"
        action={<Button type="primary" loading={undoSave.isPending} onClick={() => undoSave.mutate(undoReview)}>确认撤回</Button>} />}
      </>}
    </Space>
  </Modal>;
}
