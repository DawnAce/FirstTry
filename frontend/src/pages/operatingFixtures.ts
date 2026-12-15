import type { CirculationIssue, OperatingHome, OperatingReport, OperatingTotals } from '../api/operations';

export const operatingIssue: CirculationIssue = {
  issue_id: 12, issue_number: 9001, publish_date: '2026-12-14',
  demand: 1190, reported: 1200, printed: 1200, planned: 1170, delivered: 1160, settlement: 700,
  paid: 1100, free: 60, internal: 0, inventory: 30, makeup: 0, pending: 0, excluded: 0,
  retail_delivered: 1000, retail_returns: 300, retail_sales: 700, return_rate: 30,
  unaccounted: 10, missing_prints: 0, missing_deliveries: 0, unsettled_rows: 0, channel_alerts: 0,
  office_balance: 20, zto_balance: 10, inventory_used: 0, missing_openings: 1,
  zto_planned: 170, zto_shipped: 160, pending_shipping: 10, stopped: 0, deferred: 4,
  postal_expected: 0, postal_delivered: null,
  scenes: [
    { scene: 'retail', label: '报零发行', group: '付费发行', quantity: 1000 },
    { scene: 'subscription', label: '个人订阅', group: '付费发行', quantity: 100 },
    { scene: 'gift', label: '客情赠阅', group: '免费发行', quantity: 60 },
    { scene: 'inventory', label: '库房留存', group: '库存留存', quantity: 30 },
  ],
};

export const emptyFinance: OperatingTotals = {
  total: 0, order_count: 0, order_receivable: '0', channel_receivable: '0',
  receivable: '0', payable: '0', outstanding_receivable: '0', outstanding_payable: '0',
  collected: '0', refunded: '0', net_collected: '0', paid: '0', invoice: '0', receive_invoice: '0',
  reversal: '0', carry: '0', return_amount: '0', shipping_fee_net: '0', review_count: 0, entity_pending_count: 0,
};

export const sales: OperatingTotals = {
  ...emptyFinance, total: 1, channel_receivable: '2450', receivable: '2450', outstanding_receivable: '450',
  collected: '2000', net_collected: '2000', invoice: '2450',
};

export const freight: OperatingTotals = {
  ...emptyFinance, total: 2, payable: '126.50', outstanding_payable: '86.50', paid: '40', receive_invoice: '126.50',
};

export const operatingTotals: OperatingTotals = {
  ...sales, total: 3, payable: freight.payable, outstanding_payable: freight.outstanding_payable,
  paid: freight.paid, receive_invoice: freight.receive_invoice,
};

export const operatingHome: OperatingHome = {
  as_of: '2026-12-15', issue: operatingIssue, finance: operatingTotals, pending_shipping: 10,
  freight_pending: 3, freight_drafts: 1, freight_month: '2026-11',
};

export const operatingReport: OperatingReport = {
  date_from: '2026-12-01', date_to: '2026-12-31', issue_id: null, issue_number: null,
  circulation: { draft_count: 1, totals: operatingIssue, issues: [operatingIssue], scenes: operatingIssue.scenes },
  finance: {
    summary: operatingTotals, monthly: [], unallocated: emptyFinance,
    groups: [
      { ...sales, channel: 'retail', channel_label: '北京报零', entity_code: 'media' },
      { ...freight, channel: 'zto', channel_label: '中通', entity_code: 'press' },
    ],
  },
  cost: {
    verified_amount: '126.50', zto_amount: '126.50', cbj_amount: '87.00', bs_amount: '24.50', mixed_amount: '15.00',
    guangzhou_amount: null, shared_amount: null, shared_count: 0, pending_lines: 0,
    matched_copies: 24, matched_amount: '111.50', freight_per_copy: '4.6458',
    missing: ['印刷费待补充，完整单份发行成本暂缺'],
    sources: [
      { kind: 'zto', period: '2026-12', status: 'confirmed', amount: '126.50', shared_amount: null,
        shared_count: 0, pending_lines: 0, settlement_ids: [81, 82] },
    ],
  },
};
