import { useCallback, useEffect, useState, type RefObject } from "react";
import { Link } from "react-router";
import { ApiClientError, apiClient } from "../api/client";
import { formatUsd } from "../utils/format";
import type { HomeResponse } from "../api/types";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { FormActions } from "../components/FormActions";
import { Icon } from "../components/Icon";
import { LinkButton } from "../components/LinkButton";
import { PageHeader } from "../components/PageHeader";
import { ReasonChips } from "../components/ReasonChips";
import { EmptyState, ErrorState, LoadingState } from "../components/StateNotice";
import { StatTile } from "../components/StatTile";
import { StatusBadge } from "../components/StatusBadge";
import { Table } from "../components/Table";
import { useAppSession } from "../state/useAppSession";
import { cleanDisplayName } from "../utils/filename";
import { formatLocalDate, formatRunLabel } from "../utils/format";

export function HomePage({ headingRef }: { headingRef?: RefObject<HTMLHeadingElement | null> }) {
  const { publicSite } = useAppSession();
  const visitor = publicSite?.public === true;
  const { meta } = useAppSession();
  const [data, setData] = useState<HomeResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const loadHome = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await apiClient.getHome();
      setData(res);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to load home summary.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    apiClient
      .getHome()
      .then((res) => {
        if (!cancelled) {
          setData(res);
          setError(null);
          setLoading(false);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err instanceof ApiClientError ? err.message : "Failed to load home summary.");
          setLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, []);

  if (loading && !data) {
    return <LoadingState title="Loading home..." nextStep="Fetching your runs and review counts." />;
  }

  if (error && !data) {
    return (
      <div className="upload-stack">
        <ErrorState title="Could not load home" message={error} nextStep="Retry loading your summary." />
        <FormActions>
          <Button type="button" onClick={() => void loadHome()}>
            Retry
          </Button>
        </FormActions>
      </div>
    );
  }

  const summary = data!;
  const runningRuns = summary.running_runs ?? [];
  const recentRuns = summary.recent_runs ?? [];
  const waitingRecords = summary.waiting_records ?? [];
  const failedFiles = summary.failed_files ?? [];
  const waitingCount = summary.waiting_for_review_count ?? 0;
  const failedCount = summary.failed_files_count ?? 0;
  const isFirstUse =
    waitingCount === 0 && failedCount === 0 && runningRuns.length === 0 && recentRuns.length === 0;

  const monthly = summary.monthly_spend ?? {
    month: "",
    month_timezone: "local",
    spend_usd: 0,
    spend_inr: 0,
    limit_usd: null,
    limit_inr: null,
  };
  const nearLimit =
    typeof monthly.limit_usd === "number" &&
    monthly.limit_usd > 0 &&
    typeof monthly.spend_usd === "number" &&
    monthly.spend_usd >= 0.8 * monthly.limit_usd;

  const limitPct =
    typeof monthly.limit_usd === "number" &&
    monthly.limit_usd > 0 &&
    typeof monthly.spend_usd === "number"
      ? Math.min(100, Math.round((monthly.spend_usd / monthly.limit_usd) * 100))
      : null;

  const firstWaitingRunId = waitingRecords[0]?.run_id ?? recentRuns[0]?.run_id ?? null;
  const activeRun = runningRuns[0] ?? null;

  return (
    <div className="upload-stack">
      {nearLimit && !visitor ? (
        <div className="state-notice state-notice-warning" role="status">
          Monthly spending limit is nearly reached ({formatUsd(monthly.spend_usd)} / {formatUsd(monthly.limit_usd)}).
        </div>
      ) : null}

      {isFirstUse ? (
        <div className="upload-stack">
          <PageHeader>
            <h1 ref={headingRef} tabIndex={-1} className="page-title">
              Home
            </h1>
          </PageHeader>
          <EmptyState title="No runs yet" nextStep="Start your first run to extract safety data sheets." />
          <FormActions>
            <LinkButton to="/runs/new" variant="primary">
              New run
            </LinkButton>
            <LinkButton to="/help">Help guide</LinkButton>
          </FormActions>
        </div>
      ) : (
        <>
          <PageHeader>
              <div className="home-overview-top">
                <h1 ref={headingRef} id="home-heading" tabIndex={-1} className="page-title">
                  Home
                </h1>
                <span className="home-waiting-pill">
                  {waitingCount} waiting for review
                </span>
              </div>
              <FormActions>
                {waitingCount > 0 && firstWaitingRunId ? (
                  <LinkButton to={`/runs/${firstWaitingRunId}/review`} variant="primary">
                    <Icon name="check" size="sm" />
                    <span>Start reviewing ({waitingCount})</span>
                  </LinkButton>
                ) : null}
                <LinkButton to="/runs/new" variant={waitingCount > 0 ? "secondary" : "primary"}>
                  <Icon name="upload_file" size="sm" />
                  <span>New run</span>
                </LinkButton>
              </FormActions>
          </PageHeader>

          <div className="stat-tile-grid stat-tile-grid-lg">
              {waitingCount > 0 ? <StatTile label="Records waiting" value={waitingCount} /> : null}
              {activeRun
                ? (() => {
                    const total = activeRun.files_total ?? activeRun.file_count;
                    const done = activeRun.files_done ?? 0;
                    const pct = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 0;
                    return (
                      <StatTile label="Active run" value={`${done} of ${total} (${pct}%)`} />
                    );
                  })()
                : null}
              {failedCount > 0 ? <StatTile label="Failed records" value={failedCount} tone="danger" /> : null}
              {!visitor && typeof monthly.spend_usd === "number" && Number.isFinite(monthly.spend_usd) ? (
                <StatTile
                  label="Spend against limit"
                  value={
                    <>
                      {monthly.limit_usd !== null
                        ? `${formatUsd(monthly.spend_usd)} / ${formatUsd(monthly.limit_usd)}`
                        : `${formatUsd(monthly.spend_usd)} (no limit)`}
                      {limitPct !== null ? (
                        <progress className="home-progress-bar" max={100} value={limitPct} aria-label="Monthly spend" />
                      ) : null}
                    </>
                  }
                />
              ) : null}
          </div>

          <div className="home-split">
          <Card aria-labelledby="waiting-records-heading">
            <PageHeader>
              <h2 id="waiting-records-heading" className="section-title">
                Records waiting for review
              </h2>
              {firstWaitingRunId ? (
                <Link to={`/runs/${firstWaitingRunId}/results`}>Open results</Link>
              ) : null}
            </PageHeader>
            {waitingRecords.length === 0 ? (
              <p className="muted-note">No records waiting for review.</p>
            ) : (
              <Table
                caption="Records waiting for review"
                captionHidden
                columns={[
                  {
                    key: "record",
                    header: "Record and file",
                    render: (rec) => (
                      <div>
                        <div>
                          <strong>{cleanDisplayName(rec.title) || "Untitled record"}</strong>
                        </div>
                        <div className="muted-note">
                          {cleanDisplayName(rec.file_name) || "File unavailable"}
                          {typeof rec.page_from === "number" && typeof rec.page_to === "number"
                            ? ` (pp. ${rec.page_from}-${rec.page_to})`
                            : ""}
                        </div>
                        <div className="muted-note">{`Updated ${formatLocalDate(rec.updated_at)}`}</div>
                      </div>
                    ),
                  },
                  {
                    key: "lifecycle",
                    header: "Lifecycle",
                    className: "table-col-nowrap",
                    render: (rec) => <StatusBadge value={rec.lifecycle} />,
                  },
                  {
                    key: "reasons",
                    header: "Review reasons",
                    render: (rec) => <ReasonChips reasons={rec.flagged_reasons} maxVisible={1} />,
                  },
                  {
                    key: "action",
                    header: "Action",
                    render: (rec) => (
                      <LinkButton to={`/runs/${rec.run_id}/records/${rec.record_id}`}>Review</LinkButton>
                    ),
                  },
                ]}
                rows={waitingRecords}
                getRowKey={(rec) => rec.record_id}
              />
            )}
          </Card>

          <div className="home-side">
            <Card aria-labelledby="running-runs-heading">
              <h2 id="running-runs-heading" className="section-title">
                Runs in progress
              </h2>
              {runningRuns.length === 0 ? (
                <p className="muted-note">No runs in progress.</p>
              ) : (
                <div className="upload-stack">
                  {runningRuns.map((run) => {
                    const total = run.files_total ?? run.file_count;
                    const done = run.files_done ?? 0;
                    const pct = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 0;
                    return (
                      <div key={run.run_id} className="home-run-progress-item">
                        <PageHeader>
                          <span>
                            {done} / {total} files
                          </span>
                          <Link to={`/runs/${run.run_id}`}>Open progress</Link>
                        </PageHeader>
                        <progress className="home-progress-bar" max={100} value={pct} aria-label="Run progress" />
                        <div className="muted-note">
                          {visitor
                            ? null
                            : run.budget_usd !== null
                              ? `${formatUsd(run.spend_usd)} / ${formatUsd(run.budget_usd)} `
                              : `${formatUsd(run.spend_usd)} (no run budget) `}
                          ({run.run_id})
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </Card>

            <Card aria-labelledby="failed-files-heading">
              <h2 id="failed-files-heading" className="section-title">
                Failed files
              </h2>
              {failedFiles.length === 0 ? (
                <p className="muted-note">No failed files.</p>
              ) : (
                <ul className="detail-list">
                  {failedFiles.map((item) => (
                    <li key={item.record_id} className="home-failed-item">
                      <div>
                        <strong>{cleanDisplayName(item.file_name)}</strong>
                        <div className="muted-note">{cleanDisplayName(item.reason)}</div>
                      </div>
                      <Link to={`/runs/${item.run_id}`}>Retry in run</Link>
                    </li>
                  ))}
                </ul>
              )}
            </Card>
          </div>
          </div>

          <Card aria-labelledby="recent-runs-heading">
            <h2 id="recent-runs-heading" className="section-title">
              Recent runs
            </h2>
            <Table
              caption="Recent runs"
              captionHidden
              columns={[
                {
                  key: "started",
                  header: "Started",
                  render: (run) => (
                    <span title={run.run_id}>{formatRunLabel(run.run_id, run.created_at)}</span>
                  ),
                },
                {
                  key: "status",
                  header: "Status",
                  className: "table-col-nowrap",
                  render: (run) => (
                    <StatusBadge
                      value={
                        run.status_label ??
                        meta?.run_statuses?.find((s) => s.value === run.status)?.label ??
                        run.status
                      }
                    />
                  ),
                },
                { key: "files", header: "Files", render: (run) => run.file_count },
                ...(visitor
                  ? []
                  : [
                      {
                        key: "spend",
                        header: "Spend / Budget",
                        render: (run: (typeof recentRuns)[number]) =>
                          run.budget_usd !== null
                            ? `${formatUsd(run.spend_usd)} / ${formatUsd(run.budget_usd)}`
                            : `${formatUsd(run.spend_usd)}`,
                      },
                    ]),
                {
                  key: "actions",
                  header: "Actions",
                  render: (run) => (
                    <FormActions>
                      <LinkButton to={`/runs/${run.run_id}`} variant="link" inline>
                        Progress
                      </LinkButton>
                      <LinkButton to={`/runs/${run.run_id}/results`} variant="link" inline>
                        Results
                      </LinkButton>
                      <LinkButton to={`/runs/${run.run_id}/review`} variant="link" inline>
                        Review
                      </LinkButton>
                    </FormActions>
                  ),
                },
              ]}
              rows={recentRuns}
              getRowKey={(run) => run.run_id}
            />
          </Card>
        </>
      )}
    </div>
  );
}
