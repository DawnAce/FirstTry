import { expect, it } from 'vitest';
import { deadline, monday, taskDate } from './taskDates';

it('无截止日期时不显示今天或逾期', () => {
  expect(deadline(null, '2027-01-01')).toBe('');
});

it('合刊跳过一月底，普通月末照常提醒', () => {
  expect(taskDate('2027-01-10', 'print')).toBe('2027-02-28');
  expect(taskDate('2028-01-31', 'print')).toBe('2028-02-29');
  expect(taskDate('2028-01-31', 'monthly')).toBe('2028-01-31');
});

it('周一当天提醒，周二顺延，下月日期可识别为明天', () => {
  expect(monday('2026-12-14')).toBe('2026-12-14');
  expect(monday('2026-12-15')).toBe('2026-12-21');
  expect(deadline('2027-01-01', '2026-12-31')).toBe('明天');
});
