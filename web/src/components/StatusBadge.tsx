import type { MetaSystemStatus } from "../api/types";

export type StatusTone = "ready" | "review" | "non-sds" | "failed" | "unknown";

export interface StatusBadgeProps {
  value: string | null | undefined;
  systemStatuses?: ReadonlyArray<MetaSystemStatus>;
  tone?: StatusTone;
}

function resolveTone(value: string, systemStatuses?: ReadonlyArray<MetaSystemStatus>): StatusTone {
  if (!systemStatuses) {
    return "unknown";
  }
  const found = systemStatuses.find((item) => item.value === value);
  if (!found || !found.tone) {
    return "unknown";
  }
  if (found.tone === "ready") {
    return "ready";
  }
  if (found.tone === "review") {
    return "review";
  }
  if (found.tone === "not_an_sds") {
    return "non-sds";
  }
  if (found.tone === "failed") {
    return "failed";
  }
  return "unknown";
}

function StatusShape({ tone }: { tone: StatusTone }) {
  if (tone === "ready") {
    return (
      <svg className="status-icon" viewBox="0 0 16 16" aria-hidden="true">
        <circle cx="8" cy="8" r="6" fill="currentColor" />
      </svg>
    );
  }
  if (tone === "review") {
    return (
      <svg className="status-icon" viewBox="0 0 16 16" aria-hidden="true">
        <polygon points="8,2 14,14 2,14" fill="currentColor" />
      </svg>
    );
  }
  if (tone === "non-sds") {
    return (
      <svg className="status-icon" viewBox="0 0 16 16" aria-hidden="true">
        <rect x="3" y="3" width="10" height="10" fill="currentColor" />
      </svg>
    );
  }
  if (tone === "failed") {
    return (
      <svg className="status-icon" viewBox="0 0 16 16" aria-hidden="true">
        <polygon points="8,1 15,8 8,15 1,8" fill="currentColor" />
      </svg>
    );
  }
  return (
    <svg className="status-icon" viewBox="0 0 16 16" aria-hidden="true">
      <circle cx="8" cy="8" r="5" fill="none" stroke="currentColor" strokeWidth="2" />
    </svg>
  );
}

export function StatusBadge({ value, systemStatuses, tone }: StatusBadgeProps) {
  const safeValue = value || "Unknown";
  const resolvedTone = tone ?? resolveTone(safeValue, systemStatuses);
  return (
    <span className={`status-pill status-pill-${resolvedTone}`}>
      <StatusShape tone={resolvedTone} />
      <span>{safeValue}</span>
    </span>
  );
}
