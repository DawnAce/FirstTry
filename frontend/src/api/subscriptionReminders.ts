import api from './client';
import type { Publication, PublicationFormat } from './orders';

export type RenewalStatus = 'pending' | 'partial' | 'renewed' | 'review';
export type ReminderWindow = '0-30' | '31-60' | 'all';
export type ReminderFilter = RenewalStatus | 'outstanding';

interface SubscriptionTerm {
  order_id: number;
  order_code: string | null;
  external_order_no: string | null;
  order_item_id: number;
  target_id: number | null;
  coverage_start_date: string | null;
  coverage_end_date: string;
  quantity: number;
}

export interface SubscriptionReminder extends SubscriptionTerm {
  publication: Publication;
  publication_format: PublicationFormat;
  recipient_name: string | null;
  recipient_phone: string | null;
  days_remaining: number;
  renewed_quantity: number;
  remaining_quantity: number;
  status: RenewalStatus;
  reason: string;
  renewals: SubscriptionTerm[];
}

export interface ReminderSummary {
  outstanding_30: number;
  outstanding_60: number;
  due_30: number;
  due_60: number;
  pending: number;
  partial: number;
  renewed: number;
  review: number;
}

export interface ReminderParams {
  as_of?: string;
  window?: ReminderWindow;
  status?: ReminderFilter;
  search?: string;
  skip?: number;
  limit?: number;
}

export async function listSubscriptionReminders(params: ReminderParams) {
  const response = await api.get<{
    as_of: string;
    total: number;
    summary: ReminderSummary;
    rows: SubscriptionReminder[];
  }>('/subscription-reminders', { params });
  return response.data;
}
