import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState, type RefObject } from "react";
import { useParams } from "react-router";
import { ApiClientError, apiClient, notifyUnauthorized } from "../api/client";
import type { MetaField, ReviewRecord } from "../api/types";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { FormActions } from "../components/FormActions";
import { Icon } from "../components/Icon";
import { LinkButton } from "../components/LinkButton";
import { PageHeader } from "../components/PageHeader";
import type { PageKindInfo } from "../components/PageViewer";
import type { RawPositionItem } from "../components/pageViewerGeometry";
import { ErrorState, LoadingState } from "../components/StateNotice";
import { StatusBadge } from "../components/StatusBadge";
import { Table, type TableColumn } from "../components/Table";
import { useAppSession } from "../state/useAppSession";
import { formatFieldEntry } from "../utils/fieldEntry";
import { cleanDisplayName, truncateDisplayName } from "../utils/filename";

const LazyPageViewer = lazy(() =>
  import("../components/PageViewer").then((mod) => ({ default: mod.PageViewer })),
);

interface CompareRepeatPageProps {
  headingRef: RefObject<HTMLHeadingElement | null>;
}

const SNAKE_TOKEN_RE = /^[a-z0-9]+(?:_[a-z0-9]+)+$/;

function formatHumanScalar(val: string): string {
  if (!val) {
    return "";
  }
  if (SNAKE_TOKEN_RE.test(val)) {
    const spaced = val.replace(/_/g, " ").replace(/([a-zA-Z])(\d)/g, "$1 $2").trim();
    return spaced ? spaced.charAt(0).toUpperCase() + spaced.slice(1) : "";
  }
  return val;
}

function readFieldDisplay(raw: unknown, fieldKey: string): string {
  return formatHumanScalar(formatFieldEntry(raw, fieldKey).value);
}

function buildFieldValuesMap(rec: ReviewRecord | null, fields: ReadonlyArray<MetaField>): Record<string, string> {
  const map: Record<string, string> = {};
  if (!rec) {
    return map;
  }
  for (const field of fields) {
    const val = readFieldDisplay(rec.current_record?.[field.key], field.key);
    if (val) {
      map[field.key] = val;
    }
  }
  return map;
}

export function CompareRepeatPage({ headingRef }: CompareRepeatPageProps) {
  const { runId = "", recordId = "" } = useParams();
  const { meta } = useAppSession();
  const busyRef = useRef(false);

  const [record, setRecord] = useState<ReviewRecord | null>(null);
  const [otherRecord, setOtherRecord] = useState<ReviewRecord | null>(null);
  const [missingReason, setMissingReason] = useState<string | null>(null);
  const [leftPositions, setLeftPositions] = useState<RawPositionItem[]>([]);
  const [rightPositions, setRightPositions] = useState<RawPositionItem[]>([]);
  const [positionsFailed, setPositionsFailed] = useState(false);
  const [leftPages, setLeftPages] = useState<PageKindInfo[]>([]);
  const [rightPages, setRightPages] = useState<PageKindInfo[]>([]);
  const [loadedId, setLoadedId] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [conflictMessage, setConflictMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [differencesOnly, setDifferencesOnly] = useState(true);

  const loading = Boolean(recordId) && loadedId !== recordId;

  const applyCompareData = useCallback(
    async (data: {
      record: ReviewRecord;
      other_record: ReviewRecord | null;
      other_file_missing_reason: string | null;
    }) => {
      setRecord(data.record);
      setOtherRecord(data.other_record);
      setMissingReason(data.other_file_missing_reason);
      setError(null);
      setConflictMessage(null);
      setActionError(null);

      const leftPosPromise = apiClient.getRecordPositions(data.record.record_id).catch(() => null);
      const leftPagesPromise = data.record.file_id
        ? apiClient.getFilePages(runId, data.record.file_id).catch(() => ({ pages: [] }))
        : Promise.resolve({ pages: [] });
      const rightPosPromise = data.other_record
        ? apiClient.getRecordPositions(data.other_record.record_id).catch(() => null)
        : Promise.resolve({ positions: [] });
      const rightPagesPromise = data.other_record?.file_id
        ? apiClient.getFilePages(runId, data.other_record.file_id).catch(() => ({ pages: [] }))
        : Promise.resolve({ pages: [] });

      const [lp, lpg, rp, rpg] = await Promise.all([
        leftPosPromise,
        leftPagesPromise,
        rightPosPromise,
        rightPagesPromise,
      ]);
      setPositionsFailed(lp === null || rp === null);
      setLeftPositions(Array.isArray(lp?.positions) ? (lp.positions as RawPositionItem[]) : []);
      setLeftPages(Array.isArray(lpg.pages) ? (lpg.pages as PageKindInfo[]) : []);
      setRightPositions(Array.isArray(rp?.positions) ? (rp.positions as RawPositionItem[]) : []);
      setRightPages(Array.isArray(rpg.pages) ? (rpg.pages as PageKindInfo[]) : []);
    },
    [runId],
  );

  const loadCompare = useCallback(async () => {
    if (!recordId || !runId) {
      return;
    }
    try {
      const data = await apiClient.getCompareRecord(recordId);
      await applyCompareData(data);
    } catch (err: unknown) {
      if (err instanceof ApiClientError && err.status === 401) {
        notifyUnauthorized();
        return;
      }
      setError(err instanceof ApiClientError ? err.message : "Could not load comparison.");
    } finally {
      setLoadedId(recordId);
    }
  }, [applyCompareData, recordId, runId]);

  useEffect(() => {
    let active = true;
    if (!recordId || !runId) {
      return;
    }
    apiClient
      .getCompareRecord(recordId)
      .then((data) => {
        if (!active) {
          return;
        }
        return applyCompareData(data);
      })
      .catch((err: unknown) => {
        if (err instanceof ApiClientError && err.status === 401) {
          notifyUnauthorized();
          return;
        }
        if (active) {
          setError(err instanceof ApiClientError ? err.message : "Could not load comparison.");
        }
      })
      .finally(() => {
        if (active) {
          setLoadedId(recordId);
        }
      });
    return () => {
      active = false;
    };
  }, [applyCompareData, recordId, runId]);

  const fieldsList = useMemo<ReadonlyArray<MetaField>>(
    () => (meta?.fields ?? []).filter((f) => f.kind !== "list"),
    [meta?.fields],
  );
  const isReadOnly = record?.is_read_only === true;

  const comparisonRows = useMemo(() => {
    if (!record) {
      return [];
    }
    return fieldsList.map((field) => {
      const leftVal = readFieldDisplay(record.current_record?.[field.key], field.key);
      const rightVal = otherRecord ? readFieldDisplay(otherRecord.current_record?.[field.key], field.key) : "";
      const differs = Boolean(otherRecord && leftVal !== rightVal);
      return {
        key: field.key,
        label: field.label,
        leftVal,
        rightVal,
        differs,
      };
    });
  }, [fieldsList, otherRecord, record]);

  const diffCount = useMemo(
    () => comparisonRows.filter((row) => row.differs).length,
    [comparisonRows],
  );
  const visibleRows = useMemo(
    () => (differencesOnly && otherRecord ? comparisonRows.filter((row) => row.differs) : comparisonRows),
    [comparisonRows, differencesOnly, otherRecord],
  );

  const comparisonColumns = useMemo<ReadonlyArray<TableColumn<(typeof comparisonRows)[number]>>>(
    () => [
      {
        key: "field",
        header: "Field",
        render: (row) => row.label,
      },
      {
        key: "this_file",
        header: record
          ? `This file: ${truncateDisplayName(cleanDisplayName(record.file_name) || "File", 40)}${
              typeof record.page_from === "number" && typeof record.page_to === "number"
                ? ` (pp. ${record.page_from}-${record.page_to})`
                : ""
            }`
          : "This file",
        render: (row) => row.leftVal || "—",
      },
      {
        key: "other_file",
        header: otherRecord
          ? `Other file: ${truncateDisplayName(cleanDisplayName(otherRecord.file_name) || "File", 40)}${
              typeof otherRecord.page_from === "number" && typeof otherRecord.page_to === "number"
                ? ` (pp. ${otherRecord.page_from}-${otherRecord.page_to})`
                : ""
            }`
          : "Other file",
        render: (row) => (otherRecord ? row.rightVal || "—" : "—"),
      },
      {
        key: "match",
        header: "Match",
        render: (row) =>
          otherRecord ? (
            <span className={row.differs ? "state-pill state-pill-warning" : "state-pill state-pill-done"}>
              {row.differs ? "Different" : "Same"}
            </span>
          ) : (
            "—"
          ),
      },
    ],
    [otherRecord, record],
  );

  const leftFieldMap = useMemo(() => buildFieldValuesMap(record, fieldsList), [fieldsList, record]);
  const rightFieldMap = useMemo(() => buildFieldValuesMap(otherRecord, fieldsList), [fieldsList, otherRecord]);

  const handleDecision = useCallback(
    async (decision: "repeat" | "different") => {
      if (!record || isReadOnly || busyRef.current) {
        return;
      }
      busyRef.current = true;
      setBusy(true);
      setActionError(null);
      setConflictMessage(null);
      try {
        const updated = await apiClient.setRepeatDecision(record.record_id, {
          decision,
          version: record.version,
        });
        setRecord(updated);
      } catch (err: unknown) {
        if (err instanceof ApiClientError && err.status === 401) {
          notifyUnauthorized();
          return;
        }
        if (err instanceof ApiClientError && err.status === 409) {
          setConflictMessage(err.message || "Record was modified by another request.");
          return;
        }
        setActionError(err instanceof ApiClientError ? err.message : "Could not save decision.");
      } finally {
        busyRef.current = false;
        setBusy(false);
      }
    },
    [isReadOnly, record],
  );

  const handleUndo = useCallback(async () => {
    if (!record || !record.repeat_decision || isReadOnly || busyRef.current) {
      return;
    }
    busyRef.current = true;
    setBusy(true);
    setActionError(null);
    setConflictMessage(null);
    try {
      const updated = await apiClient.undoRecord(record.record_id, {
        version: record.version,
        event_type: "repeat_decision",
      });
      setRecord(updated);
    } catch (err: unknown) {
      if (err instanceof ApiClientError && err.status === 401) {
        notifyUnauthorized();
        return;
      }
      if (err instanceof ApiClientError && err.status === 409) {
        setConflictMessage(err.message || "Record was modified by another request.");
        return;
      }
      setActionError(err instanceof ApiClientError ? err.message : "Could not undo decision.");
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  }, [isReadOnly, record]);

  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      if (!record || loading || error || isReadOnly) {
        return;
      }
      if (event.repeat || event.ctrlKey || event.metaKey || event.altKey) {
        return;
      }
      const target = event.target as HTMLElement | null;
      if (
        target &&
        (target.tagName === "INPUT" ||
          target.tagName === "TEXTAREA" ||
          target.tagName === "SELECT" ||
          target.isContentEditable)
      ) {
        return;
      }
      const key = event.key.toLowerCase();
      if (key === "r") {
        event.preventDefault();
        void handleDecision("repeat");
      } else if (key === "d") {
        event.preventDefault();
        void handleDecision("different");
      } else if (key === "u") {
        event.preventDefault();
        void handleUndo();
      }
    }

    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [error, handleDecision, handleUndo, isReadOnly, loading, record]);

  const recordTitle = record
    ? readFieldDisplay(record.current_record?.title, "title") || cleanDisplayName(record.file_name) || ""
    : "";

  const leftPdfUrl = record?.file_id
    ? `/api/runs/${encodeURIComponent(runId)}/files/${encodeURIComponent(record.file_id)}`
    : "";
  const rightPdfUrl = otherRecord?.file_id
    ? `/api/runs/${encodeURIComponent(runId)}/files/${encodeURIComponent(otherRecord.file_id)}`
    : "";

  return (
    <section className="upload-stack" aria-labelledby="compare-repeat-heading">
      <PageHeader className="compare-head">
        <FormActions>
          <LinkButton to={`/runs/${encodeURIComponent(runId)}/review`} inline>
            <Icon name="arrow_back" size="sm" />
            <span>Review queue</span>
          </LinkButton>
          <LinkButton
            to={`/runs/${encodeURIComponent(runId)}/records/${encodeURIComponent(recordId)}`}
            inline
          >
            Record
          </LinkButton>
          <h1 id="compare-repeat-heading" ref={headingRef} tabIndex={-1} className="page-title">
            {recordTitle ? `Compare repeat: ${truncateDisplayName(recordTitle, 60)}` : "Compare repeat"}
          </h1>
          {record ? (
            <>
              <StatusBadge value={record.system_status} systemStatuses={meta?.system_statuses} />
              {record.repeat_decision === "repeat" ? (
                <span className="state-pill state-pill-done">Marked repeat</span>
              ) : record.repeat_decision === "different" ? (
                <span className="state-pill state-pill-warning">Marked different</span>
              ) : null}
            </>
          ) : null}
        </FormActions>
        {record && !isReadOnly ? (
          <FormActions>
            <span className="review-shortcut-hint">R repeat · D different · U undo</span>
            {record.repeat_decision ? (
              <Button type="button" variant="secondary" disabled={busy} onClick={() => void handleUndo()}>
                Undo
              </Button>
            ) : null}
            <Button
              type="button"
              variant="secondary"
              disabled={busy}
              onClick={() => void handleDecision("different")}
            >
              Mark different
            </Button>
            <Button
              type="button"
              variant="primary"
              disabled={busy}
              onClick={() => void handleDecision("repeat")}
            >
              Mark repeat
            </Button>
          </FormActions>
        ) : null}
      </PageHeader>

      {conflictMessage ? (
        <PageHeader className="notice-rejected" role="alert">
          <span>{conflictMessage}</span>
          <Button type="button" variant="secondary" disabled={busy} onClick={() => void loadCompare()}>
            Reload
          </Button>
        </PageHeader>
      ) : null}

      {positionsFailed ? (
        <div className="notice-amber" role="status">
          Highlights could not be loaded. Check the values against the pages.
        </div>
      ) : null}

      {actionError ? (
        <div className="notice-rejected" role="alert">
          {actionError}
        </div>
      ) : null}

      {loading ? <LoadingState title="Loading comparison..." nextStep="Fetching both records and PDF files." /> : null}
      {error ? (
        <ErrorState
          title="Could not load comparison"
          message={error}
          nextStep="Return to the review queue or record view."
        />
      ) : null}

      {!loading && !error && record ? (
        <>
          <div className="review-split-grid">
            <Card variant="summary" className="upload-stack" aria-label="This file preview">
              <PageHeader>
                <span className="mono-text">
                  {`This file: ${truncateDisplayName(cleanDisplayName(record.file_name) || "File", 45)}`}
                </span>
              </PageHeader>
              {leftPdfUrl ? (
                <Suspense fallback={<LoadingState title="Loading PDF viewer..." nextStep="Preparing page view." />}>
                  <LazyPageViewer
                    pdfUrl={leftPdfUrl}
                    downloadUrl={leftPdfUrl}
                    positions={leftPositions}
                    fields={fieldsList}
                    fieldValues={leftFieldMap}
                    pagesMeta={leftPages}
                  />
                </Suspense>
              ) : (
                <ErrorState
                  title="This file cannot be shown"
                  message="No source PDF file is linked to this record."
                  nextStep="Return to the review queue or record view."
                />
              )}
            </Card>

            <Card variant="summary" className="upload-stack" aria-label="Other file preview">
              {otherRecord && rightPdfUrl ? (
                <>
                  <PageHeader>
                    <span className="mono-text">
                      {`Other file: ${truncateDisplayName(cleanDisplayName(otherRecord.file_name) || "File", 45)}`}
                    </span>
                    <LinkButton
                      to={`/runs/${encodeURIComponent(runId)}/records/${encodeURIComponent(otherRecord.record_id)}`}
                      inline
                    >
                      Open record
                    </LinkButton>
                  </PageHeader>
                  <Suspense fallback={<LoadingState title="Loading PDF viewer..." nextStep="Preparing page view." />}>
                    <LazyPageViewer
                      pdfUrl={rightPdfUrl}
                      downloadUrl={rightPdfUrl}
                      positions={rightPositions}
                      fields={fieldsList}
                      fieldValues={rightFieldMap}
                      pagesMeta={rightPages}
                    />
                  </Suspense>
                </>
              ) : (
                <ErrorState
                  title="The other file cannot be shown"
                  message={missingReason || "The matched file could not be loaded."}
                  nextStep="Review the current record or mark it as different."
                />
              )}
            </Card>
          </div>

          <Card as="div" variant="summary" className="upload-stack">
            <PageHeader>
              <h2>Field differences</h2>
              <FormActions>
                <span className="mono-text">
                  {otherRecord
                    ? `${diffCount} ${diffCount === 1 ? "difference" : "differences"} found`
                    : "Other file unavailable"}
                </span>
                {otherRecord ? (
                  <Button
                    type="button"
                    variant="secondary"
                    aria-pressed={differencesOnly}
                    onClick={() => setDifferencesOnly((prev) => !prev)}
                  >
                    {differencesOnly ? "Show all fields" : "Differences only"}
                  </Button>
                ) : null}
              </FormActions>
            </PageHeader>
            <Table
              caption="Field differences"
              captionHidden
              columns={comparisonColumns}
              rows={visibleRows}
              getRowKey={(row) => row.key}
              emptyTitle="No differences found"
              emptyNextStep="Click Show all fields to inspect matching values."
            />
          </Card>
        </>
      ) : null}
    </section>
  );
}
