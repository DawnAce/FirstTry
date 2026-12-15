import { describe, expect, it } from 'vitest';
import { canWithdrawDemand, countDemandStatuses, demandError, demandStatusLabel, demandSummary, expandDemandLines } from './channelDemandUtils';
import type { Demand } from '../api/channelDemands';
import type { ScheduleEntry } from '../api/schedule';

describe('机构逐期需求', () => {
  it('正式刊期展开分项，跳过休刊，保留人工值与待确认的区别', () => {
    const rows: ScheduleEntry[] = [
      { id: 1, year: 2026, issue_number: 2601, publish_date: '2026-01-05', is_suspended: false },
      { id: 2, year: 2026, issue_number: null, publish_date: '2026-01-12', is_suspended: true },
    ];
    const result = expandDemandLines(rows, ['本市', '外埠'], [{ issue_number: 2601, sub_category: '本市', quantity: 0, review_status: 'confirmed' }]);
    expect(result).toHaveLength(2);
    expect(result[0].quantity).toBe(0);
    expect(result[0].review_status).toBe('confirmed');
    expect(result[1].quantity).toBeNull();
    expect(result[1].review_status).toBe('pending');
  });
  it('汇总只计已核对数量，待定建议值不进入合计', () => {
    expect(demandSummary([
      { issue_number: 1, sub_category: 'a', quantity: 15, review_status: 'confirmed' },
      { issue_number: 2, sub_category: 'a', quantity: 200, review_status: 'pending' },
      { issue_number: 3, sub_category: 'a', quantity: 0, review_status: 'none' },
    ])).toEqual({ quantity: 15, pending: 1, none: 1 });
  });

  it('按状态统计当前页，已撤回和更正历史单独计数', () => {
    const rows: Pick<Demand, 'status'>[] = [
      { status: 'draft' }, { status: 'confirmed' }, { status: 'void' }, { status: 'void' }, { status: 'superseded' },
    ];
    expect(demandStatusLabel.void).toBe('已撤回');
    expect(countDemandStatuses(rows)).toEqual({ draft: 1, confirmed: 1, void: 2, superseded: 1 });
    expect(countDemandStatuses([])).toEqual({ draft: 0, confirmed: 0, void: 0, superseded: 0 });
  });

  it('只允许有写权限的用户撤回草稿或已确认需求', () => {
    const statuses = ['draft', 'confirmed', 'void', 'superseded'] as const;
    expect(statuses.map(status => canWithdrawDemand(status, true))).toEqual([true, true, false, false]);
    expect(statuses.map(status => canWithdrawDemand(status, false))).toEqual([false, false, false, false]);
  });

  it.each(['第2601期已锁定报数并采用此需求，不能撤回', '需求版本已变化，请刷新后再撤回'])(
    '透传撤回的 409 错误：%s',
    detail => {
      expect(demandError({ response: { status: 409, data: { detail } } }, '撤回需求失败')).toBe(detail);
    },
  );
});
