import { useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Alert, Button, Card, Collapse, DatePicker, Drawer, Empty, Flex, Form, InputNumber, List, Modal,
  Popconfirm, Select, Space, Steps, Table, Tag, Tooltip, Typography, Upload, message,
} from 'antd';
import {
  ArrowLeftOutlined, CheckCircleOutlined, DownloadOutlined, FileAddOutlined, InboxOutlined,
  ThunderboltOutlined, UploadOutlined,
} from '@ant-design/icons';
import type { TableColumnsType, UploadFile } from 'antd';
import dayjs, { type Dayjs } from 'dayjs';
import { useAuth } from '../contexts/AuthContext';
import { invalidatePostalChangeDomain } from '../api/invalidation';
import { getApiErrorMessage } from '../api/errorMessage';
import {
  activateSubImport, createSubBatch, createSubImport, downloadSubArtifact, generateSubBatch,
  getSubBatch, getSubImportIssues, getSubImportRecords, listSubArtifacts, listSubBatches,
} from '../api/subscription';
import type {
  Artifact, BatchStatus, ImportStatus, ImportVersion, IssueLevel, BatchDetail, PostalTerm, SubBatch, SubRecord, ValidationIssue,
} from '../api/subscription';
import { DrawerTitle, PageHeader, StatusPill } from '../components/UiPrimitives';
import SubscriptionDistributionUnitsModal from '../components/SubscriptionDistributionUnitsModal';

const { Title, Text } = Typography;

const BATCH_STATUS_META: Record<BatchStatus, { label: string; color: string }> = {
  draft: { label: '草稿', color: 'default' },
  pending_validation: { label: '待设为有效', color: 'orange' },
  ready: { label: '可生成', color: 'cyan' },
  generated: { label: '已生成', color: 'green' },
  archived: { label: '已归档', color: 'default' },
};

const IMPORT_STATUS_META: Record<ImportStatus, { label: string; color: string }> = {
  uploading: { label: '上传中', color: 'default' },
  parsing: { label: '解析中', color: 'processing' },
  validation_failed: { label: '校验失败', color: 'red' },
  validation_passed: { label: '校验通过', color: 'blue' },
  active: { label: '当前有效', color: 'green' },
  superseded: { label: '已被替代', color: 'default' },
};

const ISSUE_META: Record<IssueLevel, { label: string; color: string }> = {
  block: { label: '阻断', color: 'red' },
  warn: { label: '警告', color: 'orange' },
  info: { label: '提示', color: 'blue' },
};

const ARTIFACT_LABEL: Record<string, string> = {
  workbook: '汇总 + 明细 + 申请',
  postal_summary: '北京局订报汇总表',
  region_detail: '地区集订分送表',
  zip: '完整压缩包',
};

function errText(err: unknown): string {
  return getApiErrorMessage(err, '操作失败');
}

/** 新建批次弹窗 */
function BatchCreateModal({ open, onClose }: { open: boolean; onClose: () => void }) {
  const qc = useQueryClient();
  const [form] = Form.useForm();
  const mut = useMutation({
    mutationFn: (v: { month: Dayjs; unit_price?: number; make_date?: Dayjs }) =>
      createSubBatch({
        year: v.month.year(), start_month: v.month.month() + 1,
        make_date: v.make_date ? v.make_date.format('YYYY-MM-DD') : null,
        unit_price: v.unit_price ?? null,
      }),
    onSuccess: () => {
      message.success('订报批次已创建');
      qc.invalidateQueries({ queryKey: ['subBatches'] });
      form.resetFields();
      onClose();
    },
    onError: (e) => message.error(errText(e)),
  });
  return (
    <Modal title="新建订报批次" open={open} onCancel={onClose} onOk={() => form.submit()}
      okText="创建" confirmLoading={mut.isPending} destroyOnHidden>
      <Form form={form} layout="vertical" onFinish={(v) => mut.mutate(v)}>
        <Flex gap={12} wrap>
          <Form.Item name="month" label="订阅起始年月" rules={[{ required: true }]} style={{ width: 200 }}>
            <DatePicker picker="month" style={{ width: '100%' }} placeholder="选择起投年月" />
          </Form.Item>
        </Flex>
        <Flex gap={12} wrap>
          <Form.Item name="make_date" label="制作日期（可选）" style={{ width: 180 }}>
            <DatePicker style={{ width: '100%' }} />
          </Form.Item>
          <Form.Item name="unit_price" label="每份完整订期单价（可选）" style={{ width: 200 }}>
            <InputNumber style={{ width: '100%' }} min={0} precision={2} placeholder="缺省按 份×月×20" />
          </Form.Item>
        </Flex>
      </Form>
    </Modal>
  );
}

/** 校验问题抽屉 */
function IssuesDrawer({ versionId, open, onClose }: { versionId: number | null; open: boolean; onClose: () => void }) {
  const q = useQuery({
    queryKey: ['subIssues', versionId],
    queryFn: () => getSubImportIssues(versionId as number).then((r) => r.data),
    enabled: open && versionId != null,
  });
  const cols: TableColumnsType<ValidationIssue> = [
    { title: '级别', dataIndex: 'level', width: 80, render: (l: IssueLevel) => <Tag color={ISSUE_META[l].color}>{ISSUE_META[l].label}</Tag> },
    {
      title: '来源 / 行号', key: 'location', width: 132,
      render: (_: unknown, issue) => [issue.source, issue.row_no != null ? `第 ${issue.row_no} 行` : null].filter(Boolean).join(' · ') || '—',
    },
    { title: '字段', dataIndex: 'field', width: 108, render: (v) => v || '—' },
    {
      title: '说明', dataIndex: 'message', width: 340,
      onCell: () => ({ style: { whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' } }),
    },
  ];
  return (
    <Drawer title={(
      <DrawerTitle
        icon="⚠️"
        title="校验问题"
        description={`来源版本 ${versionId ? `#${versionId}` : '未选择'} · 按来源行定位`}
        tone="warning"
        status={<StatusPill tone={(q.data?.length ?? 0) > 0 ? 'warning' : 'success'}>{q.isLoading ? '加载中' : `${q.data?.length ?? 0} 条`}</StatusPill>}
      />
    )} size={720} open={open} onClose={onClose} destroyOnHidden rootClassName="app-drawer-root"
      footer={(
        <div className="app-drawer-footer">
          <span className="app-drawer-footer-tip"><b>✓</b>按来源、行号和字段核对原始文件</span>
          <Button onClick={onClose}>关闭</Button>
        </div>
      )}>
      <Table<ValidationIssue> rowKey="id" size="small" loading={q.isLoading}
        columns={cols} dataSource={q.data ?? []} tableLayout="fixed" scroll={{ x: 660 }} pagination={{ pageSize: 20 }} />
    </Drawer>
  );
}

/** 明细预览抽屉（只读，解析出的全部记录） */
function RecordsDrawer({ versionId, batch, onClose }: {
  versionId: number | null; batch: BatchDetail; onClose: () => void;
}) {
  const open = versionId != null;
  const existing = batch.versions.find((v) => v.id === versionId)?.summary_json?.existing_deliveries;
  const q = useQuery({
    queryKey: ['subRecords', versionId],
    queryFn: () => getSubImportRecords(versionId as number).then((r) => r.data),
    enabled: open && versionId != null,
  });
  const cols: TableColumnsType<SubRecord> = [
    { title: '地区', dataIndex: 'region_name', width: 88, render: (v) => v || '—' },
    { title: '姓名', dataIndex: 'name', width: 104 },
    { title: '电话', dataIndex: 'phone', width: 128, render: (v) => v || '—' },
    {
      title: '地址', key: 'address', width: 300, ellipsis: { showTitle: false },
      render: (_: unknown, record) => {
        const address = [record.province, record.city, record.district, record.address].filter(Boolean).join(' ');
        return address ? (
          <Tooltip title={address} trigger={['hover', 'focus']}>
            <span tabIndex={0} style={{ display: 'block', overflow: 'hidden', textOverflow: 'ellipsis' }}>{address}</span>
          </Tooltip>
        ) : '—';
      },
    },
    {
      title: '拟报截止 / 台账', width: 148,
      render: (_, record) => {
        const month = batch.start_month + (record.months ?? (13 - batch.start_month)) - 1;
        return <Space>{dayjs(new Date(batch.year, month, 0)).format('YYYY-MM-DD')}
          {existing?.[record.id] && <Tag>已登记</Tag>}</Space>;
      },
    },
    { title: '份数', dataIndex: 'copies', width: 64, align: 'right' },
    { title: '金额', dataIndex: 'amount', width: 100, align: 'right', render: (v) => (v != null ? `¥${v}` : '—') },
    {
      title: '渠道 / 来源', key: 'source', width: 132,
      render: (_: unknown, record) => [record.source_channel, record.source_file_role && `来源 ${record.source_file_role} 第 ${record.source_row} 行`].filter(Boolean).join(' · ') || '—',
    },
  ];
  return (
    <Drawer title={(
      <DrawerTitle
        icon="📋"
        title="解析明细"
        description={`来源版本 ${versionId ? `#${versionId}` : '未选择'} · 只读预览`}
        status={<StatusPill tone="info">{q.isLoading ? '加载中' : `${q.data?.length ?? 0} 条记录`}</StatusPill>}
      />
    )} size={980} open={open} onClose={onClose} destroyOnHidden rootClassName="app-drawer-root"
      footer={(
        <div className="app-drawer-footer">
          <span className="app-drawer-footer-tip"><b>✓</b>展示当前版本解析出的全部投递记录</span>
          <Button onClick={onClose}>关闭</Button>
        </div>
      )}>
      <Table<SubRecord> rowKey="id" size="small" loading={q.isLoading}
        columns={cols} dataSource={q.data ?? []} scroll={{ x: 1100 }}
        pagination={{ pageSize: 50, showTotal: (t) => `共 ${t} 条` }} />
    </Drawer>
  );
}

function TermReview({ version, batch, onCancel, onConfirm, pending }: {
  version: ImportVersion | null;
  batch: SubBatch;
  onCancel: () => void;
  onConfirm: (id: number) => void;
  pending: boolean;
}) {
  const summary = version?.summary_json;
  const start = dayjs(new Date(batch.year, batch.start_month - 1, 1)).format('YYYY-MM-DD');
  return (
    <Modal title={`核对 V${version?.version_no ?? ''} 订期并设为有效`} open={!!version} width={680}
      onCancel={onCancel} onOk={() => version && onConfirm(version.id)} confirmLoading={pending}
      okText="确定并设为有效" destroyOnHidden>
      <Space orientation="vertical" size="middle" style={{ width: '100%' }}>
        {summary?.review_notes?.map((note, index) => <Alert key={index} type="warning" showIcon title={note} />)}
        {!!summary?.existing_copies && <Alert type="info" showIcon
          title={`其中 ${summary.existing_copies} 份已有投递记录，沿用原台账，接续部分按下列订期办理。`} />}
        {summary?.monthly_copies && <div>
          <Text strong>每月投递份数 · 共 {summary.copy_months} 份月</Text>
          <Flex wrap gap={8} style={{ marginTop: 8 }}>
            {summary.monthly_copies.map((copies, index) => index + 1 >= batch.start_month &&
              <Tag key={index}>{index + 1} 月 {copies} 份</Tag>)}
          </Flex>
        </div>}
        {!!summary?.renewals?.length && <>
          <Text strong>同时登记 {summary.renewals.length} 段待续投</Text>
          <Table size="small" pagination={false} scroll={{ y: 180, x: 610 }}
            rowKey="target_id" dataSource={summary.renewals} columns={[
              { title: '来源行 / 订单', render: (_, row) => `第 ${row.source_row} 行 · ${row.order_code}` },
              { title: '订单正式订期', render: (_, row) => `${row.order_start} 至 ${row.order_end}` },
              { title: '邮局拟登记起止范围', render: (_, row) => `${row.start} 至 ${row.end}` },
              { title: '份数', dataIndex: 'copies', width: 60, align: 'right' },
            ]} />
        </>}
        {summary?.terms && <Table<PostalTerm> size="small" pagination={false} scroll={{ y: 220, x: 510 }}
          rowKey={(row) => `${row.source_start}/${row.source_end}`} dataSource={summary.terms} columns={[
            { title: '来源订期', render: (_, row) => `${row.source_start} 至 ${row.source_end}` },
            { title: '邮局拟登记订期', render: (_, row) => `${start} 至 ${row.postal_end}` },
            { title: '份数', dataIndex: 'copies', width: 68, align: 'right' },
          ]} />}
        <Text>确认后将同步投递明细，旧版本保留在版本历史中。</Text>
      </Space>
    </Modal>
  );
}

/** 批次详情：版本历史 + 生成 + 产物 */
function BatchDetailPanel({ batchId }: { batchId: number }) {
  const { isAdmin, canExportSensitive } = useAuth();
  const qc = useQueryClient();
  const [issuesFor, setIssuesFor] = useState<number | null>(null);
  const [recordsFor, setRecordsFor] = useState<number | null>(null);
  const [workspaceOpen, setWorkspaceOpen] = useState(false);
  const [filesA, setFilesA] = useState<UploadFile[]>([]);
  const [filesB, setFilesB] = useState<UploadFile[]>([]);
  const [draftVersion, setDraftVersion] = useState<ImportVersion | null>(null);
  const [reviewVersion, setReviewVersion] = useState<ImportVersion | null>(null);
  const [activated, setActivated] = useState(false);
  const [activationNotice, setActivationNotice] = useState<{ versionNo: number; skipped: number; warnings: string[] } | null>(null);
  const [generationDone, setGenerationDone] = useState(false);
  const [distributionOpen, setDistributionOpen] = useState(false);

  const batchQ = useQuery({ queryKey: ['subBatch', batchId], queryFn: () => getSubBatch(batchId).then((r) => r.data) });
  const artifactsQ = useQuery({ queryKey: ['subArtifacts', batchId], queryFn: () => listSubArtifacts(batchId).then((r) => r.data) });

  const refresh = () => {
    qc.invalidateQueries({ queryKey: ['subBatch', batchId] });
    qc.invalidateQueries({ queryKey: ['subBatches'] });
  };
  const uploadMut = useMutation({
    mutationFn: () => createSubImport(
      batchId,
      filesA.map((file) => (file.originFileObj ?? file) as File),
      filesB.map((file) => (file.originFileObj ?? file) as File),
    ),
    onSuccess: (res) => {
      setDraftVersion(res.data);
      message.success(`已创建待确认版本 V${res.data.version_no}`);
      refresh();
    },
    onError: (e) => message.error(errText(e)),
  });
  const activateMut = useMutation({
    mutationFn: (vid: number) => activateSubImport(vid),
    onSuccess: (res) => {
      const s = res.data.postal_sync as typeof res.data.postal_sync & { skipped_protected?: number; warnings?: string[] };
      const skipped = s.skipped_protected ?? 0;
      const warnings = s.warnings ?? [];
      setActivationNotice(skipped > 0 || warnings.length > 0 ? { versionNo: res.data.version.version_no, skipped, warnings } : null);
      message.success(`已设为当前有效版本 · 名册新增 ${s.created}、更新 ${s.updated}、归档 ${s.archived} 条${s.renewed ? `，续投 ${s.renewed} 段` : ''}${skipped > 0 ? `，保护性跳过 ${skipped} 条` : ''}`);
      if (draftVersion?.id === res.data.version.id) setActivated(true);
      setReviewVersion(null);
      setDistributionOpen(true);
      refresh();
      void invalidatePostalChangeDomain(qc);
      qc.invalidateQueries({ queryKey: ['subDistributionUnits', batchId] });
    },
    onError: (e) => message.error(errText(e)),
  });
  const genMut = useMutation({
    mutationFn: () => generateSubBatch(batchId),
    onSuccess: (res) => {
      message.success(`生成完成，共 ${res.data.artifacts.length} 个文件`);
      setGenerationDone(true);
      qc.invalidateQueries({ queryKey: ['subArtifacts', batchId] });
      refresh();
    },
    onError: (e) => message.error(errText(e)),
  });

  const batch = batchQ.data;
  const versions = useMemo(
    () => [...(batch?.versions ?? [])].sort((a, b) => b.version_no - a.version_no),
    [batch],
  );
  const artifacts = artifactsQ.data ?? [];
  const current = artifacts.filter((a) => !a.is_historical);

  if (!batch) return <Card loading />;
  const activeVersion = versions.find((v) => v.id === batch.active_version_id) ?? null;
  const activeSummary = activeVersion?.summary_json as Record<string, unknown> | null;
  const termReview = <TermReview version={reviewVersion} batch={batch} pending={activateMut.isPending}
    onCancel={() => setReviewVersion(null)} onConfirm={(id) => activateMut.mutate(id)} />;
  const activationWarning = activationNotice && <Alert type="warning" showIcon
    title={`V${activationNotice.versionNo} 已激活 · 邮局台账同步提示${activationNotice.skipped > 0 ? `（保护性跳过 ${activationNotice.skipped} 条）` : ''}`}
    description={<>
      {activationNotice.skipped > 0 && <div>已转投、停投、顶替或归档的旧台账受保护，未被重传名单覆盖或恢复投递。</div>}
      {activationNotice.warnings.length > 0 && <ul style={{ marginBlock: '4px 0' }}>
        {activationNotice.warnings.map((warning, index) => <li key={`${index}-${warning}`}>{warning}</li>)}
      </ul>}
    </>} />;
  const distributionModal = distributionOpen && <SubscriptionDistributionUnitsModal
    batchId={batchId} batchLabel={`${batch.year}年${batch.start_month}月批次`}
    onClose={() => setDistributionOpen(false)} />;

  const renderVersion = (v: ImportVersion) => {
    const st = IMPORT_STATUS_META[v.status];
    const s = v.summary_json as Record<string, unknown> | null;
    return (
      <List.Item
        className="subscription-list-item"
        actions={[
          <Button key="r" type="link" size="small" onClick={() => setRecordsFor(v.id)}>查看明细</Button>,
          <Button key="i" type="link" size="small" onClick={() => setIssuesFor(v.id)}>校验问题</Button>,
          ...(isAdmin && v.status === 'validation_passed'
            ? [<Button key="a" type="link" size="small" onClick={() => setReviewVersion(v)}>设为有效</Button>]
            : []),
        ]}
      >
        <List.Item.Meta
          title={<Space>V{v.version_no}<Tag color={st.color}>{st.label}</Tag>
            {s && <Text type="secondary" style={{ fontWeight: 400 }}>
              {`条 ${s.total_count ?? 0} · 份 ${s.total_copies ?? 0} · ¥${s.total_amount ?? 0} · 地区 ${s.region_count ?? 0}`}
            </Text>}
          </Space>}
          description={<Text type="secondary" style={{ fontSize: 12 }}>
            {v.reason || '—'} · {v.source_files.map((f) => `${f.file_role}:${f.original_filename}`).join(' / ')}
            {s && (Number(s.issue_block) > 0 || Number(s.issue_warn) > 0)
              ? ` · 阻断 ${s.issue_block} / 警告 ${s.issue_warn}` : ''}
          </Text>}
        />
      </List.Item>
    );
  };

  const artifactRow = (a: Artifact) => (
    <List.Item className="subscription-list-item" actions={canExportSensitive ? [
      <Button key="d" type="link" size="small" icon={<DownloadOutlined />}
        onClick={() => downloadSubArtifact(a.id, a.filename).catch((e) =>
          message.error(getApiErrorMessage(e, '下载失败')))}>下载</Button>,
    ] : undefined}>
      <List.Item.Meta
        title={<Space>{ARTIFACT_LABEL[a.artifact_type] ?? a.artifact_type}{a.region_name && <Tag>{a.region_name}</Tag>}</Space>}
        description={<Text type="secondary" className="postal-cell-secondary">{a.filename}</Text>}
      />
    </List.Item>
  );

  if (isAdmin && workspaceOpen) {
    const summary = (draftVersion?.summary_json ?? {}) as Record<string, unknown>;
    const blockCount = Number(summary.issue_block ?? 0);
    const warnCount = Number(summary.issue_warn ?? 0);
    const canActivate = draftVersion?.status === 'validation_passed' && blockCount === 0;
    const compareRows = [
      { key: 'count', label: '记录', old: activeSummary?.total_count, next: summary.total_count },
      { key: 'copies', label: '份数', old: activeSummary?.total_copies, next: summary.total_copies },
      { key: 'copyMonths', label: '份月', old: activeSummary?.copy_months, next: summary.copy_months },
      { key: 'amount', label: '金额', old: activeSummary?.total_amount, next: summary.total_amount },
      { key: 'region', label: '地区', old: activeSummary?.region_count, next: summary.region_count },
    ];
    return (
      <>
        <Button type="text" icon={<ArrowLeftOutlined />} onClick={() => setWorkspaceOpen(false)}>返回 {batch.year}年{batch.start_month}月批次</Button>
        <Title level={3} style={{ margin: '12px 0 2px' }}>创建新版本 V{draftVersion?.version_no ?? ((versions[0]?.version_no ?? 0) + 1)}</Title>
        <Text type="secondary">当前有效版本 V{activeVersion?.version_no ?? '—'} 保持不变，确认后才会切换。</Text>
        <Steps className="subscription-steps" current={draftVersion ? (activated ? 2 : 1) : 0} items={[
          { title: '上传来源' },
          { title: '校验与对比' },
          { title: '设为有效' },
        ]} />

        {!draftVersion && (
          <Space direction="vertical" size={16} style={{ width: '100%' }}>
            <Flex gap={12} wrap>
              <Upload.Dragger className="subscription-upload" multiple maxCount={20} accept=".xlsx,.xls,.csv"
                beforeUpload={(f) => { setFilesA((prev) => [...prev, f]); return false; }}
                onRemove={(f) => { setFilesA((prev) => prev.filter((item) => item.uid !== f.uid)); }}
                fileList={filesA}>
                <p className="ant-upload-drag-icon"><InboxOutlined /></p>
                <p className="ant-upload-text">来源 A · 订阅明细</p>
                <p className="ant-upload-hint">.xlsx / .xls / .csv，按止月日登记（最多 20 个）</p>
              </Upload.Dragger>
              <Upload.Dragger className="subscription-upload" multiple maxCount={20} accept=".xlsx,.csv"
                beforeUpload={(f) => { setFilesB((prev) => [...prev, f]); return false; }}
                onRemove={(f) => { setFilesB((prev) => prev.filter((item) => item.uid !== f.uid)); }}
                fileList={filesB}>
                <p className="ant-upload-drag-icon"><InboxOutlined /></p>
                <p className="ant-upload-text">来源 B · 读者统计</p>
                <p className="ant-upload-hint">可单独上传，1 月含跨年邮局订阅。CSV 需 UTF-8</p>
              </Upload.Dragger>
            </Flex>
            <Flex justify="flex-end" gap={8}>
              <Button onClick={() => setWorkspaceOpen(false)}>取消</Button>
              <Button type="primary" icon={<UploadOutlined />} disabled={filesA.length + filesB.length === 0} loading={uploadMut.isPending}
                onClick={() => uploadMut.mutate()}>上传并校验</Button>
            </Flex>
          </Space>
        )}

        {draftVersion && !activated && (
          <Space direction="vertical" size={16} style={{ width: '100%' }}>
            <div className="subscription-metrics">
              <Card size="small"><Text type="secondary">解析记录</Text><Title level={4}>{String(summary.total_count ?? 0)} 条</Title><Text type="secondary">共 {String(summary.total_copies ?? 0)} 份</Text></Card>
              <Card size="small"><Text type="secondary">阻断问题</Text><Title level={4}>{blockCount}</Title><Text type="secondary">{blockCount ? '修正后重新上传' : '可以继续'}</Text></Card>
              <Card size="small"><Text type="secondary">提醒</Text><Title level={4}>{warnCount}</Title><Text type="secondary">不阻断版本切换</Text></Card>
            </div>
            <Card size="small" title={`与当前 V${activeVersion?.version_no ?? '—'} 对比`} styles={{ body: { padding: 0 } }}>
              <Table rowKey="key" size="small" pagination={false} dataSource={compareRows} columns={[
                { title: '指标', dataIndex: 'label' },
                { title: '当前版本', dataIndex: 'old', render: (v) => v ?? '—' },
                { title: `V${draftVersion.version_no}`, dataIndex: 'next', render: (v) => v ?? '—' },
              ]} />
            </Card>
            <Card size="small" title="来源文件" styles={{ body: { padding: 0 } }}>
              <List size="small" dataSource={draftVersion.source_files} renderItem={(f) => (
                <List.Item><Text>{f.file_role} · {f.original_filename}</Text></List.Item>
              )} />
            </Card>
            <Flex justify="space-between" wrap gap={8}>
              <Space>
                <Button onClick={() => setRecordsFor(draftVersion.id)}>查看明细</Button>
                <Button onClick={() => setIssuesFor(draftVersion.id)}>校验问题{blockCount + warnCount ? ` (${blockCount + warnCount})` : ''}</Button>
              </Space>
              <Space>
                <Button onClick={() => { setDraftVersion(null); setFilesA([]); setFilesB([]); }}>重新选择文件</Button>
                <Button type="primary" disabled={!canActivate} loading={activateMut.isPending}
                  onClick={() => setReviewVersion(draftVersion)}>设为有效版本</Button>
              </Space>
            </Flex>
          </Space>
        )}

        {draftVersion && activated && activationWarning}
        {draftVersion && activated && (
          <div className="subscription-success">
            <CheckCircleOutlined />
            <Title level={3}>V{draftVersion.version_no} 已设为当前有效版本</Title>
            <Text type="secondary">旧版本已保留，投递明细同步完成。</Text>
            <Flex justify="center" gap={8} style={{ marginTop: 20 }}>
              <Button onClick={() => setWorkspaceOpen(false)}>查看版本记录</Button>
              <Button onClick={() => setDistributionOpen(true)}>投递单位</Button>
              <Button type="primary" icon={<ThunderboltOutlined />} loading={genMut.isPending}
                onClick={() => genMut.mutate()}>{generationDone ? '重新生成文件' : '生成订报文件'}</Button>
            </Flex>
          </div>
        )}
        <IssuesDrawer versionId={issuesFor} open={issuesFor != null} onClose={() => setIssuesFor(null)} />
        <RecordsDrawer versionId={recordsFor} batch={batch} onClose={() => setRecordsFor(null)} />
        {termReview}
        {distributionModal}
      </>
    );
  }

  const regionArtifacts = current.filter((a) => a.artifact_type === 'region_detail');
  const mainArtifacts = current.filter((a) => a.artifact_type !== 'region_detail');
  const workflowStep = current.length ? 2 : (activeVersion ? 1 : 0);

  return (
    <Space direction="vertical" size={16} style={{ width: '100%' }}>
      <Flex justify="space-between" align="center" wrap gap={8}>
        <div>
          <Space wrap>
            <Title level={4} style={{ margin: 0 }}>{batch.year}年{batch.start_month}月订报批次</Title>
            <Tag color={BATCH_STATUS_META[batch.status].color}>{BATCH_STATUS_META[batch.status].label}</Tag>
          </Space>
          <Text type="secondary">当前有效 V{activeVersion?.version_no ?? '—'} · {batch.unit_price == null ? '按实际订期计费，每份每月 20 元' : `完整订期单价 ¥${Number(batch.unit_price).toFixed(2)}`}</Text>
        </div>
        {isAdmin && (
          <Space>
            <Button icon={<UploadOutlined />} onClick={() => { setWorkspaceOpen(true); setDraftVersion(null); setActivated(false); setGenerationDone(false); }}>重新上传来源</Button>
            <Button disabled={!batch.active_version_id} onClick={() => setDistributionOpen(true)}>投递单位</Button>
            <Popconfirm title="基于当前有效版本生成全部文件？" disabled={!batch.active_version_id} onConfirm={() => genMut.mutate()}>
              <Button type="primary" icon={<ThunderboltOutlined />} loading={genMut.isPending} disabled={!batch.active_version_id}>生成订报文件</Button>
            </Popconfirm>
          </Space>
        )}
      </Flex>

      <Steps className="subscription-steps" current={workflowStep} items={[
        { title: '上传来源' }, { title: '设为有效' }, { title: '下载文件' },
      ]} />

      {activeSummary && (
        <div className="subscription-metrics">
          <Card size="small"><Text type="secondary">订阅记录</Text><Title level={4}>{String(activeSummary.total_count ?? 0)} 条</Title><Text type="secondary">共 {String(activeSummary.total_copies ?? 0)} 份</Text></Card>
          <Card size="small"><Text type="secondary">订报金额</Text><Title level={4}>¥{String(activeSummary.total_amount ?? 0)}</Title><Text type="secondary">当前有效版本</Text></Card>
          <Card size="small"><Text type="secondary">地区文件</Text><Title level={4}>{String(activeSummary.region_count ?? 0)} 份</Title><Text type="secondary">{current.length ? '已生成' : '等待生成'}</Text></Card>
        </div>
      )}

      {activationWarning}
      <Card size="small" title="版本历史（不可变流水）" styles={{ body: { padding: 0 } }}>
        {versions.length === 0
          ? <Empty style={{ padding: 24 }} description="尚无导入版本" image={Empty.PRESENTED_IMAGE_SIMPLE} />
          : <List<ImportVersion> dataSource={versions} renderItem={renderVersion} />}
      </Card>

      <Card size="small" title="生成文件" styles={{ body: { padding: 0 } }} loading={artifactsQ.isLoading}>
        {current.length === 0
          ? <Empty style={{ padding: 24 }} description="尚无产物，设为有效后点「生成订报文件」" image={Empty.PRESENTED_IMAGE_SIMPLE} />
          : <>
              <List<Artifact> dataSource={mainArtifacts} renderItem={artifactRow} />
              {regionArtifacts.length > 0 && <Collapse ghost items={[{
                key: 'regions',
                label: `地区集订分送表（${regionArtifacts.length} 个地区）`,
                children: <List<Artifact> dataSource={regionArtifacts} renderItem={artifactRow} />,
              }]} />}
            </>}
      </Card>

      <IssuesDrawer versionId={issuesFor} open={issuesFor != null} onClose={() => setIssuesFor(null)} />
      <RecordsDrawer versionId={recordsFor} batch={batch} onClose={() => setRecordsFor(null)} />
      {termReview}
      {distributionModal}
    </Space>
  );
}

export default function SubscriptionGeneration() {
  const { isAdmin } = useAuth();
  const [createOpen, setCreateOpen] = useState(false);
  const [selectedId, setSelectedId] = useState<number | null>(null);

  const batchesQ = useQuery({ queryKey: ['subBatches'], queryFn: () => listSubBatches().then((r) => r.data) });
  const batches = batchesQ.data ?? [];
  const activeId = selectedId ?? batches[0]?.id ?? null;

  return (
    <div>
      <PageHeader
        title="订报转投"
        description="上传来源、校验版本并生成邮局订报文件；旧版本始终保留。"
        actions={<Space>
          <Select value={activeId} onChange={setSelectedId} placeholder="选择批次" style={{ width: 150 }}
            options={batches.map((b) => ({ label: `${b.year}-${String(b.start_month).padStart(2, '0')}`, value: b.id }))} />
          {isAdmin && <Button type="primary" icon={<FileAddOutlined />} onClick={() => setCreateOpen(true)}>新建批次</Button>}
        </Space>}
      />
      <div style={{ marginTop: 12 }}>
        {batchesQ.isLoading ? <Card loading /> : activeId == null
          ? <Empty description="选择或新建一个订报批次" />
          : <BatchDetailPanel key={activeId} batchId={activeId} />}
      </div>

      <BatchCreateModal open={createOpen} onClose={() => setCreateOpen(false)} />
    </div>
  );
}
