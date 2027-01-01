import { useEffect, useRef, useState } from "react";
import type { ReviewRecord } from "../api/types";
import { Button } from "./Button";
import { FormActions } from "./FormActions";
import { Icon } from "./Icon";
import { LinkButton } from "./LinkButton";

export interface ReviewDecisionToolbarProps {
  runId: string;
  record: ReviewRecord | null;
  isReadOnly: boolean;
  busy: boolean;
  canSendBack: boolean;
  canMarkNonSds: boolean;
  canLeaveUnresolved: boolean;
  canApprove: boolean;
  prevRecordId: string | null;
  nextRecordId: string | null;
  onSendBack: () => void;
  onMarkNonSds: () => void;
  onLeaveUnresolved: () => void;
  onApprove: () => void;
  onUndo: () => void;
  onNavigateRecord: (targetRecordId: string) => void;
}

export function ReviewDecisionToolbar({
  runId,
  record,
  isReadOnly,
  busy,
  canSendBack,
  canMarkNonSds,
  canLeaveUnresolved,
  canApprove,
  prevRecordId,
  nextRecordId,
  onSendBack,
  onMarkNonSds,
  onLeaveUnresolved,
  onApprove,
  onUndo,
  onNavigateRecord,
}: ReviewDecisionToolbarProps) {
  const [menuOpen, setMenuOpen] = useState(false);
  const menuRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!menuOpen) {
      return;
    }
    function onPointer(event: MouseEvent) {
      if (!menuRef.current?.contains(event.target as Node)) {
        setMenuOpen(false);
      }
    }
    function onKey(event: KeyboardEvent) {
      if (event.key === "Escape") {
        setMenuOpen(false);
      }
    }
    document.addEventListener("mousedown", onPointer);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onPointer);
      document.removeEventListener("keydown", onKey);
    };
  }, [menuOpen]);

  // The less common decisions sit behind "More".
  const more = record
    ? [
        { label: "Undo", show: !isReadOnly, run: onUndo },
        { label: "Mark non SDS", show: canMarkNonSds, run: onMarkNonSds },
        { label: "Leave unresolved", show: canLeaveUnresolved, run: onLeaveUnresolved },
      ].filter((item) => item.show)
    : [];

  return (
    <FormActions>
      {record?.is_repeat_candidate ? (
        <LinkButton
          to={`/runs/${encodeURIComponent(runId)}/records/${encodeURIComponent(record.record_id)}/compare`}
          inline
        >
          Compare
        </LinkButton>
      ) : null}
      {record ? (
        <>
          {canSendBack ? (
            <Button type="button" variant="secondary" disabled={busy} onClick={onSendBack}>
              Send back
            </Button>
          ) : null}
          {canApprove ? (
            <Button type="button" variant="primary" disabled={busy} onClick={onApprove}>
              Approve
            </Button>
          ) : !isReadOnly && record.approve_blocked_reason ? (
            <Button type="button" variant="primary" disabled title={record.approve_blocked_reason}>
              Approve
            </Button>
          ) : null}
        </>
      ) : null}
      {more.length > 0 ? (
        <div ref={menuRef} className="menu-anchor">
          <Button
            type="button"
            variant="secondary"
            aria-haspopup="menu"
            aria-expanded={menuOpen}
            disabled={busy}
            onClick={() => setMenuOpen((open) => !open)}
          >
            More
          </Button>
          {menuOpen ? (
            <div className="menu-popover" role="menu" aria-label="More actions">
              {more.map((item) => (
                <Button
                  key={item.label}
                  type="button"
                  role="menuitem"
                  variant="ghost"
                  onClick={() => {
                    setMenuOpen(false);
                    item.run();
                  }}
                >
                  {item.label}
                </Button>
              ))}
            </div>
          ) : null}
        </div>
      ) : null}
      <span className="toolbar-group-sep">
        <Button
          type="button"
          variant="ghost"
          className="btn-small"
          aria-label="Prev"
          title="Previous record"
          disabled={!prevRecordId || busy}
          onClick={() => prevRecordId && onNavigateRecord(prevRecordId)}
        >
          <Icon name="chevron_left" size="sm" />
        </Button>
        <Button
          type="button"
          variant="ghost"
          className="btn-small"
          aria-label="Next"
          title="Next record"
          disabled={!nextRecordId || busy}
          onClick={() => nextRecordId && onNavigateRecord(nextRecordId)}
        >
          <Icon name="chevron_right" size="sm" />
        </Button>
      </span>
    </FormActions>
  );
}
