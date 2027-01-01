import { useCallback, useEffect, useState, type RefObject } from "react";
import { ApiClientError, apiClient } from "../api/client";
import type { HomeRunItem, SavedExportItem } from "../api/types";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { FilterBar } from "../components/FilterBar";
import { FormActions } from "../components/FormActions";
import { FormField } from "../components/FormField";
import { LinkButton } from "../components/LinkButton";
import { PageHeader } from "../components/PageHeader";
import { EmptyState, ErrorState, LoadingState } from "../components/StateNotice";
import { Table } from "../components/Table";
import { formatBytes, formatLocalDate, formatRunLabel } from "../utils/format";

export function DownloadsPage({ headingRef }: { headingRef?: RefObject<HTMLHeadingElement | null> }) {
  const [runs, setRuns] = useState<HomeRunItem[]>([]);
  const [selectedRunId, setSelectedRunId] = useState("");
  const [exportsList, setExportsList] = useState<SavedExportItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [building, setBuilding] = useState(false);
  const [buildError, setBuildError] = useState<string | null>(null);
  const [exportWarnings, setExportWarnings] = useState<string | null>(null);

  const loadData = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [runsRes, expRes] = await Promise.all([apiClient.listRuns({ limit: 200 }), apiClient.listExports()]);
      setRuns(runsRes.runs);
      if (runsRes.runs.length > 0 && !selectedRunId) {
        setSelectedRunId(runsRes.runs[0].run_id);
      }
      setExportsList(expRes.exports);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to load downloads.");
    } finally {
      setLoading(false);
    }
  }, [selectedRunId]);

  useEffect(() => {
    let cancelled = false;
    Promise.all([apiClient.listRuns({ limit: 200 }), apiClient.listExports()])
      .then(([runsRes, expRes]) => {
        if (!cancelled) {
          setRuns(runsRes.runs);
          if (runsRes.runs.length > 0) {
            setSelectedRunId(runsRes.runs[0].run_id);
          }
          setExportsList(expRes.exports);
          setError(null);
          setLoading(false);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err instanceof ApiClientError ? err.message : "Failed to load downloads.");
          setLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const handleBuildExport = async (mode: "ready_only" | "ready_unapproved" | "everything", format: "xlsx" | "zip") => {
    if (!selectedRunId || building) {
      return;
    }
    setBuilding(true);
    setBuildError(null);
    setExportWarnings(null);
    try {
      const file = await apiClient.exportRun(selectedRunId, { mode, format });
      setExportWarnings(file.warnings);
      const url = URL.createObjectURL(file.blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = file.filename ?? `run_${selectedRunId}_${mode}.${format}`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      const expRes = await apiClient.listExports();
      setExportsList(expRes.exports);
    } catch (err) {
      setBuildError(err instanceof ApiClientError ? err.message : "Failed to build export.");
    } finally {
      setBuilding(false);
    }
  };

  const selectedRunActive = runs.find((r) => r.run_id === selectedRunId)?.status === "running";

  if (loading) {
    return <LoadingState title="Loading downloads..." nextStep="Checking saved exports on disk." />;
  }

  if (error) {
    return (
      <div className="upload-stack">
        <ErrorState title="Could not load downloads" message={error} nextStep="Retry loading downloads." />
        <FormActions>
          <Button type="button" onClick={() => void loadData()}>
            Retry
          </Button>
        </FormActions>
      </div>
    );
  }

  return (
    <div className="upload-stack">
      <PageHeader>
        <h1 ref={headingRef} tabIndex={-1} className="page-title">
          Downloads
        </h1>
      </PageHeader>

      {runs.length === 0 ? (
        <Card aria-label="No runs available">
          <div className="upload-stack">
            <EmptyState title="No runs yet" nextStep="Start a run first to export results." />
            <FormActions>
              <LinkButton to="/runs/new" variant="primary">
                New run
              </LinkButton>
              <LinkButton to="/help">Help guide</LinkButton>
            </FormActions>
          </div>
        </Card>
      ) : (
        <Card aria-label="Select run for export">
          <FilterBar>
            <FormField
              id="export-run-select"
              label="Run"
              as="select"
              value={selectedRunId}
              onChange={(runId) => {
                setSelectedRunId(runId);
                setExportWarnings(null);
                setBuildError(null);
              }}
              fieldClassName="filter-field"
              inputClassName="form-input"
              options={runs.map((r) => ({
                value: r.run_id,
                label: `${formatRunLabel(r.run_id, r.created_at)} (${r.status_label ?? r.status})`,
              }))}
            />
          </FilterBar>

          {building ? (
            <div className="state-notice state-notice-info" role="status">
              Building export...
            </div>
          ) : null}

          {exportWarnings ? (
            <div className="state-notice state-notice-info" role="status">
              {`Export warnings: ${exportWarnings}`}
            </div>
          ) : null}

          {selectedRunActive ? (
            <div className="state-notice state-notice-info" role="status">
              This run is still running. Export is available when it ends.
            </div>
          ) : null}

          {buildError ? (
            <div className="state-notice state-notice-error" role="alert">
              {buildError}
            </div>
          ) : null}

          <div className="home-two-col">
            <Card as="article">
              <h2 className="section-title">Ready only</h2>
              <p className="muted-note">
                Only records a person approved.
              </p>
              <FormActions>
                <Button
                  type="button"
                  variant="primary"
                  disabled={building || !selectedRunId || selectedRunActive}
                  onClick={() => void handleBuildExport("ready_only", "xlsx")}
                >
                  Download Excel
                </Button>
                <Button
                  type="button"
                  disabled={building || !selectedRunId || selectedRunActive}
                  onClick={() => void handleBuildExport("ready_only", "zip")}
                >
                  Download ZIP
                </Button>
              </FormActions>
            </Card>

            <Card as="article">
              <h2 className="section-title">Ready, not yet approved</h2>
              <p className="muted-note">
                Records marked Ready by the system that no person has approved. The file says they are not approved.
              </p>
              <FormActions>
                <Button
                  type="button"
                  disabled={building || !selectedRunId || selectedRunActive}
                  onClick={() => void handleBuildExport("ready_unapproved", "xlsx")}
                >
                  Download Excel
                </Button>
                <Button
                  type="button"
                  disabled={building || !selectedRunId || selectedRunActive}
                  onClick={() => void handleBuildExport("ready_unapproved", "zip")}
                >
                  Download ZIP
                </Button>
              </FormActions>
            </Card>

            <Card as="article">
              <h2 className="section-title">Everything with status</h2>
              <p className="muted-note">Every file from the run with its current status.</p>
              <FormActions>
                <Button
                  type="button"
                  variant="primary"
                  disabled={building || !selectedRunId || selectedRunActive}
                  onClick={() => void handleBuildExport("everything", "xlsx")}
                >
                  Download Excel
                </Button>
                <Button
                  type="button"
                  disabled={building || !selectedRunId || selectedRunActive}
                  onClick={() => void handleBuildExport("everything", "zip")}
                >
                  Download ZIP
                </Button>
              </FormActions>
            </Card>
          </div>
        </Card>
      )}

      <Card aria-labelledby="saved-exports-heading">
        <h2 id="saved-exports-heading" className="section-title">
          Saved exports on disk
        </h2>
        {exportsList.length === 0 ? (
          <EmptyState
            title="No exports on disk"
            nextStep={
              runs.length === 0
                ? "Exports will appear here after you complete a run."
                : "Generate an export above to save it here."
            }
          />
        ) : (
          <Table
            caption="Saved exports on disk"
            captionHidden
            columns={[
              { key: "filename", header: "File", render: (item) => item.filename },
              { key: "run_id", header: "Run", render: (item) => item.run_id },
              { key: "format", header: "Format", render: (item) => item.format.toUpperCase() },
              { key: "size", header: "Size", render: (item) => formatBytes(item.size_bytes) },
              { key: "created", header: "Generated", render: (item) => formatLocalDate(item.created_at) },
              {
                key: "action",
                header: "Action",
                render: (item) => <LinkButton href={item.download_url}>Download</LinkButton>,
              },
            ]}
            rows={exportsList}
            getRowKey={(item) => `${item.run_id}-${item.filename}`}
          />
        )}
      </Card>
    </div>
  );
}
