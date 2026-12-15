import api from './client';
import type { EntityCode, EntityFilter } from './financialEntities';
import type { OperatingChannel } from './operations';
import type { OrderCommercialStatus, OrderInvoiceState } from './orders';

export type FinanceKind = 'order' | 'settlement' | 'channel_return' | 'shipping_fee';
export type FinanceTask =
  | 'receivable' | 'payable' | 'invoice' | 'receive_invoice' | 'reversal'
  | 'carry' | 'review' | 'collected' | 'paid' | 'refunded';

export interface FinanceFilters {
  entity_code?: EntityFilter;
  channel?: OperatingChannel;
  issue_id?: number;
  allocation_pending?: boolean;
  kind?: FinanceKind;
  task?: FinanceTask;
  q?: string;
  date_from?: string;
  date_to?: string;
  page: number;
  page_size: number;
}

export interface FinanceRow {
  kind: FinanceKind;
  source_id: number;
  document_no: string | null;
  external_no: string | null;
  counterparty: string;
  entity_code: EntityCode | null;
  business_date: string | null;
  period: string | null;
  related_settlement_id: number | null;
  order_voided: boolean;
  commercial_status: OrderCommercialStatus | null;
  direction: 'receivable' | 'payable' | 'receipt';
  amount_due: string | null;
  cash_amount: string;
  refunded_amount: string | null;
  net_amount: string | null;
  outstanding: string | null;
  invoice_state: OrderInvoiceState | 'review';
  invoice_balance: string;
  reversal_balance: string;
  review_reason: string | null;
}

export interface FinanceSummary {
  receivable: string;
  payable: string;
  outstanding_receivable: string;
  outstanding_payable: string;
  collected: string;
  refunded: string;
  net_collected: string;
  paid: string;
  invoice: string;
  receive_invoice: string;
  reversal: string;
  carry: string;
  return_amount: string;
  shipping_fee_net: string;
  review_count: number;
  entity_pending_count: number;
}

export interface FinanceOverviewData {
  summary: FinanceSummary;
  rows: FinanceRow[];
  total: number;
  page: number;
  page_size: number;
}

export const getFinanceOverview = (params: FinanceFilters) =>
  api.get<FinanceOverviewData>('/finance-overview', { params });
