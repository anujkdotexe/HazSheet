import { ReasonChips } from "./ReasonChips";

export interface ReasonGroupHeaderProps {
  reason: string;
  count: number;
  mandatory?: boolean;
  continuesFromPrevious?: boolean;
  continuesOnNext?: boolean;
  headingId?: string;
}

export function ReasonGroupHeader({
  reason,
  count,
  mandatory = false,
  continuesFromPrevious = false,
  continuesOnNext = false,
  headingId,
}: ReasonGroupHeaderProps) {
  const continuationNote =
    continuesFromPrevious && continuesOnNext
      ? "continued"
      : continuesFromPrevious
        ? "continued from previous page"
        : continuesOnNext
          ? "continues on next page"
          : null;

  return (
    <div className="reason-group-header">
      <h2 id={headingId} className="section-title reason-group-title">
        {reason}
      </h2>
      <div className="reason-group-meta">
        {mandatory ? <ReasonChips reasons={["Approval needs a note"]} tone="danger" /> : null}
        <span className="home-waiting-pill reason-group-count">
          {`${count} ${count === 1 ? "record" : "records"}`}
        </span>
        {continuationNote ? <span className="muted-note">{continuationNote}</span> : null}
      </div>
    </div>
  );
}

export interface GroupByReasonSwitchProps {
  id: string;
  checked: boolean;
  onChange: (checked: boolean) => void;
}

export function GroupByReasonSwitch({ id, checked, onChange }: GroupByReasonSwitchProps) {
  return (
    <label className="group-reason-switch" htmlFor={id}>
      <input
        id={id}
        type="checkbox"
        role="switch"
        aria-checked={checked}
        checked={checked}
        onChange={(e) => onChange(e.target.checked)}
      />
      <span>Group by reason</span>
    </label>
  );
}
