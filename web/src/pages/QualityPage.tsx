import { useCallback, useEffect, useState, type RefObject } from "react";
import { ApiClientError, apiClient } from "../api/client";
import type { QualityResponse } from "../api/types";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { FormActions } from "../components/FormActions";
import { FormField } from "../components/FormField";
import { LinkButton } from "../components/LinkButton";
import { PageHeader } from "../components/PageHeader";
import { EmptyState, ErrorState, LoadingState } from "../components/StateNotice";
import { StatTile } from "../components/StatTile";
import { StatusBadge } from "../components/StatusBadge";
import { Table } from "../components/Table";
import { useAppSession } from "../state/useAppSession";
import { largestRemainderPercentages } from "../utils/percentages";

export function QualityPage({ headingRef }: { headingRef?: RefObject<HTMLHeadingElement | null> }) {
  const { meta } = useAppSession();
  const [period, setPeriod] = useState("all");
  const [data, setData] = useState<QualityResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const loadQuality = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await apiClient.getQuality(period);
      setData(res);
    } catch (err) {
      setData(null);
      setError(err instanceof ApiClientError ? err.message : "Failed to load quality counts.");
    } finally {
      setLoading(false);
    }
  }, [period]);

  useEffect(() => {
    let cancelled = false;
    apiClient
      .getQuality(period)
      .then((res) => {
        if (!cancelled) {
          setData(res);
          setError(null);
          setLoading(false);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setData(null);
          setError(err instanceof ApiClientError ? err.message : "Failed to load quality counts.");
          setLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [period]);

  if (loading && !data) {
    return <LoadingState title="Loading quality counts..." nextStep="Fetching review and status totals." />;
  }

  if (error && !data) {
    return (
      <div className="upload-stack">
        <ErrorState title="Could not load quality counts" message={error} nextStep="Retry loading quality counts." />
        <FormActions>
          <Button type="button" onClick={() => void loadQuality()}>
            Retry
          </Button>
        </FormActions>
      </div>
    );
  }

  const quality = data!;
  const statusEntries = Object.entries(quality.status_counts ?? {}).filter(([, count]) => count > 0);
  const statusShares = largestRemainderPercentages(statusEntries.map(([, count]) => count));
  const statusRows = statusEntries.map(([st, count], idx) => ({
    label: st,
    count,
    pct: statusShares[idx] ?? 0,
  }));
  const lifecycleEntries = Object.entries(quality.lifecycle_counts ?? {}).filter(([, count]) => count > 0);
  const lifecycleShares = largestRemainderPercentages(lifecycleEntries.map(([, count]) => count));
  const lifecycleRows = lifecycleEntries.map(([lc, count], idx) => ({
    label: lc,
    count,
    pct: lifecycleShares[idx] ?? 0,
  }));

  return (
    <div className="upload-stack">
      <PageHeader>
        <h1 ref={headingRef} tabIndex={-1} className="page-title">
          Quality and review outcomes
        </h1>
        <FormField
          id="quality-period"
          label="Period"
          as="select"
          value={period}
          onChange={(next) => {
              setData(null); // never show another period's numbers
              setLoading(true);
              setPeriod(next);
            }}
          fieldClassName="filter-field"
          inputClassName="form-input"
          options={[
            { value: "7d", label: "Last 7 days" },
            { value: "30d", label: "Last 30 days" },
            { value: "90d", label: "Last 90 days" },
            { value: "all", label: "All time" },
          ]}
        />
      </PageHeader>

      {quality.not_enough_data ? (
        <div className="upload-stack">
          <EmptyState
            title="Not enough data for this period"
            nextStep={`At least ${quality.min_records_for_summary} records are needed (${quality.total_records} found).`}
          />
          <FormActions>
            <LinkButton to="/runs/new" variant="primary">
              New run
            </LinkButton>
            <LinkButton to="/help">Help guide</LinkButton>
          </FormActions>
        </div>
      ) : (
        <>
          <section className="stat-tile-grid" aria-label="Review outcome counts">
            <StatTile label="Total records" value={quality.total_records} />
            <StatTile label="Edited records" value={quality.edited_records_count} />
            <StatTile label="Signed off without edit" value={quality.approved_without_edit_count} />
            <StatTile label="Signed off with edit" value={quality.approved_with_edit_count} />
            <StatTile label="Returned for re-check" value={quality.sent_back_count} />
          </section>

          <div className="home-two-col">
            <Card aria-labelledby="quality-status-heading">
              <h2 id="quality-status-heading" className="section-title">
                Counts by status
              </h2>
              <Table
                caption="Counts by status"
                captionHidden
                columns={[
                  {
                    key: "status",
                    header: "Status",
                    render: (row) => <StatusBadge value={row.label} systemStatuses={meta?.system_statuses} />,
                  },
                  { key: "count", header: "Count", render: (row) => row.count },
                  {
                    key: "share",
                    header: "Share",
                    render: (row) => (
                      <div className="quality-share-cell">
                        <progress className="quality-share-bar" max={100} value={row.pct} aria-label={`${row.pct}%`} />
                        <span className="mono-text">{`${row.pct}%`}</span>
                      </div>
                    ),
                  },
                ]}
                rows={statusRows}
                getRowKey={(row) => row.label}
                emptyTitle="No status counts"
                emptyNextStep="No non-zero status counts in this period."
              />
            </Card>

            <Card aria-labelledby="quality-lifecycle-heading">
              <h2 id="quality-lifecycle-heading" className="section-title">
                Counts by lifecycle
              </h2>
              <Table
                caption="Counts by lifecycle"
                captionHidden
                columns={[
                  {
                    key: "lifecycle",
                    header: "Lifecycle",
                    render: (row) => <StatusBadge value={row.label} />,
                  },
                  { key: "count", header: "Count", render: (row) => row.count },
                  {
                    key: "share",
                    header: "Share",
                    render: (row) => (
                      <div className="quality-share-cell">
                        <progress className="quality-share-bar" max={100} value={row.pct} aria-label={`${row.pct}%`} />
                        <span className="mono-text">{`${row.pct}%`}</span>
                      </div>
                    ),
                  },
                ]}
                rows={lifecycleRows}
                getRowKey={(row) => row.label}
                emptyTitle="No lifecycle counts"
                emptyNextStep="No non-zero lifecycle counts in this period."
              />
            </Card>
          </div>
        </>
      )}
    </div>
  );
}
