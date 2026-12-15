import { useQuery } from '@tanstack/react-query';
import { Alert, Button, Col, Row } from 'antd';
import { CalendarOutlined, ClockCircleOutlined, MailOutlined } from '@ant-design/icons';
import { useNavigate } from 'react-router-dom';
import dayjs from 'dayjs';
import { getApiErrorMessage } from '../api/errorMessage';
import { appQueryKeys } from '../api/invalidation';
import { getPostalRenewalSummary } from '../api/postal';
import { listSubscriptionReminders } from '../api/subscriptionReminders';
import type { ReminderSummary } from '../api/subscriptionReminders';
import { MetricCard } from './UiPrimitives';

export function SubscriptionAlerts({ summary, asOf, onWindow, loading }: {
  summary?: ReminderSummary;
  asOf?: string;
  onWindow: (window: '0-30' | 'all') => void;
  loading: boolean;
}) {
  const month = dayjs(asOf).add(1, 'month').format('YYYY-MM');
  const navigate = useNavigate();
  const postal = useQuery({
    queryKey: ['postalRenewals', 'summary', month],
    queryFn: async () => (await getPostalRenewalSummary(month)).data,
  });
  return (
    <Row gutter={[16, 12]}>
      <Col xs={24} sm={12} lg={8}>
        <MetricCard label="30 天内到期 · 待跟进" icon={<ClockCircleOutlined />} tone="warning"
          loading={loading} value={summary?.outstanding_30 ?? '—'} suffix="条"
          note="含今天，优先联系" onClick={() => onWindow('0-30')} />
      </Col>
      <Col xs={24} sm={12} lg={8}>
        <MetricCard label="60 天内到期 · 待跟进" icon={<CalendarOutlined />}
          loading={loading} value={summary?.outstanding_60 ?? '—'} suffix="条"
          note="含 30 天内到期的订阅" onClick={() => onWindow('all')} />
      </Col>
      <Col xs={24} sm={24} lg={8}>
        {postal.isError ? (
          <Alert type="error" showIcon title="邮局待续投查询失败" description={getApiErrorMessage(postal.error, '请重试')}
            action={<Button onClick={() => void postal.refetch()}>重试</Button>} />
        ) : (
          <MetricCard label={`邮局待续投 · ${month}`} icon={<MailOutlined />} tone="purple"
            loading={postal.isLoading} value={postal.data?.pending_detail_count ?? '—'} suffix="条"
            note={postal.data && `待生成 ${postal.data.pending_copies} 份 · 另有 ${postal.data.needs_link_count} 条待核对`}
            onClick={() => navigate(`/post-delivery/renewals?target_month=${month}`)} />
        )}
      </Col>
    </Row>
  );
}

export function HomeSubscriptionAlerts() {
  const navigate = useNavigate();
  const summary = useQuery({
    queryKey: [...appQueryKeys.subscriptionReminders, 'home'],
    queryFn: () => listSubscriptionReminders({ limit: 1 }),
  });
  return (
    <section aria-label="订阅与投递提醒" style={{ marginTop: 'var(--space-section)' }}>
      {summary.isError && <Alert type="error" showIcon title="续订提醒查询失败"
        description={getApiErrorMessage(summary.error, '请重试')}
        action={<Button onClick={() => void summary.refetch()}>重试</Button>} />}
      <SubscriptionAlerts summary={summary.isError ? undefined : summary.data?.summary}
        asOf={summary.data?.as_of} loading={summary.isLoading}
        onWindow={(window) => navigate(`/orders/reminders?window=${window}`)} />
    </section>
  );
}
