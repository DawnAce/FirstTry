import { useEffect } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useAuth } from '../contexts/AuthContext';
import { appQueryKeys, invalidateTasks, taskKeys } from '../api/invalidation';
import { taskSummary, refreshTasks } from '../api/personalTasks';
import { getOrderPortalSummary } from '../api/orders';
import { getWorkbenchOverview } from '../api/logisticsOverview';
import { listSubscriptionReminders } from '../api/subscriptionReminders';

export function useTaskSummary() {
  const { user, canMutate } = useAuth();
  const username = user?.username ?? '';
  const client = useQueryClient();
  const options = { enabled: !!username, staleTime: 60_000, refetchInterval: 300_000 };
  const personal = useQuery({
    ...options,
    queryKey: taskKeys.summary(username),
    queryFn: async () => (await taskSummary()).data,
    refetchInterval: 60_000,
  });
  const { mutate, isPending, error, reset } = useMutation({
    mutationFn: refreshTasks,
    onSuccess: () => invalidateTasks(client, username),
  });
  useEffect(() => {
    if (canMutate && personal.isSuccess && personal.data.more && !isPending && !error) mutate();
  }, [canMutate, personal.isSuccess, personal.data, isPending, error, mutate]);

  const orders = useQuery({
    ...options, queryKey: appQueryKeys.orderPortal,
    queryFn: async () => (await getOrderPortalSummary()).data,
  });
  const shipping = useQuery({
    ...options, queryKey: appQueryKeys.logisticsOverviewWorkbench,
    queryFn: async () => (await getWorkbenchOverview()).data,
  });
  const subscriptions = useQuery({
    ...options, queryKey: [...appQueryKeys.subscriptionReminders, 'home'],
    queryFn: () => listSubscriptionReminders({ limit: 1 }),
  });
  const reminders = [
    { title: '待确认订单', publication: 'general', count: orders.data?.pending_confirmation, unit: '单', path: '/orders?view=pending_confirmation' },
    { title: '30 天内到期的订阅待跟进', publication: 'general', count: subscriptions.data?.summary.outstanding_30, unit: '条', path: '/orders/reminders?window=0-30' },
    { title: '中国经营报 · 本年已开期待上传发货明细', publication: 'cbj', count: shipping.data?.kpi.pending, unit: '期', path: '/logistics/plans' },
  ].filter(item => item.count);
  const queries = [personal, orders, shipping, subscriptions];
  const failure = error ?? queries.find(query => query.isError)?.error;
  const loading = queries.some(query => query.isLoading);
  const count = failure || loading ? undefined : (personal.data?.pending ?? 0) + reminders.length;
  return {
    reminders, failure, loading, username, today: personal.data?.today,
    count,
    bellCount: count === undefined ? undefined : count - (personal.data?.undated ?? 0),
    retry: () => {
      reset();
      queries.filter(query => query.isError).forEach(query => void query.refetch());
    },
  };
}
