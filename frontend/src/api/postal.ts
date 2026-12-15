import type { AxiosResponse } from 'axios';
import api from './client';

// --- 投递明细（全部投递记录） ---------------------------------------------

export type PostalSlotStatus = 'normal' | 'pending_replacement' | 'gift_kept' | 'replaced';
export type PostalSegmentKind = 'formal' | 'replacement_handover';

export interface PostalDelivery {
  id: number;
  year: number;
  delivery_no: string;
  order_id: number | null;
  order_item_id: number | null;
  fulfillment_target_id: number | null;
  order_code: string | null;
  external_order_no: string | null;
  recipient_name: string;
  recipient_phone: string | null;
  recipient_province: string | null;
  recipient_city: string | null;
  recipient_district: string | null;
  recipient_address: string;
  recipient_postal_code: string | null;
  product: string | null;
  copies: number;
  amount: string | null;
  coverage_start_date: string | null;
  coverage_end_date: string | null;
  source_channel: string | null;
  distribution_unit_id: number | null;
  distribution_unit_name: string | null;
  salesperson: string | null;
  remittance_name: string | null;
  source_type: 'historical_import' | 'order_generated' | 'manual' | 'subscription_generated' | null;
  // 旧的客户端投影可能不含这两个字段；服务端 DeliveryOut 始终提供。
  slot_status?: PostalSlotStatus;
  vacated_from_issue?: number | null;
  vacated_from_date?: string | null;
  replaced_from_delivery_id?: number | null;
  segment_kind?: PostalSegmentKind;
  link_status: string | null;
  link_message: string | null;
}

export interface DeliveryOut extends PostalDelivery {
  slot_status: PostalSlotStatus;
  segment_kind: PostalSegmentKind;
}

export type DeliveryStatusFilter = 'pending' | 'active' | 'expiring' | 'completed';

export interface DeliveryListOut { rows: DeliveryOut[]; total: number; summary: { total_copies: number; unit_count: number; missing_unit_count: number; nearest_expiry_date: string | null } }

export interface DeliveryFilters {
  order_id?: number;
  year?: number;
  channel?: string;
  distribution_unit_id?: number;
  month?: number;
  status?: DeliveryStatusFilter;
  slot_status?: PostalSlotStatus;
  search?: string;
  page?: number;
  page_size?: number;
}

export interface PostalDeliveryReplacePayload {
  recipient_name: string;
  recipient_phone?: string | null;
  recipient_address?: string | null;
  recipient_postal_code?: string | null;
  copies?: number | null;
  new_order_id?: number | null;
  new_order_item_id?: number | null;
  new_fulfillment_target_id?: number | null;
  external_order_no?: string | null;
  handover_start_date: string;
  handover_end_date?: string | null;
  formal_start_date?: string | null;
  formal_end_date?: string | null;
  segment_kind?: PostalSegmentKind;
  confirm_period_mismatch?: boolean;
  notes?: string | null;
}

export interface PostalDeliveryReplaceOut {
  original: DeliveryOut;
  created: DeliveryOut[];
}

export function listDeliveries(f: DeliveryFilters): Promise<AxiosResponse<DeliveryListOut>> {
  return api.get('/postal/deliveries', { params: f });
}

export function getDelivery(id: number): Promise<AxiosResponse<DeliveryOut>> {
  return api.get(`/postal/deliveries/${id}`);
}

export function markPostalDeliveryGiftKept(id: number): Promise<AxiosResponse<DeliveryOut>> {
  return api.post(`/postal/deliveries/${id}/mark-gift-kept`);
}

export function replacePostalDelivery(id: number, body: PostalDeliveryReplacePayload): Promise<AxiosResponse<PostalDeliveryReplaceOut>> {
  return api.post(`/postal/deliveries/${id}/replace`, body);
}

// --- 跨年续投 -------------------------------------------------------------

export interface PostalRenewalRow {
  status: 'pending' | 'needs_link';
  review_reason?: string | null;
  order_id: number;
  order_code: string | null;
  external_order_no: string | null;
  order_item_id: number;
  fulfillment_target_id: number;
  recipient_name: string;
  recipient_phone: string | null;
  recipient_address: string;
  product: string;
  copies: number;
  entitlement_start_date: string;
  entitlement_end_date: string;
  previous_delivery_id: number | null;
  previous_delivery_no: string | null;
  previous_end_date: string | null;
  proposed_start_date: string;
  proposed_end_date: string;
  proposed_amount: string;
  has_period_mismatch?: boolean;
  overlap_delivery_id: number | null;
  overlap_delivery_no: string | null;
}

export interface PostalRenewalListOut {
  target_month: string;
  rows: PostalRenewalRow[];
  total: number;
  summary: {
    candidate_count: number;
    pending_order_count: number;
    pending_detail_count: number;
    pending_copies: number;
    covered_count: number;
    needs_link_count: number;
  };
}

export function getPostalRenewalSummary(targetMonth: string) {
  return api.get<PostalRenewalListOut['summary']>('/postal/renewals/summary', { params: { target_month: targetMonth } });
}

export function listPostalRenewals(targetMonth: string): Promise<AxiosResponse<PostalRenewalListOut>> {
  return api.get('/postal/renewals', { params: { target_month: targetMonth } });
}

export function generatePostalRenewals(
  targetMonth: string,
  fulfillmentTargetIds: number[],
  confirmPeriodMismatch?: boolean,
): Promise<AxiosResponse<{ created_count: number; skipped_count: number; linked_existing_count: number }>> {
  return api.post('/postal/renewals/generate', {
    target_month: targetMonth,
    fulfillment_target_ids: fulfillmentTargetIds,
    ...(confirmPeriodMismatch !== undefined ? { confirm_period_mismatch: confirmPeriodMismatch } : {}),
  });
}

export interface PostalPeriodComparison {
  entitlement_start_date: string | null;
  entitlement_end_date: string | null;
  proposed_start_date: string;
  proposed_end_date: string;
}

export type PostalRenewalPeriodComparison = PostalPeriodComparison & { fulfillment_target_id: number };

export function getSelectedPostalRenewalMismatches(rows: readonly PostalRenewalRow[], selectedIds: readonly number[]) {
  const selected = new Set(selectedIds);
  return rows.filter((row) => row.status === 'pending' && row.has_period_mismatch === true
    && selected.has(row.fulfillment_target_id));
}

function getPostalConflictDetail(error: unknown): Record<string, unknown> | null {
  const response = (error as { response?: { status?: number; data?: { detail?: unknown } } } | null)?.response;
  const detail = response?.data?.detail;
  return response?.status === 409 && detail != null && typeof detail === 'object' && !Array.isArray(detail)
    ? detail as Record<string, unknown>
    : null;
}

function isPostalPeriodComparison(value: unknown): value is PostalPeriodComparison {
  if (value == null || typeof value !== 'object') return false;
  const row = value as Record<string, unknown>;
  const isDate = (date: unknown) => typeof date === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(date);
  return (row.entitlement_start_date === null || isDate(row.entitlement_start_date))
    && (row.entitlement_end_date === null || isDate(row.entitlement_end_date))
    && isDate(row.proposed_start_date) && isDate(row.proposed_end_date)
    && (row.entitlement_start_date !== row.proposed_start_date || row.entitlement_end_date !== row.proposed_end_date);
}

export function getPostalReplacementPeriodMismatch(error: unknown): PostalPeriodComparison | null {
  const detail = getPostalConflictDetail(error);
  return isPostalPeriodComparison(detail) ? detail : null;
}

export function getPostalRenewalPeriodMismatches(error: unknown, selectedIds: readonly number[]): PostalRenewalPeriodComparison[] {
  const rows: unknown = getPostalConflictDetail(error)?.rows;
  if (!Array.isArray(rows)) return [];
  const selected = new Set(selectedIds);
  // 只有本次请求中可完整核对的差异才能进入人工确认。
  return rows.every((row): row is PostalRenewalPeriodComparison => isPostalPeriodComparison(row)
    && 'fulfillment_target_id' in row && typeof row.fulfillment_target_id === 'number'
    && selected.has(row.fulfillment_target_id)) ? rows : [];
}

export function linkExactPostalDeliveries(): Promise<AxiosResponse<{ linked: number; unresolved: number; examined: number }>> {
  return api.post('/postal/deliveries/link-exact');
}

export function linkExactPostalDelivery(id: number): Promise<AxiosResponse<PostalDelivery>> {
  return api.post(`/postal/deliveries/${id}/link-exact`);
}

export type PostalImportDecision = 'import' | 'duplicate' | 'unresolved';

export interface PostalImportRow {
  delivery_no: string;
  year: number | null;
  name: string;
  amount: string;
  decision: PostalImportDecision;
  coverage_label: string;
  distribution_unit: string;
  reason: string | null;
  warnings: string[];
}

export interface PostalImportPreview {
  session_id: string;
  counts: Record<string, number>;
  can_commit: boolean;
  rows: PostalImportRow[];
}

export interface PostalCommitOut {
  created: number;
  delivery_ids?: number[];
  order_ids?: number[];
  skipped_duplicates: number;
}

export function previewPostalImport(file: File): Promise<AxiosResponse<PostalImportPreview>> {
  const fd = new FormData();
  fd.append('file', file);
  return api.post('/postal/import/preview', fd);
}

export function commitPostalImport(sessionId: string): Promise<AxiosResponse<PostalCommitOut>> {
  return api.post('/postal/import/commit', { session_id: sessionId });
}

// --- 投诉工单 (P2) ---------------------------------------------------------

export type PostalComplaintStatus = 'open' | 'in_progress' | 'resolved';
export type PostalComplaintSource = '客服中心' | '发行电话接入' | '同事反馈';

export interface PostalComplaint {
  id: number;
  postal_delivery_id: number | null;
  order_id: number | null;
  external_order_no: string | null;
  complaint_date: string | null;
  complaint_source: PostalComplaintSource | null;
  source_platform: string | null;
  year: number | null;
  missing_issues: string | null;
  handling: string | null;
  routed_label: string | null;
  routed_unit_id: number | null;
  routed_unit_name: string | null;
  follow_up: string | null;
  handling_count: number | null;
  status: PostalComplaintStatus;
  first_handler: string | null;
  snap_name: string | null;
  snap_phone: string | null;
  snap_address: string | null;
  snap_postal_code: string | null;
  notes: string | null;
  updated_at?: string | null;
}

export interface ComplaintListOut {
  rows: PostalComplaint[];
  total: number;
  summary: { open: number; in_progress: number; resolved: number };
}

export interface ComplaintFilters {
  year?: number;
  status?: string;
  min_handling_count?: number;
  search?: string;
  page?: number;
  page_size?: number;
}

export interface ComplaintImportRow {
  external_order_no: string;
  name: string;
  complaint_date: string | null;
  missing_issues: string;
  decision: 'import' | 'duplicate';
  linked: boolean;
  routed_label: string | null;
  distribution_unit: string;
  status: string;
}

export interface ComplaintImportPreview {
  session_id: string;
  counts: Record<string, number>;
  can_commit: boolean;
  rows: ComplaintImportRow[];
}

export function listComplaints(f: ComplaintFilters): Promise<AxiosResponse<ComplaintListOut>> {
  return api.get('/postal/complaints', { params: f });
}

export function previewComplaintImport(file: File): Promise<AxiosResponse<ComplaintImportPreview>> {
  const fd = new FormData();
  fd.append('file', file);
  return api.post('/postal/tickets/import/complaint/preview', fd);
}

export function commitComplaintImport(sessionId: string): Promise<AxiosResponse<PostalCommitOut>> {
  return api.post('/postal/tickets/import/complaint/commit', { session_id: sessionId });
}

// --- 改地址工单 (P3) -------------------------------------------------------

export type AddressAllocationKind = 'changed' | 'retained' | 'pending';

export interface AddressAllocation {
  kind: AddressAllocationKind;
  copies: number;
  name: string | null;
  phone: string | null;
  address: string | null;
  start_date: string | null;
}

export interface PostalAddressChange {
  id: number;
  postal_delivery_id: number | null;
  order_id: number | null;
  external_order_no: string | null;
  change_date: string | null;
  old_name: string | null;
  old_phone: string | null;
  old_address: string | null;
  old_copies: number | null;
  new_name: string | null;
  new_phone: string | null;
  new_address: string | null;
  new_copies: number | null;
  original_start_month: string | null;
  effective_start_month: string | null;
  copy_allocations: AddressAllocation[] | null;
  unresolved_copies: number;
  handling: string | null;
  routed_label: string | null;
  applied_to_order: boolean;
  applied_at: string | null;
  notes: string | null;
}

export interface AddressChangeListOut { rows: PostalAddressChange[]; total: number; summary: { pending_apply: number; unmatched: number; applied: number } }

export interface AddrImportRow {
  external_order_no: string;
  old_name: string;
  change_date: string | null;
  new_address: string;
  decision: 'import' | 'duplicate';
  linked: boolean;
  routed_label: string | null;
}

export interface SimpleImportPreview<T> {
  session_id: string;
  counts: Record<string, number>;
  can_commit: boolean;
  rows: T[];
}

export function listAddressChanges(f: { year?: number; applied?: boolean; search?: string; page?: number; page_size?: number }): Promise<AxiosResponse<AddressChangeListOut>> {
  return api.get('/postal/address-changes', { params: f });
}
export function previewAddressChangeImport(file: File): Promise<AxiosResponse<SimpleImportPreview<AddrImportRow>>> {
  const fd = new FormData(); fd.append('file', file);
  return api.post('/postal/tickets/import/address/preview', fd);
}
export function commitAddressChangeImport(sessionId: string): Promise<AxiosResponse<PostalCommitOut>> {
  return api.post('/postal/tickets/import/address/commit', { session_id: sessionId });
}
export function applyAddressChange(id: number): Promise<AxiosResponse<PostalAddressChange>> {
  return api.post(`/postal/tickets/${id}/apply`);
}
export function getAddressChange(id: number): Promise<AxiosResponse<PostalAddressChange>> {
  return api.get(`/postal/tickets/${id}`);
}
export function resolveAddressChangePending(id: number, body: {
  kind: 'changed' | 'retained';
  copies: number;
  name?: string | null;
  phone?: string | null;
  address?: string | null;
  start_date?: string | null;
}): Promise<AxiosResponse<PostalAddressChange>> {
  return api.post(`/postal/address-changes/${id}/resolve-pending`, body);
}

export function supplementAddressAllocationStartDate(id: number, allocationIndex: number, body: {
  start_date: string;
  expected_allocation: AddressAllocation;
}): Promise<AxiosResponse<PostalAddressChange>> {
  return api.post(`/postal/address-changes/${id}/allocations/${allocationIndex}/start-date`, body);
}

// --- 回访 (P3) -------------------------------------------------------------

export interface PostalFollowUp {
  id: number;
  postal_delivery_id: number | null;
  order_id: number | null;
  external_order_no: string | null;
  parent_ticket_id: number | null;
  follow_up_date: string | null;
  communication_content: string | null;
  batch_label: string | null;
  result: string | null;
  snap_name: string | null;
  snap_phone: string | null;
}

export interface FollowUpListOut { rows: PostalFollowUp[]; total: number }

export interface FollowImportRow {
  external_order_no: string;
  name: string;
  batch_label: string;
  follow_up_date: string | null;
  result: string;
  decision: 'import' | 'duplicate';
  linked: boolean;
}

export function listFollowUps(f: { year?: number; search?: string; page?: number; page_size?: number }): Promise<AxiosResponse<FollowUpListOut>> {
  return api.get('/postal/follow-ups', { params: f });
}
export function getFollowUp(id: number): Promise<AxiosResponse<PostalFollowUp>> {
  return api.get(`/postal/tickets/${id}`);
}
export function previewFollowUpImport(file: File): Promise<AxiosResponse<SimpleImportPreview<FollowImportRow>>> {
  const fd = new FormData(); fd.append('file', file);
  return api.post('/postal/tickets/import/follow/preview', fd);
}
export function commitFollowUpImport(sessionId: string): Promise<AxiosResponse<PostalCommitOut>> {
  return api.post('/postal/tickets/import/follow/commit', { session_id: sessionId });
}

// --- 邮局工单（投诉 / 改地址 / 回访 统一列表） ------------------------------

export type TicketType = 'complaint' | 'address' | 'follow';

export interface Ticket {
  type: TicketType;
  id: number;
  year: number | null;
  delivery_no: string | null;
  recipient_name: string | null;
  recipient_phone: string | null;
  postal_delivery_id: number | null;
  order_id: number | null;
  ticket_date: string | null;
  summary: string | null;
  status: string | null;            // 投诉三态；改地址 applied/pending/unmatched；回访 null
  handling_count: number | null;
  applied_to_order: boolean | null;
  pending_copies: number;
  allocation_summary: string | null;
}

export interface TicketListOut {
  rows: Ticket[];
  total: number;
  summary: { complaint: number; address: number; follow: number; address_recipient_pending: number };
}

export function listTickets(f: {
  type?: TicketType;
  year?: number;
  status?: string;
  applied?: boolean;
  recipient_pending?: boolean;
  postal_delivery_id?: number;
  order_id?: number;
  search?: string;
  page?: number;
  page_size?: number;
}): Promise<AxiosResponse<TicketListOut>> {
  return api.get('/postal/tickets', { params: f });
}

// =====================================================================
// 手工 CRUD（新增 / 编辑 / 删除）+ 投诉三态处理流程
// =====================================================================

// --- 投递明细 ---
export interface DeliveryPayload {
  year: number;
  delivery_no: string;
  recipient_name: string;
  recipient_address: string;
  recipient_phone?: string | null;
  recipient_province?: string | null;
  recipient_city?: string | null;
  recipient_district?: string | null;
  recipient_postal_code?: string | null;
  external_order_no?: string | null;
  product?: string | null;
  copies?: number;
  amount?: number | null;
  coverage_start_date?: string | null;
  coverage_end_date?: string | null;
  source_channel?: string | null;
  distribution_unit_id?: number | null;
  salesperson?: string | null;
  remittance_name?: string | null;
}
export function createDelivery(body: DeliveryPayload): Promise<AxiosResponse<PostalDelivery>> {
  return api.post('/postal/deliveries', body);
}
export function updateDelivery(id: number, body: Partial<DeliveryPayload>): Promise<AxiosResponse<PostalDelivery>> {
  return api.put(`/postal/deliveries/${id}`, body);
}
export function deleteDelivery(id: number): Promise<AxiosResponse<void>> {
  return api.delete(`/postal/deliveries/${id}`);
}

// --- 投诉工单 + 处理流程 ---
export interface ComplaintPayload {
  year?: number | null;
  delivery_no?: string | null;
  complaint_date?: string | null;
  complaint_source?: PostalComplaintSource | null;
  missing_issues?: string | null;
  handling?: string | null;
  routed_unit_id?: number | null;
  first_handler?: string | null;
  follow_up?: string | null;
  snap_name?: string | null;
  snap_phone?: string | null;
  snap_address?: string | null;
  status?: PostalComplaintStatus | null;
  notes?: string | null;
}
export interface PostalComplaintHandling {
  id: number;
  complaint_id: number;
  event_type: 'handling' | 'follow_up' | 'address_applied' | 'makeup_created' | 'makeup_shipped' | 'makeup_completed' | 'makeup_cancelled';
  source_ticket_id: number | null;
  handled_at: string | null;
  handled_by: number | null;
  handled_by_name: string | null;
  action: string;
  follow_result: string | null;
  result_status: string | null;
}
export interface ComplaintDetail {
  complaint: PostalComplaint;
  handlings: PostalComplaintHandling[];
}
export interface HandlingPayload {
  action: string;
  follow_result?: string | null;
  result_status?: PostalComplaintStatus | null;
}
export function createComplaint(body: ComplaintPayload): Promise<AxiosResponse<PostalComplaint>> {
  return api.post('/postal/tickets', { type: 'complaint', ...body });
}
export function updateComplaint(id: number, body: Partial<ComplaintPayload>): Promise<AxiosResponse<PostalComplaint>> {
  return api.put(`/postal/tickets/${id}`, { type: 'complaint', ...body });
}
export function deleteComplaint(id: number): Promise<AxiosResponse<void>> {
  return api.delete(`/postal/tickets/${id}`);
}
export function getComplaintDetail(id: number): Promise<AxiosResponse<ComplaintDetail>> {
  return api.get(`/postal/tickets/${id}`);
}
export function addComplaintHandling(id: number, body: HandlingPayload): Promise<AxiosResponse<ComplaintDetail>> {
  return api.post(`/postal/tickets/${id}/handlings`, body);
}
export function deleteComplaintHandling(id: number, handlingId: number): Promise<AxiosResponse<ComplaintDetail>> {
  return api.delete(`/postal/tickets/${id}/handlings/${handlingId}`);
}

export type ComplaintMakeupStatus = 'ready' | 'shipped' | 'completed' | 'cancelled';
export type MakeupResponsibility = 'zto' | 'non_zto';
export interface ComplaintMakeupItem {
  id: number;
  issue_number: number;
  quantity: number;
  shipping_detail_id: number | null;
  shipped_at: string | null;
  shipped_quantity: number | null;
  tracking_no: string | null;
}
export interface ComplaintMakeupTask {
  id: number;
  complaint_id: number | null;
  refund_id?: number | null;
  responsibility: MakeupResponsibility;
  freight_exempt: boolean;
  order_id: number | null;
  postal_delivery_id: number | null;
  recipient_name: string;
  recipient_phone: string | null;
  recipient_address: string;
  status: ComplaintMakeupStatus;
  tracking_no: string | null;
  shipped_at: string | null;
  notes: string | null;
  created_by: number | null;
  created_at: string;
  updated_at: string;
  items: ComplaintMakeupItem[];
}
export interface ComplaintMakeupListOut { rows: ComplaintMakeupTask[]; total: number }
export interface ComplaintMakeupCreatePayload {
  items: Array<{ issue_number: number; quantity: number }>;
  recipient_name?: string | null;
  recipient_phone?: string | null;
  recipient_address?: string | null;
  responsibility?: MakeupResponsibility;
  notes?: string | null;
}
export function listComplaintMakeups(f: { complaint_id?: number; order_id?: number }): Promise<AxiosResponse<ComplaintMakeupListOut>> {
  return api.get('/postal/makeups', { params: f });
}
export function createComplaintMakeup(id: number, body: ComplaintMakeupCreatePayload): Promise<AxiosResponse<ComplaintMakeupTask>> {
  return api.post(`/postal/tickets/${id}/makeups`, body);
}
export function shipComplaintMakeup(id: number, body: { tracking_no: string; shipped_at?: string }): Promise<AxiosResponse<ComplaintMakeupTask>> {
  return api.post(`/postal/makeups/${id}/ship`, body);
}
export function completeComplaintMakeup(id: number): Promise<AxiosResponse<ComplaintMakeupTask>> {
  return api.post(`/postal/makeups/${id}/complete`);
}
export function cancelComplaintMakeup(id: number): Promise<AxiosResponse<ComplaintMakeupTask>> {
  return api.post(`/postal/makeups/${id}/cancel`);
}

// --- 改地址 ---
export interface AddressChangePayload {
  year?: number | null;
  delivery_no?: string | null;
  change_date?: string | null;
  old_name?: string | null;
  old_phone?: string | null;
  old_address?: string | null;
  old_copies?: number | null;
  new_name?: string | null;
  new_phone?: string | null;
  new_address?: string | null;
  new_copies?: number | null;
  original_start_month?: string | null;
  effective_start_month?: string | null;
  copy_allocations?: AddressAllocation[] | null;
  handling?: string | null;
  notes?: string | null;
}
export function createAddressChange(body: AddressChangePayload): Promise<AxiosResponse<PostalAddressChange>> {
  return api.post('/postal/tickets', { type: 'address', ...body });
}
export function updateAddressChange(id: number, body: Partial<AddressChangePayload>): Promise<AxiosResponse<PostalAddressChange>> {
  return api.put(`/postal/tickets/${id}`, { type: 'address', ...body });
}
export function deleteAddressChange(id: number): Promise<AxiosResponse<void>> {
  return api.delete(`/postal/tickets/${id}`);
}

// --- 回访 ---
export interface FollowUpPayload {
  year?: number | null;
  delivery_no?: string | null;
  follow_up_date?: string | null;
  communication_content?: string | null;
  batch_label?: string | null;
  result?: string | null;
  snap_name?: string | null;
  snap_phone?: string | null;
}
export function createFollowUp(body: FollowUpPayload): Promise<AxiosResponse<PostalFollowUp>> {
  return api.post('/postal/tickets', { type: 'follow', ...body });
}
export function updateFollowUp(id: number, body: Partial<FollowUpPayload>): Promise<AxiosResponse<PostalFollowUp>> {
  return api.put(`/postal/tickets/${id}`, { type: 'follow', ...body });
}
export function deleteFollowUp(id: number): Promise<AxiosResponse<void>> {
  return api.delete(`/postal/tickets/${id}`);
}
