import { useCallback, useEffect, useRef, useState, type RefObject } from "react";
import { useNavigate } from "react-router";
import { ApiClientError, apiClient } from "../api/client";
import { formatUsd } from "../utils/format";
import type { HomeRunItem, RunProgressResponse } from "../api/types";
import { NoCapCheckbox } from "../components/NoCapCheckbox";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { Dialog } from "../components/Dialog";
import { FilterBar } from "../components/FilterBar";
import { FormActions } from "../components/FormActions";
import { FormField } from "../components/FormField";
import { LinkButton } from "../components/LinkButton";
import { PageHeader } from "../components/PageHeader";
import { EmptyState, ErrorState, LoadingState } from "../components/StateNotice";
import { StatusBadge } from "../components/StatusBadge";
import { Table } from "../components/Table";
import { cleanDisplayName } from "../utils/filename";
import { formatRunLabel } from "../utils/format";
import { useAppSession } from "../state/useAppSession";

export function RunHistoryPage({ headingRef }: { headingRef?: RefObject<HTMLHeadingElement | null> }) {
  const { publicSite } = useAppSession();
  const visitor = publicSite?.public === true;
  const { meta } = useAppSession();
  const navigate = useNavigate();
  const [statusFilter, setStatusFilter] = useState("");
  const [runs, setRuns] = useState<HomeRunItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [deleteTarget, setDeleteTarget] = useState<HomeRunItem | null>(null);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [deleteBusy, setDeleteBusy] = useState(false);

  const [rerunTarget, setRerunTarget] = useState<HomeRunItem | null>(null);
  const [rerunFiles, setRerunFiles] = useState<RunProgressResponse["files"]>([]);
  const [selectedFileId, setSelectedFileId] = useState("");
  const [noCapChecked, setNoCapChecked] = useState(false);
  const [replaceEdits, setReplaceEdits] = useState(false);
  const [rerunError, setRerunError] = useState<string | null>(null);
  const [rerunBusy, setRerunBusy] = useState(false);

  const rerunRequestRef = useRef("");

  const loadRuns = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await apiClient.listRuns({ status: statusFilter || undefined, limit: 100 });
      setRuns(res.runs);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to load run history.");
    } finally {
      setLoading(false);
    }
  }, [statusFilter]);

  useEffect(() => {
    let cancelled = false;
    apiClient
      .listRuns({ status: statusFilter || undefined, limit: 100 })
      .then((res) => {
        if (!cancelled) {
          setRuns(res.runs);
          setError(null);
          setLoading(false);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err instanceof ApiClientError ? err.message : "Failed to load run history.");
          setLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [statusFilter]);

  const openRerunDialog = async (run: HomeRunItem) => {
    setRerunTarget(run);
    setRerunFiles([]);
    setSelectedFileId("");
    setReplaceEdits(false);
    setNoCapChecked(false);
    setRerunError(null);
    rerunRequestRef.current = run.run_id;
    try {
      const detail = await apiClient.getRun(run.run_id);
      if (rerunRequestRef.current !== run.run_id) {
        return; // the dialog now belongs to another run
      }
      const files = detail.files ?? [];
      setRerunFiles(files);
      if (files.length > 0) {
        setSelectedFileId(files[0].file_id);
      }
    } catch (err) {
      if (rerunRequestRef.current !== run.run_id) {
        return;
      }
      setRerunError(err instanceof ApiClientError ? err.message : "Failed to load run files.");
    }
  };

  const handleConfirmDelete = async () => {
    if (!deleteTarget || deleteBusy) {
      return;
    }
    setDeleteBusy(true);
    setDeleteError(null);
    try {
      await apiClient.deleteRun(deleteTarget.run_id, true);
      setRuns((prev) => prev.filter((r) => r.run_id !== deleteTarget.run_id));
      setDeleteTarget(null);
    } catch (err) {
      setDeleteError(err instanceof ApiClientError ? err.message : "Failed to delete run.");
    } finally {
      setDeleteBusy(false);
    }
  };

  const handleConfirmRerun = async () => {
    if (!rerunTarget || !selectedFileId || rerunBusy) {
      return;
    }
    setRerunBusy(true);
    setRerunError(null);
    try {
      await apiClient.rerunFile(rerunTarget.run_id, selectedFileId, {
        confirm: true,
        replace_edits: replaceEdits,
        ...(rerunTarget.needs_no_cap && noCapChecked ? { no_cap: true } : {}),
      });
      const targetId = rerunTarget.run_id;
      setRerunTarget(null);
      navigate(`/runs/${encodeURIComponent(targetId)}`);
    } catch (err) {
      setRerunError(err instanceof ApiClientError ? err.message : "Failed to start re-run.");
    } finally {
      setRerunBusy(false);
    }
  };

  if (loading && runs.length === 0) {
    return <LoadingState title="Loading run history..." nextStep="Fetching your past and active runs." />;
  }

  if (error && runs.length === 0) {
    return (
      <div className="upload-stack">
        <ErrorState title="Could not load run history" message={error} nextStep="Retry loading run history." />
        <FormActions>
          <Button type="button" onClick={() => void loadRuns()}>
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
          Run history
        </h1>
        <LinkButton to="/runs/new" variant="primary">
          New run
        </LinkButton>
      </PageHeader>

      <Card aria-label="Run history filters">
        <FilterBar>
          <FormField
            id="history-status"
            label="Outcome"
            as="select"
            value={statusFilter}
            onChange={setStatusFilter}
            fieldClassName="filter-field"
            inputClassName="form-input"
            options={[
              { value: "", label: "All" },
              ...(meta?.run_statuses ?? []).map((st) => ({
                value: st.value,
                label: st.label,
              })),
            ]}
          />
        </FilterBar>
      </Card>

      {error ? (
        <div className="state-notice state-notice-error" role="alert">
          {error}
        </div>
      ) : null}

      <Card aria-labelledby="history-list-heading">
        <h2 id="history-list-heading" className="section-title">
          Past and active runs ({runs.length})
        </h2>
        {runs.length === 0 ? (
          <div className="upload-stack">
            <EmptyState title="No runs yet" nextStep="Start a new run to see history here." />
            <FormActions>
              <LinkButton to="/runs/new" variant="primary">
                New run
              </LinkButton>
              <LinkButton to="/help">Help guide</LinkButton>
            </FormActions>
          </div>
        ) : (
          <Table
            caption="Past and active runs"
            captionHidden
            columns={[
              {
                key: "started",
                header: "Started",
                render: (run) => (
                  <div>
                    <div>{formatRunLabel(run.run_id, run.created_at)}</div>
                    <div className="muted-note">{run.run_id}</div>
                  </div>
                ),
              },
              {
                key: "files",
                header: "Files",
                className: "table-col-nowrap",
                render: (run) => `${run.file_count} ${run.file_count === 1 ? "file" : "files"}`,
              },
              ...(visitor
                ? []
                : [
                    {
                      key: "spend",
                      header: "Spend / Budget",
                      className: "table-col-nowrap",
                      render: (run: (typeof runs)[number]) =>
                        run.budget_usd !== null
                          ? `${formatUsd(run.spend_usd)} / ${formatUsd(run.budget_usd)}`
                          : formatUsd(run.spend_usd),
                    },
                  ]),
              {
                key: "outcome",
                header: "Outcome",
                className: "table-col-nowrap",
                render: (run) => (
                  <StatusBadge
                    value={
                      meta?.run_statuses?.find((s) => s.value === run.status)?.label ??
                      run.status_label ??
                      run.status
                    }
                  />
                ),
              },
              {
                key: "actions",
                header: "Actions",
                className: "table-col-actions",
                render: (run) => (
                  <FormActions className="history-actions">
                    <LinkButton to={`/runs/${run.run_id}/results`}>Open</LinkButton>
                    {visitor ? null : (
                      <Button type="button" onClick={() => void openRerunDialog(run)}>
                        Re-run file
                      </Button>
                    )}
                    <Button
                      type="button"
                      variant="destructive"
                      onClick={() => {
                        setDeleteError(null);
                        setDeleteTarget(run);
                      }}
                    >
                      Delete
                    </Button>
                  </FormActions>
                ),
              },
            ]}
            rows={runs}
            getRowKey={(run) => run.run_id}
          />
        )}
      </Card>

      <Dialog
        open={Boolean(deleteTarget)}
        title="Delete run"
        busy={deleteBusy}
        onClose={() => {
          if (!deleteBusy) {
            setDeleteTarget(null);
          }
        }}
      >
        <div className="upload-stack">
          <p>
            Deleting {deleteTarget?.run_id} permanently removes its uploaded files (when not shared by another run),
            outputs, exports, and review records from disk. The monthly spend ledger keeps its amounts.
          </p>
          {deleteError ? (
            <div className="state-notice state-notice-error" role="alert">
              {deleteError}
            </div>
          ) : null}
          <FormActions>
            <Button type="button" variant="destructive" disabled={deleteBusy} onClick={() => void handleConfirmDelete()}>
              Confirm delete
            </Button>
          </FormActions>
        </div>
      </Dialog>

      <Dialog
        open={Boolean(rerunTarget)}
        title="Re-run one file"
        busy={rerunBusy}
        onClose={() => {
          if (!rerunBusy) {
            setRerunTarget(null);
          }
        }}
      >
        <div className="upload-stack">
          <p>
            Re-running sends the selected file to the configured model ({rerunTarget?.model_name}) and counts toward
            your run budget and monthly spend limit.
          </p>
          {rerunTarget?.needs_no_cap ? <NoCapCheckbox checked={noCapChecked} onChange={setNoCapChecked} /> : null}
          <FormField
            id="rerun-file-select"
            label="File"
            as="select"
            value={selectedFileId}
            onChange={setSelectedFileId}
            fieldClassName="filter-field"
            inputClassName="form-input"
            options={rerunFiles.map((f) => ({
              value: f.file_id,
              label: cleanDisplayName(f.name),
            }))}
          />
          <label className="checkbox-row">
            <input
              type="checkbox"
              checked={replaceEdits}
              onChange={(e) => setReplaceEdits(e.target.checked)}
            />
            <span>Replace human edits and review decisions on this file</span>
          </label>
          {replaceEdits ? (
            <div className="notice-amber" role="note">
              Replacing edits permanently deletes human edits, lifecycle approvals, and earlier review decisions for
              this file.
            </div>
          ) : null}
          {rerunError ? (
            <div className="state-notice state-notice-error" role="alert">
              {rerunError}
            </div>
          ) : null}
          <FormActions>
            <Button
              type="button"
              variant="primary"
              disabled={rerunBusy || !selectedFileId || (rerunTarget?.needs_no_cap === true && !noCapChecked)}
              onClick={() => void handleConfirmRerun()}
            >
              Confirm re-run
            </Button>
          </FormActions>
        </div>
      </Dialog>
    </div>
  );
}
