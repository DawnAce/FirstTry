import type { BatchDeliveryUnit, BatchDeliveryUnits } from '../api/subscription';

export interface UnitEdit {
  row: BatchDeliveryUnit;
  unitId: number;
}

export { createRequestId as distributionRequestId } from '../utils/requestId';

/** 用全批次汇总加逐行例外计算变更数，不把“全部”缩小到当前页。 */
export function distributionChanges(data: BatchDeliveryUnits, allUnitId: number | null, edits: Record<number, UnitEdit>) {
  const changes = new Map<string, { key: string; from: string; to: string; count: number }>();
  const name = (id: number | null) => data.units.find((unit) => unit.id === id)?.name
    ?? data.unit_counts.find((unit) => unit.id === id)?.name ?? '待补投递单位';
  const add = (from: number | null, to: number, count: number) => {
    if (from === to) return;
    const key = `${from}-${to}`;
    const row = changes.get(key) ?? { key, from: name(from), to: name(to), count: 0 };
    row.count += count;
    changes.set(key, row);
  };
  if (allUnitId != null) data.unit_counts.forEach((unit) => add(unit.id, allUnitId, unit.count));
  Object.values(edits).forEach(({ row, unitId }) => {
    if (allUnitId != null) add(row.distribution_unit_id, allUnitId, -1);
    add(row.distribution_unit_id, unitId, 1);
  });
  return [...changes.values()].filter((row) => row.count > 0);
}
