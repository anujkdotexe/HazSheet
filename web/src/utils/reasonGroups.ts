import type { ReasonGroup } from "../api/types";

export const NO_FLAGGED_REASONS_LABEL = "No flagged reasons";

export function groupByPrimaryReason<T>(
  items: ReadonlyArray<T>,
  getPrimary: (item: T) => { check: string; reason: string; mandatory: boolean },
): ReasonGroup<T>[] {
  const buckets = new Map<string, ReasonGroup<T>>();
  for (const item of items) {
    const info = getPrimary(item);
    const key = `${info.check}\u0000${info.reason}\u0000${info.mandatory ? "1" : "0"}`;
    const existing = buckets.get(key);
    if (existing) {
      existing.records.push(item);
      existing.count = existing.records.length;
    } else {
      buckets.set(key, {
        reason_check: info.check,
        reason: info.reason || NO_FLAGGED_REASONS_LABEL,
        mandatory: info.mandatory,
        count: 1,
        records: [item],
      });
    }
  }
  const groups = Array.from(buckets.values());
  groups.sort((a, b) => {
    const aNone = a.reason === NO_FLAGGED_REASONS_LABEL && !a.reason_check ? 1 : 0;
    const bNone = b.reason === NO_FLAGGED_REASONS_LABEL && !b.reason_check ? 1 : 0;
    return aNone - bNone;
  });
  return groups;
}
