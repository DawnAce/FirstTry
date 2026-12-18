import { useState } from 'react';
import { Alert, Button, Card, Checkbox, DatePicker, Empty, Flex, Input, Pagination, Radio, Select, Spin, Tag, Typography } from 'antd';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useNavigate, useOutletContext } from 'react-router-dom';
import dayjs from 'dayjs';
import { useAuth } from '../contexts/AuthContext';
import { PageHeader } from '../components/UiPrimitives';
import type { useTaskSummary } from '../components/useTaskSummary';
import { getApiErrorMessage } from '../api/errorMessage';
import { invalidateTasks, taskKeys } from '../api/invalidation';
import { listTasks, saveTask, toggleTask } from '../api/personalTasks';
import type { Frequency, Publication, Task, TaskFields, TaskView } from '../api/personalTasks';
import { deadline, monday, taskDate } from './taskDates';
import { createRequestId } from '../utils/requestId';

const publications = { general: '通用', cbj: '中国经营报', bmr: '商学院' };
const frequencies = { once: '不重复', daily: '每天', weekly: '每周', monthly: '每月末', print: '商学院印数确认日' };
const views = { open: '未完成', today: '今天及逾期', recurring: '周期待办', done: '已完成' };
const options = (labels: Record<string, string>) => Object.entries(labels).map(([value, label]) => ({ value, label }));
type Summary = ReturnType<typeof useTaskSummary>;

function TaskEditor({ today, editing, onClose, username }: {
  today: string; editing?: Task; onClose: (saved: boolean) => void; username: string;
}) {
  const client = useQueryClient();
  const [requestId] = useState(createRequestId);
  const [fields, setFields] = useState<TaskFields>(() => ({
    title: editing?.title ?? '', publication: editing?.publication ?? 'general', urgent: editing?.urgent ?? false,
    due: editing ? editing.due : today, frequency: editing?.frequency ?? 'once',
  }));
  function change(patch: Partial<TaskFields>) {
    const next = { ...fields, ...patch };
    if (next.due !== null) next.due = taskDate(next.due, next.frequency);
    if (next.frequency === 'print') next.publication = 'bmr';
    setFields(next);
  }
  const save = useMutation({
    mutationFn: () => saveTask(fields, requestId, editing),
    onSuccess: () => onClose(true),
    onSettled: () => invalidateTasks(client, username),
  });
  return (
    <Card size="small" title={editing ? '修改待办' : '随手记'}>
      <form onSubmit={event => {
        event.preventDefault();
        if (fields.title.trim() && !save.isPending) save.mutate();
      }}>
        <Flex vertical gap="small">
          <Flex gap="small" wrap>
            <Input aria-label="待办内容" placeholder="输入待办，按回车添加" maxLength={120}
              style={{ flex: '1 1 240px' }} value={fields.title} disabled={save.isPending}
              onChange={event => change({ title: event.target.value })} />
            <Select aria-label="所属刊物" options={options(publications)} value={fields.publication}
              disabled={fields.frequency === 'print' || save.isPending} onChange={publication => change({ publication })} />
            <DatePicker aria-label="截止日期" allowClear={false} placeholder="无截止日"
              value={fields.due ? dayjs(fields.due) : null} disabled={fields.due === null || save.isPending}
              onChange={date => { if (date) change({ due: date.format('YYYY-MM-DD') }); }} />
            <Checkbox checked={fields.due === null} disabled={save.isPending || fields.frequency !== 'once'}
              onChange={event => change({ due: event.target.checked ? null : editing?.due ?? today })}>
              无截止日，免提醒
            </Checkbox>
            <Select aria-label="优先级" value={fields.urgent ? 'urgent' : 'normal'} disabled={save.isPending}
              options={options({ normal: '普通', urgent: '加急' })} onChange={value => change({ urgent: value === 'urgent' })} />
            <Select aria-label="重复频率" style={{ width: 175 }} value={fields.frequency} disabled={save.isPending || fields.due === null}
              options={options(frequencies)} onChange={(frequency: Frequency) => change({ frequency })} />
            <Button type="primary" htmlType="submit" loading={save.isPending} disabled={!fields.title.trim()}>
              {editing ? '保存' : '添加'}
            </Button>
            {editing && <Button onClick={() => onClose(false)} disabled={save.isPending}>取消</Button>}
          </Flex>
          {!editing && <Flex gap="small" wrap>
            <Button size="small" disabled={save.isPending} onClick={() => change({
              title: '核对中通库存周报', due: monday(today), publication: 'bmr', frequency: 'weekly',
            })}>每周一核对中通库存</Button>
            <Button size="small" disabled={save.isPending} onClick={() => change({
              title: '确认商学院下期印数', due: today, frequency: 'print',
            })}>月末确认商学院印数</Button>
          </Flex>}
          {fields.frequency === 'print' && <Typography.Text type="secondary">1 月底跳过，2 月最后一天确认 2～3 月合刊印数。</Typography.Text>}
          {save.error && <Alert type="error" title={getApiErrorMessage(save.error, '保存失败，请重试')} />}
        </Flex>
      </form>
    </Card>
  );
}

export default function PersonalTasks() {
  const summary = useOutletContext<Summary>();
  return <TaskPage key={summary.username} summary={summary} />;
}

function TaskPage({ summary }: { summary: Summary }) {
  const { username, today, reminders } = summary;
  const { canMutate } = useAuth();
  const navigate = useNavigate();
  const client = useQueryClient();
  const [view, setView] = useState<TaskView>('open');
  const [publication, setPublication] = useState<Publication>();
  const [source, setSource] = useState('all');
  const [page, setPage] = useState(1);
  const [editing, setEditing] = useState<Task>();
  const [revision, setRevision] = useState(0);
  const params = { view, publication, page };
  const personal = source !== 'business';
  const tasks = useQuery({
    queryKey: [...taskKeys.lists(username), today, params],
    queryFn: async () => (await listTasks(params)).data,
    enabled: personal && !!username && !!today,
  });
  const toggle = useMutation({
    mutationFn: toggleTask,
    onSuccess: () => {
      if (tasks.data?.rows.length === 1 && page > 1) setPage(page - 1);
    },
    onSettled: () => invalidateTasks(client, username),
  });
  const business = source !== 'mine' && view === 'open' && page === 1
    ? reminders.filter(item => !publication || publication === item.publication) : [];
  const rows = personal ? tasks.data?.rows ?? [] : [];
  const loading = summary.loading || (personal && tasks.isLoading);
  const failure = summary.failure ?? (personal ? tasks.error : null);
  const rowStyle = { borderBottom: '1px solid var(--color-border)', paddingBlock: 12 };
  return (
    <Flex vertical gap="middle">
      <PageHeader title="我的待办" description="逾期优先，其次是加急、今天、明天和后续日期。" actions={today} />
      {canMutate && today && <TaskEditor key={editing?.id ?? 'new-' + revision} editing={editing} username={username}
        today={today} onClose={saved => {
          if (saved && !editing) {
            setView('open');
            setSource('all');
            setPublication(undefined);
            setPage(1);
          }
          setEditing(undefined);
          setRevision(revision + 1);
        }} />}
      {failure && <Alert type="error" title={getApiErrorMessage(failure, '待办读取失败')}
        action={<Button onClick={() => {
          summary.retry();
          if (personal && today && tasks.isError) void tasks.refetch();
        }}>重试</Button>} />}
      {toggle.error && <Alert type="error" title={getApiErrorMessage(toggle.error, '更新失败，请重试')} />}
      <Card>
        <Flex wrap justify="space-between" gap="small">
          <Radio.Group optionType="button" value={view} options={options(views)}
            onChange={event => { setView(event.target.value); setPage(1); }} />
          <Flex wrap gap="small">
            <Select aria-label="待办来源" value={source} options={options({ all: '全部来源', mine: '个人待办', business: '业务提醒' })}
              onChange={value => { setSource(value); setPage(1); }} />
            <Select aria-label="筛选刊物" value={publication ?? 'all'} options={options({ all: '全部刊物', ...publications })}
              onChange={(value: Publication | 'all') => { setPublication(value === 'all' ? undefined : value); setPage(1); }} />
          </Flex>
        </Flex>
        {loading && <Spin />}
        {rows.map(task => {
          const label = today && !task.done ? deadline(task.due, today) : '';
          return (
            <Flex key={task.id} wrap align="center" gap="small" style={rowStyle}>
              <Flex vertical style={{ flex: '1 1 230px', overflowWrap: 'anywhere' }} gap={4}>
                <Typography.Text strong delete={task.done}>{task.title}</Typography.Text>
                <Typography.Text type="secondary">{publications[task.publication]} · {task.due ?? '无截止日，免提醒'}
                  {task.frequency !== 'once' && ' · ' + frequencies[task.frequency]}</Typography.Text>
              </Flex>
              {label && <Tag color={label === '逾期' ? 'error' : 'processing'}>{label}</Tag>}
              {task.urgent && <Tag color="warning">加急</Tag>}
              {canMutate && <>
                {!task.done && <Button type="text" disabled={toggle.isPending} onClick={() => setEditing(task)}>修改</Button>}
                <Button disabled={toggle.isPending || editing?.id === task.id} onClick={() => toggle.mutate(task)}>
                  {task.done ? '恢复' : '完成'}
                </Button>
              </>}
            </Flex>
          );
        })}
        {business.map(item => (
          <Flex key={item.path} wrap align="center" gap="small" style={rowStyle}>
            <Tag>业务提醒</Tag>
            <Typography.Text style={{ flex: '1 1 220px' }}>{item.title} · {item.count} {item.unit}</Typography.Text>
            <Button onClick={() => navigate(item.path)}>去办理</Button>
          </Flex>
        ))}
        {!loading && !failure && !rows.length && !business.length && <Empty description="当前筛选下没有待办" />}
        {personal && <Pagination hideOnSinglePage showSizeChanger={false} current={page} pageSize={20}
          total={tasks.data?.total} onChange={setPage} />}
      </Card>
    </Flex>
  );
}
