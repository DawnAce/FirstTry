import api from './client';
import type { Settlement, SettlementType } from './finance';
import type { EntityCode } from './financialEntities';

export type BillingCategory = 'postal' | 'retail' | 'guangzhou' | 'chengdu';

export interface BillingPartner {
  partner_id: number;
  category: BillingCategory;
  name: string;
  entity_code: EntityCode | null;
}

export interface BillingScope {
  partner_id: number;
  category: BillingCategory;
  period: string;
  settlement_type?: SettlementType;
  contract_id?: number;
  entity_code?: EntityCode;
}

export interface BillingSource {
  source_key: string;
  issue_id: number;
  issue_number: number;
  publish_date: string;
  sub_category: string;
  demand_id: number | null;
  line_id: number | null;
  contract_id: number | null;
  return_id: number | null;
  event_date: string | null;
  source_ids: number[];
  event_ids: number[];
  detail_ids: number[];
  reported: number;
  delivered: number | null;
  returned: number;
  supplement: number;
  supplement_shipped: number;
  quantity: number | null;
  warnings: string[];
  blocked: string | null;
}

export interface BillingCandidate extends BillingSource {
  allocated: number;
  available: number | null;
  batch_ids: number[];
}

export type ExistingSettlement = Pick<Settlement,
  'id' | 'system_no' | 'external_no' | 'direction' | 'amount_due' | 'gross_amount' | 'return_deduction_amount'
  | 'entity_code' | 'contract_id' | 'settlement_type' | 'settlement_start_date' | 'settlement_end_date'>;

interface Period {
  period_start: string;
  period_end: string;
  partner_name: string;
}

export interface BillingSources extends Period {
  rows: BillingCandidate[];
  entity_code: EntityCode | null;
  existing: ExistingSettlement[];
  settled_batch_id: number | null;
}

export interface BillingRequest {
  scope: BillingScope;
  lines: { source_key: string; quantity: number }[];
  gross_amount: string;
  return_deduction_amount?: string;
  fee_amount?: string;
  external_no?: string;
  settlement_id?: number;
  fee_settlement_id?: number;
  confirmed_legacy?: boolean;
  confirmed_existing?: boolean;
  reason: string;
}

interface Totals extends Period {
  entity_code: EntityCode;
  amount_due: string;
  fee_amount: string | null;
  quantity: number;
}

export interface BillingPreview extends Totals {
  token: string;
  contract_id: number | null;
  rows: BillingCandidate[];
}

export interface BillingSummary extends Totals {
  id: number;
  category: BillingCategory;
  settlement_type: SettlementType | null;
  settlement_id: number;
  system_no: string;
  fee_settlement_id: number | null;
  fee_system_no: string | null;
  created_at: string;
}

export interface BillingDetail extends BillingSummary {
  reason: string;
  operator: string;
  external_no: string | null;
  gross_amount: string;
  return_deduction_amount: string;
  lines: { quantity: number; source: BillingSource; current: BillingSource | null; changed: boolean }[];
  new_sources: BillingSource[];
}

const path = '/channel-billing';
export const getBillingPartners = async () => (await api.get<BillingPartner[]>(path + '/partners')).data;
export const getBillingSources = async (params: BillingScope) =>
  (await api.get<BillingSources>(path + '/sources', { params })).data;
export const previewBilling = async (request: BillingRequest) =>
  (await api.post<BillingPreview>(path + '/preview', request)).data;
export const applyBilling = async (request: BillingRequest, token: string) =>
  (await api.post<BillingSummary>(path + '/apply', { request, token, reviewed: true })).data;
export const getBillingHistory = async (skip: number, limit: number) =>
  (await api.get<{ total: number; items: BillingSummary[] }>(path, { params: { skip, limit } })).data;
export const getBillingDetail = async (id: number) => (await api.get<BillingDetail>(`${path}/${id}`)).data;
