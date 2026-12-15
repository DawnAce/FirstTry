import type {
  BillingType,
  DeliveryMethod,
  FulfillmentType,
  OrderCommercialStatus,
  OrderEntryMethod,
  OrderEventType,
  OrderItemStatus,
  OrderPaymentMethod,
  OrderStatus,
  Publication,
  SubscriptionTerm,
  TargetStatus,
} from '../api/orders';
import type { AddressAllocation, PostalAddressChange, PostalSlotStatus } from '../api/postal';
import dayjs from 'dayjs';

// =============================================================================
// Label maps (Chinese)
// =============================================================================

// 录入方式（PR-B 起列名为 entry_method，枚举收敛为 manual/excel_import/api_sync）。
// 手工录入入口固定写 manual；Excel 批量导入 / API 同步入口分别写 excel_import / api_sync。
const ENTRY_METHOD_LABELS: Record<OrderEntryMethod, string> = {
  manual: '手工录入',
  excel_import: 'Excel 导入',
  api_sync: 'API 同步',
};

export function entryMethodLabel(value: OrderEntryMethod): string {
  // 未知值原样展示（兜底），便于运维及时发现数据漂移。
  return ENTRY_METHOD_LABELS[value] ?? String(value);
}

const PAYMENT_METHOD_LABELS: Record<OrderPaymentMethod, string> = {
  wechat: '微信',
  alipay: '支付宝',
  bank_card: '银行卡',
  corporate_transfer: '对公转账',
  cash: '现金',
  offset: '冲抵',
  other: '其他',
};

export function paymentMethodLabel(value: OrderPaymentMethod | null | undefined): string {
  if (!value) return '-';
  return PAYMENT_METHOD_LABELS[value] ?? String(value);
}

const STATUS_LABELS: Record<OrderStatus, string> = {
  draft: '草稿',
  pending_confirmation: '待确认',
  active: '生效',
  void: '已作废',
};

export function statusLabel(value: OrderStatus): string {
  return STATUS_LABELS[value] ?? String(value);
}

export type BadgeStatus = 'default' | 'processing' | 'success' | 'error' | 'warning';

const STATUS_BADGE_COLORS: Record<OrderStatus, BadgeStatus> = {
  draft: 'default',
  pending_confirmation: 'processing',
  active: 'success',
  void: 'error',
};

export function statusBadgeColor(value: OrderStatus): BadgeStatus {
  return STATUS_BADGE_COLORS[value] ?? 'default';
}

const COMMERCIAL_STATUS_LABELS: Record<OrderCommercialStatus, string> = {
  pending_payment: '待付款',
  paid: '已付款',
  shipped: '已发货',
  refunded: '已退款',
  partial_refund: '部分退款',
  cancelled: '已取消',
};

export function commercialStatusLabel(
  value: OrderCommercialStatus | null | undefined,
): string {
  if (!value) return '-';
  return COMMERCIAL_STATUS_LABELS[value] ?? String(value);
}

const COMMERCIAL_STATUS_COLORS: Record<OrderCommercialStatus, string> = {
  pending_payment: 'orange',
  paid: 'blue',
  shipped: 'green',
  refunded: 'red',
  partial_refund: 'volcano',
  cancelled: 'default',
};

export function commercialStatusColor(
  value: OrderCommercialStatus | null | undefined,
): string {
  if (!value) return 'default';
  return COMMERCIAL_STATUS_COLORS[value] ?? 'default';
}

const FULFILLMENT_TYPE_LABELS: Record<FulfillmentType, string> = {
  subscription: '订阅',
  single_issue: '单期',
  gift: '赠阅',
  makeup: '补寄',
  extension: '续订',
  replacement: '换订',
};

export function fulfillmentTypeLabel(value: FulfillmentType): string {
  return FULFILLMENT_TYPE_LABELS[value] ?? String(value);
}

const BILLING_TYPE_LABELS: Record<BillingType, string> = {
  paid: '付费',
  free_gift: '免费赠阅',
  bundle_gift: '搭赠',
};

export function billingTypeLabel(value: BillingType): string {
  return BILLING_TYPE_LABELS[value] ?? String(value);
}

export function subscriptionTermLabel(value: SubscriptionTerm | null | undefined): string {
  if (value === 'half_year') return '半年';
  if (value === 'one_year') return '一年';
  if (value === 'custom') return '自定义';
  return '未设置';
}

export function deliveryMethodLabel(value: DeliveryMethod | null | undefined): string {
  if (value === 'post_office') return '邮局投递';
  if (value === 'zto_mf') return 'ZTO-MF 快递';
  return '未设置';
}

const PUBLICATION_LABELS: Record<Publication, string> = {
  cbj: '中国经营报',
  business_school: '商学院',
  other: '其他',
};

export function publicationLabel(value: Publication): string {
  return PUBLICATION_LABELS[value] ?? String(value);
}

const ORDER_ITEM_STATUS_LABELS: Record<OrderItemStatus, string> = {
  active: '有效',
  cancelled: '已取消',
};

export function orderItemStatusLabel(value: OrderItemStatus): string {
  return ORDER_ITEM_STATUS_LABELS[value] ?? String(value);
}

export const SLOT_STATUS_META = {
  normal: { label: '正常履约', tone: 'success' },
  pending_replacement: { label: '待顶替', tone: 'warning' },
  gift_kept: { label: '原读者收完', tone: 'info' },
  replaced: { label: '已换人顶替', tone: 'neutral' },
} as const satisfies Record<PostalSlotStatus, { label: string; tone: string }>;

const TARGET_STATUS_LABELS: Record<TargetStatus, string> = {
  active: '有效',
  suspended: '暂停',
  replaced: '已替换',
};

export function targetStatusLabel(value: TargetStatus): string {
  return TARGET_STATUS_LABELS[value] ?? String(value);
}

const TARGET_STATUS_COLORS: Record<TargetStatus, string> = {
  active: 'green',
  suspended: 'orange',
  replaced: 'default',
};

export function targetStatusColor(value: TargetStatus): string {
  return TARGET_STATUS_COLORS[value] ?? 'default';
}

const EVENT_TYPE_LABELS: Record<OrderEventType, string> = {
  created: '创建',
  imported: '导入',
  confirmed: '确认',
  modified: '修改',
  split: '拆分',
  voided: '作废',
  allocation_updated: '分配方案更新',
  target_added: '新增履约目标',
  target_replaced: '履约目标替换',
  target_suspended: '履约目标暂停',
  item_added: '新增明细',
  item_removed: '删除明细',
  item_modified: '修改明细',
  synced_to_shipping: '同步至快递',
  shipping_sync_conflict: '快递同步冲突',
  refunded: '退款',
  cancelled: '取消订单',
  payment_recorded: '记录收款',
  invoice_registered: '登记正票',
  invoice_reversed: '登记冲红',
  shipment_dispatched: '中通已寄出',
  makeup_dispatched: '库存补发已寄出',
  postal_delivery_registered: '登记邮局投递段',
  postal_complaint_created: '新增投诉工单',
  postal_complaint_handled: '处理投诉',
  postal_complaint_followed_up: '投诉回访',
  postal_address_change_created: '新增信息变更',
  postal_address_change_applied: '应用信息变更',
  postal_follow_up_created: '新增回访工单',
  postal_makeup_created: '创建投诉补发',
  postal_makeup_shipped: '投诉补发已发出',
  postal_makeup_completed: '投诉补发已完成',
  postal_makeup_cancelled: '取消投诉补发',
};

export function eventTypeLabel(value: OrderEventType): string {
  return EVENT_TYPE_LABELS[value] ?? String(value);
}

// =============================================================================
// Formatters
// =============================================================================

export function formatCoverage(
  start: string | null | undefined,
  end: string | null | undefined,
): string {
  if (!start && !end) return '-';
  return `${start ?? '-'} ~ ${end ?? '-'}`;
}

export type CoverageStatus = 'pending' | 'active' | 'expiring' | 'completed' | 'unknown';
export const EXPIRING_DAYS = 30;

export function coverageStatus(
  start: string | null | undefined,
  end: string | null | undefined,
  today = dayjs().format('YYYY-MM-DD'),
): CoverageStatus {
  if (!start && !end) return 'unknown';
  const current = dayjs(today);
  const startDate = start ? dayjs(start) : null;
  const endDate = end ? dayjs(end) : null;
  if (endDate?.isBefore(current, 'day')) return 'completed';
  if (startDate?.isAfter(current, 'day')) return 'pending';
  if (endDate && !endDate.isAfter(current.add(EXPIRING_DAYS, 'day'), 'day')) return 'expiring';
  return 'active';
}

function addressStartDate(change: Pick<PostalAddressChange, 'change_date' | 'external_order_no'>, raw: string | null) {
  if (!raw) return null;
  const digits = raw.replace(/\D/g, '');
  if (digits.length === 8) return `${digits.slice(0, 4)}-${digits.slice(4, 6)}-${digits.slice(6)}`;
  const year = change.external_order_no?.match(/^(\d{4})-/)?.[1]
    ?? (change.change_date ? dayjs(change.change_date).format('YYYY') : null);
  return digits.length === 4 && year ? `${year}-${digits.slice(0, 2)}-${digits.slice(2)}` : null;
}

export function addressChangeAllocations(
  change: Pick<PostalAddressChange,
    'copy_allocations' | 'old_copies' | 'new_copies' | 'old_name' | 'old_phone' |
    'old_address' | 'new_name' | 'new_phone' | 'new_address' | 'original_start_month' |
    'effective_start_month' | 'change_date' | 'external_order_no'>,
): AddressAllocation[] {
  if (change.copy_allocations) return change.copy_allocations;
  const original = Math.max(change.old_copies ?? 0, 0);
  const moved = change.new_copies == null ? original : Math.max(change.new_copies, 0);
  const rows: AddressAllocation[] = [];
  if (moved) rows.push({
    kind: 'changed', copies: moved,
    name: change.new_name || change.old_name,
    phone: change.new_phone || change.old_phone,
    address: change.new_address || change.old_address,
    start_date: addressStartDate(change, change.effective_start_month),
  });
  const remaining = Math.max(original - moved, 0);
  if (remaining) rows.push({
    kind: 'pending', copies: remaining,
    name: change.old_name, phone: change.old_phone, address: change.old_address,
    start_date: addressStartDate(change, change.original_start_month),
  });
  return rows;
}

const currencyFormatter = new Intl.NumberFormat('zh-CN', {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});

export function formatCurrency(value: string | number | null | undefined): string {
  if (value === null || value === undefined || value === '') return '-';
  const n = typeof value === 'string' ? Number(value) : value;
  if (!Number.isFinite(n)) return '-';
  return `¥${currencyFormatter.format(n)}`;
}

// =============================================================================
// Drift helpers
// =============================================================================

export function driftLabel(value: number | null | undefined): string {
  if (value === null || value === undefined) return '-';
  if (value > 0) return `+${value}`;
  return String(value);
}

export type DriftColor = 'success' | 'warning' | 'error' | 'default';

export function driftColor(value: number | null | undefined): DriftColor {
  if (value === null || value === undefined) return 'default';
  if (value === 0) return 'success';
  if (value > 0) return 'warning';
  return 'error';
}

// =============================================================================
// Permissions (which actions are allowed for a given status)
// =============================================================================

export function canEditOrder(status: OrderStatus): boolean {
  return status === 'draft' || status === 'active';
}

export function canConfirmOrder(status: OrderStatus): boolean {
  return status === 'draft' || status === 'pending_confirmation';
}

export function canVoidOrder(status: OrderStatus): boolean {
  return status !== 'void';
}

// 删除是管理员清理入口（草稿 / 误建 / 测试遗留）：仅草稿或已作废、且未生成任何
// 发货明细（synced_count === 0）的订单可硬删。生效订单须先作废；已生成发货明细的
// 订单被后端 RESTRICT 拦下（改用作废停发）。
export function canDeleteOrder(status: OrderStatus, syncedCount: number): boolean {
  return (status === 'draft' || status === 'void') && syncedCount === 0;
}

// 退款 / 取消是「生效订单」上的商业操作；已作废订单不可退；已全额退款 / 已取消不再可退/可取消。
export function canRefundOrder(
  status: OrderStatus,
  commercialStatus: OrderCommercialStatus | null,
): boolean {
  return (
    status === 'active' &&
    commercialStatus !== 'refunded' &&
    commercialStatus !== 'cancelled'
  );
}

export function canCancelOrder(
  status: OrderStatus,
  commercialStatus: OrderCommercialStatus | null,
): boolean {
  return status === 'active' && commercialStatus !== 'cancelled';
}
