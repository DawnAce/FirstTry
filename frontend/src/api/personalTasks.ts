import api from './client';

export type Publication = 'general' | 'cbj' | 'bmr';
export type Frequency = 'once' | 'daily' | 'weekly' | 'monthly' | 'print';
export type TaskView = 'open' | 'today' | 'recurring' | 'done';

export interface TaskFields {
  title: string;
  publication: Publication;
  due: string | null;
  urgent: boolean;
  frequency: Frequency;
}

export interface Task extends TaskFields {
  id: number;
  version: number;
  done: boolean;
}

interface Summary {
  today: string;
  pending: number;
  undated: number;
  more: boolean;
}

export function taskSummary() {
  return api.get<Summary>('/tasks/summary');
}

export function refreshTasks() {
  return api.post<Summary>('/tasks/refresh');
}

export function listTasks(params: { view: TaskView; page: number; publication?: Publication }) {
  return api.get<{ rows: Task[]; total: number }>('/tasks', { params });
}

export function saveTask(fields: TaskFields, requestId: string, editing?: Task) {
  if (editing) {
    return api.put<Task>(`/tasks/${editing.id}`, { ...fields, version: editing.version });
  }
  return api.post<Task>('/tasks', { ...fields, request_id: requestId });
}

export function toggleTask(task: Task) {
  return api.put<Task>(`/tasks/${task.id}/state`, { done: !task.done, version: task.version });
}
