import type { QueryClient, QueryKey } from '@tanstack/react-query';
import { demandKeys } from './channelDemands';
import { customerQueryKeys } from './customers';
import { channelReturnQueryKeys, invoiceQueryKeys, settlementQueryKeys } from './finance';
import { orderQueryKeys } from './orders';
import { sourceQueryKeys } from './orderSources';

export const taskKeys = {
  owner: (username: string) => ['personal-tasks', username] as const,
  lists: (username: string) => [...taskKeys.owner(username), 'list'] as const,
  summary: (username: string) => [...taskKeys.owner(username), 'summary'] as const,
};

const reportPrefix = ['report'] as const;
const reportSourcesPrefix = ['reportSources'] as const;
const issuePrefix = ['issue'] as const;
const issuesPrefix = ['issues'] as const;
const shippingPrefix = ['shipping'] as const;
const shippingDetailsPrefix = ['shippingDetails'] as const;
const shippingDetailsAllPrefix = ['shippingDetailsAll'] as const;
const shippingFulfillmentPrefix = ['shippingFulfillment'] as const;
const waybillImportPrefix = ['waybillImportDraft'] as const;
const logisticsOverview = ['logistics-overview'] as const;
const circulationPrefix = ['circulation'] as const;
const operationLogs = ['operationLogs'] as const;
const recentOperations = [...operationLogs, 'recent-workbench'] as const;

export const appQueryKeys = {
  orders: orderQueryKeys,
  invoices: invoiceQueryKeys,
  settlements: settlementQueryKeys,
  financeOverview: ['finance-overview'] as const,
  operations: ['operations'] as const,
  channelBilling: ['channel-billing'] as const,
  ztoBilling: ['zto-billing'] as const,
  channelDemands: demandKeys,
  orderPortal: ['orders', 'portal-summary'] as const,
  orderCoverage: ['order-coverage'] as const,
  subscriptionReminders: ['orders', 'subscription-reminders'] as const,
  orderSyncPreview: (orderId: number) => [...orderQueryKeys.detail(orderId), 'sync-preview'] as const,
  postalDeliveries: ['postalDeliveries'] as const,
  postalDelivery: ['postalDelivery'] as const,
  postalTickets: ['postalTickets'] as const,
  postalAddressChanges: ['postalAddrChanges'] as const,
  postalAddressDetail: ['postalAddrDetail'] as const,
  report: (issueId: number) => [...reportPrefix, issueId] as const,
  reportSources: (issueId: number) => [...reportSourcesPrefix, issueId] as const,
  issue: (issueId: number) => [...issuePrefix, issueId] as const,
  issues: issuesPrefix,
  circulation: (issueId: number) => [...circulationPrefix, issueId] as const,
  reportHistory: [...issuesPrefix, 'history'] as const,
  dashboard: ['dashboard'] as const,
  shipping: (issueId: number) => [...shippingPrefix, issueId] as const,
  shippingDetails: (issueId: number) => [...shippingDetailsPrefix, issueId] as const,
  // This key is indexed by the public issue number, NOT the database issue ID.
  shippingDetailsAll: (issueNumber: number) => [...shippingDetailsAllPrefix, issueNumber] as const,
  shippingFulfillment: (issueId: number) => [...shippingFulfillmentPrefix, issueId] as const,
  waybillImportDraft: (issueId: number) => [...waybillImportPrefix, issueId] as const,
  logisticsOverview,
  logisticsOverviewWorkbench: [...logisticsOverview, 'workbench'] as const,
  logisticsOverviewPeriods: [...logisticsOverview, 'periods'] as const,
};

type OrderScope = { orderId?: number };
type IssueScope = { issueId?: number };

async function invalidate(qc: QueryClient, keys: readonly QueryKey[]): Promise<void> {
  await Promise.all(keys.map(queryKey => qc.invalidateQueries({ queryKey })));
}

const circulationKeys = [circulationPrefix, appQueryKeys.channelBilling, appQueryKeys.ztoBilling, appQueryKeys.operations];

export function invalidateTasks(qc: QueryClient, username: string): Promise<void> {
  return invalidate(qc, [taskKeys.owner(username), operationLogs]);
}

export function invalidateCirculationQueries(qc: QueryClient): Promise<void> {
  return invalidate(qc, circulationKeys);
}

export function invalidateSettlementDomain(qc: QueryClient): Promise<void> {
  return invalidate(qc, [
    settlementQueryKeys.all, ...circulationKeys, channelReturnQueryKeys.all, appQueryKeys.financeOverview,
  ]);
}

export function invalidateZtoBillingDomain(qc: QueryClient): Promise<void> {
  return invalidate(qc, [
    appQueryKeys.ztoBilling, settlementQueryKeys.all, appQueryKeys.financeOverview, appQueryKeys.operations, operationLogs,
  ]);
}

export function invalidateChannelReturns(qc: QueryClient): Promise<void> {
  return invalidate(qc, [channelReturnQueryKeys.all, appQueryKeys.financeOverview, appQueryKeys.operations]);
}

export function invalidatePostalFinance(qc: QueryClient): Promise<void> {
  return invalidate(qc, [['postalFinance']]);
}

function issueKeys(issueId: number | undefined, ...prefixes: readonly QueryKey[]): QueryKey[] {
  // Existing routes such as ShippingPreview still use string URL params for their keys.
  // Keep the new public factories numeric while refreshing both representations during migration.
  return prefixes.flatMap(prefix => issueId == null ? [prefix] : [[...prefix, issueId], [...prefix, String(issueId)]]);
}

function orders(orderId?: number, analyticsKey: QueryKey = ['analytics', 'outstanding']): QueryKey[] {
  return [
    ...(orderId == null ? [orderQueryKeys.all] : [orderQueryKeys.lists(), orderQueryKeys.detail(orderId), appQueryKeys.orderPortal, appQueryKeys.subscriptionReminders]),
    appQueryKeys.orderCoverage, ...circulationKeys, appQueryKeys.financeOverview, analyticsKey,
  ];
}

const postalKeys: readonly QueryKey[] = [
  appQueryKeys.postalDeliveries, ['postal-deliveries'], appQueryKeys.postalDelivery,
  appQueryKeys.postalTickets, appQueryKeys.postalAddressChanges, appQueryKeys.postalAddressDetail,
  ['postalRenewals'], ['postalReaderLookup'], ['postalMakeups'], ['postalComplaints'],
  ['postalComplaintDetail'], ['postalComplaintMakeups'], ['postalFollowUps'], ['postalFollowDetail'],
];

function logistics(issueId?: number): QueryKey[] {
  return [
    appQueryKeys.logisticsOverview, operationLogs,
    ...issueKeys(issueId, shippingPrefix, shippingDetailsPrefix, shippingFulfillmentPrefix, waybillImportPrefix),
    // These are keyed by issueNumber, which cannot be derived from an issueId.
    shippingDetailsAllPrefix, ['issueGap'], ['issueRecon'], ['shippingDeferrals'], ['shippingCompanies'],
  ];
}

function reports(issueId?: number): QueryKey[] {
  return [
    ...issueKeys(issueId, reportPrefix, reportSourcesPrefix, issuePrefix),
    appQueryKeys.issues, // includes report history and all paginated issue lists
    appQueryKeys.dashboard,
  ];
}

export function invalidateOrderDomain(qc: QueryClient, opts: OrderScope & {
  includeFinance?: boolean;
  includePostal?: boolean;
  includeLogistics?: boolean;
} = {}): Promise<void> {
  return invalidate(qc, [
    ...orders(opts.orderId, ['analytics']), customerQueryKeys.all, sourceQueryKeys.all, ['globalSearch'],
    ...(opts.includeFinance ? [invoiceQueryKeys.all] : []),
    ...(opts.includePostal ? postalKeys : []),
    ...(opts.includeLogistics ? [...logistics(), reportPrefix] : [recentOperations]),
  ]);
}

// The orders prefix covers the specified order as well; do not refetch the same active detail twice.
export const invalidateInvoiceDomain: (qc: QueryClient, opts?: OrderScope) => Promise<void> = qc =>
  invalidate(qc, [invoiceQueryKeys.all, ...orders(), recentOperations]);

export function invalidateLogisticsSyncDomain(qc: QueryClient, { orderId, issueId }: OrderScope & IssueScope = {}): Promise<void> {
  return invalidate(qc, [...orders(orderId), ...logistics(issueId), ...issueKeys(issueId, reportPrefix)]);
}

export function invalidatePostalChangeDomain(qc: QueryClient, { orderId }: OrderScope = {}): Promise<void> {
  return invalidate(qc, [...postalKeys, ...orders(orderId), customerQueryKeys.all, sourceQueryKeys.all]);
}

export function invalidateReportDomain(qc: QueryClient, { issueId }: IssueScope = {}): Promise<void> {
  return invalidate(qc, [...reports(issueId), demandKeys.all, ...logistics(issueId), ...circulationKeys]);
}

export function invalidateChannelDemandDomain(
  qc: QueryClient,
  { issueId }: IssueScope & { demandId?: number } = {},
): Promise<void> {
  // Invalidate all demand versions/traces; applying or revising one demand can change another demand's trace.
  return invalidateReportDomain(qc, { issueId });
}
