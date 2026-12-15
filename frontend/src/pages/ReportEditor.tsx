import ChannelDemandPrint from '../components/ChannelDemandPrint';
import { useState, useLayoutEffect, useRef } from 'react';
import { isAxiosError } from 'axios';
import { useParams, useNavigate } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  InputNumber,
  Button,
  Spin,
  message,
  Modal,
  Input,
  Timeline,
  Select,
  Alert,
  Drawer,
  Upload,
} from 'antd';
import {
  CheckOutlined,
  DownloadOutlined,
  ArrowLeftOutlined,
  UndoOutlined,
  PlusOutlined,
  DeleteOutlined,
  SendOutlined,
  WarningOutlined,
  InboxOutlined,
  PaperClipOutlined,
  FileSearchOutlined,
} from '@ant-design/icons';
import { getIssue, updateIssue, deleteIssue } from '../api/issues';
import type { Issue } from '../api/issues';
import { getApiErrorMessage } from '../api/errorMessage';
import { appQueryKeys, invalidateReportDomain } from '../api/invalidation';
import {
  downloadIssueReportExport,
  getIssueReportExportFallbackFilename,
  resolveDownloadFilename,
} from '../api/exports';
import type { ReportEntry, TempPrintDetail } from '../api/reports';
import { getReport, updateReport, confirmReport, revokeReport, getRevisions, getTempPrintDetails, updateTempPrintDetails } from '../api/reports';
import type { RevisionRecord } from '../api/reports';
import { useAuth } from '../contexts/AuthContext';
import { IssueDeleteConfirmButton } from '../components/IssueDeleteConfirmButton';
import { DrawerTitle, PageHeader, StatusPill } from '../components/UiPrimitives';
import {
  confirmReportSource,
  correctReportSource,
  deleteReportSource,
  downloadReportSource,
  getIssueReportSources,
  updateReportSourceShipping,
  uploadReportSource,
} from '../api/reportSources';
import type {
  ReportSourceAdjustmentKind,
  ReportSourceChannel,
  ReportSourceConfirmItem,
  ReportSourceDocumentType,
  ReportSourceDocument,
  ReportSourceItem,
  ReportSourceStatus,
  ReportSourceSuggestion,
  ReportSourceUpload,
} from '../api/reportSources';
import { sortVisibleSocialUseEntries } from './reportOrder';
import { calculateSocialDistributionTotal, SOCIAL_DISTRIBUTION_ITEMS } from './reportTotals';
import { formatIssueReportTitle } from './reportTitle';
import {
  compareReportEntriesToSources,
  sourceActionForSubmission,
  sourceCorrectionSuggestions,
  sourceAdjustmentDescription,
  sourceCardStatus,
  sourceIssueLinkLabel,
  sourceItemQuantityLabel,
  sourceItemsForIssue,
  sourcePurposeLabel,
  sourceQuantityLabel,
  sourceTargetTreatment,
  type SourceOperation,
} from './reportSourceDisplay';
import './ReportEditor.css';

const categoryLabels: Record<string, string> = {
  postal: '北京邮发',
  retail: '北京报零',
  guangzhou: '广州日报',
  chengdu: '成都杂志铺',
  guotumao: '国图贸',
  social_use: '社用报',
  binding: '合订本',
};

// Display order (临时加印 extracted from social_use, shown at top separately; binding merged into social_use)
const categoryOrder = ['postal', 'retail', 'guangzhou', 'chengdu', 'guotumao', 'social_use'];

const categoryFrequency: Record<string, string> = {
  postal: '每周',
  retail: '每周',
  guangzhou: '每周',
  chengdu: '每月',
  guotumao: '每年',
};

const sourceChannels: ReportSourceChannel[] = ['postal', 'retail', 'guangzhou', 'chengdu'];

const sourceSubCategory: Record<ReportSourceChannel, string> = {
  postal: '本市',
  retail: '东部',
  guangzhou: '订阅',
  chengdu: '成都杂志铺',
};

const sourceStatusOptions: { label: string; value: ReportSourceStatus }[] = [
  { label: '已人工核对', value: 'confirmed' },
  { label: '渠道待确认', value: 'channel_pending' },
  { label: 'OCR待核对', value: 'pending_review' },
];

const adjustmentKindOptions: { label: string; value: ReportSourceAdjustmentKind }[] = [
  { label: '仅归档凭证（不改变任何数据）', value: 'archive_only' },
  { label: '追加订数（结算+补发）', value: 'billable_addition' },
  { label: '补损重发（只补发）', value: 'replacement' },
  { label: '冲减（减少结算）', value: 'reduction' },
];

// Items hidden from social_use display (shown separately or managed by temp print details)
const EXTRA_ITEMS = ['临时加印', '临时加印_自留', '营报传媒加印', '财经中心加印', '中经未来', '产经中心加印'];

// Composite groups: parent label → sub_category prefixes
const COMPOSITE_GROUPS: { label: string; prefix: string; items: string[] }[] = [
  {
    label: '营报传媒',
    prefix: '营报传媒_',
    items: ['营报传媒_收发室', '营报传媒_读者', '营报传媒_备用报'],
  },
  {
    label: '报社订阅自投 / 展示',
    prefix: '',
    items: ['营报传媒_上犹', '高铁展示'],
  },
];

const DEPARTMENT_OPTIONS = [
  { label: '营报传媒', value: '营报传媒' },
  { label: '财经中心', value: '财经中心' },
  { label: '中经未来', value: '中经未来' },
  { label: '产经中心', value: '产经中心' },
  { label: '其他', value: '其他' },
];

type IssueSnapshot<T> = { issueId: number; data: T };
type SaveKind = 'report' | 'temp';
type ReportEdits = Map<number, ReportEntry>;

// Keep the save queue beside its editor so its timing and lifetime can be regression-tested in Node.
// eslint-disable-next-line react-refresh/only-export-components
export function createReportSaveQueue(activeIssueIdRef: { current: number | null }) {
  const timers = new Map<SaveKind, ReturnType<typeof setTimeout>>();
  let generation = 0;
  let tail = Promise.resolve();
  const isCurrent = (issueId: number, version: number) => (
    activeIssueIdRef.current === issueId && generation === version
  );
  const clearTimer = (kind: SaveKind) => {
    clearTimeout(timers.get(kind));
    timers.delete(kind);
  };
  const clearTimers = () => {
    timers.forEach(timer => clearTimeout(timer));
    timers.clear();
  };
  const run = <T, R>(
    snapshot: IssueSnapshot<T>,
    write: (snapshot: IssueSnapshot<T>) => Promise<R>,
    onSaved?: (result: R) => void,
  ) => {
    const version = generation;
    if (!isCurrent(snapshot.issueId, version)) return Promise.resolve(false);
    const request = tail.then(async () => {
      if (!isCurrent(snapshot.issueId, version)) return false;
      try {
        const result = await write(snapshot);
        if (!isCurrent(snapshot.issueId, version)) return false;
        onSaved?.(result);
        return true;
      } catch (error) {
        if (!isCurrent(snapshot.issueId, version)) return false;
        throw error;
      }
    });
    // A failed request must not block later saves.
    tail = request.then(() => undefined, () => undefined);
    return request;
  };
  return {
    run,
    clearTimer,
    clearTimers,
    reset() {
      generation += 1;
      clearTimers();
      tail = Promise.resolve();
    },
    schedule<T>(
      kind: SaveKind,
      snapshot: IssueSnapshot<T>,
      save: (snapshot: IssueSnapshot<T>) => Promise<unknown>,
      onError?: (error: unknown) => void,
    ) {
      const version = generation;
      if (!isCurrent(snapshot.issueId, version)) return;
      clearTimer(kind);
      timers.set(kind, setTimeout(() => {
        timers.delete(kind);
        if (!isCurrent(snapshot.issueId, version)) return;
        void save(snapshot).catch(error => {
          if (isCurrent(snapshot.issueId, version)) onError?.(error);
        });
      }, 1500));
    },
  };
}

const reportRevisionsKey = (issueId: number) => [...appQueryKeys.report(issueId), 'revisions'] as const;
const tempPrintDetailsKey = (issueId: number) => [...appQueryKeys.report(issueId), 'tempDetails'] as const;
const reportPayload = (entries: Iterable<ReportEntry>) => Array.from(entries, ({ category, sub_category, value }) => ({ category, sub_category, value }));

function reportConfirmationError(error: unknown): string {
  const fallback = '本次报数没有确认成功，请核对当前状态后重试';
  if (isAxiosError<{ detail?: unknown }>(error) && error.response?.status === 422) {
    const detail = error.response.data?.detail;
    if (Array.isArray(detail)) {
      // 报数业务校验返回 field/message，转换为共享错误处理所识别的 msg。
      const validation = (detail as unknown[]).map(item => {
        if (!item || typeof item !== 'object') return item;
        const { field, message } = item as { field?: unknown; message?: unknown };
        return typeof message === 'string'
          ? { msg: typeof field === 'string' ? `${field}：${message}` : message }
          : item;
      });
      return getApiErrorMessage({ response: { status: 422, data: { detail: validation } } }, fallback);
    }
  }
  return getApiErrorMessage(error, fallback);
}

export default function ReportEditor() {
  const { issueId } = useParams<{ issueId: string }>();
  const parsedIssueId = Number(issueId);
  const numericIssueId = /^\d+$/.test(issueId ?? '') && Number.isSafeInteger(parsedIssueId) && parsedIssueId > 0
    ? parsedIssueId : 0;
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { isAdmin, canMutate, canExportSensitive } = useAuth();
  const [saving, setSaving] = useState(false);
  const [flushingDraft, setFlushingDraft] = useState(false);
  const [saveStatus, setSaveStatus] = useState<'idle' | 'saving' | 'saved' | 'error'>('idle');
  const activeIssueIdRef = useRef<number | null>(null);
  const saveQueueRef = useRef<ReturnType<typeof createReportSaveQueue> | null>(null);
  const issueDialogRef = useRef<ReturnType<typeof Modal.confirm> | null>(null);
  const [reportDraft, setReportDraft] = useState<IssueSnapshot<ReportEdits> | null>(null);
  const reportDraftRef = useRef<IssueSnapshot<ReportEdits> | null>(null);
  const [tempDraft, setTempDraft] = useState<IssueSnapshot<TempPrintDetail[]> | null>(null);
  const tempDraftRef = useRef<IssueSnapshot<TempPrintDetail[]> | null>(null);
  const [revokeModalVisible, setRevokeModalVisible] = useState(false);
  const [revokeReason, setRevokeReason] = useState('');
  const [revoking, setRevoking] = useState(false);
  const [sourceDrawerOpen, setSourceDrawerOpen] = useState(false);
  const [sourceChannel, setSourceChannel] = useState<ReportSourceChannel>('postal');
  const [sourceDocumentType, setSourceDocumentType] = useState<ReportSourceDocumentType>('weekly');
  const [sourceFile, setSourceFile] = useState<File | null>(null);
  const [sourcePreview, setSourcePreview] = useState<ReportSourceUpload | null>(null);
  const [sourceSuggestions, setSourceSuggestions] = useState<ReportSourceSuggestion[]>([]);
  const [sourceUploading, setSourceUploading] = useState(false);
  const [sourceConfirming, setSourceConfirming] = useState(false);
  const [sourceOperation, setSourceOperation] = useState<SourceOperation>('initial');
  const [sourceReplacementTarget, setSourceReplacementTarget] = useState<ReportSourceDocument | null>(null);
  const [shippingItem, setShippingItem] = useState<ReportSourceItem | null>(null);
  const [shippingQuantity, setShippingQuantity] = useState(0);
  const [shippingTracking, setShippingTracking] = useState('');
  const [shippingSaving, setShippingSaving] = useState(false);

  const issueQuery = useQuery({
    queryKey: appQueryKeys.issue(numericIssueId),
    queryFn: async () => (await getIssue(numericIssueId)).data,
    enabled: numericIssueId > 0,
  });
  const reportQuery = useQuery({
    queryKey: appQueryKeys.report(numericIssueId),
    queryFn: async () => (await getReport(numericIssueId)).data,
    enabled: numericIssueId > 0,
  });
  const sourceQuery = useQuery({
    queryKey: appQueryKeys.reportSources(numericIssueId),
    queryFn: async () => (await getIssueReportSources(numericIssueId)).data,
    enabled: numericIssueId > 0,
  });
  const revisionQuery = useQuery({
    queryKey: reportRevisionsKey(numericIssueId),
    queryFn: async () => (await getRevisions(numericIssueId)).data,
    enabled: numericIssueId > 0,
  });
  const tempQuery = useQuery({
    queryKey: tempPrintDetailsKey(numericIssueId),
    queryFn: async () => (await getTempPrintDetails(numericIssueId)).data,
    enabled: numericIssueId > 0,
  });
  const { data: issue } = issueQuery;
  const { data: report } = reportQuery;
  const { data: sourceSummary } = sourceQuery;
  const { data: revisions } = revisionQuery;
  const isConfirmed = issue?.status === 'confirmed';
  const isDraft = issue?.status === 'draft';
  const localReport = isDraft && reportDraft?.issueId === numericIssueId ? reportDraft : null;
  const localTemp = isDraft && tempDraft?.issueId === numericIssueId ? tempDraft : null;
  const entries = report?.entries.map(entry => localReport?.data.get(entry.id) ?? entry) ?? [];
  const tempDetails = localTemp?.data ?? tempQuery.data ?? [];

  // App also remounts this editor per route key. Invalidate callbacks at commit time, before timers can run.
  useLayoutEffect(() => {
    activeIssueIdRef.current = numericIssueId > 0 ? numericIssueId : null;
    const queue = createReportSaveQueue(activeIssueIdRef);
    saveQueueRef.current = queue;
    return () => {
      activeIssueIdRef.current = null;
      queue.reset();
      saveQueueRef.current = null;
      reportDraftRef.current = null;
      tempDraftRef.current = null;
      issueDialogRef.current?.destroy();
      issueDialogRef.current = null;
    };
  }, [numericIssueId]);

  if (reportDraft && reportDraft.issueId !== numericIssueId) setReportDraft(null);
  if (tempDraft && tempDraft.issueId !== numericIssueId) setTempDraft(null);

  const isActiveIssue = (boundIssueId: number) => activeIssueIdRef.current === boundIssueId;
  const assertWritableDraft = (boundIssueId: number) => {
    if (!isActiveIssue(boundIssueId) || !canMutate
      || queryClient.getQueryData<Issue>(appQueryKeys.issue(boundIssueId))?.status !== 'draft') {
      throw new Error('刊期已切换或报数已锁定');
    }
  };

  const saveReportDraft = async (snapshot: IssueSnapshot<ReportEdits>) => saveQueueRef.current?.run(snapshot, async current => {
    if (reportDraftRef.current !== current) return false;
    assertWritableDraft(current.issueId);
    const reportEdits = [...current.data.values()];
    const hasAllocations = tempDraftRef.current?.issueId === current.issueId
      || (queryClient.getQueryData<TempPrintDetail[]>(tempPrintDetailsKey(current.issueId))?.length ?? 0) > 0;
    const payload = reportPayload(hasAllocations ? reportEdits.filter(edit => (
      edit.category !== 'social_use' || edit.sub_category !== '临时加印_自留'
    )) : reportEdits);
    if (payload.length > 0) {
      setSaveStatus('saving');
      await updateReport(current.issueId, payload);
      await invalidateReportDomain(queryClient, { issueId: current.issueId });
    }
    return true;
  }, wroteReport => {
    if (!wroteReport || reportDraftRef.current !== snapshot) return;
    reportDraftRef.current = null;
    setReportDraft(null);
    setSaveStatus('saved');
  });

  const saveTempDraft = async (snapshot: IssueSnapshot<TempPrintDetail[]>) => saveQueueRef.current?.run(snapshot, async current => {
    if (tempDraftRef.current !== current) return false;
    assertWritableDraft(current.issueId);
    // An empty snapshot removes the last allocation rather than leaving it on the server.
    await updateTempPrintDetails(current.issueId, current.data);
    await invalidateReportDomain(queryClient, { issueId: current.issueId });
    return true;
  }, wroteDetails => {
    if (!wroteDetails || tempDraftRef.current !== snapshot) return;
    tempDraftRef.current = null;
    setTempDraft(null);
  });

  const handleTempDetailsChange = (next: TempPrintDetail[], immediate = false) => {
    if (!isDraft || !canMutate || !isActiveIssue(numericIssueId) || !tempQuery.isSuccess) return;
    const queue = saveQueueRef.current;
    if (!queue) return;
    const snapshot = { issueId: numericIssueId, data: next };
    tempDraftRef.current = snapshot;
    setTempDraft(snapshot);
    const onError = (error: unknown) => {
      if (tempDraftRef.current !== snapshot) return;
      setSaveStatus('error');
      message.error(getApiErrorMessage(error, '保存临时加印明细失败'));
    };
    if (immediate) {
      queue.clearTimer('temp');
      void saveTempDraft(snapshot).catch(onError);
    } else {
      queue.schedule('temp', snapshot, saveTempDraft, onError);
    }
  };

  const handleAddTempDetail = () => handleTempDetailsChange([
    ...tempDetails, { department: '营报传媒', quantity: 0, self_quantity: 0 },
  ], true);
  const handleRemoveTempDetail = (index: number) => handleTempDetailsChange(tempDetails.filter((_, i) => i !== index), true);

  const handleTempDetailChange = <K extends keyof TempPrintDetail>(index: number, field: K, value: TempPrintDetail[K]) => {
    handleTempDetailsChange(tempDetails.map((detail, i) => {
      if (i !== index) return detail;
      const updated = { ...detail, [field]: value };
      if (field === 'department' && updated.department !== '其他') updated.custom_name = null;
      updated.self_quantity = Math.min(updated.self_quantity, updated.quantity);
      return updated;
    }));
  };

  const handleValueChange = (entryId: number, value: number | null | undefined) => {
    if (!isDraft || !canMutate || !isActiveIssue(numericIssueId)) return;
    const entry = entries.find(item => item.id === entryId);
    if (!entry || entry.value === (value ?? 0)) return;
    const previousDraft = reportDraftRef.current;
    const data = new Map(previousDraft?.issueId === numericIssueId ? previousDraft.data : undefined);
    data.set(entryId, { ...entry, value: value ?? 0 });
    const snapshot = { issueId: numericIssueId, data };
    if (entry.category === 'social_use' && entry.sub_category === '临时加印' && !value) {
      // Saving a zero total removes the allocations on the server. Do not replay an older allocation afterwards.
      saveQueueRef.current?.clearTimer('temp');
      tempDraftRef.current = null;
      setTempDraft(null);
    }
    reportDraftRef.current = snapshot;
    setReportDraft(snapshot);
    setSaveStatus('idle');
    saveQueueRef.current?.schedule('report', snapshot, saveReportDraft, error => {
      if (reportDraftRef.current !== snapshot) return;
      setSaveStatus('error');
      message.error(getApiErrorMessage(error, '自动保存报数失败'));
    });
  };

  const flushDrafts = async () => {
    const boundIssueId = numericIssueId;
    assertWritableDraft(boundIssueId);
    const currentReport = reportDraftRef.current;
    const currentTemp = tempDraftRef.current;
    const queue = saveQueueRef.current;
    queue?.clearTimers();
    setFlushingDraft(true);
    try {
      const saves = [];
      if (currentReport?.issueId === boundIssueId) saves.push(saveReportDraft(currentReport));
      if (currentTemp?.issueId === boundIssueId) saves.push(saveTempDraft(currentTemp));
      await Promise.all(saves);
      // Prevent the caller from requesting a channel-demand preview for an abandoned editor.
      if (queue !== saveQueueRef.current) throw new Error('刊期已切换');
      assertWritableDraft(boundIssueId);
      if (!reportDraftRef.current) setSaveStatus('saved');
    } catch (error) {
      if (isActiveIssue(boundIssueId) && queue === saveQueueRef.current) setSaveStatus('error');
      throw error;
    } finally {
      if (isActiveIssue(boundIssueId) && queue === saveQueueRef.current) setFlushingDraft(false);
    }
  };

  const handleSaveDraft = async () => {
    try {
      await flushDrafts();
    } catch (error) {
      if (isActiveIssue(numericIssueId)) message.error(getApiErrorMessage(error, '保存草稿失败'));
    }
  };

  const handleRevoke = async () => {
    const boundIssueId = numericIssueId;
    if (!isActiveIssue(boundIssueId)) return;
    saveQueueRef.current?.reset();
    setRevoking(true);
    try {
      await revokeReport(boundIssueId, revokeReason || undefined);
      await invalidateReportDomain(queryClient, { issueId: boundIssueId });
      if (!isActiveIssue(boundIssueId)) return;
      reportDraftRef.current = null;
      tempDraftRef.current = null;
      setReportDraft(null);
      setTempDraft(null);
      message.success('已作废，可重新编辑');
      setRevokeModalVisible(false);
      setRevokeReason('');
      setSaveStatus('idle');
    } catch (error) {
      if (isActiveIssue(boundIssueId)) message.error(getApiErrorMessage(error, '作废失败'));
    } finally {
      if (isActiveIssue(boundIssueId)) setRevoking(false);
    }
  };

  const calculateTotal = () => {
    // Exclude sub-allocations and deprecated extras
    const excluded = new Set(['临时加印_自留', '营报传媒加印', '财经中心加印', '中经未来', '产经中心加印']);
    return entries
      .filter(e => !excluded.has(e.sub_category))
      .reduce((sum, entry) => sum + entry.value, 0);
  };

  const groupEntriesByCategory = () => {
    const grouped: Record<string, ReportEntry[]> = {};
    entries.forEach(entry => {
      if (!grouped[entry.category]) {
        grouped[entry.category] = [];
      }
      grouped[entry.category].push(entry);
    });
    return grouped;
  };

  const calculateCategoryTotal = (categoryEntries: ReportEntry[]) => {
    // Exclude items managed separately (temp print + deprecated department extras)
    return categoryEntries
      .filter(e => !EXTRA_ITEMS.includes(e.sub_category))
      .reduce((sum, entry) => sum + entry.value, 0);
  };

  const openReportConfirmation = (issueNumber: number, total: number) => {
    const boundIssueId = numericIssueId;
    const queue = saveQueueRef.current;
    if (!queue || !isActiveIssue(boundIssueId) || !isDraft || !canMutate) return;
    const snapshot = {
      issueId: boundIssueId,
      data: reportPayload(entries.map(entry => (
        entry.category === 'social_use' && entry.sub_category === '临时加印_自留' && (localTemp || tempDetails.length > 0)
          ? { ...entry, value: tempDetails.reduce((sum, detail) => sum + detail.self_quantity, 0) }
          : entry
      ))),
    };
    issueDialogRef.current = Modal.confirm({
      title: `确认第 ${issueNumber} 期报数？`,
      content: (
        <>
          <p>本期总印数：<strong>{total.toLocaleString('zh-CN')} 份</strong></p>
          <p>确认后本期印数将锁定，不能直接修改；如需更改，必须先作废重开。</p>
        </>
      ),
      okText: '确认并锁定',
      cancelText: '取消',
      onOk: async () => {
        if (!isActiveIssue(boundIssueId) || saveQueueRef.current !== queue) return;
        queue.clearTimers();
        setSaving(true);
        try {
          const pendingTemp = tempDraftRef.current;
          if (pendingTemp?.issueId === boundIssueId && !(await saveTempDraft(pendingTemp))) return;
          if (saveQueueRef.current !== queue) return;
          // Confirm accepts the latest values and persists them in the same DB transaction.
          await queue.run(snapshot, async current => {
            assertWritableDraft(current.issueId);
            const { data } = await confirmReport(current.issueId, current.data);
            void invalidateReportDomain(queryClient, { issueId: current.issueId });
            return data;
          }, data => {
            reportDraftRef.current = null;
            setReportDraft(null);
            message.success('确认成功');
            if ((data.shipping_details_copied ?? 0) > 0) {
              message.info(`已从上一期复制 ${data.shipping_details_copied} 条 ZTO-MF`);
            }
            if (data.warning) {
              issueDialogRef.current = Modal.warning({
                title: '中通发货份数不一致',
                content: data.warning,
                okText: '确定',
                onOk: () => { if (isActiveIssue(boundIssueId)) navigate('/print'); },
              });
            } else {
              navigate('/print');
            }
          });
        } catch (error) {
          if (isActiveIssue(boundIssueId) && saveQueueRef.current === queue) message.error(reportConfirmationError(error));
        } finally {
          if (isActiveIssue(boundIssueId) && saveQueueRef.current === queue) setSaving(false);
        }
      },
    });
  };

  const handlePageCountChange = async (value: number | null) => {
    const boundIssueId = numericIssueId;
    if (!value || value === issue?.page_count || !isActiveIssue(boundIssueId)) return;
    try {
      await updateIssue(boundIssueId, { page_count: value });
      void invalidateReportDomain(queryClient, { issueId: boundIssueId });
    } catch (error) {
      if (isActiveIssue(boundIssueId)) message.error(getApiErrorMessage(error, '保存实际版数失败'));
    }
  };

  const handleExport = async () => {
    const boundIssueId = numericIssueId;
    if (!issue || !isActiveIssue(boundIssueId)) return;
    try {
      const res = await downloadIssueReportExport(boundIssueId);
      if (!isActiveIssue(boundIssueId)) return;
      const contentDisposition = res.headers['content-disposition'];
      const filename = resolveDownloadFilename(
        typeof contentDisposition === 'string' ? contentDisposition : undefined,
        getIssueReportExportFallbackFilename(issue),
      );
      const url = URL.createObjectURL(res.data);
      const link = document.createElement('a');
      link.href = url;
      link.download = filename;
      link.click();
      URL.revokeObjectURL(url);
    } catch (error) {
      if (isActiveIssue(boundIssueId)) message.error(getApiErrorMessage(error, '导出失败'));
    }
  };

  const handleDeleteIssue = async () => {
    const boundIssueId = numericIssueId;
    if (!isActiveIssue(boundIssueId)) return;
    try {
      await deleteIssue(boundIssueId);
      void invalidateReportDomain(queryClient, { issueId: boundIssueId });
      if (!isActiveIssue(boundIssueId)) return;
      message.success(`第 ${issue?.issue_number} 期已删除`);
      navigate('/print');
    } catch (error) {
      if (isActiveIssue(boundIssueId)) message.error(getApiErrorMessage(error, '删除失败'));
    }
  };

  const resetSourceDrawer = () => {
    setSourceFile(null);
    setSourcePreview(null);
    setSourceSuggestions([]);
    setSourceUploading(false);
    setSourceConfirming(false);
    setSourceOperation('initial');
    setSourceReplacementTarget(null);
  };

  const openSourceDrawer = (channel: ReportSourceChannel) => {
    resetSourceDrawer();
    setSourceChannel(channel);
    const hasActivePrintSource = (sourceSummary?.documents ?? []).some(document => (
      document.channel === channel && document.items.some(item => (
        item.issue_number === issue?.issue_number
        && item.item_kind === 'base'
        && item.source_status === 'confirmed'
        && item.effect_status === 'active'
      ))
    ));
    setSourceOperation(isConfirmed ? 'postpress' : hasActivePrintSource ? 'addition' : 'initial');
    setSourceDocumentType(isConfirmed ? 'adjustment' : channel === 'chengdu' ? 'monthly' : 'weekly');
    setSourceDrawerOpen(true);
  };

  const openSourceReplacement = (document: ReportSourceDocument) => {
    resetSourceDrawer();
    setSourceChannel(document.channel);
    setSourceDocumentType(document.document_type);
    setSourceOperation('replacement');
    setSourceReplacementTarget(document);
    setSourceDrawerOpen(true);
  };

  const openSourceCorrection = (document: ReportSourceDocument) => {
    resetSourceDrawer();
    const suggestions = sourceCorrectionSuggestions(document);
    setSourceChannel(document.channel);
    setSourceDocumentType(document.document_type);
    setSourceOperation('correction');
    setSourceReplacementTarget(document);
    setSourcePreview({ ...document, suggestions, duplicate: false });
    setSourceSuggestions(suggestions);
    setSourceDrawerOpen(true);
  };

  const openSourceReview = (document: ReportSourceDocument) => {
    resetSourceDrawer();
    setSourceChannel(document.channel);
    setSourceDocumentType(document.document_type);
    setSourceOperation('review');
    const suggestions: ReportSourceSuggestion[] = document.items.map(item => ({
      issue_number: item.issue_number,
      source_period: null,
      item_kind: item.item_kind,
      category: item.category as ReportSourceChannel,
      sub_category: item.sub_category,
      source_label: item.source_label,
      source_quantity: item.source_quantity,
      applied_quantity: item.applied_quantity,
      source_status: item.source_status,
      adjustment_kind: item.adjustment_kind,
      source_action: item.source_action,
      supersedes_item_id: item.supersedes_item_id,
      confidence: null,
      notes: item.notes,
      target_issue_status: item.target_issue_status,
    }));
    setSourcePreview({ ...document, suggestions, duplicate: false });
    setSourceSuggestions(suggestions);
    setSourceDrawerOpen(true);
  };

  const handleSourceChannelChange = (channel: ReportSourceChannel) => {
    resetSourceDrawer();
    setSourceChannel(channel);
    setSourceDocumentType(channel === 'chengdu' ? 'monthly' : 'weekly');
  };

  const handleSourceUpload = async () => {
    const boundIssueId = numericIssueId;
    if (!sourceFile || !issue || !isActiveIssue(boundIssueId)) return;
    setSourceUploading(true);
    try {
      const response = await uploadReportSource(
        sourceFile,
        sourceChannel,
        issue.issue_number,
        sourceDocumentType,
      );
      void invalidateReportDomain(queryClient, { issueId: boundIssueId });
      if (!isActiveIssue(boundIssueId)) return;
      if (response.data.duplicate && response.data.extraction_status === 'confirmed') {
        message.info(sourceOperation === 'replacement'
          ? '文件内容与原归档一致；如只需修改人工核对数字，请使用“更正核对数字”'
          : '这份文件已经归档并确认，无需重复上传');
        setSourceDrawerOpen(false);
        resetSourceDrawer();
        return;
      }
      setSourcePreview(response.data);
      setSourceSuggestions(response.data.suggestions.map(suggestion => ({
        ...suggestion,
        issue_number: suggestion.issue_number ?? issue.issue_number,
      })));
      message.success(response.data.duplicate ? '已找到同一来源文件，请继续完成核对' : '来源文件已归档，识别结果待核对');
    } catch (error) {
      if (isActiveIssue(boundIssueId)) message.error(getApiErrorMessage(error, '来源文件上传失败'));
    } finally {
      if (isActiveIssue(boundIssueId)) setSourceUploading(false);
    }
  };

  const handleSourceReupload = async () => {
    const boundIssueId = numericIssueId;
    if (!sourcePreview || !isActiveIssue(boundIssueId)) return;
    try {
      await deleteReportSource(sourcePreview.id);
      void invalidateReportDomain(queryClient, { issueId: boundIssueId });
      if (!isActiveIssue(boundIssueId)) return;
      setSourceFile(null);
      setSourcePreview(null);
      setSourceSuggestions([]);
      message.success('错误文件已移除，请重新选择正确文件');
    } catch (error) {
      if (isActiveIssue(boundIssueId)) message.error(getApiErrorMessage(error, '撤销来源文件失败'));
    }
  };

  const updateSourceSuggestion = <K extends keyof ReportSourceSuggestion>(
    index: number,
    key: K,
    value: ReportSourceSuggestion[K],
  ) => {
    setSourceSuggestions(current => current.map((suggestion, suggestionIndex) => (
      suggestionIndex === index ? { ...suggestion, [key]: value } : suggestion
    )));
  };

  const updateSourceIssueNumber = (index: number, value: number | null) => {
    setSourceSuggestions(current => current.map((suggestion, suggestionIndex) => (
      suggestionIndex === index
        ? {
            ...suggestion,
            issue_number: value,
            target_issue_status: value === issue?.issue_number ? issue.status : null,
          }
        : suggestion
    )));
  };

  const addSourceSuggestion = () => {
    if (!issue) return;
    setSourceSuggestions(current => [...current, {
      issue_number: issue.issue_number,
      source_period: null,
      item_kind: sourceDocumentType === 'adjustment' ? 'adjustment' : 'base',
      category: sourceChannel,
      sub_category: sourceSubCategory[sourceChannel],
      source_label: '人工补录',
      source_quantity: null,
      applied_quantity: null,
      source_status: 'pending_review',
      adjustment_kind: sourceDocumentType === 'adjustment' ? 'archive_only' : null,
      source_action: sourceDocumentType === 'adjustment'
        ? 'archive_only'
        : sourceOperation === 'addition' ? 'prepress_addition' : 'base',
      supersedes_item_id: null,
      confidence: null,
      notes: 'OCR未识别，人工补录',
      target_issue_status: issue.status,
    }]);
  };

  const handleSourceConfirm = async () => {
    const boundIssueId = numericIssueId;
    if (!sourcePreview || !isActiveIssue(boundIssueId)) return;
    if (sourceSuggestions.length === 0) {
      message.warning('请至少添加一条来源明细');
      return;
    }
    if (sourceSuggestions.some(suggestion => !suggestion.issue_number)) {
      message.warning('请补全所有明细的刊期');
      return;
    }
    if (sourceSuggestions.some(suggestion => suggestion.source_status === 'pending_review')) {
      message.warning('仍有 OCR 待核对项，请逐行确认状态');
      return;
    }
    if (sourceOperation === 'correction' && sourceSuggestions.some(suggestion => suggestion.source_status !== 'confirmed')) {
      message.warning('更正核对数字时，所有明细都必须设为已人工核对');
      return;
    }
    const replacementItems = sourceReplacementTarget?.items.filter(item => (
      item.effect_status === 'active' && item.source_status === 'confirmed' && item.item_kind === 'base'
    )) ?? [];
    if ((sourceOperation === 'replacement' || sourceOperation === 'correction') && sourceSuggestions.some(suggestion => !replacementItems.some(item => (
      item.issue_number === suggestion.issue_number
      && item.category === suggestion.category
      && item.sub_category === suggestion.sub_category
    )))) {
      message.warning('新文件中有明细无法对应到被替换文件，请核对刊期和项目');
      return;
    }
    setSourceConfirming(true);
    try {
      const confirmedItems: ReportSourceConfirmItem[] = sourceSuggestions.map(suggestion => ({
        issue_number: suggestion.issue_number!,
        item_kind: suggestion.item_kind,
        category: suggestion.category,
        sub_category: suggestion.sub_category,
        source_label: suggestion.source_label,
        source_quantity: suggestion.source_quantity,
        applied_quantity: suggestion.item_kind === 'base' ? suggestion.applied_quantity : null,
        source_status: suggestion.source_status,
        adjustment_kind: suggestion.item_kind === 'adjustment' ? suggestion.adjustment_kind : null,
        source_action: sourceActionForSubmission(
          sourceOperation,
          suggestion,
          replacementItems.find(item => (
            item.issue_number === suggestion.issue_number
            && item.category === suggestion.category
            && item.sub_category === suggestion.sub_category
          ))?.source_action,
        ),
        supersedes_item_id: sourceOperation === 'correction'
          ? suggestion.supersedes_item_id
          : sourceOperation === 'replacement'
            ? replacementItems.find(item => (
              item.issue_number === suggestion.issue_number
              && item.category === suggestion.category
              && item.sub_category === suggestion.sub_category
            ))?.id ?? null
            : sourceOperation === 'review'
              ? suggestion.supersedes_item_id
              : null,
        notes: suggestion.notes,
      }));
      if (isDraft) await flushDrafts();
      if (!isActiveIssue(boundIssueId)) return;
      if (sourceOperation === 'correction') {
        if (!sourceReplacementTarget) throw new Error('更正来源不存在');
        await correctReportSource(sourceReplacementTarget.id, confirmedItems);
      } else {
        await confirmReportSource(sourcePreview.id, confirmedItems);
      }
      await invalidateReportDomain(queryClient, { issueId: boundIssueId });
      if (!isActiveIssue(boundIssueId)) return;
      message.success(sourceOperation === 'correction'
        ? '来源核对数字已更正，旧记录已保留为“已替换”'
        : '来源识别与刊期映射已确认');
      setSourceDrawerOpen(false);
      resetSourceDrawer();
    } catch (error) {
      if (isActiveIssue(boundIssueId)) message.error(getApiErrorMessage(error, '确认来源失败'));
    } finally {
      if (isActiveIssue(boundIssueId)) setSourceConfirming(false);
    }
  };

  const handleSourceDownload = async (documentId: number, filename: string) => {
    try {
      await downloadReportSource(documentId, filename);
    } catch (error) {
      if (isActiveIssue(numericIssueId)) message.error(getApiErrorMessage(error, '下载来源文件失败'));
    }
  };

  const openShippingModal = (item: ReportSourceItem) => {
    setShippingItem(item);
    setShippingQuantity(item.shipped_quantity);
    setShippingTracking(item.tracking_no || '');
  };

  const handleShippingSave = async () => {
    const boundIssueId = numericIssueId;
    if (!shippingItem || !isActiveIssue(boundIssueId)) return;
    setShippingSaving(true);
    try {
      await updateReportSourceShipping(shippingItem.id, {
        shipped_quantity: shippingQuantity,
        tracking_no: shippingTracking.trim() || null,
        shipped_at: shippingQuantity > 0 ? new Date().toISOString() : null,
      });
      void invalidateReportDomain(queryClient, { issueId: boundIssueId });
      if (!isActiveIssue(boundIssueId)) return;
      message.success('补发登记已保存');
      setShippingItem(null);
    } catch (error) {
      if (isActiveIssue(boundIssueId)) message.error(getApiErrorMessage(error, '补发登记失败'));
    } finally {
      if (isActiveIssue(boundIssueId)) setShippingSaving(false);
    }
  };

  if (numericIssueId <= 0 || issueQuery.isError || reportQuery.isError
    || (!issueQuery.isLoading && !reportQuery.isLoading && (issue?.id !== numericIssueId || report?.issue_id !== numericIssueId))) {
    const retry = () => {
      if (issueQuery.isError || issue?.id !== numericIssueId) void issueQuery.refetch();
      if (reportQuery.isError || !report || report.issue_id !== numericIssueId) void reportQuery.refetch();
    };
    const loadErrors = [
      issueQuery.isError && getApiErrorMessage(issueQuery.error, '期数加载失败'),
      reportQuery.isError && getApiErrorMessage(reportQuery.error, '报数加载失败'),
    ].filter(Boolean).join('；');
    return (
      <div className="report-editor-page">
        <PageHeader title="报数编辑" actions={<Button onClick={() => navigate('/print')}>返回印数管理</Button>} />
        <Alert
          type="error"
          showIcon
          title={numericIssueId <= 0 ? '期数链接无效' : '未能加载本期报数'}
          description={numericIssueId <= 0 ? '请从印数管理重新选择期数。' : loadErrors || '未取得本期报数数据，请重试。'}
          action={numericIssueId > 0 && <Button loading={issueQuery.isFetching || reportQuery.isFetching} onClick={retry}>重试</Button>}
        />
      </div>
    );
  }

  if (!issue || !report || issueQuery.isLoading || reportQuery.isLoading) {
    return <div className="report-editor-loading" role="status" aria-label="正在加载本期报数"><Spin size="large" /></div>;
  }

  const groupedEntries = groupEntriesByCategory();
  const sortedCategories = categoryOrder.filter(c => groupedEntries[c]);
  const confirmationSummary = report?.confirmation_summary;

  // Extract 临时加印 from social_use for prominent display at top
  const tempEntry = entries.find(e => e.category === 'social_use' && e.sub_category === '临时加印');
  const tempSelfEntry = entries.find(e => e.category === 'social_use' && e.sub_category === '临时加印_自留');
  const tempExpressValue = Math.max((tempEntry?.value ?? 0) - (tempSelfEntry?.value ?? 0), 0);

  const formatCount = (value: number) => value.toLocaleString('zh-CN');
  const total = calculateTotal();
  const channelTotal = total - (tempEntry?.value ?? 0);
  const destinationSummary = report?.destination_summary ?? [];
  const shippingCheck = report?.shipping_check;
  const shippingMismatch = Boolean(shippingCheck && !shippingCheck.is_match);
  const completionPercent = entries.length
    ? Math.round(entries.filter(entry => Number.isFinite(entry.value) && entry.value >= 0).length / entries.length * 100)
    : 0;
  const updatedAt = issue.updated_at?.replace('T', ' ').slice(5, 16) || '—';
  const tempSelfValue = localTemp || tempDetails.length > 0
    ? tempDetails.reduce((sum, detail) => sum + detail.self_quantity, 0)
    : (tempSelfEntry?.value ?? 0);
  const tempExpressDisplayValue = localTemp || tempDetails.length > 0
    ? Math.max(tempDetails.reduce((sum, detail) => sum + detail.quantity - detail.self_quantity, 0), 0)
    : tempExpressValue;
  const socialEntries = groupedEntries.social_use ?? [];
  const bindingEntries = groupedEntries.binding ?? [];
  const compositeNames = new Set(COMPOSITE_GROUPS.flatMap(group => group.items));
  const mainSocialEntries = sortVisibleSocialUseEntries(socialEntries.filter(
    entry => !EXTRA_ITEMS.includes(entry.sub_category) && !compositeNames.has(entry.sub_category),
  ));
  const socialTotal = calculateCategoryTotal([...socialEntries, ...bindingEntries]);
  const socialItemCount = COMPOSITE_GROUPS.reduce(
    (count, group) => count + group.items.filter(name => entries.some(entry => entry.sub_category === name)).length,
    mainSocialEntries.length + bindingEntries.length,
  );
  const socialDistributionTotal = calculateSocialDistributionTotal(entries, tempSelfValue);
  const socialDistributionRemainder = socialDistributionTotal % 5;
  const socialDistributionRoundUp = socialDistributionRemainder === 0 ? 0 : 5 - socialDistributionRemainder;
  const socialDistributionBundleCount = socialDistributionTotal / 50;
  const socialDistributionBreakdown = [
    ...SOCIAL_DISTRIBUTION_ITEMS.map(item => ({
      label: item.label,
      value: socialEntries.find(entry => entry.sub_category === item.subCategory)?.value ?? 0,
    })),
    { label: '临时加印（报社内存）', value: tempSelfValue },
  ];
  const sourceChannelSummaries = Object.fromEntries(
    (sourceSummary?.channels ?? []).map(channel => [channel.channel, channel]),
  );
  const sourceEntryComparison = compareReportEntriesToSources(
    sourceSummary?.documents ?? [],
    issue.issue_number,
    entries,
  );
  const currentSourceItems = (sourceSummary?.documents ?? []).flatMap(document =>
    document.items.filter(item => item.issue_number === issue.issue_number),
  );
  const pendingSourceItems = currentSourceItems.filter(item => item.source_status !== 'confirmed');
  const pendingSourceDocumentCount = (sourceSummary?.documents ?? []).filter(document => (
    !document.file_available
    || (document.extraction_status !== 'confirmed'
      && !pendingSourceItems.some(item => item.document_id === document.id))
  )).length;
  const sourcePendingCount = pendingSourceItems.length + pendingSourceDocumentCount;
  const sourceStateForChannel = (channel: ReportSourceChannel) => {
    const documents = (sourceSummary?.documents ?? []).filter(document => document.channel === channel);
    const items = documents.flatMap(document =>
      document.items.filter(item => item.issue_number === issue.issue_number),
    );
    if (documents.some(document => !document.file_available)) {
      return { label: '文件异常', tone: 'danger' as const, documents, items };
    }
    if (documents.some(document => document.extraction_status === 'pending_review')
      || items.some(item => item.source_status === 'pending_review')) {
      return { label: 'OCR待核对', tone: 'warning' as const, documents, items };
    }
    if (items.some(item => item.source_status === 'channel_pending')) {
      return { label: '渠道待确认', tone: 'warning' as const, documents, items };
    }
    if (documents.length > 0) {
      return { label: '已归档', tone: 'success' as const, documents, items };
    }
    return { label: '缺来源', tone: 'neutral' as const, documents, items };
  };

  const sourceOperationLabels: Record<SourceOperation, string> = {
    initial: '上传基础来源',
    addition: '印数确认前追加',
    replacement: '定向替换原来源',
    correction: '更正已确认的核对数字',
    postpress: '上传确认后凭证',
    review: '继续核对已有来源',
  };
  const previewChannelSummary = sourceChannelSummaries[sourceChannel];
  const replacementCurrentItems = sourceReplacementTarget?.items.filter(item => (
    item.issue_number === issue.issue_number
    && item.item_kind === 'base'
    && item.effect_status === 'active'
    && item.source_status === 'confirmed'
  )) ?? [];
  const previewContribution = sourceSuggestions
    .filter(item => item.issue_number === issue.issue_number && item.item_kind === 'base' && item.source_status === 'confirmed')
    .reduce((sum, item) => sum + (item.applied_quantity ?? 0), 0);
  const replacedContribution = replacementCurrentItems.reduce((sum, item) => sum + item.print_delta, 0);
  const reviewedContribution = sourceOperation === 'review'
    ? (sourcePreview?.items ?? [])
      .filter(item => (
        item.issue_number === issue.issue_number
        && item.item_kind === 'base'
        && item.source_status === 'confirmed'
        && item.effect_status === 'active'
      ))
      .reduce((sum, item) => sum + item.print_delta, 0)
    : 0;
  const currentSourceTotal = previewChannelSummary?.source_total ?? 0;
  const previewSourceTotal = sourceOperation === 'replacement' || sourceOperation === 'correction'
    ? currentSourceTotal - replacedContribution + previewContribution
    : sourceOperation === 'review'
      ? currentSourceTotal - reviewedContribution + previewContribution
      : sourceOperation === 'addition'
        ? currentSourceTotal + previewContribution
        : previewContribution;

  const renderEntryControl = (entry: ReportEntry) => !isDraft || !canMutate ? (
    <span className="report-editor-static-count">{formatCount(entry.value)}</span>
  ) : (
    <InputNumber
      aria-label={`${entry.sub_category}份数`}
      className="report-editor-count-input"
      controls={false}
      value={entry.value}
      onChange={(value) => handleValueChange(entry.id, value ?? undefined)}
      min={0}
      precision={0}
    />
  );

  const renderMiniField = (entry: ReportEntry, label = entry.sub_category) => (
    <div className="report-editor-mini-field" key={entry.id}>
      <span>{label}</span>
      <div className="report-editor-mini-value">
        {renderEntryControl(entry)}
        <em>份</em>
      </div>
    </div>
  );

  const renderCompositeGroup = (group: typeof COMPOSITE_GROUPS[number]) => {
    const groupEntries = group.items.flatMap(name => {
      const entry = entries.find(item => item.sub_category === name);
      return entry ? [entry] : [];
    });
    if (groupEntries.length === 0) return null;
    const groupTotal = groupEntries.reduce((sum, entry) => sum + entry.value, 0);
    return (
      <div className="report-editor-social-group" key={group.label}>
        <div className="report-editor-social-head">
          <span>{group.label}</span>
          <span className="report-editor-pill">自动合计</span>
          <strong>{formatCount(groupTotal)} 份</strong>
        </div>
        <div className="report-editor-social-grid">
          {groupEntries.map(entry => renderMiniField(
            entry,
            group.prefix ? entry.sub_category.replace(group.prefix, '') : entry.sub_category,
          ))}
        </div>
      </div>
    );
  };

  const renderReadOnlyField = (value: number, label: string) => (
    <div className="report-editor-readonly-count" aria-label={label}>
      <span>{formatCount(value)}</span><em>份</em>
    </div>
  );

  return (
    <div className="report-editor-page">
      <section className="report-editor-shell">
        <header className="report-editor-title">
          <Button
            className="report-editor-back"
            icon={<ArrowLeftOutlined />}
            aria-label="返回印数管理"
            onClick={() => navigate('/print')}
          />
          <span className="report-editor-title-icon" aria-hidden="true">📰</span>
          <div className="report-editor-title-copy">
            <div className="report-editor-title-line">
              <h1>{formatIssueReportTitle(issue)}</h1>
              <span className="report-editor-pill">报数单</span>
            </div>
            <div className="report-editor-title-meta">
              <span>出版日期 {issue.publish_date}</span><i>·</i>
              <span>人民日报印厂</span><i>·</i>
              {issue.planned_page_count != null && (
                <><span>计划 <b>{issue.planned_page_count}</b> 版</span><i>·</i></>
              )}
              <label className="report-editor-page-count">
                实际
                {!isDraft || !canMutate ? (
                  <b>{issue.page_count ?? 24}</b>
                ) : (
                  <InputNumber
                    aria-label="实际版数"
                    controls
                    size="small"
                    value={issue.page_count ?? 24}
                    min={4}
                    step={4}
                    precision={0}
                    onChange={value => { void handlePageCountChange(value); }}
                  />
                )}
                版
              </label>
              {issue.planned_page_count != null && issue.page_count !== issue.planned_page_count && (
                <span className="report-editor-page-warning"><WarningOutlined />版数与计划不一致</span>
              )}
              <i>·</i><span>最后更新 {updatedAt}</span>
            </div>
          </div>
          <div className="report-editor-title-actions">
            <StatusPill tone={isConfirmed ? 'success' : isDraft ? 'warning' : 'neutral'}>
              {isConfirmed ? '已确认' : isDraft ? '待确认' : '已导出'}
            </StatusPill>
            {isConfirmed && (
              <Button type="primary" icon={<SendOutlined />} onClick={() => navigate(`/shipping/${numericIssueId}`)}>发货</Button>
            )}
            {isConfirmed && isAdmin && (
              <Button danger icon={<UndoOutlined />} onClick={() => setRevokeModalVisible(true)}>作废</Button>
            )}
            {!isDraft && <Button onClick={() => navigate(`/circulation/${numericIssueId}`)}>发行核对</Button>}
            <Button icon={<DownloadOutlined />} onClick={handleExport}>导出</Button>
            {canMutate && isConfirmed && (
              <IssueDeleteConfirmButton
                issueNumber={issue.issue_number}
                onConfirm={handleDeleteIssue}
                buttonProps={{ size: 'middle' }}
              />
            )}
          </div>
        </header>

        <div className="report-editor-body">
          {shippingMismatch && shippingCheck && (
            <div className="report-editor-notice">
              <WarningOutlined />
              <span>
                <b>中通份数待核对：</b>
                报数合计 {formatCount(shippingCheck.report_zt_total)} 份，
                {shippingCheck.shipping_total === 0
                  ? '发货明细尚未生成'
                  : `发货明细合计 ${formatCount(shippingCheck.shipping_total)} 份，差值 ${formatCount(shippingCheck.delta)} 份`}
                ；确认前需完成校验。
              </span>
            </div>
          )}

          <div className="report-editor-work-grid">
            <div className="report-editor-main-column">
              {tempEntry && (
                <section className="report-editor-section">
                  <div className="report-editor-section-head">
                    <span className="report-editor-section-icon" aria-hidden="true">🖨️</span>
                    <h2>临时加印与分配</h2>
                    <span className="report-editor-pill is-orange">变动项</span>
                    <strong className="report-editor-section-total">合计 {formatCount(tempEntry.value)} 份</strong>
                  </div>
                  <div className="report-editor-field-grid">
                    <div className="report-editor-field">
                      <label>临时加印总数</label>
                      {!isDraft || !canMutate ? renderReadOnlyField(tempEntry.value, '临时加印总数') : (
                        <div className="report-editor-editable-count">
                          <InputNumber
                            aria-label="临时加印总数"
                            className="report-editor-wide-input"
                            controls={false}
                            value={tempEntry.value}
                            onChange={(value) => handleValueChange(tempEntry.id, value ?? undefined)}
                            min={0}
                            precision={0}
                          />
                          <span>份</span>
                        </div>
                      )}
                    </div>
                    <div className="report-editor-field">
                      <label>自留分发</label>
                      {tempDetails.length > 0 || localTemp || !tempQuery.isSuccess || !isDraft || !canMutate || !tempSelfEntry
                        ? renderReadOnlyField(tempSelfValue, '自留分发')
                        : (
                          <div className="report-editor-editable-count">
                            <InputNumber
                              aria-label="自留分发"
                              className="report-editor-wide-input"
                              controls={false}
                              value={tempSelfEntry.value}
                              onChange={(value) => handleValueChange(tempSelfEntry.id, value ?? undefined)}
                              min={0}
                              max={tempEntry.value}
                              precision={0}
                            />
                            <span>份</span>
                          </div>
                        )}
                    </div>
                    <div className="report-editor-field">
                      <label>北京快递</label>
                      {renderReadOnlyField(tempExpressDisplayValue, '北京快递')}
                    </div>
                  </div>

                  {tempEntry.value > 0 && (
                    <div className="report-editor-temp-details">
                      {tempQuery.isError ? (
                        <Alert
                          type="error"
                          title={getApiErrorMessage(tempQuery.error, '临时加印明细加载失败')}
                          action={<Button loading={tempQuery.isFetching} onClick={() => { void tempQuery.refetch(); }}>重试</Button>}
                        />
                      ) : tempQuery.isPending ? <Spin size="small" /> : (
                        <>
                          <div className="report-editor-temp-details-head">
                            <span><b>＋</b>{tempDetails.length > 0 ? '归属明细' : '尚无归属明细；需要按部门归属时，点击“添加”。'}</span>
                            {isDraft && canMutate && <Button size="small" icon={<PlusOutlined />} onClick={handleAddTempDetail}>添加</Button>}
                          </div>
                          {tempDetails.length > 0 && (
                            <div className="report-editor-table-scroll">
                              <table className="report-editor-temp-table">
                                <thead><tr><th>部门</th><th>份数</th><th>自留</th><th>快递</th>{isDraft && canMutate && <th>操作</th>}</tr></thead>
                                <tbody>
                                  {tempDetails.map((detail, index) => (
                                    <tr key={index}>
                                      <td>
                                        {!isDraft || !canMutate ? (
                                          detail.department === '其他' ? (detail.custom_name || '其他') : detail.department
                                        ) : (
                                          <div className="report-editor-department-control">
                                            <Select
                                              size="small"
                                              value={detail.department}
                                              options={DEPARTMENT_OPTIONS}
                                              onChange={(value) => handleTempDetailChange(index, 'department', value)}
                                            />
                                            {detail.department === '其他' && (
                                              <Input
                                                size="small"
                                                aria-label={`第${index + 1}条自定义部门名称`}
                                                placeholder="名称"
                                                value={detail.custom_name || ''}
                                                onChange={(event) => handleTempDetailChange(index, 'custom_name', event.target.value)}
                                              />
                                            )}
                                          </div>
                                        )}
                                      </td>
                                      <td>{!isDraft || !canMutate ? detail.quantity : <InputNumber size="small" aria-label={`第${index + 1}条份数`} controls={false} value={detail.quantity} min={0} precision={0} onChange={(value) => handleTempDetailChange(index, 'quantity', value ?? 0)} />}</td>
                                      <td>{!isDraft || !canMutate ? detail.self_quantity : <InputNumber size="small" aria-label={`第${index + 1}条自留`} controls={false} value={detail.self_quantity} min={0} max={detail.quantity} precision={0} onChange={(value) => handleTempDetailChange(index, 'self_quantity', value ?? 0)} />}</td>
                                      <td>{formatCount(detail.quantity - detail.self_quantity)}</td>
                                      {isDraft && canMutate && <td><Button size="small" type="text" danger aria-label={`删除第${index + 1}条归属明细`} icon={<DeleteOutlined />} onClick={() => handleRemoveTempDetail(index)} /></td>}
                                    </tr>
                                  ))}
                                </tbody>
                              </table>
                            </div>
                          )}
                        </>
                      )}
                    </div>
                  )}
                </section>
              )}

              <section className="report-editor-section">
                <div className="report-editor-section-head">
                  <span className="report-editor-section-icon" aria-hidden="true">📦</span>
                  <h2>发行渠道报数</h2>
                  <small>完整保留全部类别与项目，点击组头可收起</small>
                  <strong className="report-editor-section-total">{formatCount(channelTotal)} 份</strong>
                </div>
                <div className="report-editor-channels">
                  {sortedCategories.filter(category => category !== 'social_use').map(category => {
                    const categoryEntries = groupedEntries[category];
                    const frequency = categoryFrequency[category];
                    const categoryTotal = calculateCategoryTotal(categoryEntries);
                    const categorySourceSummary = sourceChannelSummaries[category];
                    const adjustmentDelta = categorySourceSummary?.settlement_delta ?? 0;
                    return (
                      <details className="report-editor-channel" open key={category}>
                        <summary>
                          <span className="report-editor-chevron">⌄</span>
                          <strong>{categoryLabels[category]}</strong>
                          {frequency && <span className={`report-editor-pill ${frequency === '每周' ? '' : 'is-orange'}`}>{frequency}</span>}
                          {category === 'chengdu' && adjustmentDelta !== 0 && (
                            <span className="report-editor-pill is-orange">
                              后续 {adjustmentDelta > 0 ? '+' : ''}{formatCount(adjustmentDelta)}
                            </span>
                          )}
                          <small>{categoryEntries.length} 个项目</small>
                          <b>{formatCount(categoryTotal)} 份</b>
                        </summary>
                        <div className="report-editor-channel-body">
                          {categoryEntries.map(entry => renderMiniField(entry))}
                          {category === 'chengdu' && categorySourceSummary && (
                            categorySourceSummary.settlement_delta !== 0 || categorySourceSummary.shipping_delta > 0
                          ) && (
                            <div className="report-editor-source-adjustment-strip">
                              <span><small>锁定印数</small><b>{formatCount(categoryTotal)} 份</b></span>
                              <span><small>结算数量</small><b>{formatCount(categorySourceSummary.settlement_total)} 份</b></span>
                              <span><small>补发待发</small><b>{formatCount(categorySourceSummary.pending_shipping)} 份</b></span>
                            </div>
                          )}
                        </div>
                      </details>
                    );
                  })}

                  {groupedEntries.social_use && (
                    <details className="report-editor-channel" open>
                      <summary>
                        <span className="report-editor-chevron">⌄</span>
                        <strong>社用报</strong>
                        <span className="report-editor-pill">完整 {socialItemCount} 项</span>
                        <small>含 2 个自动合计组与合订本</small>
                        <b>{formatCount(socialTotal)} 份</b>
                      </summary>
                      <div className="report-editor-channel-body is-social">
                        <div className="report-editor-distribution-summary" aria-live="polite">
                          <div className="report-editor-distribution-copy">
                            <div>
                              <strong>收发室自留分发表合计</strong>
                              <span className="report-editor-pill">只读实时</span>
                            </div>
                            <small>取自现有录入项，不产生第二套数据</small>
                          </div>
                          <div className="report-editor-distribution-metrics">
                            <div className="report-editor-distribution-total">
                              <strong>{formatCount(socialDistributionTotal)}</strong><span>份</span>
                            </div>
                            <div className="report-editor-distribution-status">
                              <span className={socialDistributionRemainder === 0 ? 'is-ready' : 'needs-rounding'}>
                                {socialDistributionRemainder === 0
                                  ? '✓ 已是 5 的倍数'
                                  : `再加 ${socialDistributionRoundUp} 份可凑到 ${formatCount(socialDistributionTotal + socialDistributionRoundUp)}`}
                              </span>
                              <small>约 {socialDistributionBundleCount.toLocaleString('zh-CN', { maximumFractionDigits: 1 })} 捆 · 50份/捆</small>
                            </div>
                          </div>
                        </div>
                        <details className="report-editor-distribution-details">
                          <summary>
                            <span className="report-editor-chevron">⌄</span>
                            <strong>计算明细（只读）</strong>
                            <small>如需修改，请在下方对应项目中调整</small>
                            <b>{socialDistributionBreakdown.length} 项</b>
                          </summary>
                          <ul>
                            {socialDistributionBreakdown.map(item => (
                              <li key={item.label}><span>{item.label}</span><b>{formatCount(item.value)} 份</b></li>
                            ))}
                          </ul>
                        </details>
                        {renderCompositeGroup(COMPOSITE_GROUPS[0])}
                        {mainSocialEntries.length > 0 && (
                          <div className="report-editor-social-group">
                            <div className="report-editor-social-head">
                              <span>社用报常规项目</span>
                              <span className="report-editor-pill">{mainSocialEntries.length} 个项目</span>
                              <strong>{formatCount(mainSocialEntries.reduce((sum, entry) => sum + entry.value, 0))} 份</strong>
                            </div>
                            <div className="report-editor-social-grid">
                              {mainSocialEntries.map(entry => renderMiniField(entry))}
                            </div>
                          </div>
                        )}
                        {renderCompositeGroup(COMPOSITE_GROUPS[1])}
                        {bindingEntries.length > 0 && (
                          <div className="report-editor-social-group">
                            <div className="report-editor-social-head">
                              <span>合订本</span>
                              <span className="report-editor-pill is-orange">固定项</span>
                              <strong>{formatCount(bindingEntries.reduce((sum, entry) => sum + entry.value, 0))} 份</strong>
                            </div>
                            <div className="report-editor-social-grid">
                              {bindingEntries.map(entry => renderMiniField(entry))}
                            </div>
                          </div>
                        )}
                      </div>
                    </details>
                  )}
                </div>
              </section>
            </div>

            <div className="report-editor-side-column">
              <ChannelDemandPrint
                key={numericIssueId}
                issueId={numericIssueId}
                disabled={!canMutate || !isDraft || saving || saveStatus === 'saving' || flushingDraft}
                beforePreview={flushDrafts}
                onApplied={async () => {
                  if (!isActiveIssue(numericIssueId)) return;
                  // ChannelDemandPrint 已通过 invalidateChannelDemandDomain 刷新报数域；这里不覆盖新编辑。
                  if (!reportDraftRef.current && !tempDraftRef.current) setSaveStatus('saved');
                }}
              />
              <aside className="report-editor-section report-editor-summary">
                <div className="report-editor-section-head">
                  <span className="report-editor-section-icon" aria-hidden="true">∑</span>
                  <h2>本期汇总</h2>
                  <span className="report-editor-pill">实时</span>
                </div>
                <div className="report-editor-summary-total">
                  <small>当前总印数</small>
                  <strong>{formatCount(total)}</strong><span>份</span>
                </div>
                {destinationSummary.length > 0 && (
                  <ul className="report-editor-summary-list">
                    {destinationSummary.map(item => (
                      <li key={item.destination}><span>{item.destination}</span><b>{formatCount(item.total)} 份</b></li>
                    ))}
                  </ul>
                )}
                {shippingCheck && (
                  <div className={`report-editor-check-card ${shippingCheck.is_match ? 'is-success' : ''}`}>
                    <strong>{shippingCheck.is_match ? '✓ 中通份数一致' : '⚠ 1 项待处理'}</strong>
                    {shippingCheck.is_match
                      ? `报数与发货明细均为 ${formatCount(shippingCheck.report_zt_total)} 份。`
                      : `中通报数与发货明细存在 ${formatCount(Math.abs(shippingCheck.delta))} 份差值，完成发货明细后即可确认。`}
                  </div>
                )}
                <div className="report-editor-progress">
                  <div><span>报数项目完整度</span><b>{completionPercent}%</b></div>
                  <span><i style={{ width: `${completionPercent}%` }} /></span>
                </div>
              </aside>

              <aside className="report-editor-section report-editor-sources">
                <div className="report-editor-section-head">
                  <span className="report-editor-section-icon" aria-hidden="true"><PaperClipOutlined /></span>
                  <h2>数据来源与调整</h2>
                  {sourceQuery.isError || sourceQuery.isPending ? null : sourcePendingCount > 0
                    ? <span className="report-editor-pill is-orange">{sourcePendingCount} 项待处理</span>
                    : sourceEntryComparison.mismatches.length > 0
                      ? <span className="report-editor-pill is-orange">{sourceEntryComparison.mismatches.length} 项数字不一致</span>
                    : <span className="report-editor-pill">已关联 {sourceSummary?.document_count ?? 0} 份</span>}
                </div>
                {sourceQuery.isError ? (
                  <Alert
                    type="error"
                    title={getApiErrorMessage(sourceQuery.error, '原始来源加载失败')}
                    action={<Button loading={sourceQuery.isFetching} onClick={() => { void sourceQuery.refetch(); }}>重试</Button>}
                  />
                ) : sourceQuery.isPending ? (
                  <div className="report-editor-source-loading"><Spin size="small" /></div>
                ) : (
                  <div className="report-editor-source-groups">
                    {sourceChannels.map(channel => {
                      const state = sourceStateForChannel(channel);
                      const channelSummary = sourceChannelSummaries[channel];
                      const liveComparison = sourceEntryComparison.channels[channel];
                      const sourceTotal = liveComparison?.sourceTotal ?? channelSummary?.source_total ?? 0;
                      const reportTotal = liveComparison?.reportTotal ?? channelSummary?.base_quantity ?? 0;
                      const sourceDifference = liveComparison?.difference ?? channelSummary?.source_difference ?? 0;
                      const entryMismatches = liveComparison?.mismatches ?? [];
                      const printDocuments = state.documents.filter(document => document.items.some(item => (
                        item.issue_number === issue.issue_number && item.item_kind === 'base'
                      )));
                      return (
                        <div className="report-editor-source-group" key={channel}>
                          <div className="report-editor-source-group-head">
                            <strong>{categoryLabels[channel]}</strong>
                            <StatusPill tone={state.tone}>{state.label}</StatusPill>
                            {canMutate && <Button type="link" size="small" onClick={() => openSourceDrawer(channel)}>
                              {isConfirmed ? '上传凭证' : (channelSummary?.active_source_count ?? 0) > 0 ? '追加' : '上传'}
                            </Button>}
                          </div>
                          {(channelSummary?.active_source_count ?? 0) > 0 && (
                            <div className={`report-editor-source-total ${entryMismatches.length > 0 ? 'has-difference' : ''}`}>
                              <span>有效来源合计 <b>{formatCount(sourceTotal)} 份</b></span>
                              <small>
                                {entryMismatches.length > 0
                                  ? sourceDifference === 0
                                    ? `渠道合计一致，但 ${entryMismatches.length} 个项目不一致`
                                    : `当前印数 ${formatCount(reportTotal)} 份，相差 ${sourceDifference > 0 ? '+' : ''}${formatCount(sourceDifference)} 份`
                                  : `与当前印数一致 · ${channelSummary?.active_source_count ?? 0} 份来源`}
                              </small>
                            </div>
                          )}
                          {entryMismatches.length > 0 && (
                            <ul className="report-editor-source-mismatches">
                              {entryMismatches.map(mismatch => (
                                <li key={`${mismatch.category}-${mismatch.subCategory}`}>
                                  <b>{mismatch.subCategory}</b>
                                  <span>来源 {formatCount(mismatch.sourceValue)} · 当前 {mismatch.reportValue == null ? '缺少项目' : formatCount(mismatch.reportValue)}</span>
                                </li>
                              ))}
                            </ul>
                          )}
                          {state.documents.length > 0 ? (
                            <div className="report-editor-source-files">
                              {state.documents.map(document => {
                                const documentItems = sourceItemsForIssue(document, issue.issue_number);
                                const baseItems = documentItems.filter(item => item.item_kind === 'base');
                                const detailItems = document.channel === 'chengdu' ? [] : documentItems;
                                const isReplaced = documentItems.length > 0 && documentItems.every(item => item.effect_status === 'replaced');
                                const cardStatus = sourceCardStatus(document, documentItems);
                                const purpose = sourcePurposeLabel(document, documentItems);
                                const quantity = sourceQuantityLabel(documentItems);
                                const issueLinks = sourceIssueLinkLabel(document, issue.issue_number);
                                const warningCount = document.extraction_status === 'confirmed'
                                  ? 0
                                  : (document.extraction_json?.warnings?.length ?? 0);
                                const otherPendingCount = document.items.filter(item => (
                                  item.issue_number !== issue.issue_number && item.source_status !== 'confirmed'
                                )).length;
                                return (
                                <div className={`report-editor-source-card ${isReplaced ? 'is-replaced' : ''} ${document.file_available ? '' : 'has-error'}`} key={document.id}>
                                  <div className="report-editor-source-card-head">
                                    <button
                                      type="button"
                                      disabled={!canExportSensitive || !document.file_available}
                                      onClick={() => { void handleSourceDownload(document.id, document.original_filename); }}
                                      title={!canExportSensitive ? '原件由管理员下载' : document.file_available ? `下载 ${document.original_filename}` : '归档文件不存在，请联系管理员'}
                                    >
                                      <FileSearchOutlined />
                                      <span>
                                        <strong>{document.display_name}</strong>
                                        <small>原名：{document.original_filename}</small>
                                      </span>
                                    </button>
                                    <StatusPill tone={cardStatus.tone}>{cardStatus.label}</StatusPill>
                                  </div>
                                  <div className="report-editor-source-card-meta">
                                    <span>{purpose}</span>
                                    {document.extraction_json?.correction_of_document_id && <span>人工更正版</span>}
                                    {quantity && <span>{quantity}</span>}
                                    <span>{issueLinks}</span>
                                    <span>{Math.max(1, Math.round(document.size / 1024))} KB</span>
                                  </div>
                                  {warningCount > 0 && <small className="report-editor-source-card-warning">识别警告 {warningCount} 条，请继续核对</small>}
                                  {otherPendingCount > 0 && <small className="report-editor-source-card-warning">文件另有 {otherPendingCount} 条跨期待处理明细</small>}
                                  {detailItems.length > 0 && (
                                    <div className="report-editor-source-card-details">
                                      {detailItems.map(item => (
                                        <div key={item.id}>
                                          <span>
                                            <b>{item.source_label || item.sub_category}</b>
                                            {item.item_kind === 'adjustment' && (
                                              <small>{item.source_status === 'confirmed' ? sourceAdjustmentDescription(item) : '待完成核对'}</small>
                                            )}
                                          </span>
                                          <div className="report-editor-source-card-detail-actions">
                                            <strong>{sourceItemQuantityLabel(item)}</strong>
                                            {canMutate && item.source_status === 'confirmed' && item.shipping_delta > 0 && (
                                              <Button size="small" onClick={() => openShippingModal(item)}>登记补发</Button>
                                            )}
                                          </div>
                                        </div>
                                      ))}
                                    </div>
                                  )}
                                  {canMutate && (
                                    <div className="report-editor-source-card-actions">
                                      {(document.extraction_status !== 'confirmed' || document.items.some(item => item.source_status !== 'confirmed')) && (
                                        <Button size="small" type="link" onClick={() => openSourceReview(document)}>继续核对</Button>
                                      )}
                                      {!isConfirmed && document.extraction_status === 'confirmed' && !isReplaced && baseItems.some(item => (
                                        item.source_status === 'confirmed' && item.effect_status === 'active'
                                      )) && (
                                        <>
                                          <Button size="small" type="link" onClick={() => openSourceCorrection(document)}>更正核对数字</Button>
                                          <Button size="small" type="link" onClick={() => openSourceReplacement(document)}>重新上传文件</Button>
                                        </>
                                      )}
                                    </div>
                                  )}
                                </div>
                              );})}
                            </div>
                          ) : (
                            <small className="report-editor-source-empty">尚未上传来源文件</small>
                          )}
                          {printDocuments.length === 0 && state.documents.length > 0 && (
                            <small className="report-editor-source-empty">尚未上传印前原始来源；上方文件为确认后凭证或待关联文件</small>
                          )}
                        </div>
                      );
                    })}
                  </div>
                )}
                {canMutate && sourceQuery.isSuccess && <Button
                  block
                  className="report-editor-source-primary"
                  icon={<PaperClipOutlined />}
                  onClick={() => openSourceDrawer('postal')}
                >
                  上传原始来源 / 补发凭证
                </Button>}
              </aside>
            </div>
          </div>

          {confirmationSummary && (
            <section className="report-editor-section report-editor-trace">
              <div className="report-editor-section-head">
                <span className="report-editor-section-icon" aria-hidden="true">✓</span>
                <h2>中通校验追溯</h2>
                <span className={`report-editor-pill ${confirmationSummary.confirmed_is_match ? '' : 'is-orange'}`}>确认时{confirmationSummary.confirmed_is_match ? '一致' : '不一致'}</span>
                <span className={`report-editor-pill ${confirmationSummary.current_is_match ? '' : 'is-orange'}`}>当前{confirmationSummary.current_is_match ? '一致' : '不一致'}</span>
                {confirmationSummary.has_shipping_drift && <span className="report-editor-pill is-orange">确认后明细已变更</span>}
              </div>
              <div className="report-editor-trace-grid">
                <div><small>确认时快照</small><span>报数中通：{formatCount(confirmationSummary.confirmed_report_total)} 份</span><span>发货明细：{formatCount(confirmationSummary.confirmed_shipping_total)} 份</span><span>差值：{formatCount(confirmationSummary.confirmed_delta)} 份</span></div>
                <div>
                  <small>当前中通明细</small>
                  <span>计划总数：{shippingCheck ? formatCount(shippingCheck.shipping_total) : '—'} 份</span>
                  <span>停发后应发：{formatCount(confirmationSummary.current_shipping_total)} 份</span>
                  <span>{confirmationSummary.has_shipping_drift ? '计划总数已偏离确认快照' : '计划总数与确认快照一致'}</span>
                </div>
              </div>
            </section>
          )}

          {revisionQuery.isError && (
            <Alert
              type="error"
              title={getApiErrorMessage(revisionQuery.error, '变更历史加载失败')}
              action={<Button loading={revisionQuery.isFetching} onClick={() => { void revisionQuery.refetch(); }}>重试</Button>}
            />
          )}
          {revisions && revisions.length > 0 && (
            <section className="report-editor-section report-editor-revisions">
              <div className="report-editor-section-head">
                <span className="report-editor-section-icon" aria-hidden="true">↺</span>
                <h2>变更历史</h2>
                <span className="report-editor-pill">共 {revisions.length} 次作废</span>
              </div>
              <Timeline>
                {revisions.map((revision: RevisionRecord) => (
                  <Timeline.Item key={revision.id} label={revision.revoked_at?.replace('T', ' ').slice(0, 16)}>
                    <div className="report-editor-revision-item">
                      <strong>第 {revision.revision_number} 次作废</strong>
                      <span>操作人：{revision.operator}</span>
                      {revision.reason && <div>原因：{revision.reason}</div>}
                    </div>
                  </Timeline.Item>
                ))}
              </Timeline>
            </section>
          )}
        </div>

        <footer className="report-editor-footer">
          <span className={`report-editor-save-tip ${saveStatus === 'error' ? 'is-error' : ''}`}>
            <b>{saveStatus === 'saving' ? '…' : saveStatus === 'error' ? '!' : '✓'}</b>
            {isConfirmed && '报数已确认，数据已锁定'}
            {!isConfirmed && saveStatus === 'saving' && '正在自动保存…'}
            {!isConfirmed && saveStatus === 'saved' && '已自动保存'}
            {!isConfirmed && saveStatus === 'error' && '保存失败，请重试'}
            {!isConfirmed && saveStatus === 'idle' && '修改自动暂存；确认后将锁定报数数据'}
          </span>
          {isDraft && canMutate && (
            <>
              <Button className="report-editor-save-button" loading={saveStatus === 'saving' || flushingDraft} disabled={saving} onClick={() => { void handleSaveDraft(); }}>保存草稿</Button>
              <Button
                type="primary"
                icon={<CheckOutlined />}
                loading={saving}
                disabled={flushingDraft}
                onClick={() => openReportConfirmation(issue.issue_number, total)}
              >
                确认报数
              </Button>
            </>
          )}
        </footer>
      </section>

      <Modal
        title="作废确认"
        open={revokeModalVisible}
        onOk={() => { handleRevoke(); }}
        onCancel={() => setRevokeModalVisible(false)}
        confirmLoading={revoking}
        okText="确认作废"
        cancelText="取消"
        okButtonProps={{ danger: true }}
      >
        <p className="report-editor-revoke-copy">作废后该期报数将恢复为可编辑状态，此操作将被记录。</p>
        <Input.TextArea
          placeholder="作废原因（可选）"
          value={revokeReason}
          onChange={(event) => setRevokeReason(event.target.value)}
          autoSize={{ minRows: 2 }}
        />
      </Modal>

      <Drawer
        title={(
          <DrawerTitle
            icon="📎"
            title={sourceOperation === 'correction' ? '更正来源核对数字' : '原始来源文件与识别'}
            description={sourceOperation === 'correction'
              ? `第 ${issue.issue_number} 期 · 沿用原归档文件，只创建新的核对版本`
              : `第 ${issue.issue_number} 期 · 文件先归档，再由你确认识别结果`}
            tone="info"
            status={(
              <StatusPill tone={sourcePreview ? 'warning' : 'neutral'}>
                {sourceOperation === 'correction' ? '待确认更正' : sourcePreview ? 'OCR待核对' : '等待上传'}
              </StatusPill>
            )}
          />
        )}
        open={sourceDrawerOpen}
        onClose={() => {
          setSourceDrawerOpen(false);
          resetSourceDrawer();
        }}
        size={720}
        rootClassName="app-drawer-root report-source-drawer-root"
        footer={(
          <div className="app-drawer-footer">
            <span className="app-drawer-footer-tip">
              <b>✓</b>
              {sourceOperation === 'correction'
                ? '提交后生成新的核对版本；旧数字保留为已替换记录'
                : sourcePreview
                ? '人工核对只确认识别结果；服务端提交时会再次按每期状态决定写入或仅归档'
                : '支持 PDF、JPG、JPEG、PNG，原文件只归档一份'}
            </span>
            <Button onClick={() => {
              setSourceDrawerOpen(false);
              resetSourceDrawer();
            }}>关闭</Button>
            {sourcePreview ? (
              <Button type="primary" loading={sourceConfirming} onClick={() => { void handleSourceConfirm(); }}>
                {sourceOperation === 'correction'
                  ? '确认更正并更新印数'
                  : sourceOperation === 'replacement' ? '确认替换并更新印数' : '确认识别与映射'}
              </Button>
            ) : (
              <Button
                type="primary"
                loading={sourceUploading}
                disabled={!sourceFile}
                onClick={() => { void handleSourceUpload(); }}
              >
                上传并识别
              </Button>
            )}
          </div>
        )}
      >
        <div className="report-source-drawer">
          <Alert
            type={sourceOperation === 'replacement' || sourceOperation === 'correction' ? 'warning' : 'info'}
            showIcon
            title={sourceOperationLabels[sourceOperation]}
            description={sourceOperation === 'correction'
              ? `直接更正“${sourceReplacementTarget?.display_name ?? '所选文件'}”的人工核对数字；原文件和旧数字不会被删除。`
              : sourceOperation === 'replacement'
              ? `只替换“${sourceReplacementTarget?.display_name ?? '所选文件'}”的有效贡献，其他追加来源保持不变。`
              : sourceOperation === 'addition'
                ? '新文件确认后会与现有有效来源相加，不会覆盖之前的数字。'
                : sourceOperation === 'review'
                  ? '继续核对同一份跨期文件；已确认明细保持原有用途，只处理尚待核对的刊期，不需要重新上传。'
                : sourceOperation === 'postpress'
                  ? '当前印数已经锁定；如本次只补充来源证明，请选择“仅归档凭证”，不会改变印数、结算或补发数据。'
                  : '首份确认来源将作为该渠道的基础贡献。'}
          />
          {(!sourcePreview || sourceFile) && <section className="report-source-panel">
            <h3><span aria-hidden>①</span>来源类型</h3>
            <div className="report-source-type-grid">
              <label>
                渠道
                <Select<ReportSourceChannel>
                  value={sourceChannel}
                  disabled={Boolean(sourcePreview)}
                  options={sourceChannels.map(channel => ({ value: channel, label: categoryLabels[channel] }))}
                  onChange={handleSourceChannelChange}
                />
              </label>
              <label>
                文件用途
                <Select<ReportSourceDocumentType>
                  value={sourceDocumentType}
                  disabled={Boolean(sourcePreview) || sourceOperation !== 'initial'}
                  options={[
                    { value: 'weekly', label: '每周原始报数' },
                    { value: 'monthly', label: '每月整月报数' },
                    { value: 'adjustment', label: '确认后凭证（仅归档 / 追加 / 补发 / 冲减）' },
                  ]}
                  onChange={value => {
                    setSourceDocumentType(value);
                    setSourcePreview(null);
                    setSourceSuggestions([]);
                  }}
                />
              </label>
            </div>
          </section>}

          {sourceOperation !== 'correction' && sourceOperation !== 'review' && <section className="report-source-panel">
            <h3><span aria-hidden>②</span>上传原始文件</h3>
            <Upload.Dragger
              className="report-source-dragger"
              maxCount={1}
              accept=".pdf,.jpg,.jpeg,.png"
              showUploadList={false}
              disabled={Boolean(sourcePreview)}
              beforeUpload={file => {
                setSourceFile(file);
                setSourcePreview(null);
                setSourceSuggestions([]);
                return false;
              }}
            >
              {sourceFile ? (
                <div className="report-source-selected-file">
                  <PaperClipOutlined />
                  <strong title={sourceFile.name}>{sourceFile.name}</strong>
                  <small>{sourcePreview ? '文件已上传并归档' : '点击或拖拽文件可重新选择'}</small>
                </div>
              ) : (
                <>
                  <p className="ant-upload-drag-icon"><InboxOutlined /></p>
                  <p className="ant-upload-text">点击或拖拽当期来源文件</p>
                  <p className="ant-upload-hint">上传后自动识别数字、日期和刊期；原文件同步归档</p>
                </>
              )}
            </Upload.Dragger>
          </section>}

          {sourcePreview && (
            <section className="report-source-panel">
              <div className="report-source-review-head">
                <h3><span aria-hidden>③</span>{sourceOperation === 'correction' ? '更正核对数字' : '核对识别结果'}</h3>
                <div className="report-source-review-actions">
                  {sourcePreview.extraction_status === 'pending_review' && (
                    <Button
                      size="small"
                      danger
                      icon={<UndoOutlined />}
                      onClick={() => {
                        issueDialogRef.current = Modal.confirm({
                          title: '重新上传来源文件？',
                          content: '当前错误文件和识别结果将从本期归档中移除。',
                          okText: '移除并重新选择',
                          cancelText: '取消',
                          okButtonProps: { danger: true },
                          onOk: handleSourceReupload,
                        });
                      }}
                    >
                      重新上传
                    </Button>
                  )}
                  {sourceOperation !== 'correction' && (
                    <Button size="small" icon={<PlusOutlined />} onClick={addSourceSuggestion}>人工补录</Button>
                  )}
                </div>
              </div>
              <div className="report-source-file-meta">
                <PaperClipOutlined />
                <span>{sourcePreview.display_name}</span>
                <small>原名：{sourcePreview.original_filename}</small>
              </div>
              {sourceOperation !== 'postpress' && (
                <Alert
                  type="info"
                  showIcon
                  title={sourceOperation === 'correction'
                    ? '更正后的印数变化'
                    : sourceOperation === 'review' ? '继续核对后的印数变化' : '确认后的印数变化'}
                  description={sourceOperation === 'replacement' || sourceOperation === 'correction'
                    ? `替换贡献：${formatCount(replacedContribution)} → ${formatCount(previewContribution)} 份；来源合计：${formatCount(currentSourceTotal)} → ${formatCount(previewSourceTotal)} 份。`
                    : sourceOperation === 'review'
                      ? `本文件贡献：${formatCount(reviewedContribution)} → ${formatCount(previewContribution)} 份；来源合计：${formatCount(currentSourceTotal)} → ${formatCount(previewSourceTotal)} 份。`
                    : sourceOperation === 'addition'
                      ? `本次追加 +${formatCount(previewContribution)} 份；来源合计：${formatCount(currentSourceTotal)} → ${formatCount(previewSourceTotal)} 份。`
                      : `本次基础贡献 ${formatCount(previewContribution)} 份；来源合计将变为 ${formatCount(previewSourceTotal)} 份。`}
                />
              )}
              {(sourcePreview.extraction_json?.warnings?.length ?? 0) > 0 && (
                <Alert
                  type="warning"
                  showIcon
                  title="识别结果需要重点核对"
                  description={(
                    <ul>
                      {sourcePreview.extraction_json?.warnings?.map(warning => <li key={warning}>{warning}</li>)}
                    </ul>
                  )}
                />
              )}
              {sourceSuggestions.length === 0 ? (
                <Alert
                  type="warning"
                  showIcon
                  title="没有识别出结构化数字"
                  description="文件已经安全归档，请点击“人工补录”录入刊期和份数。"
                />
              ) : (
                <div className="report-source-review-list">
                  {sourceSuggestions.map((suggestion, index) => {
                    const targetTreatment = sourceTargetTreatment(suggestion);
                    return (
                    <div className="report-source-review-row" key={`${suggestion.source_period || suggestion.issue_number}-${suggestion.sub_category}-${index}`}>
                      <div className="report-source-review-row-head">
                        <strong>{suggestion.source_label || suggestion.sub_category}</strong>
                        <small className={targetTreatment.archiveOnly ? 'is-archive' : ''}>{targetTreatment.label}</small>
                        {suggestion.confidence != null && (
                          <small>OCR {Math.round(suggestion.confidence * 100)}%</small>
                        )}
                        {sourceOperation !== 'correction' && <Button
                          type="text"
                          size="small"
                          danger
                          icon={<DeleteOutlined />}
                          aria-label={`删除第${index + 1}条来源明细`}
                          onClick={() => setSourceSuggestions(current => current.filter((_, rowIndex) => rowIndex !== index))}
                        />}
                      </div>
                      <div className="report-source-review-fields">
                        <label>
                          对应期号
                          <InputNumber
                            controls={false}
                            precision={0}
                            disabled={sourceOperation === 'correction'}
                            value={suggestion.issue_number}
                            onChange={value => updateSourceIssueNumber(index, value)}
                          />
                        </label>
                        <label>
                          项目
                          <Input
                            disabled={sourceOperation === 'correction'}
                            value={suggestion.sub_category}
                            onChange={event => updateSourceSuggestion(index, 'sub_category', event.target.value)}
                          />
                        </label>
                        <label>
                          来源数字
                          <InputNumber
                            controls={false}
                            precision={0}
                            min={0}
                            value={suggestion.source_quantity}
                            onChange={value => updateSourceSuggestion(index, 'source_quantity', value)}
                          />
                        </label>
                        {suggestion.item_kind === 'base' && targetTreatment.archiveOnly ? (
                          <label>
                            最终处理
                            <Input value="仅归档凭证（不修改印数）" disabled />
                          </label>
                        ) : suggestion.item_kind === 'base' ? (
                          <label>
                            写入份数
                            <InputNumber
                              controls={false}
                              precision={0}
                              min={0}
                              value={suggestion.applied_quantity}
                              onChange={value => updateSourceSuggestion(index, 'applied_quantity', value)}
                            />
                          </label>
                        ) : (
                          <label className="is-wide">
                            调整性质
                            <Select
                              value={suggestion.adjustment_kind}
                              options={adjustmentKindOptions}
                              onChange={value => updateSourceSuggestion(index, 'adjustment_kind', value)}
                            />
                          </label>
                        )}
                        <label className="is-wide">
                          核对状态
                          <Select
                            disabled={sourceOperation === 'correction'}
                            value={suggestion.source_status}
                            options={sourceStatusOptions}
                            onChange={value => updateSourceSuggestion(index, 'source_status', value)}
                          />
                        </label>
                      </div>
                      {targetTreatment.archiveOnly && <p>目标期印数已锁定，本行只保存来源证明，不改变印数、结算或补发。</p>}
                      {suggestion.notes && <p>{suggestion.notes}</p>}
                    </div>
                  );})}
                </div>
              )}
              {sourcePreview.extraction_json?.raw_text && (
                <details className="report-source-raw-text">
                  <summary>查看 OCR 原始文字</summary>
                  <pre>{sourcePreview.extraction_json.raw_text}</pre>
                </details>
              )}
            </section>
          )}
        </div>
      </Drawer>

      <Modal
        title="登记补发执行"
        open={Boolean(shippingItem)}
        onCancel={() => setShippingItem(null)}
        onOk={() => { void handleShippingSave(); }}
        confirmLoading={shippingSaving}
        okText="保存登记"
        cancelText="取消"
      >
        {shippingItem && (
          <div className="report-source-shipping-form">
            <Alert
              type="info"
              showIcon
              title={shippingItem.source_label || '补发调整'}
              description={`应补发 ${shippingItem.shipping_delta} 份；结算变化 ${shippingItem.settlement_delta >= 0 ? '+' : ''}${shippingItem.settlement_delta} 份。`}
            />
            <label>
              已补发份数
              <InputNumber
                min={0}
                max={shippingItem.shipping_delta}
                precision={0}
                value={shippingQuantity}
                onChange={value => setShippingQuantity(value ?? 0)}
              />
            </label>
            <label>
              快递单号 / 备注
              <Input value={shippingTracking} onChange={event => setShippingTracking(event.target.value)} />
            </label>
          </div>
        )}
      </Modal>
    </div>
  );
}
