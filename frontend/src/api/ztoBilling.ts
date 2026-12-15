import { isAxiosError } from 'axios';
import api from './client';
import { resolveDownloadFilename } from './exports';

export type ZtoPublication = 'cbj' | 'bs';
export type ZtoCost = ZtoPublication | 'mixed';
export type ZtoStatus = 'pending' | 'reviewed' | 'normal';

export interface ZtoFilters {
  status: 'all' | ZtoStatus;
  tracking_no?: string;
  publication?: ZtoPublication;
}

export interface ZtoIssue {
  publication: ZtoPublication;
  issue_no: string;
}

export interface ZtoWeight extends ZtoIssue {
  unit_weight_g: string | null;
  version: number;
}

export interface ZtoReview {
  decision: 'accept' | 'adjust' | 'deduct';
  amount: string;
  publication: ZtoPublication;
  cost_publication: ZtoCost;
  reason: string;
}

interface BillRow {
  file_index: number;
  sheet: string;
  row: number;
  publication: ZtoPublication;
  tracking_no: string | null;
  shipped_date: string | null;
  date_from_heading: boolean;
  province: string | null;
  weight_g: string | null;
  quantity: number | null;
  issue_no: string | null;
  amount: string;
  kind: 'freight' | 'special' | 'return' | 'other' | 'deduction';
  flags: string[];
  publication_hint: ZtoCost | null;
  billing_warning: string | null;
}

export interface ZtoLine {
  id: number;
  status: ZtoStatus;
  source: BillRow | null;
  tracking_no: string | null;
  package_id: number | null;
  carrier: string | null;
  detail_ids: number[];
  detail_issues: Record<string, number>;
  order_ids: number[];
  shipped_date: string | null;
  province: string | null;
  contents: (ZtoIssue & { quantity: number; unit_weight_g: string | null })[];
  cost_publication: ZtoCost | null;
  responsibility: 'zto' | 'non_zto' | 'mixed' | null;
  tariff: string;
  expected_weight_g: string | null;
  calculated_amount: string | null;
  expected_amount: string | null;
  difference: string | null;
  exempt_amount: string | null;
  flags: string[];
  review: (ZtoReview & { reviewer: string; reviewed_at: string }) | null;
  final_amount: string | null;
}

export interface ZtoBatch {
  id: number;
  month: string;
  version: number;
  partner_id: number;
  partner_name: string;
  status: 'draft' | 'confirmed';
  warnings: string[];
  warning_reason: string | null;
  files: string[];
  total: number;
  pending: number;
  reviewed: number;
  original_amount: string;
  calculated_amount: string;
  expected_amount: string;
  exempt_amount: string;
  final_amount: string;
  cbj_amount: string;
  bs_amount: string;
  cbj_cost: string;
  bs_cost: string;
  mixed_cost: string;
  cbj_settlement_id: number | null;
  bs_settlement_id: number | null;
  confirmed_at: string | null;
}

export interface ZtoMonth {
  partners: { id: number; name: string }[];
  batch: ZtoBatch | null;
  total: number;
  rows: ZtoLine[];
  weights: ZtoWeight[];
  existing: { id: number; system_no: string; amount_due: string | null }[];
}

export interface ZtoUpload {
  files: File[];
  partner_id: number;
  version: number;
  reason?: string;
}

export interface ZtoConfirmation {
  version: number;
  cbj_settlement_id?: number;
  bs_settlement_id?: number;
  warning_reason?: string;
}

const base = (month: string) => `/zto-billing/${month}`;
export const getZtoMonth = async (month: string, params: ZtoFilters & { page: number; page_size: number }) =>
  (await api.get<ZtoMonth>(base(month), { params })).data;

export async function uploadZtoBill(month: string, input: ZtoUpload) {
  const data = new FormData();
  input.files.forEach(file => data.append('files', file));
  data.append('partner_id', String(input.partner_id));
  data.append('version', String(input.version));
  if (input.reason) data.append('reason', input.reason);
  return (await api.post<ZtoBatch>(base(month) + '/upload', data)).data;
}

export const getZtoWeight = async (month: string, params: ZtoIssue) =>
  (await api.get<ZtoWeight | null>(base(month) + '/weights', { params })).data;
export const saveZtoWeight = async (month: string, input: ZtoWeight) =>
  (await api.put<ZtoWeight>(base(month) + '/weights', input)).data;
export const refreshZtoBill = async (month: string, version: number) =>
  (await api.post<ZtoBatch>(base(month) + '/refresh', { version })).data;
export const reviewZtoLine = async (month: string, id: number, input: ZtoReview & { version: number }) =>
  (await api.post<ZtoBatch>(`${base(month)}/lines/${id}/review`, input)).data;
export const confirmZtoBill = async (month: string, input: ZtoConfirmation) =>
  (await api.post<ZtoBatch>(base(month) + '/confirm', input)).data;

export async function downloadZtoBill(month: string, source: { index: number; name: string } | ZtoFilters) {
  const original = 'index' in source;
  const path = original ? `/files/${source.index}` : '/export';
  const fallback = original ? source.name : `中通运费核对表-${month}.xlsx`;
  try {
    const { data, headers } = await api.get<Blob>(base(month) + path, {
      params: original ? undefined : source, responseType: 'blob',
    });
    const link = document.createElement('a');
    link.download = resolveDownloadFilename(headers['content-disposition'], fallback);
    link.href = URL.createObjectURL(data);
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  } catch (error) {
    if (isAxiosError(error) && error.response?.data instanceof Blob && error.response.data.type.includes('json')) {
      error.response.data = await error.response.data.text().then(JSON.parse).catch(() => undefined);
    }
    throw error;
  }
}
