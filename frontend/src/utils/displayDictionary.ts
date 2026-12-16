import type { EntityCode } from '../api/financialEntities';
import dayjs from 'dayjs';
import type { Demand } from '../api/channelDemands';
import type { Invoice, InvoiceOrderRow, InvoiceType } from '../api/finance';
import type {
  DeliveryMethod, FulfillmentAllocationOut, FulfillmentTargetOut, OrderCommercialStatus,
  OrderInvoiceState, OrderItemOut, OrderOut, OrderPaymentMethod, OrderStatus, PaymentOut, RefundOut,
} from '../api/orders';
import type { PostalDelivery } from '../api/postal';
import { canonicalPlatform } from '../api/salesSources';
import type { SemanticTone } from '../components/UiPrimitives';
import { demandStatusLabel } from '../pages/channelDemandUtils';
import { commercialStatusColor, commercialStatusLabel, formatCurrency, paymentMethodLabel, statusLabel } from '../pages/orderUtils';

export const entityNames: Record<EntityCode, string> = {
  press: '《中国经营报》社有限公司',
  media: '北京营报传媒文化发展有限责任公司',
};

export const entityOptions = (Object.keys(entityNames) as EntityCode[]).map(value => ({
  value, label: entityNames[value],
}));

export function entityLabel(code?: EntityCode | null): string {
  if (!code) return '待确认';
  return code === 'press' ? '报社' : '营报传媒';
}

export function effectiveCash(entry: PaymentOut | RefundOut): string {
  return entry.adjustments?.at(-1)?.amount_after ?? entry.amount;
}

export const entityFilters = [
  ...entityOptions.map(({ value }) => ({ value, label: entityLabel(value) })),
  { value: 'pending' as const, label: '待确认' },
];

export interface DisplayMetadata {
  label: string;
  tone: SemanticTone;
  tagColor: string;
}

const tagColorByTone: Record<SemanticTone, string> = {
  neutral: 'default', info: 'blue', success: 'green', warning: 'orange', danger: 'red', purple: 'purple',
};

function meta(label: string, tone: SemanticTone, tagColor = tagColorByTone[tone]): DisplayMetadata {
  return { label, tone, tagColor };
}

export const orderStatusMeta = {
  draft: meta(statusLabel('draft'), 'neutral'),
  pending_confirmation: meta(statusLabel('pending_confirmation'), 'info'),
  active: meta(statusLabel('active'), 'success'),
  void: meta(statusLabel('void'), 'danger'),
} satisfies Record<OrderStatus, DisplayMetadata>;

function commercialMeta(status: OrderCommercialStatus, tone: SemanticTone) {
  return meta(commercialStatusLabel(status), tone, commercialStatusColor(status));
}

export const orderCommercialStatusMeta = {
  pending_payment: commercialMeta('pending_payment', 'warning'),
  paid: commercialMeta('paid', 'info'),
  shipped: commercialMeta('shipped', 'success'),
  refunded: commercialMeta('refunded', 'danger'),
  partial_refund: commercialMeta('partial_refund', 'warning'),
  cancelled: commercialMeta('cancelled', 'neutral'),
} satisfies Record<OrderCommercialStatus, DisplayMetadata>;

export const invoiceStatusMeta = {
  not_required: meta('无需开票', 'neutral'),
  pending: meta('待开票', 'warning'),
  issued: meta('已开票', 'success'),
  needs_red_reversal: meta('需冲红', 'danger'),
} satisfies Record<OrderInvoiceState, DisplayMetadata>;

export const invoiceTypeMeta = {
  normal: meta('正票', 'info'),
  red_reversal: meta('红冲', 'danger'),
} satisfies Record<InvoiceType, DisplayMetadata>;

export const channelDemandStatusMeta = {
  draft: meta(demandStatusLabel.draft, 'neutral'),
  confirmed: meta(demandStatusLabel.confirmed, 'success'),
  superseded: meta(demandStatusLabel.superseded, 'neutral'),
  void: meta(demandStatusLabel.void, 'danger'),
} satisfies Record<Demand['status'], DisplayMetadata>;

export const paymentMethodMeta = {
  wechat: meta(paymentMethodLabel('wechat'), 'success'),
  alipay: meta(paymentMethodLabel('alipay'), 'info'),
  bank_card: meta(paymentMethodLabel('bank_card'), 'info'),
  corporate_transfer: meta(paymentMethodLabel('corporate_transfer'), 'info'),
  cash: meta(paymentMethodLabel('cash'), 'neutral'),
  offset: meta(paymentMethodLabel('offset'), 'purple'),
  other: meta(paymentMethodLabel('other'), 'neutral'),
} satisfies Record<OrderPaymentMethod, DisplayMetadata>;

const salesSourceTones: ReadonlyMap<string, SemanticTone> = new Map([
  ['微信小程序', 'success'], ['淘宝', 'warning'], ['有赞', 'purple'],
]);

export function salesSourceMeta(value?: string | null): DisplayMetadata {
  const platform = canonicalPlatform(value);
  return platform ? meta(platform, salesSourceTones.get(platform) ?? 'neutral') : meta('未记录平台', 'neutral');
}

type MoneyValue = string | number | null | undefined;

function readMoney(value: MoneyValue): number | undefined {
  if (value == null || (typeof value === 'string' && value.trim() === '')) return undefined;
  const number = Number(value);
  return Number.isFinite(number) ? number : undefined;
}

export function formatMoney(value: MoneyValue, fallback = '¥0.00'): string {
  const amount = readMoney(value);
  return amount === undefined ? fallback : formatCurrency(amount);
}

const unitCostFormatter = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 4, maximumFractionDigits: 4 });

export function formatUnitCost(value: MoneyValue): string {
  const amount = readMoney(value);
  return amount === undefined ? '—' : `¥${unitCostFormatter.format(amount)}`;
}

export interface InvoiceReversalInput extends Pick<InvoiceOrderRow, 'order_voided'> {
  total_amount: MoneyValue;
  refunded_amount: MoneyValue;
  normal_invoiced_amount: MoneyValue;
  remaining_invoice_amount?: MoneyValue;
  needs_red_reversal?: InvoiceOrderRow['needs_red_reversal'];
  commercial_status?: string | null;
  effective_invoicable_amount?: MoneyValue;
  required_red_reversal_amount?: MoneyValue;
  invoices: readonly (Pick<Invoice, 'invoice_type'> & { amount?: MoneyValue })[];
}

const centsFormatter = new Intl.NumberFormat('en-US', {
  useGrouping: false, minimumFractionDigits: 2, maximumFractionDigits: 2,
});

function readCents(value: MoneyValue): number | undefined {
  const amount = readMoney(value);
  // Use decimal rounding before converting to cents, so e.g. 1.005 does not round down due to binary floats.
  return amount === undefined ? undefined : Number(centsFormatter.format(amount).replace('.', ''));
}

export function computeInvoiceReversalMetrics(row: InvoiceReversalInput) {
  const total = readCents(row.total_amount) ?? 0;
  const refunded = readCents(row.refunded_amount) ?? 0;
  const normalInvoiced = readCents(row.normal_invoiced_amount) ?? 0;
  const closed = row.order_voided || row.commercial_status === 'refunded' || row.commercial_status === 'cancelled';
  // If the caller knows the commercial status, a full refund of a partially paid order also closes its allowance.
  const effectiveInvoicable = Math.max(readCents(row.effective_invoicable_amount) ?? (closed ? 0 : total - refunded), 0);
  let redReversed = 0;
  let hasUnpricedNormal = false;
  let hasUnpricedRed = false;
  for (const invoice of row.invoices) {
    const amount = readCents(invoice.amount);
    if (invoice.invoice_type === 'red_reversal') {
      if (amount === undefined) hasUnpricedRed = true;
      else redReversed += Math.abs(amount);
    } else if (amount === undefined) hasUnpricedNormal = true;
  }
  const netInvoiced = Math.max(normalInvoiced - redReversed, 0);
  // 历史红票金额缺失时避免重复冲红。历史正票缺金额时按已提示的退款额核对。
  let inferredReversal = 0;
  if (refunded > 0 && !hasUnpricedRed) {
    if (!hasUnpricedNormal) inferredReversal = netInvoiced - effectiveInvoicable;
    else if (row.needs_red_reversal) inferredReversal = refunded - redReversed;
  }
  const requiredRedReversal = Math.max(readCents(row.required_red_reversal_amount) ?? inferredReversal, 0);
  const canInfer = !hasUnpricedNormal && !hasUnpricedRed && redReversed <= normalInvoiced;
  const inferredRemaining = canInfer ? Math.max(effectiveInvoicable - netInvoiced, 0) : 0;
  const remainingNormal = effectiveInvoicable === 0 ? 0
    : Math.max(readCents(row.remaining_invoice_amount) ?? inferredRemaining, 0);
  return {
    effectiveInvoicable: effectiveInvoicable / 100,
    normalInvoiced: normalInvoiced / 100,
    redReversed: redReversed / 100,
    netInvoiced: netInvoiced / 100,
    requiredRedReversal: requiredRedReversal / 100,
    remainingNormal: remainingNormal / 100,
  };
}

type RecipientTarget = Pick<FulfillmentTargetOut,
  'id' | 'status' | 'replaced_by_target_id' | 'recipient_name' | 'recipient_phone' | 'recipient_address' |
  'recipient_postal_code' | 'resolved_shipping_channel' | 'shipping_channel' | 'source_delivery_managed' | 'effective_recipient'
> & {
  // Some callers already normalize target-level postal methods; API orders use the channel fields above.
  delivery_method?: DeliveryMethod | 'post' | 'postal' | null;
};

type RecipientItem = Pick<OrderItemOut, 'id' | 'status' | 'delivery_method' | 'delivery_segments'> & {
  allocations: readonly (Pick<FulfillmentAllocationOut, 'version_no' | 'effective_from_issue' | 'effective_until_issue'> & {
    targets: readonly RecipientTarget[];
  })[];
};

type RecipientOrder = Pick<OrderOut, 'id'> & { items: readonly RecipientItem[] };

export interface EffectiveRecipient extends Pick<FulfillmentTargetOut,
  'recipient_name' | 'recipient_phone' | 'recipient_address' | 'recipient_postal_code'
> {
  order_item_id: number;
  fulfillment_target_id: number;
  postal_delivery_id: number | null;
}

function isPostalTarget(item: RecipientItem, target: RecipientTarget): boolean {
  if (target.resolved_shipping_channel) return target.resolved_shipping_channel === 'post_office';
  if (target.delivery_method) return ['post', 'postal', 'post_office'].includes(target.delivery_method);
  // An explicitly unmanaged postal item can still have the backend's historical default ZTO channel.
  if (target.source_delivery_managed === false && item.delivery_method === 'post_office') return true;
  return target.shipping_channel === 'post_office';
}

/** 两期之间继续使用已出刊的版本，避免把下一期的换址或转投提前当作当前地址。 */
export function effectiveTargets<T extends RecipientTarget>(
  item: Pick<RecipientItem, 'status' | 'delivery_segments'> & {
    allocations: readonly (Pick<FulfillmentAllocationOut, 'version_no' | 'effective_from_issue' | 'effective_until_issue'> & {
      targets: readonly T[];
    })[];
  },
): T[] {
  if (item.status === 'cancelled') return [];
  const segments = item.delivery_segments ?? [];
  const today = dayjs().format('YYYY-MM-DD');
  if (!segments.some(segment => segment.start_date <= today) &&
      item.allocations.some(row => row.version_no > 1 && row.effective_from_issue != null)) {
    // 刊期表缺失或仅有未来版本，沿用原版，避免提前展示换址。
    return item.allocations.find(row => row.version_no === 1)?.targets.filter(target => target.status === 'active') ?? [];
  }
  if (segments.length) {
    const dates = segments.flatMap(segment => [segment.start_date, segment.end_date]).sort();
    const boundary = dates.filter(day => day <= today).at(-1) ?? dates[0];
    const ids = new Set(segments.filter(segment => segment.start_date <= boundary && segment.end_date >= boundary)
      .map(segment => segment.target_id));
    return item.allocations.flatMap(allocation => allocation.targets)
      .filter(target => target.status === 'active' && ids.has(target.id));
  }
  const allocation = item.allocations.filter(row => row.effective_until_issue == null)
    .sort((a, b) => b.version_no - a.version_no)[0];
  return allocation?.targets.filter(target => target.status === 'active' && target.replaced_by_target_id == null) ?? [];
}

/** Resolve a representative recipient in order-item/target display order, never from payer fields. */
export function resolveEffectiveRecipient(
  order: RecipientOrder | null | undefined,
  postalDeliveries: readonly PostalDelivery[] = [],
  targetId?: number,
): EffectiveRecipient | null {
  const today = dayjs().format('YYYY-MM-DD');
  for (const item of order?.items ?? []) {
    for (const target of effectiveTargets(item)) {
      if (targetId != null && target.id !== targetId) continue;
      // /postal/deliveries already excludes archives; the date bounds exclude truncated/future ledger segments.
      // Never match by name alone, or select a record linked to a different target/order.
      const delivery = isPostalTarget(item, target) ? postalDeliveries.filter(row => (
        row.fulfillment_target_id === target.id && row.order_id === order?.id &&
        (row.order_item_id == null || row.order_item_id === item.id) && row.copies > 0 &&
        (row.coverage_start_date == null || row.coverage_start_date <= today) &&
        (row.coverage_end_date == null || row.coverage_end_date >= today) && row.recipient_name.trim() !== ''
      )).sort((a, b) => (
        (b.coverage_start_date ?? '').localeCompare(a.coverage_start_date ?? '') || b.id - a.id
      ))[0] : undefined;
      const recipient = delivery ?? target.effective_recipient ?? target;
      if (!recipient.recipient_name.trim()) continue;
      return {
        recipient_name: recipient.recipient_name,
        recipient_phone: recipient.recipient_phone,
        recipient_address: recipient.recipient_address,
        recipient_postal_code: recipient.recipient_postal_code,
        order_item_id: item.id,
        fulfillment_target_id: target.id,
        postal_delivery_id: delivery?.id ?? null,
      };
    }
  }
  return null;
}
