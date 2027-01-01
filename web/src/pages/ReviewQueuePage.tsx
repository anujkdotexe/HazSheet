import { useEffect, useMemo, useState, type RefObject } from "react";
import { useNavigate, useParams } from "react-router";
import { ApiClientError, apiClient } from "../api/client";
import type { MetaReason, ReviewRecord } from "../api/types";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { FilterBar } from "../components/FilterBar";
import { FormActions } from "../components/FormActions";
import { Icon } from "../components/Icon";
import { LinkButton } from "../components/LinkButton";
import { PageHeader } from "../components/PageHeader";
import { ReasonChips } from "../components/ReasonChips";
import { GroupByReasonSwitch, ReasonGroupHeader } from "../components/ReasonGroupHeader";
import { NO_FLAGGED_REASONS_LABEL, groupByPrimaryReason } from "../utils/reasonGroups";
import { ErrorState, LoadingState } from "../components/StateNotice";
import { StatusBadge } from "../components/StatusBadge";
import { Table, type TableColumn } from "../components/Table";
import { useAppSession } from "../state/useAppSession";
import { plainReason } from "../utils/fieldEntry";
import { cleanDisplayName, truncateDisplayName } from "../utils/filename";

interface ReviewQueuePageProps {
  headingRef: RefObject<HTMLHeadingElement | null>;
}

type QueueGroup = "all" | "easiest" | "mandatory";

function extractRecordTitle(rec: ReviewRecord): string {
  const titleObj = rec.current_record?.title ?? rec.current_record?.mock_title;
  if (titleObj && typeof titleObj === "object" && "value" in titleObj) {
    const val = (titleObj as { value?: unknown }).value;
    if (typeof val === "string" && val.trim()) {
      return val.trim();
    }
  }
  return cleanDisplayName(rec.file_name) || "Untitled record";
}

function hasMandatoryReason(rec: ReviewRecord, reasonsMeta: ReadonlyArray<MetaReason>): boolean {
  const mandatorySet = new Set(reasonsMeta.filter((r) => r.mandatory).map((r) => r.check));
  return (rec.flagged_checks ?? []).some((ch) => !ch.cleared && (ch.check ? mandatorySet.has(ch.check) : false));
}

function getPrimaryReasonForRecord(
  rec: ReviewRecord,
  reasonsMeta: ReadonlyArray<MetaReason>,
): { check: string; reason: string; mandatory: boolean } {
  if (rec.primary_reason) {
    return {
      check: rec.primary_reason_check ?? "",
      reason: rec.primary_reason,
      mandatory: Boolean(rec.primary_reason_mandatory),
    };
  }
  const active = (rec.flagged_checks ?? []).find((ch) => !ch.cleared);
  if (!active) {
    return { check: "", reason: NO_FLAGGED_REASONS_LABEL, mandatory: false };
  }
  const check = (active.check ?? "").trim();
  const metaItem = reasonsMeta.find((r) => r.check === check);
  return {
    check,
    reason: metaItem?.label || active.reason || check || NO_FLAGGED_REASONS_LABEL,
    mandatory: Boolean(metaItem?.mandatory),
  };
}

export function ReviewQueuePage({ headingRef }: ReviewQueuePageProps) {
  const { runId = "" } = useParams();
  const navigate = useNavigate();
  const { meta } = useAppSession();

  const [records, setRecords] = useState<ReviewRecord[]>([]);
  const [loadedRunId, setLoadedRunId] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [group, setGroup] = useState<QueueGroup>("all");
  const [groupByReason, setGroupByReason] = useState(false);

  const loading = Boolean(runId) && loadedRunId !== runId;

  useEffect(() => {
    let active = true;
    if (!runId) {
      return;
    }
    apiClient
      .getReviewRecords(runId)
      .then((res) => {
        if (active) {
          setRecords(res.records ?? []);
          setError(null);
        }
      })
      .catch((err: unknown) => {
        if (active) {
          setError(err instanceof ApiClientError ? err.message : "Could not load review queue.");
        }
      })
      .finally(() => {
        if (active) {
          setLoadedRunId(runId);
        }
      });

    return () => {
      active = false;
    };
  }, [runId]);

  const reasonsMeta = useMemo(() => meta?.reasons ?? [], [meta?.reasons]);
  const firstReadyStatus = meta?.system_statuses.find((s) => s.tone === "ready")?.value;
  const finishedSet = useMemo(() => new Set(meta?.finished_lifecycles ?? []), [meta?.finished_lifecycles]);

  const flaggedQueue = useMemo(() => {
    const activeCount = (rec: ReviewRecord) => (rec.flagged_checks ?? []).filter((ch) => !ch.cleared).length;
    const isFinished = (rec: ReviewRecord) => rec.is_finished === true || finishedSet.has(rec.lifecycle);
    const needing = records.filter(
      (rec) =>
        rec.rerun_conflict === true ||
        (!isFinished(rec) && (activeCount(rec) > 0 || (firstReadyStatus && rec.system_status !== firstReadyStatus))),
    );
    return [...needing].sort((a, b) => {
      const lenDiff = activeCount(a) - activeCount(b);
      if (lenDiff !== 0) {
        return lenDiff;
      }
      const aMand = hasMandatoryReason(a, reasonsMeta) ? 1 : 0;
      const bMand = hasMandatoryReason(b, reasonsMeta) ? 1 : 0;
      if (aMand !== bMand) {
        return aMand - bMand;
      }
      return a.record_id.localeCompare(b.record_id);
    });
  }, [finishedSet, firstReadyStatus, reasonsMeta, records]);

  const easiestCount = useMemo(
    () => flaggedQueue.filter((rec) => (rec.flagged_checks ?? []).filter((ch) => !ch.cleared).length === 1).length,
    [flaggedQueue],
  );
  const mandatoryCount = useMemo(
    () => flaggedQueue.filter((rec) => hasMandatoryReason(rec, reasonsMeta)).length,
    [flaggedQueue, reasonsMeta],
  );

  const visibleQueue = useMemo(() => {
    if (group === "easiest") {
      return flaggedQueue.filter((rec) => (rec.flagged_checks ?? []).filter((ch) => !ch.cleared).length === 1);
    }
    if (group === "mandatory") {
      return flaggedQueue.filter((rec) => hasMandatoryReason(rec, reasonsMeta));
    }
    return flaggedQueue;
  }, [flaggedQueue, group, reasonsMeta]);

  const queueIds = useMemo(() => visibleQueue.map((r) => r.record_id), [visibleQueue]);
  const reasonGroups = useMemo(
    () =>
      groupByReason
        ? groupByPrimaryReason(visibleQueue, (rec) => getPrimaryReasonForRecord(rec, reasonsMeta))
        : [],
    [groupByReason, reasonsMeta, visibleQueue],
  );
  const currentRecord = visibleQueue[0] ?? null;

  const columns = useMemo<ReadonlyArray<TableColumn<ReviewRecord>>>(
    () => [
      {
        key: "order",
        header: "Order",
        render: (row) => {
          const idx = visibleQueue.indexOf(row);
          return <span className="mono-text">{`${idx + 1} of ${visibleQueue.length}`}</span>;
        },
      },
      {
        key: "record",
        header: "Record & File",
        render: (row) => {
          const title = extractRecordTitle(row);
          const cleanedFile = cleanDisplayName(row.file_name) || "File unavailable";
          const pagesText =
            typeof row.page_from === "number" && typeof row.page_to === "number"
              ? ` · pp. ${row.page_from}-${row.page_to}`
              : "";
          return (
            <div>
              <div>{truncateDisplayName(title, 60)}</div>
              <div className="field-card-meta">
                {`${truncateDisplayName(cleanedFile, 45)}${pagesText}`}
              </div>
              {row.rerun_conflict ? (
                <div className="field-card-meta">Newer re-run result: decide on the record page</div>
              ) : null}
            </div>
          );
        },
      },
      {
        key: "lifecycle",
        header: "Lifecycle",
        className: "table-col-nowrap",
        render: (row) => <StatusBadge value={row.lifecycle} />,
      },
      {
        key: "case_type",
        header: "Case type",
        className: "table-col-case-type",
        render: (row) => {
          const ct =
            row.case_type ||
            (typeof row.current_record?.case_type === "string" ? row.current_record.case_type : "");
          return ct ? <ReasonChips reasons={[ct]} /> : null;
        },
      },
      {
        key: "reasons",
        header: "Flagged Reasons",
        render: (row) => {
          const isMand = hasMandatoryReason(row, reasonsMeta);
          const texts = (row.flagged_checks ?? [])
            .map((ch) => plainReason(ch.reason || ch.check || ""))
            .filter(Boolean);
          return (
            <ReasonChips
              reasons={texts}
              maxVisible={1}
              tone={isMand ? "danger" : "default"}
              emptyText={row.system_status || "Needs review"}
            />
          );
        },
      },
      {
        key: "action",
        header: "Action",
        render: (row) => (
          <FormActions as="span">
            {row.is_repeat_candidate ? (
              <LinkButton
                to={`/runs/${encodeURIComponent(runId)}/records/${encodeURIComponent(row.record_id)}/compare`}
                inline
              >
                Compare
              </LinkButton>
            ) : null}
            <LinkButton
              to={`/runs/${encodeURIComponent(runId)}/records/${encodeURIComponent(row.record_id)}`}
              state={{ queueIds }}
              inline
            >
              Review
            </LinkButton>
          </FormActions>
        ),
      },
    ],
    [queueIds, reasonsMeta, runId, visibleQueue],
  );

  function openRecord(rec: ReviewRecord) {
    navigate(`/runs/${encodeURIComponent(runId)}/records/${encodeURIComponent(rec.record_id)}`, {
      state: { queueIds },
    });
  }

  return (
    <section className="upload-stack" aria-labelledby="review-queue-heading">
      <PageHeader>
        <div>
          <h1 id="review-queue-heading" ref={headingRef} tabIndex={-1} className="page-title">
            {`Review queue: ${flaggedQueue.length} ${flaggedQueue.length === 1 ? "record" : "records"} left`}
          </h1>
        </div>
        <FormActions>
          {currentRecord ? (
            <LinkButton
              to={`/runs/${encodeURIComponent(runId)}/records/${encodeURIComponent(currentRecord.record_id)}`}
              state={{ queueIds }}
              variant="primary"
              inline
            >
              <Icon name="play_arrow" size="sm" />
              <span>Start review</span>
            </LinkButton>
          ) : null}
          <LinkButton to={`/runs/${encodeURIComponent(runId)}/results`} inline>
            View results
          </LinkButton>
        </FormActions>
      </PageHeader>

      {loading ? <LoadingState title="Loading review queue..." nextStep="Fetching flagged records." /> : null}
      {error ? (
        <ErrorState title="Could not load review queue" message={error} nextStep="Return to Results or refresh." />
      ) : null}

      {!loading && !error && flaggedQueue.length === 0 ? (
        <Card variant="summary" className="upload-stack" aria-label="Queue finished">
          <FormActions>
            <Icon name="check" size="lg" />
            <div>
              <h2>Review queue finished</h2>
              <p className="muted-text">All flagged records in this run have been reviewed.</p>
            </div>
          </FormActions>
          <FormActions>
            <LinkButton to={`/runs/${encodeURIComponent(runId)}/results`} variant="primary" inline>
              View results
            </LinkButton>
            <LinkButton to="/runs/new" inline>
              New run
            </LinkButton>
          </FormActions>
        </Card>
      ) : null}

      {!loading && !error && flaggedQueue.length > 0 ? (
        <>
          <div className="queue-groups-grid" role="group" aria-label="Queue groups">
            <Button
              type="button"
              className={group === "all" ? "queue-group-card queue-group-card-active" : "queue-group-card"}
              aria-pressed={group === "all"}
              onClick={() => setGroup("all")}
            >
              <span className="field-card-label">All flagged</span>
              <span className="stat-tile-value">{`${flaggedQueue.length} ${flaggedQueue.length === 1 ? "record" : "records"}`}</span>
            </Button>
            <Button
              type="button"
              className={group === "easiest" ? "queue-group-card queue-group-card-active" : "queue-group-card"}
              aria-pressed={group === "easiest"}
              onClick={() => setGroup("easiest")}
            >
              <span className="field-card-label">Easiest first (1 reason)</span>
              <span className="stat-tile-value">{`${easiestCount} ${easiestCount === 1 ? "record" : "records"}`}</span>
            </Button>
            <Button
              type="button"
              className={group === "mandatory" ? "queue-group-card queue-group-card-active" : "queue-group-card"}
              aria-pressed={group === "mandatory"}
              onClick={() => setGroup("mandatory")}
            >
              <span className="field-card-label">Approval needs a note</span>
              <span className="stat-tile-value notice-rejected">{`${mandatoryCount} ${mandatoryCount === 1 ? "record" : "records"}`}</span>
            </Button>
          </div>

          <FilterBar aria-label="Queue view">
            <GroupByReasonSwitch
              id="queue-group-by-reason"
              checked={groupByReason}
              onChange={setGroupByReason}
            />
          </FilterBar>

          {groupByReason && visibleQueue.length > 0 ? (
            <div className="reason-groups-stack">
              {reasonGroups.map((grp, idx) => {
                const headingId = `queue-reason-group-${idx}`;
                return (
                  <section key={`${grp.reason_check}-${grp.reason}-${idx}`} className="reason-group-section" aria-labelledby={headingId}>
                    <ReasonGroupHeader
                      headingId={headingId}
                      reason={grp.reason}
                      count={grp.count}
                      mandatory={grp.mandatory}
                    />
                    <Table
                      caption={grp.reason}
                      captionHidden
                      columns={columns}
                      rows={grp.records}
                      getRowKey={(row) => row.record_id}
                      selectedKey={currentRecord?.record_id ?? null}
                      onSelectRow={openRecord}
                    />
                  </section>
                );
              })}
            </div>
          ) : (
            <Table
              caption="Review queue"
              captionHidden
              columns={columns}
              rows={visibleQueue}
              getRowKey={(row) => row.record_id}
              selectedKey={currentRecord?.record_id ?? null}
              onSelectRow={openRecord}
              emptyTitle="No records in this filter"
              emptyNextStep="Select All flagged above to see all records."
            />
          )}
        </>
      ) : null}
    </section>
  );
}
