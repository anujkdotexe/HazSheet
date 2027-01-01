import { cleanDisplayName } from "../utils/filename";

export interface ReasonChipsProps {
  reasons: ReadonlyArray<string> | null | undefined;
  maxVisible?: number;
  emptyText?: string;
  tone?: "default" | "danger";
}

export function ReasonChips({
  reasons,
  maxVisible,
  emptyText = "None",
  tone = "default",
}: ReasonChipsProps) {
  const items = (reasons ?? []).map((r) => cleanDisplayName(r)).filter(Boolean);
  if (items.length === 0) {
    return <span className="muted-note">{emptyText}</span>;
  }
  const limit = maxVisible && maxVisible > 0 ? maxVisible : items.length;
  const visible = items.slice(0, limit);
  const extraItems = items.slice(limit);
  const chipClass = tone === "danger" ? "reason-chip reason-chip-danger" : "reason-chip";

  return (
    <div className="reason-chips">
      {visible.map((reason, idx) => (
        <span key={`${reason}-${idx}`} className={chipClass} title={reason}>
          {reason}
        </span>
      ))}
      {extraItems.length > 0 ? (
        <span className={chipClass} title={extraItems.join("; ")}>
          {`+${extraItems.length} more`}
        </span>
      ) : null}
    </div>
  );
}
