import { useMemo, useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import OrderCoverageDrawer from './OrderCoverageDrawer';
import LinkProductAliasModal from './LinkProductAliasModal';
import OrderImportDetail from './OrderImportDetail';
import OrderImportIssueReview from './OrderImportIssueReview';
import OrderImportPeriod from './OrderImportPeriod';
import OrderImportStatus from './OrderImportStatus';
import OrderImportReviewEditor from './OrderImportReviewEditor';
import OrderImportFeeEditor from './OrderImportFeeEditor';
import { formatImportValue, importReason, isValidImportIssueLabel } from './orderImportDisplay';
import {
  Alert,
  Button,
  Card,
  DatePicker,
  Drawer,
  Form,
  Input,
  InputNumber,
  Modal,
  Segmented,
  Select,
  Space,
  Table,
  Tag,
  Typography,
  Upload,
  message,
} from 'antd';
import { ArrowRightOutlined, ExportOutlined, InboxOutlined, PlusOutlined, ReloadOutlined, UploadOutlined } from '@ant-design/icons';
import type { TableColumnsType, UploadFile } from 'antd';
import type { Dayjs } from 'dayjs';
import { commitOrderImport, getImportDraft, previewOrderImport } from '../api/orderImport';
import { getApiErrorMessage, isApiConnectionError } from '../api/errorMessage';
import { useAuth } from '../contexts/AuthContext';
import type { ImportDecision, ImportItemPreview, ImportPreviewOut, ImportPreviewRow, PreviewSettings } from '../api/orderImport';
import { createProduct, productQueryKeys } from '../api/products';
import { ProductFormFields, PUBLICATION_OPTIONS, buildProductPayload } from './ProductForm';
import type { ProductFormValues } from './ProductForm';
import { deliveryMethodLabel, fulfillmentTypeLabel, publicationLabel } from './orderUtils';
import EcommerceRules from './ecommerceRules';
import { DrawerTitle, PageHeader, StatusPill } from '../components/UiPrimitives';

const { Text } = Typography;

type Mode = 'recent' | 'historical';
type PreviewFilter = 'all' | 'issue_review' | 'review' | 'fee' | Exclude<ImportDecision, 'retain'>;

const PREVIEW_FILTERS = [
  { value: 'all', label: '全部' },
  { value: 'unresolved', label: '待确认' },
  { value: 'source_update', label: '来源更新' },
  { value: 'duplicate', label: '重复' },
  { value: 'import', label: '可导入' },
  { value: 'skip_status', label: '跳过' },
] as const;

const DECISION_META: Record<ImportDecision, { label: string; color: string }> = {
  import: { label: '✅ 可导入', color: 'green' },
  skip_status: { label: '⏭ 跳过', color: 'default' },
  duplicate: { label: '♻ 重复', color: 'blue' },
  unresolved: { label: '⚠ 待确认', color: 'red' },
  retain: { label: '✅ 可导入', color: 'green' },
  source_update: { label: '来源更新待核对', color: 'orange' },
};

/** Smart defaults for a quick-add product from its name (fewer fields to fill). */
export function guessDefaults(name: string): Partial<ProductFormValues> {
  // 商学院月刊单期的标题形如 “2026年4月刊《…》”“2~3月合刊《…》”，名里并不含“商学院”
  // 三字，所以按 “N月刊 / N月合刊” 模式 + 不含“中国经营报” 兜底也判为商学院。
  const looksLikeBusinessSchoolMonthly = /月合?刊/.test(name);
  const d: Partial<ProductFormValues> = {
    publication_format: 'paper',
    billing_type: 'paid',
    active: true,
    is_bundle: false,
    publication:
      !name.includes('中国经营报') && (name.includes('商学院') || looksLikeBusinessSchoolMonthly)
        ? 'business_school'
        : 'cbj',
    delivery_method: name.includes('中通') ? 'zto_mf' : 'post_office',
  };
  if (name.includes('全年') || name.includes('一年')) {
    d.fulfillment_type = 'subscription';
    d.subscription_term = 'one_year';
    d.coverage_rule = 'term_from_month';
  } else if (name.includes('半年')) {
    d.fulfillment_type = 'subscription';
    d.subscription_term = 'half_year';
    d.coverage_rule = 'term_from_month';
  } else if (name.includes('往期') || name.includes('零售')) {
    // 往期零售：单期，具体期号由客服按单告知 → 自定义、导入后人工补期号
    d.fulfillment_type = 'single_issue';
    d.coverage_rule = 'custom';
  } else if (name.includes('最新一期') || name.includes('刊')) {
    d.fulfillment_type = 'single_issue';
    d.coverage_rule = 'latest_issue';
  } else {
    d.fulfillment_type = 'subscription';
    d.coverage_rule = 'term_from_month';
  }
  return d;
}

function suggestCode(): string {
  return 'CBJ-' + Date.now().toString(36).toUpperCase().slice(-6);
}

export default function OrderImport() {
  const { isAdmin, canEditOrders } = useAuth();
  const queryClient = useQueryClient();
  const [modal, modalContext] = Modal.useModal();
  const [coverageOpen, setCoverageOpen] = useState(false);
  const [aliasName, setAliasName] = useState<string | null>(null);
  const [hasCoverageEdits, setHasCoverageEdits] = useState(false);
  const [hasReviewEdits, setHasReviewEdits] = useState(false);
  const [workflow, setWorkflow] = useState<{ number: string; kind: 'review' | 'fee' } | null>(null);
  const [feeResults, setFeeResults] = useState<{ id: number; external_order_no: string; linked: boolean }[]>([]);
  const [importedOrderIds, setImportedOrderIds] = useState<number[] | null>(null);
  const [mode, setMode] = useState<Mode>('recent');
  const [file, setFile] = useState<File | null>(null);
  const [postOfficeStart, setPostOfficeStart] = useState<Dayjs | null>(null);
  const [ztoStart, setZtoStart] = useState<Dayjs | null>(null);
  const [cutoff, setCutoff] = useState<Dayjs | null>(null);
  const [campaign, setCampaign] = useState('');
  const [bonusMonths, setBonusMonths] = useState<number>(0);
  const [giftPublication, setGiftPublication] = useState<string | undefined>(undefined);
  const [giftNote, setGiftNote] = useState('');
  const [preview, setPreview] = useState<ImportPreviewOut | null>(null);
  const [confirmedSourceUpdates, setConfirmedSourceUpdates] = useState<string[]>([]);
  const [issueSelections, setIssueSelections] = useState<Record<string, number | null>>({});
  const [confirmedIssueNumbers, setConfirmedIssueNumbers] = useState<Record<string, number>>({});
  const [previewFilter, setPreviewFilter] = useState<PreviewFilter>('all');
  const [previewPage, setPreviewPage] = useState(1);
  const [previewPageSize, setPreviewPageSize] = useState(50);
  // 往期单选填补期号：{external_order_no: 期号}。留空=不补，照常导入。
  const [issueOverrides, setIssueOverrides] = useState<Record<string, number>>({});
  // 商学院单期选填补期次标签：{external_order_no: "YYYY-MM" / "YYYY-MM~MM"}。
  const [labelOverrides, setLabelOverrides] = useState<Record<string, string>>({});

  const [drawerMode, setDrawerMode] = useState<'quick' | 'detail' | null>(null);
  const [detailRow, setDetailRow] = useState<ImportPreviewRow | null>(null);
  const [quickForm] = Form.useForm<ProductFormValues>();

  const previewMutation = useMutation({
    mutationFn: () => {
      const settings: PreviewSettings = { mode };
      if (campaign.trim()) settings.campaign = campaign.trim();
      if (mode === 'recent') {
        if (postOfficeStart) settings.post_office_start_month = postOfficeStart.format('YYYY-MM');
        if (ztoStart) settings.zto_start_month = ztoStart.format('YYYY-MM');
        if (cutoff) settings.cutoff_date = cutoff.format('YYYY-MM-DD');
        if (bonusMonths > 0) settings.bonus_months = bonusMonths;
        if (giftPublication) {
          settings.gift_publication = giftPublication;
          if (giftNote.trim()) settings.gift_note = giftNote.trim();
        }
      }
      return previewOrderImport(file as File, settings);
    },
    onSuccess: (res) => {
      setPreview(res.data);
      refreshDraft.reset();
      commitMutation.reset();
      setConfirmedSourceUpdates([]);
      setIssueSelections({});
      setConfirmedIssueNumbers({});
      setDetailRow(null);
      setDrawerMode(null);
      setPreviewPage(1);
      setHasCoverageEdits(false);
      setHasReviewEdits(false);
      setWorkflow(null);
      setFeeResults([]);
      setCoverageOpen(false);
      setImportedOrderIds(null);
      setIssueOverrides({}); // 新预览：行可能重排，作废旧的补期号
      setLabelOverrides({});
    },
    onError: (err: unknown) => { void message.error(getApiErrorMessage(err, '预览失败')); },
  });

  const commitMutation = useMutation({
    mutationFn: () => {
      // 只把格式合法的期次标签传给后端（非法值前端就丢弃，后端也会再兜一层）
      const validLabels: Record<string, string> = {};
      for (const [ext, label] of Object.entries(labelOverrides)) {
        if (isValidImportIssueLabel(label)) validLabels[ext] = label;
      }
      return commitOrderImport(preview!.session_id, issueOverrides, validLabels, confirmedSourceUpdates, confirmedIssueNumbers, preview!.version);
    },
    onSuccess: (res) => {
      message.success(`导入完成：新建 ${res.data.created} 单，保存 ${res.data.retained_sources ?? 0} 笔交易记录${preview?.counts.source_update ? `，更新 ${preview.counts.source_update} 笔来源` : ''}（跳过重复 ${res.data.skipped_duplicates}）`);
      setImportedOrderIds(res.data.order_ids);
      setFeeResults(res.data.fee_sources ?? []);
      void queryClient.invalidateQueries();
      setPreview(null);
      setHasCoverageEdits(false);
      setHasReviewEdits(false);
      setFile(null);
      setIssueOverrides({});
      setLabelOverrides({});
      setIssueSelections({});
      setConfirmedIssueNumbers({});
    },
    onError: (err: unknown) => { void message.error(getApiErrorMessage(err, '导入失败')); },
  });

  const quickAddMutation = useMutation({
    mutationFn: (values: ProductFormValues) => createProduct(buildProductPayload(values)),
    onSuccess: () => {
      message.success('商品已加入商品库');
      void queryClient.invalidateQueries({ queryKey: productQueryKeys.all });
      setDrawerMode(null);
      runPreview(); // re-resolve the whole batch against the updated catalog
    },
    onError: (err: { response?: { data?: { detail?: string } } }) =>
      message.error(err.response?.data?.detail ?? '保存失败'),
  });

  // Group the 待确认 rows by distinct product name → add once, clear many orders.
  const unresolvedSummary = useMemo(() => {
    const map = new Map<string, number>();
    for (const r of preview?.rows ?? []) {
      if (r.decision === 'unresolved' && r.unresolved_product) {
        map.set(r.unresolved_product, (map.get(r.unresolved_product) ?? 0) + 1);
      }
    }
    return [...map.entries()].map(([name, count]) => ({ name, count })).sort((a, b) => b.count - a.count);
  }, [preview]);

  const openQuickAdd = (productName: string) => {
    quickForm.resetFields();
    quickForm.setFieldsValue({
      display_name: productName,
      code: suggestCode(),
      ...guessDefaults(productName),
    } as ProductFormValues);
    setDrawerMode('quick');
  };

  const handleRowClick = (row: ImportPreviewRow) => {
    if (isAdmin && row.decision === 'unresolved' && row.unresolved_product) {
      setAliasName(row.unresolved_product);
    } else {
      setDetailRow(row);
      setDrawerMode('detail');
    }
  };

  const confirmPreviewReset = (action: () => void) => {
    if (commitMutation.isPending) return;
    if (hasCoverageEdits || hasReviewEdits || Object.keys(issueSelections).length || Object.keys(confirmedIssueNumbers).length) {
      modal.confirm({
        title: '重新生成导入预览？',
        content: '本次订期、期号核对、识别核对及运费关联草稿尚未正式入库。重新识别、修改导入设置或更换文件会清除这些结果，之后需要重新补录和核对。',
        okText: '清除并继续', cancelText: '保留当前预览', onOk: action,
      });
    } else action();
  };
  const runPreview = () => confirmPreviewReset(() => previewMutation.mutate());
  const updateImportSettings = (update: () => void) => confirmPreviewReset(() => {
    update();
    previewMutation.reset();
    commitMutation.reset();
    setPreview(null);
    setPreviewFilter('all');
    setPreviewPage(1);
    setHasCoverageEdits(false);
    setHasReviewEdits(false);
    setIssueSelections({});
    setConfirmedIssueNumbers({});
  });
  const handlePreview = () => {
    if (!file) {
      message.warning('请先选择电商订单 Excel');
      return;
    }
    runPreview();
  };

  const selectedIssue = (row: ImportPreviewRow, item: ImportItemPreview, index: number) => {
    const key = `${row.external_order_no}#${index}`;
    return key in issueSelections ? issueSelections[key] : item.issue_number;
  };
  const renderItemPeriod = (row: ImportPreviewRow, item: ImportItemPreview, index: number) => {
    const key = `${row.external_order_no}#${index}`;
    return <OrderImportPeriod item={item}
      manualNumber={!item.issue_number ? issueOverrides[key] : undefined}
      manualLabel={!item.issue_label ? labelOverrides[key] : undefined} />;
  };
  const renderIssueReview = (row: ImportPreviewRow, item: ImportItemPreview, index: number) => {
    if (row.decision !== 'import') return null;
    const key = `${row.external_order_no}#${index}`;
    const value = selectedIssue(row, item, index);
    if (item.issue_review) return <OrderImportIssueReview review={item.issue_review} index={index}
      options={preview?.issue_review_options ?? []} value={value}
      confirmed={value != null && confirmedIssueNumbers[key] === value}
      disabled={!canEditOrders || previewMutation.isPending || commitMutation.isPending}
      onChange={number => {
        setIssueSelections(previous => ({ ...previous, [key]: number }));
        setConfirmedIssueNumbers(previous => {
          const next = { ...previous };
          delete next[key];
          return next;
        });
      }}
      onConfirm={number => setConfirmedIssueNumbers(previous => ({ ...previous, [key]: number }))} />;
    const needNumber = item.fulfillment_type === 'single_issue' && item.publication !== 'business_school' && !item.issue_number;
    const needLabel = item.fulfillment_type === 'single_issue' && item.publication === 'business_school' && !item.issue_label;
    return <>
      {needNumber && (
        <Space size={4} style={{ marginLeft: 8 }} onClick={(e) => e.stopPropagation()}>
          <Text type="warning" style={{ fontSize: 12 }}>补期号：</Text>
          <InputNumber
            size="small"
            min={1}
            disabled={!canEditOrders || previewMutation.isPending || commitMutation.isPending}
            placeholder="选填"
            aria-label={`明细 ${index + 1} 补期号`}
            style={{ width: 100 }}
            value={issueOverrides[key] ?? null}
            onChange={(v) =>
              setIssueOverrides((prev) => {
                const next = { ...prev };
                if (v == null) delete next[key];
                else next[key] = v;
                return next;
              })
            }
          />
        </Space>
      )}
      {needLabel && (
        <Space size={4} style={{ marginLeft: 8 }} onClick={(e) => e.stopPropagation()}>
          <Text type="warning" style={{ fontSize: 12 }}>补期次：</Text>
          <Input
            size="small"
            placeholder="选填，如 2026-06"
            aria-label={`明细 ${index + 1} 补期次`}
            disabled={!canEditOrders || previewMutation.isPending || commitMutation.isPending}
            style={{ width: 130 }}
            status={labelOverrides[key] && !isValidImportIssueLabel(labelOverrides[key]) ? 'error' : undefined}
            value={labelOverrides[key] ?? ''}
            onChange={(e) => {
              const v = e.target.value;
              setLabelOverrides((prev) => {
                const next = { ...prev };
                if (!v.trim()) delete next[key];
                else next[key] = v.trim();
                return next;
              });
            }}
          />
        </Space>
      )}
    </>;
  };

  const acceptDraft = (data: ImportPreviewOut, number?: string) => {
    const changed = new Set(number ? [number] : data.rows.filter(row => {
      const old = preview?.rows.find(item => item.external_order_no === row.external_order_no);
      return JSON.stringify(old?.items) !== JSON.stringify(row.items) || old?.commercial_status !== row.commercial_status;
    }).map(row => row.external_order_no));
    const keep = <T,>(values: Record<string, T>) => Object.fromEntries(Object.entries(values).filter(([key]) => !changed.has(key.slice(0, key.lastIndexOf('#')))));
    setIssueSelections(keep); setConfirmedIssueNumbers(keep); setIssueOverrides(keep); setLabelOverrides(keep);
    setPreview(data); setHasReviewEdits(true);
    void queryClient.invalidateQueries({ queryKey: ['order-import', data.session_id] });
    void queryClient.invalidateQueries({ queryKey: ['order-coverage'] });
  };
  const refreshDraft = useMutation({ mutationFn: () => getImportDraft(preview!.session_id), onSuccess: res => acceptDraft(res.data),
    onError: error => { void message.error(getApiErrorMessage(error, '草稿刷新失败')); } });
  const workflowActions = (row: ImportPreviewRow) => <Space wrap onClick={event => event.stopPropagation()}>
    {row.december_splits?.map(split => <Text key={split.postal_index}>
      12 月中通周寄（明细 {split.zto_index + 1}），免收额外快递费。次年 1 月转邮局（明细 {split.postal_index + 1}），两段报款合计 {formatImportValue('paid_amount', split.subtotal)}。
    </Text>)}
    {row.is_shipping_fee ? row.source_id ? <Button size="small" href={`/orders/sources?source=${row.source_id}`}>查看运费关联</Button> : <>
      <Tag color={row.fee_link_count ? 'green' : 'orange'}>{row.fee_link_count ? `已选 ${row.fee_link_count} 个订阅，待导入保存` : '运费待关联'}</Tag>
      <Button size="small" disabled={!isAdmin || previewMutation.isPending || commitMutation.isPending} onClick={() => setWorkflow({ number: row.external_order_no, kind: 'fee' })}>查找关联订阅</Button>
    </> : !row.source_id && row.decision !== 'retain' && row.decision !== 'duplicate' && <>
      {!!row.reviews?.length && <Tag color={row.reviews.some(review => review.status === 'pending') ? 'orange' : 'green'}>
        {row.reviews.some(review => review.status === 'pending') ? `待核对 ${row.reviews.filter(review => review.status === 'pending').length} 项` : '识别已核对'}
      </Tag>}
      <Button size="small" disabled={!canEditOrders || previewMutation.isPending || commitMutation.isPending} onClick={() => setWorkflow({ number: row.external_order_no, kind: 'review' })}>核对／修改识别</Button>
    </>}
  </Space>;

  const columns: TableColumnsType<ImportPreviewRow> = [
    { title: '结果', dataIndex: 'decision', key: 'decision', width: 100, render: (d: ImportDecision) => <Tag color={DECISION_META[d].color}>{DECISION_META[d].label}</Tag> },
    { title: '来源单号', dataIndex: 'external_order_no', key: 'ext', width: 160, ellipsis: true },
    { title: '收件人', dataIndex: 'recipient_name', key: 'name', width: 90 },
    { title: '付款', dataIndex: 'paid_amount', key: 'paid', width: 100, align: 'right', render: (v) => formatImportValue('paid_amount', v) },
    {
      title: '状态', key: 'status', width: 150,
      render: (_: unknown, r) => <OrderImportStatus row={r} />,
    },
    {
      title: '识别明细 / 原因', key: 'items',
      render: (_: unknown, r) => {
        if (r.decision !== 'import') {
          return (
            <Space direction="vertical">
              <Text type="secondary">{importReason(r) || '—'}</Text>
              {workflowActions(r)}
              {isAdmin && r.decision === 'unresolved' && r.unresolved_product && (
                <Button type="link" size="small" icon={<PlusOutlined />} onClick={(e) => { e.stopPropagation(); openQuickAdd(r.unresolved_product!); }}>
                  加入商品库
                </Button>
              )}
            </Space>
          );
        }
        return (
          <Space direction="vertical" size={2} style={{ width: '100%' }}>
            {workflowActions(r)}
            {r.items.map((it, i) => {
              const issueNumber = selectedIssue(r, it, i);
              const singleIssue = it.fulfillment_type === 'single_issue';
              return (
                <div key={i} className="order-import-item">
                  {renderItemPeriod(r, it, i)}
                  <Text style={{ fontSize: 12 }}>
                    {it.billing_type === 'free_gift' && <Tag color="gold" style={{ marginInlineEnd: 4 }}>🎁 赠品</Tag>}
                    {publicationLabel((it.publication ?? 'other') as never)}/{fulfillmentTypeLabel(it.fulfillment_type as never)}
                    {it.delivery_method ? `/${deliveryMethodLabel(it.delivery_method as never)}` : ''}{!singleIssue && issueNumber ? ` · 第${issueNumber}期` : ''}{!singleIssue && it.issue_label ? ` · 期${it.issue_label}` : ''} · ¥{it.subtotal}
                  </Text>
                  {renderIssueReview(r, it, i)}

                </div>
              );
            })}
            {r.warnings.filter(w => !r.items.some(it => it.issue_review?.reason === w))
              .map((w, i) => (<Text key={`w${i}`} type="warning" style={{ fontSize: 12 }}>⚠ {w}</Text>))}
          </Space>
        );
      },
    },
  ];

  const counts = preview?.counts ?? {};
  const importableCount = (counts.import ?? 0) + (counts.retain ?? 0);
  const pendingIssueReviews = useMemo(() => new Map((preview?.rows ?? []).filter(row => row.decision === 'import').map(row => [
    row.external_order_no,
    row.items.filter((item, index) => item.issue_review && confirmedIssueNumbers[`${row.external_order_no}#${index}`] == null).length,
  ])), [preview, confirmedIssueNumbers]);
  const pendingIssueCount = [...pendingIssueReviews.values()].reduce((sum, count) => sum + count, 0);
  const pendingReviewCount = preview?.pending_review_count ?? 0;
  const feeRows = preview?.rows.filter(row => row.is_shipping_fee && !row.source_id) ?? [];
  const needsAdmin = !isAdmin && preview?.rows.some(row => row.decision === 'source_update' || !!row.fee_link_count);
  const previewBusy = previewMutation.isPending || commitMutation.isPending || refreshDraft.isPending;
  const commitResultUnknown = commitMutation.isError && isApiConnectionError(commitMutation.error);
  const isTaskFilter = previewFilter === 'issue_review' || previewFilter === 'review' || previewFilter === 'fee';
  const selectPreviewFilter = (filter: PreviewFilter) => { setPreviewFilter(filter); setPreviewPage(1); };
  const visibleRows = useMemo(() => {
    const rows = preview?.rows ?? [];
    if (previewFilter === 'issue_review') return rows.filter(row => (pendingIssueReviews.get(row.external_order_no) ?? 0) > 0);
    if (previewFilter === 'review') return rows.filter(row => row.decision === 'import' && row.reviews?.some(review => review.status === 'pending'));
    if (previewFilter === 'fee') return rows.filter(row => row.is_shipping_fee);
    return previewFilter === 'all' ? rows : rows.filter(row =>
      row.decision === previewFilter || (previewFilter === 'import' && row.decision === 'retain'));
  }, [preview, previewFilter, pendingIssueReviews]);
  const previewFilterLabel = previewFilter === 'issue_review' ? '期号待核对' : previewFilter === 'review' ? '识别待核对' : previewFilter === 'fee' ? '运费关联' : PREVIEW_FILTERS.find(filter => filter.value === previewFilter)!.label;
  const currentDetailRow = preview?.rows.find(row => row.external_order_no === detailRow?.external_order_no) ?? detailRow;
  const workflowRow = preview?.rows.find(row => row.external_order_no === workflow?.number);

  return (
    <div>
      <PageHeader title="电商订单导入" description="预览、校验并导入各平台订单" actions={<Button href="/orders/sources">查看来源交易</Button>} />
      {modalContext}
      {preview && workflowRow && workflow && (workflow.kind === 'review' ? <OrderImportReviewEditor key={`${preview.session_id}:${workflowRow.external_order_no}`} row={workflowRow}
        sessionId={preview.session_id} version={preview.version ?? 1} disabled={!canEditOrders || commitMutation.isPending || previewMutation.isPending}
        onApplied={acceptDraft} onClose={() => setWorkflow(null)} /> : <OrderImportFeeEditor key={`${preview.session_id}:${workflowRow.external_order_no}`} row={workflowRow}
        sessionId={preview.session_id} version={preview.version ?? 1} disabled={!isAdmin || commitMutation.isPending || previewMutation.isPending}
        onApplied={acceptDraft} onClose={() => setWorkflow(null)} />)}
      {isAdmin && aliasName && <LinkProductAliasModal alias={aliasName} orderCount={unresolvedSummary.find(row => row.name === aliasName)?.count ?? 0}
        onClose={() => setAliasName(null)} onCreate={() => { openQuickAdd(aliasName); setAliasName(null); }}
        onLinked={() => { setAliasName(null); message.success('已关联到现有商品，原别名和参考价保留'); runPreview(); }} />}

      <EcommerceRules />
      {importedOrderIds && importedOrderIds.length > 0 && <Alert type="success" showIcon title={`本次已导入 ${importedOrderIds.length} 单`} action={<Button onClick={() => setCoverageOpen(true)}>继续补本次订期</Button>} style={{ marginBottom: 16 }} />}
      {feeResults.length > 0 && <Card size="small" title={`本批运费后续处理 · ${feeResults.length} 笔`} style={{ marginBottom: 16 }}>
        <Space direction="vertical">{feeResults.map(fee => <Space key={fee.id} wrap><Text>{fee.external_order_no}</Text>
          <Tag color={fee.linked ? 'green' : 'orange'}>{fee.linked ? '已关联订阅' : '待关联订阅'}</Tag>
          <Button href={`/orders/sources?source=${fee.id}${isAdmin && !fee.linked ? '&action=link' : ''}`}>
            {!isAdmin ? '查看运费记录' : fee.linked ? '查看关联并核对投递' : '继续关联此笔运费'}
          </Button>
        </Space>)}<Text type="secondary">运费原件已保存；关联完成后，按实际需求另行核对邮局停投与中通生效刊期。</Text></Space>
      </Card>}
      {coverageOpen && (preview || importedOrderIds) && <OrderCoverageDrawer
        importSessionId={preview?.session_id} orderIds={preview ? undefined : importedOrderIds ?? undefined}
        onClose={() => setCoverageOpen(false)} onApplied={result => {
          if (preview) setHasCoverageEdits(true);
          if (preview && result.refresh_import) {
            // 分段会改变投递渠道、金额与明细数量，以服务器重算后的整份草稿为准。
            setPreview({ ...preview, can_commit: false });
            refreshDraft.mutate();
            return;
          }
          const changed = new Map(result.changes.map(c => [c.key, c]));
          setPreview(previous => previous ? { ...previous, version: result.import_version ?? previous.version, rows: previous.rows.map(row => ({ ...row,
            items: row.items.map((item, index) => {
              const dates = changed.get(`${row.external_order_no}#${index}`);
              return dates ? { ...item, coverage_start_date: dates.coverage_start_date, coverage_end_date: dates.coverage_end_date } : item;
            }),
          })) } : null);
        }} />}

      <Card size="small" title="① 导入模式与起投设置" style={{ marginBottom: 16 }}>
        <Space direction="vertical" style={{ width: '100%' }}>
          <Segmented
            value={mode}
            disabled={commitMutation.isPending}
            onChange={(v) => updateImportSettings(() => setMode(v as Mode))}
            options={[
              { label: '近期订单（要安排投递）', value: 'recent' },
              { label: '历史归档（只补记录）', value: 'historical' },
            ]}
          />
          <Space wrap>
            <span>活动标签：<Input disabled={commitMutation.isPending} value={campaign} onChange={({ target: { value } }) => updateImportSettings(() => setCampaign(value))} placeholder="如 2026-618（可空）" style={{ width: 200 }} allowClear /></span>
            <Text type="secondary" style={{ fontSize: 12 }}>写到这批每张订单，便于追溯 + 按活动统计</Text>
          </Space>
          {mode === 'recent' ? (
            <>
              <Space wrap>
                <span>邮局起投月：<DatePicker disabled={commitMutation.isPending} picker="month" value={postOfficeStart} onChange={(v) => updateImportSettings(() => setPostOfficeStart(v))} placeholder="如 2026-07" /></span>
                <span>中通起投月：<DatePicker disabled={commitMutation.isPending} picker="month" value={ztoStart} onChange={(v) => updateImportSettings(() => setZtoStart(v))} placeholder="如 2026-07" /></span>
                <span>截止日：<DatePicker disabled={commitMutation.isPending} value={cutoff} onChange={(v) => updateImportSettings(() => setCutoff(v))} placeholder="此日后付款→下月" /></span>
              </Space>
              <Card size="small" type="inner" title="活动赠品（只给本批「含订阅」的订单，单期不送）">
                <Space wrap align="end">
                  <span>订期延长：<InputNumber disabled={commitMutation.isPending} min={0} max={12} value={bonusMonths} onChange={(v) => updateImportSettings(() => setBonusMonths(v ?? 0))} addonAfter="个月" style={{ width: 130 }} /></span>
                  <span>赠送刊物：
                    <Select
                      allowClear
                      disabled={commitMutation.isPending}
                      placeholder="不送可空"
                      value={giftPublication}
                      onChange={(v) => updateImportSettings(() => setGiftPublication(v))}
                      options={PUBLICATION_OPTIONS}
                      style={{ width: 150 }}
                    />
                  </span>
                  <span>赠品说明：<Input value={giftNote} onChange={({ target: { value } }) => updateImportSettings(() => setGiftNote(value))} placeholder="如《商学院》2-3月合刊（2026-618）" style={{ width: 280 }} disabled={commitMutation.isPending || !giftPublication} allowClear /></span>
                </Space>
              </Card>
            </>
          ) : (
            <Alert type="info" title="历史归档：保留下单日期；订期可在预览中批量补录，也可导入后补填。补录后仍需按既有流程安排投递。赠品仅近期模式可设。" />
          )}
        </Space>
      </Card>

      <Card size="small" title="② 上传电商订单 Excel" style={{ marginBottom: 16 }}>
        <Space direction="vertical" style={{ width: '100%' }}>
          <Upload.Dragger
            maxCount={1}
            disabled={commitMutation.isPending}
            accept=".xlsx"
            beforeUpload={(f) => { updateImportSettings(() => setFile(f)); return false; }}
            onRemove={() => { updateImportSettings(() => setFile(null)); return false; }}
            fileList={file ? [{ uid: '1', name: file.name } as UploadFile] : []}
          >
            <p className="ant-upload-drag-icon"><InboxOutlined /></p>
            <p className="ant-upload-text">点击或拖拽 CBJ 小程序 / 淘宝 导出的 .xlsx 到此处（自动识别平台）</p>
          </Upload.Dragger>
          <Button type="primary" icon={<UploadOutlined />} onClick={handlePreview} loading={previewMutation.isPending} disabled={commitMutation.isPending || !file}>预览导入</Button>
          {previewMutation.isError && <Alert type="error" showIcon title="预览未完成"
            description={getApiErrorMessage(previewMutation.error, '预览失败')} />}
        </Space>
      </Card>

      {preview && (
        <>
          {unresolvedSummary.length > 0 && (
            <Card
              size="small"
              title={`⚠ 待确认商品（${unresolvedSummary.length} 种，涉及 ${unresolvedSummary.reduce((total, row) => total + row.count, 0)} 单）`}
              style={{ marginBottom: 16, borderColor: 'var(--color-danger)' }}
            >
              <Space direction="vertical" style={{ width: '100%' }}>
                {unresolvedSummary.map((u) => (
                  <Space key={u.name} wrap style={{ justifyContent: 'space-between', width: '100%' }}>
                    <Text>{u.name} <Text type="secondary">× {u.count} 单</Text></Text>
                    {isAdmin ? <Space wrap>
                      <Button type="primary" size="small" disabled={previewMutation.isPending || commitMutation.isPending} onClick={() => setAliasName(u.name)}>关联已有商品</Button>
                      <Button size="small" icon={<PlusOutlined />} disabled={previewMutation.isPending || commitMutation.isPending} onClick={() => openQuickAdd(u.name)}>新增商品</Button>
                    </Space> : <Text type="secondary">请管理员维护商品关联</Text>}
                  </Space>
                ))}
                <Text type="secondary" style={{ fontSize: 12 }}>同款促销可关联已有商品的别名；刊物、期限或投递规则不同时再新增商品。保存后同名订单一起重新识别，保留实际成交金额。</Text>
              </Space>
            </Card>
          )}

          <Card
            className="order-import-preview-card"
            size="small"
            title={<div className="order-import-preview-heading">
              <span>③ 导入预览</span>
              <Text type="secondary">共 {preview.rows.length} 笔 · 新建 {counts.import ?? 0} 单 · 仅保存交易 {counts.retain ?? 0} 笔{counts.source_update ? ` · 来源更新 ${counts.source_update} 笔` : ''}</Text>
            </div>}
            extra={
              canEditOrders && !needsAdmin ? (
                <Button className="order-import-commit" type="primary" onClick={() => commitMutation.mutate()} loading={commitMutation.isPending} disabled={commitMutation.isPending || commitResultUnknown || !preview.can_commit || pendingIssueCount > 0 || pendingReviewCount > 0 || previewMutation.isPending || previewMutation.isError || refreshDraft.isPending}>
                  确认导入 {importableCount} 笔{counts.source_update ? `，更新 ${counts.source_update} 笔来源` : ''}
                </Button>
              ) : (
                <Text type="secondary">{needsAdmin ? '本批涉及来源更新或运费关联，请管理员重新预览并确认导入。' : '只读账号不能确认导入'}</Text>
              )
            }
          >
            {commitMutation.isPending && <Alert type="info" showIcon style={{ marginBottom: 12 }} title="正在保存整批订单和来源交易"
              description="批量导入可能需要几分钟，请保持页面打开，等待处理结果。" />}
            {commitMutation.isError && <Alert type={commitResultUnknown ? 'warning' : 'error'} showIcon style={{ marginBottom: 12 }}
              title={commitResultUnknown ? '尚未收到导入结果' : '导入未完成'}
              description={<>{getApiErrorMessage(commitMutation.error, '导入失败')}
                {commitResultUnknown && <div>请到订单管理和来源交易核对；确认处理结果后再重新预览。</div>}</>} />}
            <div className="order-import-preview-tools" role="group" aria-label="批次工具">
              <Button type="text" size="small" href="/orders/sources">来源交易 <ExportOutlined aria-hidden /></Button>
              {canEditOrders && <>
                <Button type="text" size="small" icon={<ReloadOutlined aria-hidden />} onClick={() => refreshDraft.mutate()}
                  loading={refreshDraft.isPending} disabled={previewBusy}>刷新草稿</Button>
                <Button type="text" size="small" onClick={() => setCoverageOpen(true)} disabled={previewBusy}>批量补订期</Button>
              </>}
              {feeRows.length > 0 && <Button type="text" size="small" aria-pressed={previewFilter === 'fee'}
                disabled={previewBusy} onClick={() => selectPreviewFilter('fee')}>运费关联 {feeRows.length} <ArrowRightOutlined aria-hidden /></Button>}
            </div>
            <div className="order-import-result-filters" role="group" aria-label="按识别结果筛选">
              {PREVIEW_FILTERS.map(filter => (
                <button key={filter.value} type="button" className="order-import-result-filter"
                  aria-pressed={previewFilter === filter.value} disabled={previewBusy}
                  onClick={() => selectPreviewFilter(filter.value)}>
                  {filter.label} <span>{filter.value === 'all' ? preview.rows.length : filter.value === 'import' ? importableCount : counts[filter.value] ?? 0}</span>
                </button>
              ))}
            </div>
            {refreshDraft.isError && <Alert showIcon type="error" title={getApiErrorMessage(refreshDraft.error, '草稿刷新失败，请点击“刷新草稿”重试')} />}
            {(pendingIssueCount > 0 || pendingReviewCount > 0) && <section aria-label="导入前核对" className="order-import-review-notice">
              <Alert type="warning" showIcon title={<div className="order-import-review-notice-content">
                <strong>导入前请完成核对</strong>
                <div className="order-import-review-links">
                  {pendingIssueCount > 0 && <Button type="link" size="small" disabled={previewBusy}
                    aria-pressed={previewFilter === 'issue_review'} onClick={() => selectPreviewFilter('issue_review')}>
                    期号 {pendingIssueCount} 条 <ArrowRightOutlined aria-hidden />
                  </Button>}
                  {pendingReviewCount > 0 && <Button type="link" size="small" disabled={previewBusy}
                    aria-pressed={previewFilter === 'review'} onClick={() => selectPreviewFilter('review')}>
                    识别 {pendingReviewCount} 项 <ArrowRightOutlined aria-hidden />
                  </Button>}
                </div>
              </div>} />
            </section>}
            <div className="order-import-preview-scope">
              <Text type="secondary">{previewFilter === 'all' ? '全部记录' : previewFilterLabel}</Text>
              {previewFilter === 'review' && pendingReviewCount > 0 && <Button type="link" size="small" disabled={previewBusy || !canEditOrders} onClick={() => {
                const row = preview.rows.find(row => row.decision === 'import' && row.reviews?.some(review => review.status === 'pending'));
                if (row) setWorkflow({ number: row.external_order_no, kind: 'review' });
              }}>处理下一条</Button>}
              {isTaskFilter && <Button type="link" size="small" disabled={previewBusy} onClick={() => selectPreviewFilter('all')}>返回全部</Button>}
              <Text type="secondary" role="status">当前显示 {visibleRows.length} 笔 / 全部 {preview.rows.length} 笔</Text>
            </div>
            {!!counts.unresolved && <p className="order-import-preview-note">
              还有 {counts.unresolved} 笔待确认，尚未录入。可先补齐后重新预览；若先导入其他记录，请保留原文件，补齐后再次上传。
            </p>}
            <Table<ImportPreviewRow>
              rowKey="external_order_no"
              columns={columns}
              dataSource={visibleRows}
              loading={previewMutation.isPending || refreshDraft.isPending}
              size="small"
              locale={{ emptyText: previewFilter === 'all' ? '没有可预览的记录' : `当前没有“${previewFilterLabel}”记录` }}
              pagination={{ current: previewPage, pageSize: previewPageSize, showTotal: (t) => `共 ${t} 笔`,
                onChange: (page, pageSize) => { setPreviewPage(pageSize === previewPageSize ? page : 1); setPreviewPageSize(pageSize); } }}
              scroll={{ x: 1000 }}
              onRow={(row) => ({ onClick: () => handleRowClick(row), style: { cursor: 'pointer' } })}
            />
            <div className="order-import-preview-footer">
              <span>确认导入处理整批，筛选仅影响显示。</span>
              {!!counts.retain && <span>仅保存交易的记录可在“来源交易”查看。</span>}
              {!!counts.source_update && <span>来源更新须点开逐笔核对后确认。</span>}
            </div>
          </Card>
        </>
      )}

      <Drawer
        title={(
          <DrawerTitle
            icon={drawerMode === 'quick' ? '➕' : '📦'}
            title={drawerMode === 'quick' ? '新增商品' : '订单识别详情'}
            description={drawerMode === 'quick'
              ? '补齐商品后自动重新识别本次导入'
              : `来源单号 ${detailRow?.external_order_no || '未记录'}`}
            tone={drawerMode === 'quick' ? 'purple' : 'info'}
            status={(
              <StatusPill tone={drawerMode === 'quick' ? 'warning' : detailRow?.decision === 'import' || detailRow?.decision === 'retain' ? 'success' : detailRow?.decision === 'unresolved' ? 'danger' : 'neutral'}>
                {drawerMode === 'quick' ? '待补商品' : detailRow ? DECISION_META[detailRow.decision].label : '查看中'}
              </StatusPill>
            )}
          />
        )}
        open={drawerMode === 'detail' || (isAdmin && drawerMode === 'quick')}
        onClose={() => setDrawerMode(null)}
        size={drawerMode === 'detail' ? 640 : 560}
        rootClassName={`app-drawer-root${drawerMode === 'detail' ? ' order-import-detail-drawer' : ''}`}
        footer={(
          <div className="app-drawer-footer">
            <span className="app-drawer-footer-tip">{drawerMode === 'quick' ? '保存后自动刷新全部订单识别结果' : '当前为预览，请返回列表确认整批导入'}</span>
            <Button onClick={() => setDrawerMode(null)}>{drawerMode === 'quick' ? '取消' : '关闭'}</Button>
            {drawerMode === 'quick' && <Button type="primary" onClick={() => quickForm.submit()} loading={quickAddMutation.isPending}>保存并重新识别</Button>}
          </div>
        )}
      >
        {drawerMode === 'quick' && (
          <div className="app-drawer-stack">
            <Alert type="info" style={{ marginBottom: 12 }} title="填好这一个商品并保存后，会自动重新预览——用到它的所有订单会一起变为「导入」。" />
            <div className="app-drawer-panel">
              <h3><span aria-hidden>📦</span>商品信息</h3>
              <Form<ProductFormValues> form={quickForm} layout="vertical" onFinish={(v) => quickAddMutation.mutate(v)}>
                <ProductFormFields editing={false} />
              </Form>
            </div>
          </div>
        )}
        {drawerMode === 'detail' && currentDetailRow && (
          <OrderImportDetail key={currentDetailRow.external_order_no} row={currentDetailRow}
            renderItemPeriod={(item, index) => renderItemPeriod(currentDetailRow, item, index)}
            renderIssueReview={(item, index) => renderIssueReview(currentDetailRow, item, index)}
            reviewActions={workflowActions(currentDetailRow)}
            confirmed={confirmedSourceUpdates.includes(currentDetailRow.external_order_no)}
            disabled={!isAdmin || previewMutation.isPending || commitMutation.isPending}
            onConfirmChange={checked => setConfirmedSourceUpdates(previous => checked
              ? [...new Set([...previous, currentDetailRow.external_order_no])]
              : previous.filter(no => no !== currentDetailRow.external_order_no))} />
        )}
      </Drawer>
    </div>
  );
}
