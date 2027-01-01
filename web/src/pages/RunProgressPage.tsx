import { useCallback, useEffect, useMemo, useRef, useState, type RefObject } from "react";
import { RunNotes } from "../components/RunNotes";
import { useLocation, useParams } from "react-router";
import { ApiClientError, apiClient } from "../api/client";
import { formatMoney } from "../utils/format";
import type { MonthlySpendResponse, RunFileProgress, RunProgressResponse } from "../api/types";
import { NoCapCheckbox } from "../components/NoCapCheckbox";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { Dialog } from "../components/Dialog";
import { FormActions } from "../components/FormActions";
import { FormField } from "../components/FormField";
import { Icon } from "../components/Icon";
import { LinkButton } from "../components/LinkButton";
import { LiveRegion } from "../components/LiveRegion";
import { PageHeader } from "../components/PageHeader";
import { ErrorState, LoadingState } from "../components/StateNotice";
import { StatTile } from "../components/StatTile";
import { StatusBadge, type StatusTone } from "../components/StatusBadge";
import { Table, type TableColumn } from "../components/Table";
import { useAppSession } from "../state/useAppSession";
import { cleanDisplayName, truncateDisplayName } from "../utils/filename";
import { plainStepLabel } from "../utils/stepLabels";

interface RunProgressPageProps {
  headingRef: RefObject<HTMLHeadingElement | null>;
}

interface RunLocationState {
  status?: string;
}

function formatElapsed(createdAt?: string, updatedAt?: string, currentStatus?: string, nowMs?: number): string {
  if (!createdAt) {
    return "—";
  }
  const startMs = Date.parse(createdAt);
  const endMs = currentStatus === "running" ? (nowMs ?? Date.now()) : (updatedAt ? Date.parse(updatedAt) : (nowMs ?? Date.now()));
  if (!Number.isFinite(startMs) || !Number.isFinite(endMs) || endMs < startMs) {
    return "0s";
  }
  const sec = Math.floor((endMs - startMs) / 1000);
  if (sec < 60) {
    return `${sec}s`;
  }
  const min = Math.floor(sec / 60);
  return `${min}m ${sec % 60}s`;
}

function describeFileState(file: RunFileProgress, runStatus: string, message?: string | null): string {
  const st = file.status;
  const detail = (file.extraction_status ?? "").toLowerCase();
  if (st === "waiting") {
    return "Queued";
  }
  if (st === "running") {
    if (detail.includes("read") || detail.includes("pdf")) {
      return "Reading";
    }
    if (detail.includes("check") || detail === "record") {
      return "Checking";
    }
    return "Extracting";
  }
  if (st === "finished") {
    return "Done";
  }
  if (st === "failed") {
    return "Failed";
  }
  if (st === "skipped") {
    return "Skipped";
  }
  if (st === "not_done") {
    if (runStatus === "stopped" && isBudgetStop(message)) {
      return "Stopped by spending limit";
    }
    if (runStatus === "interrupted") {
      return "Interrupted";
    }
    return "Stopped";
  }
  return plainStepLabel(st);
}

const END_STATUSES: ReadonlySet<string> = new Set(["finished", "failed", "stopped", "interrupted"]);

function isBudgetStop(message: string | null | undefined): boolean {
  return /^(Run stopped: )?spending limit/i.test(message ?? "");
}

function fileStatusTone(file: RunFileProgress, runStatus: string): StatusTone {
  const st = file.status;
  if (st === "finished") {
    return "ready";
  }
  if (st === "failed") {
    return "failed";
  }
  if (st === "running") {
    return "review";
  }
  if (st === "not_done" && (runStatus === "stopped" || runStatus === "interrupted")) {
    return "review";
  }
  return "unknown";
}

function runStatusTone(runStatus: string): StatusTone {
  if (runStatus === "finished") {
    return "ready";
  }
  if (runStatus === "failed") {
    return "failed";
  }
  if (runStatus === "running" || runStatus === "stopped" || runStatus === "interrupted") {
    return "review";
  }
  return "unknown";
}

function describeRunOutcome(runData: RunProgressResponse): { title: string; nextStep: string } | null {
  switch (runData.status) {
    case "running":
      // A message on a running run says why it has not started: it is waiting for its turn.
      return runData.message ? { title: "Waiting for another run", nextStep: runData.message } : null;
    case "finished":
      return {
        title: "Run completed",
        nextStep: "Open finished records to review results or download Excel/ZIP.",
      };
    case "stopped":
      if (!isBudgetStop(runData.message)) {
        return {
          title: "Run stopped",
          nextStep: "Click Resume run to continue remaining files without re-sending finished files.",
        };
      }
      return {
        title: "Stopped by the spending limit",
        nextStep: `Cap was ${formatMoney(
          runData.budget_usd,
          "$",
        )}. Increase the spending cap and click Resume run to continue without re-sending finished files.`,
      };
    case "interrupted":
      return {
        title: "Run interrupted",
        nextStep: "The server stopped while this run was active. Click Resume run to continue without re-sending finished files.",
      };
    case "failed":
      return {
        title: "Run failed",
        nextStep: runData.message || "The model provider may be unavailable. Click Retry failed to try remaining files.",
      };
    default:
      return null;
  }
}

export function RunProgressPage({ headingRef }: RunProgressPageProps) {
  const { publicSite } = useAppSession();
  const visitor = publicSite?.public === true;
  const { runId = "" } = useParams();
  const location = useLocation();
  const locationState = (location.state as RunLocationState | null) ?? null;
  const { meta } = useAppSession();

  const [runData, setRunData] = useState<RunProgressResponse | null>(null);
  const [monthlySpend, setMonthlySpend] = useState<MonthlySpendResponse | null>(null);
  const [loading, setLoading] = useState(Boolean(runId) && !locationState?.status);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [connectionLost, setConnectionLost] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [stoppingRequested, setStoppingRequested] = useState(false);
  const [stopDialogOpen, setStopDialogOpen] = useState(false);
  const [resumeDialogOpen, setResumeDialogOpen] = useState(false);
  const [noCapChecked, setNoCapChecked] = useState(false);
  const openResumeDialog = () => {
    setNoCapChecked(false); // the tick is given again each time
    setResumeDialogOpen(true);
  };
  const [resumeBudget, setResumeBudget] = useState("");
  const [nowMs, setNowMs] = useState(() => Date.now());
  const [actionBusy, setActionBusy] = useState(false);
  const [liveMessage, setLiveMessage] = useState("");

  const inFlightRef = useRef(false);
  const pollCountRef = useRef(0);
  const timerRef = useRef<number | null>(null);
  const prevStatusRef = useRef<string | null>(locationState?.status ?? null);
  const fetchStatusRef = useRef<(scheduleNext: boolean) => Promise<void>>(async () => undefined);

  const clearScheduledPoll = useCallback(() => {
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  const fetchStatus = useCallback(
    async (scheduleNext: boolean) => {
      if (!runId || inFlightRef.current) {
        return;
      }
      inFlightRef.current = true;
      try {
        const data = await apiClient.getRun(runId);
        setRunData(data);
        setConnectionLost(false);
        setLoadError(null);
        pollCountRef.current += 1;

        if (prevStatusRef.current === "running" && data.status !== "running") {
          setStoppingRequested(false);
          setLiveMessage(`Run ${data.run_id} finished with status: ${data.status}.`);
        }
        prevStatusRef.current = data.status;

        if (scheduleNext && !END_STATUSES.has(data.status) && !document.hidden) {
          const delayMs = pollCountRef.current >= 10 ? 5000 : 1000;
          clearScheduledPoll();
          timerRef.current = window.setTimeout(() => {
            void fetchStatusRef.current(true);
          }, delayMs);
        }
      } catch (err: unknown) {
        // one bad answer while a run is going must not end the polling
        const passing =
          err instanceof ApiClientError &&
          (err.status === 0 || (prevStatusRef.current === "running" && (err.status === 429 || err.status >= 500)));
        if (passing) {
          setConnectionLost(true);
          if (scheduleNext && !document.hidden) {
            clearScheduledPoll();
            timerRef.current = window.setTimeout(() => {
              void fetchStatusRef.current(true);
            }, 2000);
          }
        } else if (err instanceof ApiClientError) {
          setLoadError(
            err.status === 404
              ? `${err.message}. This run may have been deleted.`
              : err.message,
          );
        } else {
          setConnectionLost(true);
        }
      } finally {
        inFlightRef.current = false;
        setLoading(false);
      }
    },
    [clearScheduledPoll, runId],
  );

  useEffect(() => {
    fetchStatusRef.current = fetchStatus;
  }, [fetchStatus]);

  useEffect(() => {
    if (!runId) {
      return;
    }
    void Promise.resolve().then(() => {
      void fetchStatusRef.current(true);
    });
    apiClient
      .getMonthlySpend()
      .then((sp) => setMonthlySpend(sp))
      .catch(() => undefined);

    function handleVisibilityChange() {
      if (document.hidden) {
        clearScheduledPoll();
      } else if (prevStatusRef.current === "running") {
        void fetchStatusRef.current(true);
      }
    }

    document.addEventListener("visibilitychange", handleVisibilityChange);
    return () => {
      clearScheduledPoll();
      document.removeEventListener("visibilitychange", handleVisibilityChange);
    };
  }, [clearScheduledPoll, runId]);

  async function handleConfirmStop() {
    if (!runId) {
      return;
    }
    setActionBusy(true);
    setActionError(null);
    try {
      await apiClient.stopRun(runId);
      setStoppingRequested(true);
      setStopDialogOpen(false);
      setLiveMessage("Stop requested.");
    } catch (err: unknown) {
      setStopDialogOpen(false);
      setActionError(err instanceof ApiClientError ? err.message : "Could not stop run.");
    } finally {
      setActionBusy(false);
    }
  }

  async function handleConfirmResume() {
    if (!runId) {
      return;
    }
    setActionBusy(true);
    setActionError(null);
    const trimmed = resumeBudget.trim();
    const parsedBudget = trimmed === "" ? null : Number(trimmed);
    if (trimmed !== "" && (!Number.isFinite(parsedBudget) || (parsedBudget ?? 0) <= 0)) {
      setActionError("Spending cap must be a positive number.");
      setResumeDialogOpen(false);
      setActionBusy(false);
      return;
    }

    try {
      const fn = runData?.status === "failed" ? apiClient.retryFailedRun : apiClient.resumeRun;
      const noCap = parsedBudget === null && runData?.needs_no_cap === true && noCapChecked;
      await fn(runId, { confirm: true, budget_usd: parsedBudget, ...(noCap ? { no_cap: true } : {}) });
      setResumeDialogOpen(false);
      setStoppingRequested(false);
      setActionError(null);
      setLiveMessage("");
      setRunData((prev) => (prev ? { ...prev, status: "running", message: "" } : prev));
      setNowMs(Date.now());
      pollCountRef.current = 0;
      prevStatusRef.current = "running";
      clearScheduledPoll();
      if (inFlightRef.current) {
        timerRef.current = window.setTimeout(() => {
          void fetchStatusRef.current(true);
        }, 200);
      } else {
        await fetchStatus(true);
      }
    } catch (err: unknown) {
      setResumeDialogOpen(false);
      setActionError(err instanceof ApiClientError ? err.message : "Could not resume run.");
    } finally {
      setActionBusy(false);
    }
  }

  const files = useMemo(() => runData?.files ?? [], [runData?.files]);
  const currentStatus = runData?.status ?? locationState?.status ?? "unknown";

  useEffect(() => {
    if (currentStatus !== "running") {
      return;
    }
    const id = window.setInterval(() => setNowMs(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, [currentStatus]);
  const totalFiles = runData?.files_total ?? files.length;
  const doneFiles =
    runData?.files_done ?? files.filter((f) => f.status === "finished" || f.status === "failed" || f.status === "skipped").length;
  const progressPct = totalFiles > 0 ? Math.round((doneFiles / totalFiles) * 100) : 0;

  const summaryBuckets = useMemo(() => {
    let done = 0;
    let active = 0;
    let queued = 0;
    let failed = 0;
    for (const f of files) {
      if (f.status === "finished") {
        done += 1;
      } else if (f.status === "failed") {
        failed += 1;
      } else if (f.status === "running") {
        active += 1;
      } else {
        queued += 1;
      }
    }
    return { done, active, queued, failed };
  }, [files]);

  const firstReadyStatus = meta?.system_statuses.find((s) => s.tone === "ready")?.value;
  const resultsPath = `/runs/${encodeURIComponent(runId)}/results`;
  const filteredResultsPath = firstReadyStatus
    ? `${resultsPath}?status=${encodeURIComponent(firstReadyStatus)}`
    : resultsPath;

  const fileColumns = useMemo<ReadonlyArray<TableColumn<RunFileProgress>>>(
    () => [
      {
        key: "name",
        header: "File",
        sortable: true,
        sortValue: (row) => cleanDisplayName(row.name),
        render: (row) => {
          const cleaned = cleanDisplayName(row.name);
          return (
            <span className="mono-text" title={cleaned}>
              {truncateDisplayName(cleaned)}
            </span>
          );
        },
      },
      {
        key: "state",
        header: "State",
        sortable: true,
        sortValue: (row) => describeFileState(row, currentStatus, runData?.message),
        render: (row) => {
          const label = describeFileState(row, currentStatus, runData?.message);
          return <StatusBadge value={label} tone={fileStatusTone(row, currentStatus)} />;
        },
      },
      {
        key: "detail",
        header: "Detail",
        className: "table-col-nowrap",
        render: (row) =>
          row.extraction_status ? (
            <StatusBadge value={plainStepLabel(row.extraction_status)} systemStatuses={meta?.system_statuses} />
          ) : (
            <span>—</span>
          ),
      },
      {
        key: "action",
        header: "Action",
        render: (row) => {
          if (row.status === "finished") {
            return (
              <LinkButton to={resultsPath} variant="link" inline>
                View Records
              </LinkButton>
            );
          }
          if (row.status === "failed" && currentStatus !== "running") {
            return (
              <Button type="button" variant="link" onClick={openResumeDialog}>
                Retry failed
              </Button>
            );
          }
          return <span className="muted-text">—</span>;
        },
      },
    ],
    [currentStatus, meta?.system_statuses, runData?.message, resultsPath],
  );

  const outcomeNotice = runData ? describeRunOutcome(runData) : null;
  const statusDisplay =
    stoppingRequested && currentStatus === "running"
      ? "Stopping..."
      : (meta?.run_statuses?.find((s) => s.value === currentStatus)?.label ?? currentStatus);

  return (
    <section className="upload-stack" aria-labelledby="run-progress-heading">
      {publicSite?.public && runId ? <RunNotes runId={runId} /> : null}
      <PageHeader>
        <div>
          <h1 id="run-progress-heading" ref={headingRef} tabIndex={-1} className="page-title">
            Run progress
          </h1>
        </div>
        <FormActions>
          <Button type="button" variant="secondary" onClick={() => void fetchStatus(false)}>
            Refresh status
          </Button>
          {currentStatus === "running" ? (
            <Button
              type="button"
              variant="destructive"
              disabled={stoppingRequested || actionBusy}
              onClick={() => setStopDialogOpen(true)}
            >
              Stop run
            </Button>
          ) : null}
          {runData &&
          currentStatus !== "running" &&
          currentStatus !== "finished" &&
          (runData.files_to_send ?? 0) > 0 ? (
            <Button type="button" variant="secondary" disabled={actionBusy} onClick={openResumeDialog}>
              {currentStatus === "failed" ? "Retry failed" : "Resume run"}
            </Button>
          ) : null}
          <LinkButton to={filteredResultsPath} variant="primary" inline>
            Open finished records
          </LinkButton>
        </FormActions>
      </PageHeader>

      <LiveRegion message={liveMessage} />

      {loading ? <LoadingState title="Loading run..." nextStep="Fetching current run status." /> : null}
      {loadError ? (
        <div className="upload-stack">
          <ErrorState title="Could not load run" message={loadError} nextStep="Return to Run history or New run." />
          <FormActions>
            <LinkButton to="/runs">Run history</LinkButton>
          </FormActions>
        </div>
      ) : null}
      {connectionLost ? (
        <div className="signin-banner signin-banner-warning" role="status">
          <Icon name="warning" size="sm" />
          <p>Connection lost, retrying...</p>
        </div>
      ) : null}
      {actionError ? (
        <ErrorState title="Action could not be completed" message={actionError} nextStep="Review the message and try again." />
      ) : null}
      {outcomeNotice ? (
        <div className="signin-banner signin-banner-warning" role="status">
          <Icon name="schedule" size="sm" />
          <div>
            <h2>{outcomeNotice.title}</h2>
            <p>{outcomeNotice.nextStep}</p>
          </div>
        </div>
      ) : null}

      <Card variant="summary" className="upload-stack" aria-label="Overall progress">
        <PageHeader>
          <FormActions>
            <span>{`${doneFiles} of ${totalFiles} files processed (${progressPct}%)`}</span>
            <StatusBadge value={statusDisplay} tone={runStatusTone(currentStatus)} />
            <span className="muted-note" title={runId}>{runId}</span>
          </FormActions>
        </PageHeader>

        <div className="stat-tile-grid">
          <StatTile label="Elapsed" value={formatElapsed(runData?.created_at, runData?.updated_at, currentStatus, nowMs)} />
          {!visitor && typeof runData?.spend_usd === "number" && Number.isFinite(runData.spend_usd) ? (
            <StatTile
              label="Spend so far (estimate)"
              value={`${formatMoney(runData.spend_usd, "$")}${
                typeof runData.spend_inr === "number" && Number.isFinite(runData.spend_inr)
                  ? ` (₹${runData.spend_inr.toFixed(2)})`
                  : ""
              }${runData.budget_usd !== null && runData.budget_usd !== undefined ? ` / $${runData.budget_usd}` : ""}`}
            />
          ) : null}
          {!visitor && monthlySpend && typeof monthlySpend.spend_usd === "number" && Number.isFinite(monthlySpend.spend_usd) ? (
            <StatTile
              label={`Month ${monthlySpend.month}`}
              value={`${formatMoney(monthlySpend.spend_usd, "$")}${
                monthlySpend.limit_usd !== null ? ` / $${monthlySpend.limit_usd}` : ""
              }`}
            />
          ) : null}
        </div>

        <progress
          className="themed-progress themed-progress-lg"
          max={100}
          value={progressPct}
          aria-valuenow={progressPct}
          aria-valuetext={`${doneFiles} of ${totalFiles} files processed`}
          aria-label="Run progress"
        />
        {runData?.backup_key_used ? (
          <p className="muted-text">
            {`Backup key used after ${runData.backup_key_used.calls_after_switch} calls: ${runData.backup_key_used.reason}`}
          </p>
        ) : null}

        <div className="stat-tile-grid">
          <StatTile label="Done" value={summaryBuckets.done} tone="ready" />
          <StatTile label="Active" value={summaryBuckets.active} />
          <StatTile label="Queued / Stopped" value={summaryBuckets.queued} tone="warning" />
          <StatTile label="Failed" value={summaryBuckets.failed} tone="danger" />
        </div>
      </Card>

      <Table
        caption="Per-file run progress"
        columns={fileColumns}
        rows={files}
        getRowKey={(row) => row.file_id}
        emptyTitle="No files in this run"
        emptyNextStep="Start a new run from the New run page."
      />

      <FormActions>
        <LinkButton to={resultsPath}>Open Results</LinkButton>
        <LinkButton to="/runs/new">Start another run</LinkButton>
      </FormActions>

      <Dialog
        open={stopDialogOpen}
        title="Stop run"
        variant="destructive"
        confirmLabel="Stop run"
        busy={actionBusy}
        onConfirm={() => void handleConfirmStop()}
        onClose={() => setStopDialogOpen(false)}
      >
        <p>Stop this run? Already finished files will be kept so you can resume later.</p>
      </Dialog>

      <Dialog
        open={resumeDialogOpen}
        title={currentStatus === "failed" ? "Retry failed files" : "Resume run"}
        confirmLabel="Confirm and continue"
        busy={actionBusy}
        onConfirm={() => void handleConfirmResume()}
        onClose={() => setResumeDialogOpen(false)}
        confirmDisabled={runData?.needs_no_cap === true && !resumeBudget.trim() && !noCapChecked}
      >
        <p>{`${runData?.files_to_send ?? 0} file(s) will be sent. Already finished files will not be re-sent.`}</p>
        <FormField
          id="resume-budget"
          label="Spending cap (USD)"
          type="number"
          value={resumeBudget}
          onChange={setResumeBudget}
          helpText="Optional updated cap for this run."
        />
        {runData?.needs_no_cap && !resumeBudget.trim() ? (
          <NoCapCheckbox checked={noCapChecked} onChange={setNoCapChecked} />
        ) : null}
      </Dialog>
    </section>
  );
}
