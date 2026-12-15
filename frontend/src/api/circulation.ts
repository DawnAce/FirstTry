import api from './client';
import type { WarehouseBalance } from './issueInventory';

export interface CirculationItem {
  key: string;
  title: string;
  basis: string;
  action: 'print' | 'demand' | 'deliver' | 'classify' | 'explain' | null;
  planned: number | null;
  quantity: number | null;
  allocations: Record<string, number>;
  excluded: number;
  order_id: number | null;
  demand_id: number | null;
  token: string;
  operator: string | null;
  recorded_at: string | null;
  reason: string | null;
  stale: boolean;
}

export interface SceneTotal {
  scene: string;
  label: string;
  group: string;
  quantity: number;
}

export interface ReportLine {
  key: string;
  title: string;
  destination: string;
  source: string;
  demand: number | null;
  reported: number;
  review: CirculationItem | null;
}

export interface Circulation {
  issue_id: number;
  issue_number: number;
  publish_date: string;
  draft: boolean;
  demand: number | null;
  reported: number;
  printing: CirculationItem;
  planned: number;
  delivered: number;
  unaccounted: number | null;
  settlement: number | null;
  unsettled_rows: number;
  zto_reported: number;
  zto_planned: number;
  zto_shipped: number;
  stopped: number;
  deferred: number;
  postal_expected: number;
  postal_delivered: number | null;
  retail_delivered: number;
  retail_returns: number;
  retail_sales: number;
  return_rate: number | null;
  supplement: number;
  supplement_shipped: number;
  channel_alerts: number;
  balances: WarehouseBalance[];
  report_lines: ReportLine[];
  totals: SceneTotal[];
  rows: CirculationItem[];
  reconciliation: CirculationItem;
}

export interface CirculationInput {
  key: string;
  token: string;
  quantity?: number;
  allocations?: Record<string, number>;
  reason: string;
}

const endpoint = (id: number) => `/issues/${id}/circulation`;
export const getCirculation = async (id: number) => (await api.get<Circulation>(endpoint(id))).data;
export const recordCirculation = (id: number, data: CirculationInput) =>
  api.post<{ record_id: number }>(endpoint(id), data);
