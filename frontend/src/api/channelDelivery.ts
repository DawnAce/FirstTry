import api from './client';

export type DeliveryAction = 'deliver' | 'link' | 'dispatch' | 'return' | 'billable_addition'
  | 'replacement' | 'reduction' | 'supplement' | 'settlement' | 'void';

export interface DeliveryRequest {
  row_key: string;
  action: DeliveryAction;
  event_date: string;
  reason: string;
  quantity?: number;
  reference?: string;
  shipping_detail_id?: number;
  related_id?: number;
}

export interface DeliveryEvent {
  id: number;
  action: DeliveryAction;
  event_date: string;
  quantity: number;
  reference: string;
  reason: string;
  pending: number;
  combined_id: number | null;
  voided: boolean;
}

export interface DeliveryRow {
  row_key: string;
  category: string;
  sub_category: string;
  display_name: string;
  demand_id: number | null;
  transport: 'channel' | 'zto' | 'pending';
  destination: string;
  quantity: number;
  planned_quantity: number | null;
  delivered_quantity: number | null;
  is_retail: boolean;
  return_quantity: number;
  settlement_quantity: number | null;
  supplement_quantity: number;
  supplement_shipped_quantity: number;
  shipping_detail_ids: number[];
  source_item_ids: number[];
  events: DeliveryEvent[];
  errors: string[];
  actions: DeliveryAction[];
}

export interface DeliveryData {
  issue_number: number;
  publish_date: string;
  confirmed: boolean;
  rows: DeliveryRow[];
  candidates: { id: number; label: string; quantity: number }[];
}

export interface DeliveryPreview {
  token: string;
  impact: string;
  quantity: number;
}

const endpoint = (issueId: number) => `/issues/${issueId}/channel-delivery`;
export const getChannelDelivery = (issueId: number) => api.get<DeliveryData>(endpoint(issueId));
export const previewChannelDelivery = (issueId: number, body: DeliveryRequest) =>
  api.post<DeliveryPreview>(`${endpoint(issueId)}/preview`, body);
export const applyChannelDelivery = (issueId: number, request: DeliveryRequest, token: string) =>
  api.post<{ event_id: number }>(`${endpoint(issueId)}/apply`, { request, token });
