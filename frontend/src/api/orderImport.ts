import type { AxiosResponse } from 'axios';
import api from './client';
import type { SourceCandidate, DeliveryArrangement, SourceDeliveryReview } from './orderSources';

export interface ImportReview {
  id: string;
  kind: 'delivery' | 'status' | 'amount' | 'coverage';
  title: string;
  reason: string;
  item_index?: number;
  original?: string | null;
  suggested?: string | null;
  value?: string | null;
  status: 'pending' | 'confirmed';
}

export interface ImportReviewChange {
  kind: ImportReview['kind'] | 'date' | 'product';
  reason: string;
  item_index?: number;
  value?: string | null;
  amounts?: string[];
  product_id?: number;
}

export interface ImportFeeCandidate extends Omit<SourceCandidate, 'order_id' | 'order_item_id' | 'target_id'> {
  order_id: number | null;
  order_item_id: number | null;
  target_id: number | null;
  draft_key?: string;
}
export interface ImportFeeAllocation {
  draft_key?: string;
  order_id?: number;
  order_item_id?: number;
  target_id?: number;
  expected_target_version: string;
  amount: string;
  delivery?: DeliveryArrangement;
}

// retain 是仅保存交易的后台动作，页面与 import 一起展示为「可导入」。
export type ImportDecision = 'import' | 'skip_status' | 'duplicate' | 'unresolved' | 'retain' | 'source_update';

export interface ImportIssueReview {
  suggested_issue_number: number | null;
  suggested_publish_date: string | null;
  reason: string;
}

export interface ImportIssueOption {
  issue_number: number;
  publish_date: string;
}

export interface ImportItemPreview {
  publication: string | null;
  fulfillment_type: string;
  billing_type: string;
  subscription_term: string | null;
  delivery_method: string | null;
  issue_label: string | null;
  issue_number: number | null;
  issue_publish_date?: string | null;
  issue_review?: ImportIssueReview | null;
  total_quantity: number;
  unit_price: string;
  subtotal: string;
  coverage_start_date: string | null;
  coverage_end_date: string | null;
}

export interface ImportPreviewRow {
  external_order_no: string;
  recipient_name: string;
  paid_amount: string;
  status_raw: string;
  commercial_status: string | null;
  decision: ImportDecision;
  reason: string | null;
  status_unknown: boolean;
  delivery_overridden_to_zto: boolean;
  warnings: string[];
  items: ImportItemPreview[];
  december_splits?: {
    postal_index: number;
    zto_index: number;
    subtotal: string;
  }[];
  dual_subscription_splits?: {
    cbj_index: number;
    business_school_index: number;
    quantity: number;
  }[];
  unresolved_product: string | null;
  source_id?: number | null;
  source_snapshot?: Record<string, unknown>;
  previous_snapshot?: Record<string, unknown> | null;
  reviews?: ImportReview[];
  money?: { paid: string; shipping: string; excluded: string; items: string };
  corrected?: boolean;
  order_date?: string | null;
  is_shipping_fee?: boolean;
  fee_link_count?: number;
}

export interface ImportPreviewOut {
  session_id: string;
  counts: Record<string, number>;
  can_commit: boolean;
  rows: ImportPreviewRow[];
  issue_review_options?: ImportIssueOption[];
  version?: number;
  pending_review_count?: number;
}

export interface ImportCommitOut {
  created: number;
  order_ids: number[];
  skipped_duplicates: number;
  retained_sources?: number;
  source_ids?: number[];
  fee_sources?: { id: number; external_order_no: string; linked: boolean }[];
}

export interface PreviewSettings {
  mode: 'recent' | 'historical';
  post_office_start_month?: string;
  zto_start_month?: string;
  cutoff_date?: string;
  // 活动 + 赠品（按批次套用到每张订单，用于追溯 + 按活动统计）
  campaign?: string;
  bonus_months?: number;
  gift_publication?: string;
  gift_note?: string;
}

export function previewOrderImport(
  file: File,
  settings: PreviewSettings,
): Promise<AxiosResponse<ImportPreviewOut>> {
  const fd = new FormData();
  fd.append('file', file);
  fd.append('mode', settings.mode);
  if (settings.post_office_start_month) fd.append('post_office_start_month', settings.post_office_start_month);
  if (settings.zto_start_month) fd.append('zto_start_month', settings.zto_start_month);
  if (settings.cutoff_date) fd.append('cutoff_date', settings.cutoff_date);
  if (settings.campaign) fd.append('campaign', settings.campaign);
  if (settings.bonus_months) fd.append('bonus_months', String(settings.bonus_months));
  if (settings.gift_publication) fd.append('gift_publication', settings.gift_publication);
  if (settings.gift_note) fd.append('gift_note', settings.gift_note);
  return api.post('/order-import/preview', fd);
}

export function commitOrderImport(
  sessionId: string,
  issueOverrides?: Record<string, number>,
  issueLabelOverrides?: Record<string, string>,
  confirmedSourceUpdates?: string[],
  confirmedIssueNumbers?: Record<string, number>,
  expectedVersion?: number,
): Promise<AxiosResponse<ImportCommitOut>> {
  const body: {
    session_id: string;
    issue_overrides?: Record<string, number>;
    issue_label_overrides?: Record<string, string>;
    confirmed_source_updates?: string[];
    confirmed_issue_numbers?: Record<string, number>;
    expected_version?: number;
  } = {
    session_id: sessionId,
  };
  if (expectedVersion != null) body.expected_version = expectedVersion;
  if (confirmedSourceUpdates?.length) body.confirmed_source_updates = confirmedSourceUpdates;
  if (confirmedIssueNumbers && Object.keys(confirmedIssueNumbers).length > 0) {
    body.confirmed_issue_numbers = confirmedIssueNumbers;
  }
  if (issueOverrides && Object.keys(issueOverrides).length > 0) {
    body.issue_overrides = issueOverrides;
  }
  if (issueLabelOverrides && Object.keys(issueLabelOverrides).length > 0) {
    body.issue_label_overrides = issueLabelOverrides;
  }
  // 整批原子写入可能超过普通请求的两分钟；超时断开并不会取消后端事务。
  // 保持等待直到服务器返回，页面同时禁止重复提交并显示处理状态。
  return api.post('/order-import/commit', body, { timeout: 0 });
}

export const getImportDraft = (sessionId: string) => api.get<ImportPreviewOut>(`/order-import/sessions/${sessionId}`);
export const reviewImportDraft = (sessionId: string, externalOrderNo: string, version: number, change: ImportReviewChange) =>
  api.post<ImportPreviewOut>(`/order-import/sessions/${sessionId}/review`, { external_order_no: externalOrderNo, expected_version: version, ...change });
export const getImportFeeCandidates = (sessionId: string, externalOrderNo: string, search?: string) =>
  api.get<{ rows: ImportFeeCandidate[]; truncated: boolean; allocations: ImportFeeAllocation[] }>(`/order-import/sessions/${sessionId}/fee-candidates`, { params: { external_order_no: externalOrderNo, search } });
export const saveImportFeeLinks = (sessionId: string, externalOrderNo: string, version: number, reason: string, allocations: ImportFeeAllocation[]) =>
  api.post<ImportPreviewOut>(`/order-import/sessions/${sessionId}/fee-links`, { external_order_no: externalOrderNo, expected_version: version, reason, allocations });
export const previewImportFeeLinks = (sessionId: string, externalOrderNo: string, version: number, reason: string, allocations: ImportFeeAllocation[]) =>
  api.post<{ allocations: ImportFeeAllocation[]; delivery_previews: (Omit<SourceDeliveryReview, 'order_id' | 'target_id'> & { draft_key?: string; order_id: number | null; target_id: number | null })[] }>(`/order-import/sessions/${sessionId}/fee-links/preview`, { external_order_no: externalOrderNo, expected_version: version, reason, allocations });
