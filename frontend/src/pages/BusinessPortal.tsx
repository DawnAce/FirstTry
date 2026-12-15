import { useMemo } from 'react';
import { Alert, Button } from 'antd';
import { Navigate, useNavigate, useParams } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import { getDashboard } from '../api/issues';
import { getWorkbenchOverview } from '../api/logisticsOverview';
import OperatingSummary from './OperatingSummary';
import { PageHeader } from '../components/UiPrimitives';
import { HomeSubscriptionAlerts } from '../components/SubscriptionAlerts';
import { getOrderPortalSummary } from '../api/orders';
import { customerQueryKeys, listCustomers } from '../api/customers';
import { listProducts, productQueryKeys } from '../api/products';
import { contractQueryKeys, listContracts } from '../api/contracts';
import { getFinanceOverview } from '../api/financeOverview';
import { appQueryKeys } from '../api/invalidation';
import { getApiErrorMessage } from '../api/errorMessage';
import { formatMoney } from '../utils/displayDictionary';
import { getCampaignSummary, getOutstandingSummary } from '../api/analytics';
import { businessCenters, type BusinessCenterKey } from '../businessPortalConfig';

type Metric = { label: string; value: string; caption: string };
type AnalysisRow = { label: string; value: string; percent: number };
type PortalData = { metrics: Metric[]; analysisTitle: string; analysis: AnalysisRow[]; guides: string[]; loading: boolean; error?: string; retry?: () => void };

const loadingMetrics = (labels: string[]): Metric[] => labels.map((label) => ({ label, value: '…', caption: '正在读取' }));
const ratio = (value: number, total: number) => total > 0 ? Math.max(4, Math.round(value / total * 100)) : 0;
const money = (value: string | number | undefined) => {
  const amount = Number(value ?? 0);
  if (!Number.isFinite(amount)) return '—';
  return amount >= 10000 ? `¥${(amount / 10000).toFixed(1)}万` : `¥${amount.toLocaleString('zh-CN')}`;
};

function distribution<T>(rows: T[], getLabel: (row: T) => string): AnalysisRow[] {
  const counts = new Map<string, number>();
  rows.forEach((row) => {
    const label = getLabel(row);
    counts.set(label, (counts.get(label) ?? 0) + 1);
  });
  return [...counts.entries()]
    .sort((a, b) => b[1] - a[1])
    .slice(0, 4)
    .map(([label, count]) => ({ label, value: `${count} 条`, percent: ratio(count, rows.length) }));
}

function useCenterPortalData(key?: BusinessCenterKey): PortalData {
  const planning = useQuery({ queryKey: ['dashboard'], queryFn: async () => (await getDashboard()).data, enabled: key === 'planning' });
  const fulfilment = useQuery({ queryKey: ['logistics-overview', 'workbench'], queryFn: async () => (await getWorkbenchOverview()).data, enabled: key === 'fulfilment' });
  const orders = useQuery({ queryKey: ['orders', 'portal-summary'], queryFn: async () => (await getOrderPortalSummary()).data, enabled: key === 'commerce' });
  const customers = useQuery({ queryKey: customerQueryKeys.list({ page: 1, page_size: 1 }), queryFn: async () => (await listCustomers({ page: 1, page_size: 1 })).data, enabled: key === 'commerce' });
  const products = useQuery({ queryKey: productQueryKeys.list({ active: true }), queryFn: async () => (await listProducts({ active: true })).data, enabled: key === 'commerce' });
  const contracts = useQuery({ queryKey: contractQueryKeys.list(), queryFn: async () => (await listContracts()).data, enabled: key === 'finance' });
  const finance = useQuery({
    queryKey: [...appQueryKeys.financeOverview, 'portal'],
    queryFn: async () => (await getFinanceOverview({ page: 1, page_size: 1 })).data.summary,
    enabled: key === 'finance',
  });
  const { refetch: refreshFinance, error: financeError } = finance;
  const { refetch: refreshContracts, error: contractError } = contracts;
  const campaigns = useQuery({ queryKey: ['analytics', 'campaigns', {}], queryFn: async () => (await getCampaignSummary()).data, enabled: key === 'analytics' });
  const outstanding = useQuery({ queryKey: ['analytics', 'outstanding'], queryFn: async () => (await getOutstandingSummary()).data, enabled: key === 'analytics' });

  const { refetch: refreshCampaigns, error: campaignError } = campaigns;
  const { refetch: refreshOutstanding, error: outstandingError } = outstanding;
  return useMemo(() => {
    if (key === 'planning') {
      const data = planning.data;
      if (!data) return { metrics: loadingMetrics(['已创建报数', '待确认报数', '本周印数', '下期出版']), analysisTitle: '近期印数趋势', analysis: [], guides: ['正在读取发行计划数据'], loading: planning.isLoading };
      const recent = [...data.recent_issues].slice(0, 4).reverse();
      const max = Math.max(...recent.map((item) => item.print_total ?? 0), 1);
      return {
        metrics: [
          { label: '已创建报数', value: `${data.stats.total} 期`, caption: '全部期数' },
          { label: '待确认报数', value: `${data.stats.draft} 期`, caption: data.stats.draft ? '需要处理' : '当前已清零' },
          { label: '本周印数', value: `${data.weekly_stats.this_week_total.toLocaleString()} 份`, caption: `较上周 ${data.weekly_stats.week_change >= 0 ? '+' : ''}${data.weekly_stats.week_change.toLocaleString()}` },
          { label: '下期出版', value: data.next_issue?.publish_date ?? '—', caption: data.next_issue ? `第 ${data.next_issue.issue_number} 期` : '暂无排期' },
        ],
        analysisTitle: '近期印数趋势',
        analysis: recent.map((item) => ({ label: `第${item.issue_number}期`, value: `${(item.print_total ?? 0).toLocaleString()} 份`, percent: ratio(item.print_total ?? 0, max) })),
        guides: [data.stats.draft ? `确认 ${data.stats.draft} 期待处理报数` : '当前没有待确认报数', data.next_issue ? `准备第 ${data.next_issue.issue_number} 期报数` : '检查后续刊期安排', '刊期变化后及时同步印数计划'],
        loading: false,
      };
    }

    if (key === 'fulfilment') {
      const data = fulfilment.data;
      if (!data) return { metrics: loadingMetrics(['已到出版日期期数', '已上传', '待处理', '异常']), analysisTitle: '履约状态分布', analysis: [], guides: ['正在读取履约数据'], loading: fulfilment.isLoading };
      const kpi = data.kpi;
      const reminders = data.extras?.reminders;
      return {
        metrics: [
          { label: '已到出版日期期数', value: `${kpi.total} 期`, caption: data.year ? `${data.year} 年` : '全部年份' },
          { label: '已上传', value: `${kpi.uploaded} 期`, caption: '快递明细已完成' },
          { label: '待处理', value: `${kpi.pending + kpi.uncreated} 期`, caption: '待上传或未建期' },
          { label: '异常', value: `${kpi.exception} 期`, caption: kpi.exception ? '需要核对' : '当前正常' },
        ],
        analysisTitle: '履约状态分布',
        analysis: [
          { label: '已上传', value: `${kpi.uploaded} 期`, percent: ratio(kpi.uploaded, kpi.total) },
          { label: '待上传', value: `${kpi.pending} 期`, percent: ratio(kpi.pending, kpi.total) },
          { label: '未创建', value: `${kpi.uncreated} 期`, percent: ratio(kpi.uncreated, kpi.total) },
          { label: '异常', value: `${kpi.exception} 期`, percent: ratio(kpi.exception, kpi.total) },
        ],
        guides: [`处理 ${reminders?.no_shipping_count ?? 0} 期未上传明细`, `核对 ${reminders?.delta_diff_count ?? 0} 期报数差异`, `确认 ${reminders?.draft_unconfirmed_count ?? 0} 期草稿`],
        loading: false,
      };
    }

    if (key === 'commerce') {
      const loading = orders.isLoading || customers.isLoading || products.isLoading;
      const channels = orders.data?.channels ?? [];
      return {
        metrics: orders.data ? [
          { label: '订单总数', value: `${orders.data.total} 单`, caption: '当前筛选口径' },
          { label: '客户总数', value: customers.data ? `${customers.data.total} 位` : '—', caption: '当前在订客户' },
          { label: '在售商品', value: products.data ? `${products.data.length} 个` : '—', caption: '有效商品' },
          { label: '待确认订单', value: `${orders.data.pending_confirmation} 单`, caption: orders.data.pending_confirmation ? '需要处理' : '当前已清零' },
        ] : loadingMetrics(['订单总数', '客户总数', '在售商品', '待确认订单']),
        analysisTitle: '近期订单渠道分布',
        analysis: channels.map((row) => ({ label: row.label, value: `${row.count} 条`, percent: ratio(row.count, orders.data?.total ?? 0) })),
        guides: [orders.data?.pending_confirmation ? `审核 ${orders.data.pending_confirmation} 笔待确认订单` : '当前没有待确认订单', '定期检查商品价格和有效状态', '维护客户收件信息，避免履约退回'],
        loading,
      };
    }

    if (key === 'finance') {
      const rows = contracts.data ?? [];
      const active = rows.filter((item) => item.status === 'active');
      const loading = contracts.isLoading || finance.isLoading;
      const balances = finance.data;
      const error = financeError || contractError;
      return {
        error: error ? getApiErrorMessage(error, '合同与财务数据加载失败') : undefined,
        retry: () => { void refreshFinance(); void refreshContracts(); },
        metrics: contracts.data && balances ? [
          { label: '执行中合同', value: `${active.length} 份`, caption: `共 ${rows.length} 份合同` },
          { label: '待收款', value: formatMoney(balances.outstanding_receivable), caption: `净收 ${formatMoney(balances.net_collected)}` },
          { label: '待付款', value: formatMoney(balances.outstanding_payable), caption: `已付 ${formatMoney(balances.paid)}` },
          { label: '待开票', value: formatMoney(balances.invoice), caption: `需冲红 ${formatMoney(balances.reversal)}` },
        ] : loadingMetrics(['执行中合同', '待收款', '待付款', '待开票']),
        analysisTitle: '合同状态分布',
        analysis: distribution(rows, (row) => ({ active: '执行中', expired: '已到期', archived: '已归档', void: '已作废' })[row.status]),
        guides: balances ? [`跟进 ${active.filter((item) => item.is_expiring).length} 份即将到期合同`,
          `核对 ${balances.review_count} 笔账款，其中主体待确认 ${balances.entity_pending_count} 笔`,
          `应付业务待收票 ${formatMoney(balances.receive_invoice)}`] : ['正在读取财务数据'],
        loading,
      };
    }

    const error = campaignError || outstandingError;
    const rows = campaigns.data?.rows ?? [];
    const maxPaid = Math.max(...rows.map((row) => Number(row.total_paid)), 1);
    return {
      error: error ? getApiErrorMessage(error, '活动统计加载失败') : undefined,
      retry: () => { void refreshCampaigns(); void refreshOutstanding(); },
      metrics: campaigns.data ? [
        { label: '营销活动', value: `${campaigns.data.total_campaigns} 个`, caption: '当前统计范围' },
        { label: '活动订单', value: `${campaigns.data.grand_total_orders} 单`, caption: '汇总订单' },
        { label: '活动实付', value: money(campaigns.data.grand_total_paid), caption: '累计实收' },
        { label: '未收金额', value: outstanding.data ? money(outstanding.data.total_outstanding) : '—', caption: outstanding.data ? `${outstanding.data.unpaid_orders} 笔订单` : '正在读取' },
      ] : loadingMetrics(['营销活动', '活动订单', '活动实付', '未收金额']),
      analysisTitle: '活动实付金额排行',
      analysis: [...rows].sort((a, b) => Number(b.total_paid) - Number(a.total_paid)).slice(0, 4).map((row) => ({ label: row.campaign || '未命名活动', value: money(row.total_paid), percent: ratio(Number(row.total_paid), maxPaid) })),
      guides: [outstanding.data?.unpaid_orders ? `关注 ${outstanding.data.unpaid_orders} 笔未结清订单` : '当前没有未结清订单', '对比活动实付与标价差异', '结合期数发行量评估活动效果'],
      loading: campaigns.isLoading || outstanding.isLoading,
    };
  }, [campaignError, outstandingError, refreshCampaigns, refreshOutstanding, campaigns.data, campaigns.isLoading, contracts.data, contracts.isLoading, customers.data, customers.isLoading, finance.data, finance.isLoading, financeError, contractError, refreshContracts, refreshFinance, fulfilment.data, fulfilment.isLoading, key, orders.data, orders.isLoading, outstanding.data, outstanding.isLoading, planning.data, planning.isLoading, products.data, products.isLoading]);
}

export function BusinessHome() {
  const navigate = useNavigate();

  return (
    <div className="business-home">
      <PageHeader title="业务首页" actions={<Button onClick={() => navigate('/circulation')}>本期发行工作台</Button>} />
      <OperatingSummary />
      <HomeSubscriptionAlerts />
      <div className="business-section-heading"><h2>业务中心</h2></div>
      <div className="business-center-grid">
        {businessCenters.map((center) => (
          <button className={`business-center-card ${center.key === 'fulfilment' ? 'is-featured' : ''}`} key={center.key} onClick={() => navigate(center.path)}>
            {center.key === 'fulfilment' && <span className="business-card-tag">履约主链路</span>}
            <span className="business-center-head"><span className="business-center-icon" style={{ background: center.color }}>{center.icon}</span><span><b>{center.title}</b><small>{center.modules.length} 个业务模块</small></span></span>
            <span className="business-center-description">{center.description}</span>
            <span className="business-center-modules">{center.modules.map((module) => module.title).join('　·　')}</span>
            <span className="business-center-enter">进入业务中心 →</span>
          </button>
        ))}
      </div>

      <section className="business-panel" style={{ marginTop: 'var(--space-section)' }}>
        <h3>常用入口</h3>
        <div className="business-quick-links">
          <button onClick={() => navigate('/orders/reminders')}>续订提醒</button>
          <button onClick={() => navigate('/orders')}>订单查询</button>
          <button onClick={() => navigate('/post-delivery/deliveries')}>投递明细</button>
          <button onClick={() => navigate('/post-delivery/tickets')}>邮局工单</button>
          <button onClick={() => navigate('/finance?tab=overview')}>财务管理</button>
        </div>
      </section>
    </div>
  );
}

export function BusinessCenterPortal() {
  const navigate = useNavigate();
  const { centerKey } = useParams<{ centerKey: string }>();
  const center = businessCenters.find((item) => item.key === centerKey);
  const data = useCenterPortalData(center?.key);
  if (!center) return <Navigate to="/" replace />;

  return (
    <div className="business-portal-page">
      <header className="business-page-heading"><h1>{center.title}</h1><p>{center.description}</p><span>左侧仅显示当前大类下的功能</span></header>
      {data.error ? <Alert type="error" showIcon title={data.error}
        action={<Button onClick={data.retry}>重试</Button>} /> : <>
      <div className="business-metric-grid">
        {data.metrics.map((metric) => <section className="business-metric" key={metric.label}><span>{metric.label}</span><b>{metric.value}</b><small>{metric.caption}</small></section>)}
      </div>
      <div className="business-overview-grid">
        <section className="business-panel"><div className="business-panel-heading"><h3>{data.analysisTitle}</h3>{data.loading && <span>读取中</span>}</div><div className="business-analysis-list">{data.analysis.length ? data.analysis.map((row) => <div className="business-analysis-row" key={row.label}><span>{row.label}</span><i><i style={{ width: `${row.percent}%` }} /></i><b>{row.value}</b></div>) : <div className="business-empty">暂无可分析数据</div>}</div></section>
        <section className="business-panel"><div className="business-panel-heading"><h3>{center.key === 'analytics' ? '经营提示' : '工作指引'}</h3><span>当前</span></div>{data.guides.map((guide) => <div className="business-guide" key={guide}><i />{guide}</div>)}</section>
      </div>
      </>}
      {center.key === 'fulfilment' && <div className="business-flow"><div><b>订单生效</b><small>订单管理</small></div><span>→</span><div><b>履约分流</b><small>按订单渠道</small></div><span>→</span><div><b>邮局管理 / 快递管理</b><small>两个同级履约模块</small></div><span>→</span><div><b>投递完成</b><small>跟踪与异常处理</small></div></div>}
      <div className="business-section-heading"><div><h2>{center.key === 'fulfilment' ? '履约模块' : '功能模块'}</h2><p>选择具体功能开始工作</p></div></div>
      <div className="business-module-grid">
        {center.modules.map((module) => <button className="business-module-card" key={module.key} onClick={() => navigate(module.path)}><span>{module.icon}</span><div><b>{module.title}</b><p>{module.description}</p>{module.detail && <small>{module.detail}</small>}</div><i>›</i></button>)}
      </div>
    </div>
  );
}
