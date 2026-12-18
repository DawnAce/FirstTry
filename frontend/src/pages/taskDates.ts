import dayjs from 'dayjs';
import type { Frequency } from '../api/personalTasks';

export function taskDate(value: string, frequency: Frequency): string {
  let day = dayjs(value);
  if (frequency === 'print' && day.month() === 0) day = day.add(1, 'month');
  if (frequency === 'monthly' || frequency === 'print') day = day.endOf('month');
  return day.format('YYYY-MM-DD');
}

export function monday(today: string): string {
  const day = dayjs(today);
  return day.add((8 - day.day()) % 7, 'day').format('YYYY-MM-DD');
}

export function deadline(due: string | null, today: string): string {
  if (due === null) return '';
  if (due < today) return '逾期';
  if (due === today) return '今天';
  if (due === dayjs(today).add(1, 'day').format('YYYY-MM-DD')) return '明天';
  return '';
}
