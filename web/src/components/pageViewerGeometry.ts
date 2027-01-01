import type { MetaField } from "../api/types";

export type FractionRect = [number, number, number, number];

export interface RawPositionPlace {
  quote_rects?: number[][];
  value_rects?: number[][];
}

export interface RawPositionItem {
  field: string;
  page: number;
  status: string;
  places?: RawPositionPlace[];
}

export interface HighlightEntry {
  id: string;
  field: string;
  baseKey: string;
  label: string;
  valueText: string;
  accessibleName: string;
  page: number;
  rects: FractionRect[];
}

export interface MissingHighlightEntry {
  id: string;
  field: string;
  baseKey: string;
  label: string;
  valueText: string;
  page: number | null;
}

export function baseFieldKey(fieldPath: string): string {
  return fieldPath.replace(/\[[^\]]*\]/g, "").split(".")[0] || fieldPath;
}

export function normalizeFractionRect(raw: ReadonlyArray<number> | null | undefined): FractionRect | null {
  if (!Array.isArray(raw) || raw.length !== 4) {
    return null;
  }
  const [rx0, ry0, rx1, ry1] = raw;
  if (!Number.isFinite(rx0) || !Number.isFinite(ry0) || !Number.isFinite(rx1) || !Number.isFinite(ry1)) {
    return null;
  }
  const cx0 = Math.max(0, Math.min(1, rx0));
  const cy0 = Math.max(0, Math.min(1, ry0));
  const cx1 = Math.max(0, Math.min(1, rx1));
  const cy1 = Math.max(0, Math.min(1, ry1));
  const x0 = Math.min(cx0, cx1);
  const y0 = Math.min(cy0, cy1);
  const x1 = Math.max(cx0, cx1);
  const y1 = Math.max(cy0, cy1);
  if (x1 - x0 <= 0 || y1 - y0 <= 0) {
    return null;
  }
  return [x0, y0, x1, y1];
}

export function rectToViewportPixels(
  rect: FractionRect,
  viewportWidth: number,
  viewportHeight: number,
): { left: number; top: number; width: number; height: number } {
  const [x0, y0, x1, y1] = rect;
  return {
    left: x0 * viewportWidth,
    top: y0 * viewportHeight,
    width: Math.max(0, (x1 - x0) * viewportWidth),
    height: Math.max(0, (y1 - y0) * viewportHeight),
  };
}

export function buildHighlightEntries(
  positions: ReadonlyArray<RawPositionItem>,
  fields: ReadonlyArray<MetaField>,
  fieldValues: Record<string, string>,
  maxPage: number,
): { highlights: HighlightEntry[]; missing: MissingHighlightEntry[] } {
  const labelByKey = new Map<string, string>();
  for (const f of fields) {
    labelByKey.set(f.key, f.label);
  }

  const highlights: HighlightEntry[] = [];
  const missing: MissingHighlightEntry[] = [];

  const safePositions = Array.isArray(positions) ? positions : [];
  safePositions.forEach((item, idx) => {
    if (!item || typeof item.field !== "string" || !item.field) {
      return;
    }
    const key = baseFieldKey(item.field);
    const label = labelByKey.get(key) ?? item.field;
    const valueText = fieldValues[item.field] ?? fieldValues[key] ?? "";
    const validPage =
      Number.isInteger(item.page) && item.page >= 1 && (maxPage <= 0 || item.page <= maxPage)
        ? item.page
        : null;

    const firstPlace = Array.isArray(item.places) && item.places.length > 0 ? item.places[0] : undefined;
    const rawRects =
      Array.isArray(firstPlace?.value_rects) && firstPlace.value_rects.length > 0
        ? firstPlace.value_rects
        : Array.isArray(firstPlace?.quote_rects)
          ? firstPlace.quote_rects
          : [];
    const normalizedRects = rawRects
      .map((r: ReadonlyArray<number>) => normalizeFractionRect(r))
      .filter((r: FractionRect | null): r is FractionRect => r !== null);

    if (item.status === "not_found" || validPage === null || normalizedRects.length === 0) {
      missing.push({
        id: `missing-${idx}-${item.field}`,
        field: item.field,
        baseKey: key,
        label,
        valueText,
        page: validPage,
      });
      return;
    }

    const accessibleName = valueText ? `${label}: ${valueText}` : label;
    highlights.push({
      id: `hl-${idx}-${item.field}`,
      field: item.field,
      baseKey: key,
      label,
      valueText,
      accessibleName,
      page: validPage,
      rects: normalizedRects,
    });
  });

  highlights.sort((a, b) => {
    if (a.page !== b.page) {
      return a.page - b.page;
    }
    const ay = a.rects[0]?.[1] ?? 0;
    const by = b.rects[0]?.[1] ?? 0;
    if (ay !== by) {
      return ay - by;
    }
    const ax = a.rects[0]?.[0] ?? 0;
    const bx = b.rects[0]?.[0] ?? 0;
    return ax - bx;
  });

  return { highlights, missing };
}
