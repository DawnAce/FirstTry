import api from './client';
import type { SceneTotal } from './circulation';
import type { FinanceSummary } from './financeOverview';
import type { EntityCode, EntityFilter } from './financialEntities';

export const operatingChannels = {
  postal: '北京邮发', retail: '北京报零', guangzhou: '广州日报', chengdu: '成都杂志铺',
  wechat: '微信小程序', taobao: '淘宝', youzan: '有赞', manual: '线下订单',
  zto: '中通', logistics: '其他物流', other: '其他来源',
};

export type OperatingChannel = keyof typeof operatingChannels;
export const channelOptions = Object.entries(operatingChannels).map(([value, label]) => ({ value, label }));

export function operatingDimensions(params: URLSearchParams) {
  const entity = params.get('entity_code');
  const channel = params.get('channel');
  return {
    entity_code: entity === 'press' || entity === 'media' || entity === 'pending' ? entity as EntityFilter : undefined,
    channel: channel && Object.hasOwn(operatingChannels, channel) ? channel as OperatingChannel : undefined,
  };
}

export interface OperatingFilters {
  issue_id?: number;
  month?: string;
  year?: number;
  entity_code?: EntityFilter;
  channel?: OperatingChannel;
}

export interface CirculationMetrics {
  demand: number | null;
  reported: number;
  printed: number | null;
  planned: number;
  delivered: number;
  settlement: number | null;
  paid: number;
  free: number;
  internal: number;
  inventory: number;
  makeup: number;
  pending: number;
  excluded: number;
  retail_delivered: number;
  retail_returns: number;
  retail_sales: number;
  return_rate: number | null;
  unaccounted: number | null;
  missing_prints: number;
  missing_deliveries: number;
  unsettled_rows: number;
  channel_alerts: number;
  office_balance: number;
  zto_balance: number;
  inventory_used: number;
  missing_openings: number;
  zto_planned: number;
  zto_shipped: number;
  pending_shipping: number;
  stopped: number;
  deferred: number;
  postal_expected: number;
  postal_delivered: number | null;
}

export interface CirculationIssue extends CirculationMetrics {
  issue_id: number;
  issue_number: number;
  publish_date: string;
  scenes: SceneTotal[];
}

export interface OperatingCirculation {
  totals: CirculationMetrics;
  issues: CirculationIssue[];
  scenes: SceneTotal[];
  draft_count: number;
}

export interface OperatingTotals extends FinanceSummary {
  total: number;
  order_count: number;
  order_receivable: string;
  channel_receivable: string;
}

export interface OperatingGroup extends OperatingTotals {
  channel: OperatingChannel;
  channel_label: string;
  entity_code: EntityCode | null;
}

export interface MonthlyFinance extends OperatingTotals {
  month: string;
}

export interface OperatingFinance {
  summary: OperatingTotals;
  groups: OperatingGroup[];
  monthly: MonthlyFinance[];
  unallocated: OperatingTotals;
}

export interface CostSource {
  kind: 'zto' | 'guangzhou';
  period: string;
  status: 'confirmed' | 'draft';
  amount: string | null;
  shared_amount: string | null;
  shared_count: number;
  pending_lines: number;
  settlement_ids: number[];
}

export interface OperatingCost {
  verified_amount: string | null;
  zto_amount: string | null;
  cbj_amount: string | null;
  bs_amount: string | null;
  mixed_amount: string | null;
  guangzhou_amount: string | null;
  shared_amount: string | null;
  shared_count: number;
  pending_lines: number;
  matched_copies: number;
  matched_amount: string | null;
  freight_per_copy: string | null;
  missing: string[];
  sources: CostSource[];
}

export interface OperatingReport {
  date_from: string;
  date_to: string;
  issue_id: number | null;
  issue_number: number | null;
  finance: OperatingFinance;
  circulation: OperatingCirculation;
  cost: OperatingCost;
}

export interface OperatingHome {
  as_of: string;
  issue: CirculationIssue | null;
  finance: FinanceSummary;
  pending_shipping: number;
  freight_pending: number;
  freight_drafts: number;
  freight_month: string | null;
}

export const getOperatingHome = async () => (await api.get<OperatingHome>('/operations/home')).data;
export const getOperatingReport = async (params: OperatingFilters) =>
  (await api.get<OperatingReport>('/operations', { params })).data;
