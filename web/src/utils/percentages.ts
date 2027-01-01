/**
 * Compute integer percentages that sum to 100 using the largest remainder (Hamilton) method.
 * Returns all zeros when the total is <= 0.
 */
export function largestRemainderPercentages(counts: readonly number[], total?: number): number[] {
  if (counts.length === 0) {
    return [];
  }
  const safeCounts = counts.map((c) => (Number.isFinite(c) && c > 0 ? c : 0));
  const denom = total !== undefined ? total : safeCounts.reduce((sum, c) => sum + c, 0);
  if (!Number.isFinite(denom) || denom <= 0) {
    return safeCounts.map(() => 0);
  }
  const exact = safeCounts.map((c) => (c / denom) * 100);
  const floors = exact.map((val) => Math.floor(val));
  const remainder = 100 - floors.reduce((sum, val) => sum + val, 0);
  if (remainder <= 0) {
    return floors;
  }
  const order = exact
    .map((val, idx) => ({ idx, frac: val - floors[idx] }))
    .sort((a, b) => (b.frac !== a.frac ? b.frac - a.frac : a.idx - b.idx));
  const result = [...floors];
  for (let i = 0; i < Math.min(remainder, order.length); i += 1) {
    result[order[i].idx] += 1;
  }
  return result;
}
