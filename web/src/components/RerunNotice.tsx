import type { ReviewRecord } from "../api/types";
import { Button } from "./Button";

interface RerunNoticeProps {
  record: ReviewRecord;
  busy: boolean;
  onSettle: (choice: "keep" | "take_new") => void;
  onReopen: () => void;
}

/** A newer re-run result on a reviewed record: it stays out of export until a person settles it. */
export function RerunNotice({ record, busy, onSettle, onReopen }: RerunNoticeProps) {
  const stillProduced = Boolean(record.rerun_record);
  const message = record.rerun_removed
    ? "Removed from export: the newer re-run no longer produces this record."
    : stillProduced
      ? "A newer re-run gave a different result. This record is not exported until you choose."
      : "A newer re-run no longer produces this record. It is not exported until you choose.";
  return (
    <div className="notice-amber" role="status">
      <p>{message}</p>
      {record.is_read_only ? (
        <>
          <p>Exported records are read-only. Move it back to review to choose.</p>
          <Button type="button" variant="secondary" disabled={busy} onClick={onReopen}>
            Move back to review
          </Button>
        </>
      ) : (
        <>
          <Button type="button" variant="secondary" disabled={busy} onClick={() => onSettle("keep")}>
            Keep my version
          </Button>
          {record.rerun_conflict ? (
            <Button type="button" variant="secondary" disabled={busy} onClick={() => onSettle("take_new")}>
              {stillProduced ? "Take the new result" : "Remove from export"}
            </Button>
          ) : null}
        </>
      )}
    </div>
  );
}
