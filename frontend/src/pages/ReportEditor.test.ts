import { afterEach, describe, expect, it, vi } from 'vitest';
import { createReportSaveQueue } from './ReportEditor';
import { sortVisibleSocialUseEntries } from './reportOrder';
import { calculateSocialDistributionTotal } from './reportTotals';
import { formatIssueReportTitle } from './reportTitle';

describe('切期保存隔离', () => {
  afterEach(() => vi.useRealTimers());

  it('切期或卸载时清除两类计时器，只保存新一期排入的快照', async () => {
    vi.useFakeTimers();
    const activeIssueIdRef = { current: 1 as number | null };
    const queue = createReportSaveQueue(activeIssueIdRef);
    const save = vi.fn(async () => {});
    queue.schedule('report', { issueId: 1, data: [101] }, save);
    queue.schedule('temp', { issueId: 1, data: [102] }, save);
    expect(vi.getTimerCount()).toBe(2);

    activeIssueIdRef.current = null;
    queue.reset();
    expect(vi.getTimerCount()).toBe(0);

    activeIssueIdRef.current = 2;
    queue.schedule('report', { issueId: 2, data: [201] }, save);
    queue.schedule('temp', { issueId: 2, data: [202] }, save);
    await vi.advanceTimersByTimeAsync(1500);
    expect(save.mock.calls).toEqual([[{ issueId: 2, data: [201] }], [{ issueId: 2, data: [202] }]]);
  });

  it('即使计时器未清理，也拒绝旧期快照及旧的手动保存或预览回调', async () => {
    vi.useFakeTimers();
    const activeIssueIdRef = { current: 1 as number | null };
    const queue = createReportSaveQueue(activeIssueIdRef);
    const save = vi.fn(async () => {});
    const oldSnapshot = { issueId: 1, data: [101] };
    queue.schedule('report', oldSnapshot, save);
    queue.schedule('temp', oldSnapshot, save);
    activeIssueIdRef.current = 2;

    expect(await queue.run(oldSnapshot, save)).toBe(false);
    await vi.advanceTimersByTimeAsync(1500);
    expect(save).not.toHaveBeenCalled();
  });

  it('已发出的 A 期请求仍绑定 A，迟到的结果不会提交到切走或重新打开的 A', async () => {
    const activeIssueIdRef = { current: 1 as number | null };
    const queue = createReportSaveQueue(activeIssueIdRef);
    let finishA!: () => void;
    const response = new Promise<void>(resolve => { finishA = resolve; });
    const saved = vi.fn();
    const saveA = vi.fn(() => response);
    const queuedSaveA = vi.fn(async () => {});
    const savingA = queue.run({ issueId: 1, data: [101] }, saveA, saved);
    const queuedA = queue.run({ issueId: 1, data: [102] }, queuedSaveA, saved);
    await Promise.resolve();
    expect(saveA).toHaveBeenCalledWith({ issueId: 1, data: [101] });

    queue.reset();
    activeIssueIdRef.current = 2;
    const saveB = vi.fn(async () => {});
    expect(await queue.run({ issueId: 2, data: [201] }, saveB, saved)).toBe(true);
    expect(saveB).toHaveBeenCalledWith({ issueId: 2, data: [201] });

    queue.reset();
    activeIssueIdRef.current = 1;
    finishA();
    expect(await savingA).toBe(false);
    expect(await queuedA).toBe(false);
    expect(queuedSaveA).not.toHaveBeenCalled();
    expect(saved).toHaveBeenCalledTimes(1);
  });
});

describe('formatIssueReportTitle', () => {
  it('includes the annual sequence label when the issue has one', () => {
    expect(
      formatIssueReportTitle({
        issue_number: 2648,
        publish_date: '2026-04-20',
        year_issue_label: '十四',
      }),
    ).toBe('2026年《中国经营报》第2648期（第十四期）');
  });

  describe('sortVisibleSocialUseEntries', () => {
    it('orders only visible social use entries by the reference sheet order', () => {
      const entries = [
        { sub_category: '上海站用' },
        { sub_category: '中经传媒智库' },
        { sub_category: '产经中心' },
        { sub_category: '出版中心' },
        { sub_category: '品牌中心' },
        { sub_category: '广东站用' },
        { sub_category: '库房' },
        { sub_category: '成都站用' },
        { sub_category: '新闻中心' },
        { sub_category: '法务' },
        { sub_category: '社科院、工经所' },
        { sub_category: '经营网' },
        { sub_category: '行政' },
        { sub_category: '西安站用' },
        { sub_category: '财务' },
        { sub_category: '财经中心' },
      ];

      expect(sortVisibleSocialUseEntries(entries).map(entry => entry.sub_category)).toEqual([
        '中经传媒智库',
        '新闻中心',
        '行政',
        '财经中心',
        '产经中心',
        '出版中心',
        '品牌中心',
        '经营网',
        '法务',
        '社科院、工经所',
        '财务',
        '库房',
        '上海站用',
        '广东站用',
        '成都站用',
        '西安站用',
      ]);
    });
  });

  describe('calculateSocialDistributionTotal', () => {
    it('matches the self-distribution sheet total and excludes unrelated social-use items', () => {
      const includedValues = [39, 3, 45, 4, 13, 25, 10, 5, 7, 2, 71, 1, 10];
      const includedNames = [
        '营报传媒_收发室', '中经传媒智库', '新闻中心', '行政', '财经中心', '产经中心',
        '出版中心', '品牌中心', '经营网', '法务', '社科院、工经所', '财务', '库房',
      ];
      const entries = includedNames.map((sub_category, index) => ({
        category: 'social_use',
        sub_category,
        value: includedValues[index],
      }));
      entries.push(
        { category: 'social_use', sub_category: '营报传媒_读者', value: 46 },
        { category: 'social_use', sub_category: '营报传媒_备用报', value: 72 },
        { category: 'social_use', sub_category: '上海站用', value: 10 },
        { category: 'binding', sub_category: '合订本（印厂留存）', value: 15 },
      );

      expect(calculateSocialDistributionTotal(entries, 0)).toBe(235);
    });

    it('uses the live temporary self-distribution value', () => {
      const entries = [
        { category: 'social_use', sub_category: '营报传媒_收发室', value: 39 },
        { category: 'social_use', sub_category: '临时加印_自留', value: 2 },
      ];

      expect(calculateSocialDistributionTotal(entries, 6)).toBe(45);
    });
  });

  it('uses the publication year instead of a hardcoded year', () => {
    expect(
      formatIssueReportTitle({
        issue_number: 2700,
        publish_date: '2027-01-04',
        year_issue_label: '一',
      }),
    ).toBe('2027年《中国经营报》第2700期（第一期）');
  });

  it('omits the annual sequence text when the label is unavailable', () => {
    expect(
      formatIssueReportTitle({
        issue_number: 2700,
        publish_date: '2027-01-04',
        year_issue_label: null,
      }),
    ).toBe('2027年《中国经营报》第2700期');
  });
});
