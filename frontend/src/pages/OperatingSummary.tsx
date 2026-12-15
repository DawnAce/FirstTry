import { useQuery } from '@tanstack/react-query';
import { Alert, Button, Col, Flex, Row, Skeleton, Typography } from 'antd';
import { Link, useNavigate } from 'react-router-dom';
import { getApiErrorMessage } from '../api/errorMessage';
import { appQueryKeys } from '../api/invalidation';
import { getOperatingHome } from '../api/operations';
import { MetricCard } from '../components/UiPrimitives';
import { formatMoney } from '../utils/displayDictionary';

export default function OperatingSummary() {
  const navigate = useNavigate();
  const query = useQuery({
    queryKey: [...appQueryKeys.operations, 'home'],
    queryFn: getOperatingHome,
  });
  if (query.isError) return <Alert style={{ marginTop: 'var(--space-section)' }} showIcon type="error"
    title="经营摘要加载失败" description={getApiErrorMessage(query.error, '请稍后重试')}
    action={<Button onClick={() => void query.refetch()} loading={query.isFetching}>重试</Button>} />;
  if (!query.data) return <div role="status" aria-label="正在读取经营摘要"><Skeleton active /></div>;

  const { issue, as_of, pending_shipping, finance, freight_drafts, freight_pending, freight_month } = query.data;
  const financeUrl = '/finance?tab=overview';
  const freightUrl = '/finance?tab=zto-billing' + (freight_month ? '&month=' + freight_month : '');
  return <section aria-label="经营摘要" style={{ overflowWrap: 'anywhere' }}>
    <div className="business-section-heading" style={{ flexWrap: 'wrap', gap: 8 }}>
      <div>
        <h2>经营摘要</h2>
        <p>截至 {as_of}{issue && ` · 最近出刊第${issue.issue_number}期（${issue.publish_date}）`}</p>
      </div>
      <Flex wrap gap="small">
        {issue && <Link to={`/operations?issue_id=${issue.issue_id}`}>本期分析</Link>}
        <Link to="/operations">成本及经营分析</Link>
      </Flex>
    </div>
    {issue ? <Row gutter={[12, 12]}>
      <Col xs={24} sm={12} lg={6}>
        <MetricCard label="本期实印" value={issue.printed ?? '待登记'} suffix={issue.printed != null && '份'}
          note={`报数 ${issue.reported} 份`} onClick={() => navigate(`/circulation/${issue.issue_id}`)} />
      </Col>
      <Col xs={24} sm={12} lg={6}>
        <MetricCard label="付费发行" value={issue.paid} suffix="份" tone="success"
          note={`免费发行 ${issue.free} 份 · 待核对 ${issue.pending} 份`}
          onClick={() => navigate(`/circulation/${issue.issue_id}?tab=destinations`)} />
      </Col>
      <Col xs={24} sm={12} lg={6}>
        <MetricCard label="本期库存余额" value={issue.office_balance + issue.zto_balance} suffix="份"
          note={`报社 ${issue.office_balance} · 中通 ${issue.zto_balance}${issue.missing_openings ? ' · 期初待核' : ''}`}
          noteTone={issue.missing_openings ? 'warning' : undefined}
          onClick={() => navigate(`/circulation/${issue.issue_id}?tab=inventory`)} />
      </Col>
      <Col xs={24} sm={12} lg={6}>
        <MetricCard label="本期中通待发货" value={pending_shipping} suffix="份" tone="warning"
          note={`已寄 ${issue.zto_shipped} 份 · 待合寄 ${issue.deferred} 份`}
          onClick={() => navigate(`/logistics/issues/${issue.issue_id}?section=actual`)} />
      </Col>
    </Row> : <Typography.Text type="secondary">截至今日暂无已出刊的确认期次</Typography.Text>}
    <Row gutter={[12, 12]} style={{ marginTop: 12 }}>
      <Col xs={24} sm={12} lg={6}>
        <MetricCard label="累计待收款" value={formatMoney(finance.outstanding_receivable)}
          note={`应收 ${formatMoney(finance.receivable)}`} onClick={() => navigate(financeUrl + '&task=receivable')} />
      </Col>
      <Col xs={24} sm={12} lg={6}>
        <MetricCard label="累计待付款" value={formatMoney(finance.outstanding_payable)} tone="warning"
          note={`应付 ${formatMoney(finance.payable)}`} onClick={() => navigate(financeUrl + '&task=payable')} />
      </Col>
      <Col xs={24} sm={12} lg={6}>
        <MetricCard label="累计待开票" value={formatMoney(finance.invoice)}
          note={`待收票 ${formatMoney(finance.receive_invoice)}`} onClick={() => navigate(financeUrl + '&task=invoice')} />
      </Col>
      <Col xs={24} sm={12} lg={6}>
        <MetricCard label="中通异常费用待核实" value={freight_pending} suffix="条" tone={freight_pending ? 'warning' : 'success'}
          note={`待月结 ${freight_drafts} 个月${freight_month ? ' · ' + freight_month : ''}`}
          onClick={() => navigate(freightUrl)} />
      </Col>
    </Row>
  </section>;
}
