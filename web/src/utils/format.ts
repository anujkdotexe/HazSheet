/** Format an ISO timestamp in the user's local locale, falling back to the raw string. */
export function formatLocalDate(iso: string | null | undefined): string {
  if (!iso) {
    return "—";
  }
  const dt = new Date(iso);
  return Number.isNaN(dt.getTime()) ? iso : dt.toLocaleString();
}

/** Format a run label for display using its local timestamp when available. */
export function formatRunLabel(runId: string, createdAt?: string | null): string {
  if (createdAt) {
    const dt = new Date(createdAt);
    if (!Number.isNaN(dt.getTime())) {
      return dt.toLocaleString();
    }
  }
  return runId;
}

/** Format a byte count into B, KB, or MB. */
export function formatBytes(bytes: number): string {
  if (bytes < 1024) {
    return `${bytes} B`;
  }
  if (bytes < 1024 * 1024) {
    return `${(bytes / 1024).toFixed(1)} KB`;
  }
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

/** Format a currency amount with 4 decimal places or return "unknown". */
export function formatMoney(value: number | string | null | undefined, prefix: string): string {
  if (value === null || value === undefined || value === "" || value === "unknown") {
    return "unknown";
  }
  const num = typeof value === "number" ? value : Number(value);
  if (!Number.isFinite(num)) {
    return String(value);
  }
  return `${prefix}${num.toFixed(4)}`;
}

/** Format a USD amount with 2 decimal places or return "unknown". */
export function formatUsd(val: string | number | null | undefined): string {
  if (typeof val !== "number" || !Number.isFinite(val)) {
    return "unknown";
  }
  return `$${val.toFixed(2)}`;
}
