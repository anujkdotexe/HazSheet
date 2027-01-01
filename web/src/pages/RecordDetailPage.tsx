import { useCallback, useEffect, useState, type RefObject } from "react";
import { Link, useParams } from "react-router";
import { ApiClientError, apiClient } from "../api/client";
import type { ReviewRecord } from "../api/types";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { FormActions } from "../components/FormActions";
import { LinkButton } from "../components/LinkButton";
import { PageHeader } from "../components/PageHeader";
import { ErrorState, LoadingState } from "../components/StateNotice";
import { StatusBadge } from "../components/StatusBadge";
import { Table } from "../components/Table";
import { useAppSession } from "../state/useAppSession";
import { formatFieldEntry, plainReason } from "../utils/fieldEntry";
import { cleanDisplayName } from "../utils/filename";

function extractTitle(record: ReviewRecord): string {
  const titleObj = record.current_record?.title as { value?: unknown } | undefined;
  const val = titleObj && typeof titleObj === "object" ? titleObj.value : undefined;
  return cleanDisplayName(typeof val === "string" && val.trim() ? val : record.file_name) || "Untitled record";
}

function formatPageRange(pageFrom: number | null | undefined, pageTo: number | null | undefined): string {
  if (typeof pageFrom === "number" && typeof pageTo === "number") {
    return ` (pp. ${pageFrom}-${pageTo})`;
  }
  if (typeof pageFrom === "number") {
    return ` (p. ${pageFrom})`;
  }
  return "";
}

function formatEventValue(val: unknown): string {
  if (val === null || val === undefined || val === "") {
    return "empty";
  }
  if (typeof val === "string") {
    return cleanDisplayName(val);
  }
  if (Array.isArray(val)) {
    return formatFieldEntry(val).value || "empty";
  }
  return formatFieldEntry(val).value || "empty";
}

function formatLocalTimestamp(iso: string): string {
  const dt = new Date(iso);
  return Number.isNaN(dt.getTime()) ? iso : dt.toLocaleString();
}

function describeEvent(ev: NonNullable<ReviewRecord["events"]>[number]): string {
  let summary: string;
  if (ev.event_type === "repeat_decision") {
    summary =
      ev.new_value === "repeat"
        ? "Marked as repeat"
        : ev.new_value === "different"
          ? "Marked as different"
          : ev.new_value === null
            ? "Cleared repeat decision"
            : `Updated repeat decision to ${formatEventValue(ev.new_value)}`;
  } else if (ev.event_type === "undo" && ev.field_name === "repeat_decision") {
    summary = "Undid repeat decision";
  } else {
    const action =
      ev.event_type === "edit" && ev.field_name
        ? `Edited ${cleanDisplayName(ev.field_name).replace(/_/g, " ")}`
        : ev.event_type === "lifecycle"
          ? "Changed status"
          : cleanDisplayName(ev.event_type).replace(/_/g, " ");
    summary = `${action} from ${formatEventValue(ev.old_value)} to ${formatEventValue(ev.new_value)}`;
  }
  const parts = [
    summary,
    `by ${cleanDisplayName(ev.user_id)}`,
    `on ${formatLocalTimestamp(ev.created_at)}`,
  ];
  if (ev.note) {
    parts.push(`Note: ${cleanDisplayName(ev.note)}`);
  }
  return parts.join(", ");
}

export function RecordDetailPage({ headingRef }: { headingRef?: RefObject<HTMLHeadingElement | null> }) {
  const { runId = "", recordId = "" } = useParams();
  const { meta } = useAppSession();
  const [record, setRecord] = useState<ReviewRecord | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [conflict, setConflict] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const loadRecord = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await apiClient.getReviewRecord(recordId);
      setRecord(res);
      setConflict(null);
    } catch (err) {
      setError(
        err instanceof ApiClientError
          ? err.status === 404
            ? `${err.message}. This run or record may have been deleted.`
            : err.message
          : "Failed to load record detail.",
      );
    } finally {
      setLoading(false);
    }
  }, [recordId]);

  useEffect(() => {
    let cancelled = false;
    apiClient
      .getReviewRecord(recordId)
      .then((res) => {
        if (!cancelled) {
          setRecord(res);
          setConflict(null);
          setError(null);
          setLoading(false);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setError(
            err instanceof ApiClientError
              ? err.status === 404
                ? `${err.message}. This run or record may have been deleted.`
                : err.message
              : "Failed to load record detail.",
          );
          setLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [recordId]);

  const finishedSet = new Set(meta?.finished_lifecycles ?? []);
  const reopenTarget =
    record && finishedSet.has(record.lifecycle)
      ? (record.allowed_transitions?.find((t) => !finishedSet.has(t)) ?? null)
      : null;
  const canReopen = Boolean(reopenTarget);

  const handleReopen = useCallback(async () => {
    if (!record || !reopenTarget || busy) {
      return;
    }
    setBusy(true);
    setConflict(null);
    setNotice(null);
    setError(null);
    try {
      const updated = await apiClient.transitionLifecycle(record.record_id, {
        lifecycle: reopenTarget,
        version: record.version,
      });
      setRecord(updated);
      setNotice("Record reopened for review.");
    } catch (err) {
      if (err instanceof ApiClientError && err.status === 409) {
        setConflict(err.message);
      } else {
        setError(err instanceof ApiClientError ? err.message : "Failed to reopen record.");
      }
    } finally {
      setBusy(false);
    }
  }, [record, reopenTarget, busy]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null;
      if (event.ctrlKey || event.metaKey || event.altKey || event.repeat) {
        return;
      }
      if (
        target &&
        (target.tagName === "INPUT" ||
          target.tagName === "TEXTAREA" ||
          target.tagName === "SELECT" ||
          target.isContentEditable ||
          target.closest('[role="dialog"]'))
      ) {
        return;
      }
      if (event.key.toLowerCase() === "r" && canReopen && !busy) {
        event.preventDefault();
        void handleReopen();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [canReopen, busy, handleReopen]);

  if (loading && !record) {
    return <LoadingState title="Loading record..." nextStep="Fetching record details and audit history." />;
  }

  if (error && !record) {
    return (
      <div className="upload-stack">
        <ErrorState
          title="Could not load record"
          message={error}
          nextStep="Retry loading this record."
        />
        <FormActions>
          <Button type="button" onClick={() => void loadRecord()}>
            Retry
          </Button>
          <LinkButton to="/runs">Run history</LinkButton>
        </FormActions>
      </div>
    );
  }

  if (!record) {
    return null;
  }

  const titleText = extractTitle(record);
  const events = record.events ?? [];
  const flaggedChecks = record.flagged_checks ?? [];
  const pageRangeText = formatPageRange(record.page_from, record.page_to);

  return (
    <div className="upload-stack">
      <PageHeader>
        <div>
          <Link to={`/runs/${runId}/results`} className="back-link">
            Back to results
          </Link>
          <h1 ref={headingRef} tabIndex={-1} className="page-title">
            {titleText}
          </h1>
          <FormActions>
            <StatusBadge value={record.system_status} systemStatuses={meta?.system_statuses} />
            <StatusBadge value={record.lifecycle} />
            <span>
              {(cleanDisplayName(record.file_name) || "File unavailable") + pageRangeText}
            </span>
          </FormActions>
        </div>
        <FormActions>
          {canReopen ? (
            <Button type="button" variant="primary" disabled={busy} onClick={() => void handleReopen()}>
              Reopen
            </Button>
          ) : null}
          <LinkButton to={`/runs/${runId}/records/${record.record_id}`}>Open in review</LinkButton>
        </FormActions>
      </PageHeader>

      {notice ? (
        <div className="state-notice state-notice-info" role="status">
          {notice}
        </div>
      ) : null}

      {error ? (
        <div className="state-notice state-notice-error" role="alert">
          {error}
        </div>
      ) : null}

      {conflict ? (
        <div className="state-notice state-notice-warning" role="alert">
          <span>{conflict}</span>
          <Button type="button" onClick={() => void loadRecord()}>
            Reload
          </Button>
        </div>
      ) : null}

      <div className="detail-two-col">
        <div className="upload-stack">
          <Card aria-labelledby="flagged-checks-heading">
            <h2 id="flagged-checks-heading" className="section-title">
              Flagged checks
            </h2>
            <p className="muted-note">{record.flagged_checks_note}</p>
            <Table
              caption="Flagged checks"
              captionHidden
              columns={[
                {
                  key: "check",
                  header: "Check",
                  render: (ch) => plainReason(cleanDisplayName(ch.reason ?? ch.check ?? "Flagged")),
                },
                {
                  key: "field",
                  header: "Field",
                  render: (ch) =>
                    ch.field
                      ? (meta?.fields.find((f) => f.key === ch.field)?.label ?? cleanDisplayName(ch.field))
                      : "—",
                },
                {
                  key: "page",
                  header: "Page",
                  className: "table-col-nowrap",
                  render: (ch) => (ch.page !== null && ch.page !== undefined ? `p. ${ch.page}` : "—"),
                },
              ]}
              rows={flaggedChecks}
              getRowKey={(ch, ) => `${ch.doubt_id ?? ch.check ?? "chk"}-${ch.field ?? ""}-${ch.page ?? ""}`}
              emptyTitle="No flagged checks"
              emptyNextStep="No active checks were recorded on this record."
            />
          </Card>

          <Card aria-labelledby="notes-heading">
            <h2 id="notes-heading" className="section-title">
              Notes
            </h2>
            <p>{record.last_note ? cleanDisplayName(record.last_note) : "No notes recorded."}</p>
          </Card>
        </div>

        <div className="upload-stack">
          <Card aria-labelledby="history-heading">
            <h2 id="history-heading" className="section-title">
              Edit and approval history
            </h2>
            {events.length === 0 ? (
              <p>No edit or approval history yet.</p>
            ) : (
              <ul className="detail-list">
                {events.map((ev) => (
                  <li key={ev.event_id}>{describeEvent(ev)}</li>
                ))}
              </ul>
            )}
          </Card>

          <Card aria-labelledby="original-file-heading">
            <h2 id="original-file-heading" className="section-title">
              Original file
            </h2>
            <p>
              {(cleanDisplayName(record.file_name) || "File unavailable") + pageRangeText}
            </p>
            <FormActions>
              {record.file_id ? (
                <LinkButton href={`/api/runs/${runId}/files/${record.file_id}`}>Open original file</LinkButton>
              ) : null}
              <LinkButton to={`/runs/${runId}/records/${record.record_id}`}>Open PDF in review</LinkButton>
            </FormActions>
          </Card>
        </div>
      </div>
    </div>
  );
}
