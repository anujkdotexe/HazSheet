import { useCallback, useEffect, useMemo, useRef, useState, type RefObject } from "react";
import { RunNotes } from "../components/RunNotes";
import { useNavigate, useParams, useSearchParams } from "react-router";
import { ApiClientError, apiClient } from "../api/client";
import type { RunResultRow, RunResultsResponse } from "../api/types";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { FilterBar } from "../components/FilterBar";
import { FormActions } from "../components/FormActions";
import { FormField } from "../components/FormField";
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
import { cleanDisplayName, truncateDisplayName } from "../utils/filename";
import { useDebouncedCallback } from "../utils/useDebouncedCallback";

interface ResultsPageProps {
  headingRef: RefObject<HTMLHeadingElement | null>;
}

const PAGE_SIZE = 200;
const DEFAULT_RESULT_KEYS = new Set(["title", "manufacturer", "manufacturers", "supplier", "suppliers"]);

function formatCellScalar(raw: unknown): string {
  if (raw === null || raw === undefined) {
    return "";
  }
  if (Array.isArray(raw)) {
    return raw.map((item) => formatCellScalar(item)).filter(Boolean).join(", ");
  }
  if (typeof raw === "object") {
    const obj = raw as Record<string, unknown>;
    if ("value" in obj) {
      return formatCellScalar(obj.value);
    }
    if ("text" in obj) {
      return formatCellScalar(obj.text);
    }
    return "";
  }
  return cleanDisplayName(String(raw));
}

export function ResultsPage({ headingRef }: ResultsPageProps) {
  const { publicSite } = useAppSession();
  const { runId = "" } = useParams();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const { meta } = useAppSession();

  const statusFilter = searchParams.get("status") ?? "";
  const lifecycleFilter = searchParams.get("lifecycle") ?? "";
  const reasonFilter = searchParams.get("reason") ?? "";
  const caseTypeFilter = searchParams.get("case_type") ?? "";
  const urlSearch = searchParams.get("search") ?? "";
  const sortBy = searchParams.get("sort") ?? "seq";
  const order = searchParams.get("order") === "desc" ? "desc" : "asc";
  const groupByReason = searchParams.get("group_by") === "reason";
  const page = Math.max(0, Number.parseInt(searchParams.get("page") ?? "0", 10) || 0);

  const [searchInput, setSearchInput] = useState(urlSearch);
  const [data, setData] = useState<RunResultsResponse | null>(null);
  const [loadedKey, setLoadedKey] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [exportBusy, setExportBusy] = useState<string | null>(null);
  const [exportError, setExportError] = useState<string | null>(null);
  const [exportWarnings, setExportWarnings] = useState<string | null>(null);
  const [downloadMenuOpen, setDownloadMenuOpen] = useState(false);
  const downloadMenuRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!downloadMenuOpen) {
      return;
    }
    function handleOutside(e: MouseEvent) {
      if (downloadMenuRef.current && !downloadMenuRef.current.contains(e.target as Node)) {
        setDownloadMenuOpen(false);
      }
    }
    function handleKey(e: KeyboardEvent) {
      if (e.key === "Escape") {
        setDownloadMenuOpen(false);
      }
    }
    document.addEventListener("mousedown", handleOutside);
    window.addEventListener("keydown", handleKey);
    return () => {
      document.removeEventListener("mousedown", handleOutside);
      window.removeEventListener("keydown", handleKey);
    };
  }, [downloadMenuOpen]);

  const queryKey = `${runId}|${statusFilter}|${lifecycleFilter}|${reasonFilter}|${caseTypeFilter}|${urlSearch}|${sortBy}|${order}|${groupByReason ? "reason" : ""}|${page}`;
  const loading = Boolean(runId) && loadedKey !== queryKey;

  const updateParam = useCallback(
    (key: string, value: string) => {
      setSearchParams(
        (prev) => {
          const next = new URLSearchParams(prev);
          if (value) {
            next.set(key, value);
          } else {
            next.delete(key);
          }
          if (key !== "page") {
            next.delete("page");
          }
          return next;
        },
        { replace: true },
      );
    },
    [setSearchParams],
  );

  const { debounced: scheduleSearchParam, cancel: cancelSearchDebounce } = useDebouncedCallback((val: string) => {
    updateParam("search", val);
  }, 250);

  function handleSearchChange(value: string) {
    setSearchInput(value);
    scheduleSearchParam(value.trim());
  }

  function handleClearFilters() {
    cancelSearchDebounce();
    setSearchInput("");
    setSearchParams({}, { replace: true });
  }

  useEffect(() => {
    let active = true;
    if (!runId) {
      return;
    }
    apiClient
      .getRunResults(runId, {
        status: statusFilter || undefined,
        lifecycle: lifecycleFilter || undefined,
        reason: reasonFilter || undefined,
        case_type: caseTypeFilter || undefined,
        search: urlSearch || undefined,
        sort: sortBy,
        order,
        group_by: groupByReason ? "reason" : undefined,
        limit: PAGE_SIZE,
        offset: page * PAGE_SIZE,
      })
      .then((res) => {
        if (active) {
          setData(res);
          setError(null);
        }
      })
      .catch((err: unknown) => {
        if (active) {
          setData(null);
          setError(
            err instanceof ApiClientError
              ? err.status === 404
                ? `${err.message}. This run may have been deleted.`
                : err.message
              : "Could not load results.",
          );
        }
      })
      .finally(() => {
        if (active) {
          setLoadedKey(queryKey);
        }
      });

    return () => {
      active = false;
    };
  }, [runId, statusFilter, lifecycleFilter, reasonFilter, caseTypeFilter, urlSearch, sortBy, order, groupByReason, page, queryKey]);

  async function handleDownload(mode: "ready_only" | "ready_unapproved" | "everything", format: "xlsx" | "zip") {
    if (!runId) {
      return;
    }
    const key = `${mode}-${format}`;
    setExportBusy(key);
    setExportError(null);
    try {
      const file = await apiClient.exportRun(runId, { mode, format });
      setExportWarnings(file.warnings);
      const blobUrl = URL.createObjectURL(file.blob);
      const anchor = document.createElement("a");
      const safeRun = runId.replace(/[^A-Za-z0-9_-]/g, "_");
      anchor.href = blobUrl;
      anchor.download = file.filename ?? `run_${safeRun}_${mode}.${format}`;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(blobUrl);
    } catch (err: unknown) {
      setExportError(err instanceof ApiClientError ? err.message : "Export failed.");
    } finally {
      setExportBusy(null);
    }
  }

  const columns = useMemo<ReadonlyArray<TableColumn<RunResultRow>>>(() => {
    const mainFields = (meta?.fields ?? []).filter(
      (f) => f.main_column && DEFAULT_RESULT_KEYS.has((f.results_key ?? f.key).toLowerCase()),
    );
    const dynamicCols: TableColumn<RunResultRow>[] = mainFields.map((field) => {
      const rowKey = (field.results_key ?? field.key) as keyof RunResultRow;
      return {
        key: String(rowKey),
        header: field.label,
        render: (row) => {
          const val = formatCellScalar(row[rowKey]);
          return <span title={val}>{truncateDisplayName(val, 60) || "—"}</span>;
        },
      };
    });

    return [
      {
        key: "file_name",
        header: "File & Pages",
        render: (row) => {
          const cleaned = cleanDisplayName(row.file_name) || "File unavailable";
          const pages = row.page_from && row.page_to ? ` · pp. ${row.page_from}-${row.page_to}` : "";
          return (
            <span className="mono-text" title={cleaned}>
              {`${truncateDisplayName(cleaned, 45)}${pages}`}
            </span>
          );
        },
      },
      ...dynamicCols,
      {
        key: "system_status",
        header: "Status",
        className: "table-col-nowrap",
        render: (row) => <StatusBadge value={row.system_status} systemStatuses={meta?.system_statuses} />,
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
        render: (row) => (row.case_type ? <ReasonChips reasons={[row.case_type]} /> : null),
      },
      {
        key: "reason_count",
        header: "Review Reasons",
        render: (row) => <span className="mono-text">{row.reason_count}</span>,
      },
      {
        key: "edited",
        header: "Edited",
        render: (row) => <span>{row.edited ? "Edited" : "—"}</span>,
      },
    ];
  }, [meta?.fields, meta?.system_statuses]);

  const hasFilters = Boolean(statusFilter || lifecycleFilter || reasonFilter || caseTypeFilter || urlSearch || groupByReason);
  const totalRows = data?.total ?? 0;
  const totalPages = Math.max(1, Math.ceil(totalRows / PAGE_SIZE));
  const statusCounts = data?.status_counts ?? {};
  const lifecycleCounts = data?.lifecycle_counts ?? {};
  const wholeRunTotal = Object.values(statusCounts).reduce((sum, n) => sum + n, 0);
  const reasonGroups = useMemo(() => {
    if (!groupByReason || !data?.rows?.length) {
      return [];
    }
    if (data.groups && data.groups.length > 0) {
      return data.groups;
    }
    return groupByPrimaryReason(data.rows, (row) => ({
      check: row.primary_reason_check ?? "",
      reason: row.primary_reason || NO_FLAGGED_REASONS_LABEL,
      mandatory: Boolean(row.primary_reason_mandatory),
    }));
  }, [data, groupByReason]);

  return (
    <section className="upload-stack" aria-labelledby="results-heading">
      {publicSite?.public && runId ? <RunNotes runId={runId} /> : null}
      <PageHeader>
        <div>
          <h1 id="results-heading" ref={headingRef} tabIndex={-1} className="page-title">
            Results
          </h1>
          {data?.backup_key_used ? (
            <p className="muted-text">
              {`Backup key used after ${data.backup_key_used.calls_after_switch} calls: ${data.backup_key_used.reason}`}
            </p>
          ) : null}
        </div>
        {!error || data ? (
          <FormActions>
            <LinkButton to={`/runs/${encodeURIComponent(runId)}`} inline>
              Back to run progress
            </LinkButton>
            <LinkButton to={`/runs/${encodeURIComponent(runId)}/review`} variant="primary" inline>
              Open review queue
            </LinkButton>
            <div ref={downloadMenuRef} className="menu-anchor">
              <Button
                type="button"
                variant="secondary"
                aria-haspopup="menu"
                aria-expanded={downloadMenuOpen}
                busy={exportBusy !== null}
                disabled={exportBusy !== null}
                onClick={() => setDownloadMenuOpen((prev) => !prev)}
              >
                <Icon name="download" size="sm" />
                <span>Download</span>
              </Button>
              {downloadMenuOpen ? (
                <div className="menu-popover" role="menu" aria-label="Download options">
                  <Button
                    type="button"
                    role="menuitem"
                    variant="ghost"
                    disabled={exportBusy !== null}
                    onClick={() => {
                      setDownloadMenuOpen(false);
                      void handleDownload("ready_only", "xlsx");
                    }}
                  >
                    Ready only (Excel)
                  </Button>
                  <Button
                    type="button"
                    role="menuitem"
                    variant="ghost"
                    disabled={exportBusy !== null}
                    onClick={() => {
                      setDownloadMenuOpen(false);
                      void handleDownload("ready_only", "zip");
                    }}
                  >
                    Ready only (ZIP)
                  </Button>
                  <Button
                    type="button"
                    role="menuitem"
                    variant="ghost"
                    disabled={exportBusy !== null}
                    onClick={() => {
                      setDownloadMenuOpen(false);
                      void handleDownload("ready_unapproved", "xlsx");
                    }}
                  >
                    Ready, not yet approved (Excel)
                  </Button>
                  <Button
                    type="button"
                    role="menuitem"
                    variant="ghost"
                    disabled={exportBusy !== null}
                    onClick={() => {
                      setDownloadMenuOpen(false);
                      void handleDownload("ready_unapproved", "zip");
                    }}
                  >
                    Ready, not yet approved (ZIP)
                  </Button>
                  <Button
                    type="button"
                    role="menuitem"
                    variant="ghost"
                    disabled={exportBusy !== null}
                    onClick={() => {
                      setDownloadMenuOpen(false);
                      void handleDownload("everything", "xlsx");
                    }}
                  >
                    Everything with status (Excel)
                  </Button>
                  <Button
                    type="button"
                    role="menuitem"
                    variant="ghost"
                    disabled={exportBusy !== null}
                    onClick={() => {
                      setDownloadMenuOpen(false);
                      void handleDownload("everything", "zip");
                    }}
                  >
                    Everything with status (ZIP)
                  </Button>
                </div>
              ) : null}
            </div>
          </FormActions>
        ) : null}
      </PageHeader>

      {exportWarnings ? (
        <div className="state-notice state-notice-info" role="status">
          {`Export warnings: ${exportWarnings}`}
        </div>
      ) : null}
      {exportError ? (
        <ErrorState title="Download failed" message={exportError} nextStep="Try the download again." />
      ) : null}

      {!error || data ? (
        <Card variant="summary" className="results-controls" aria-label="Filters">
        <div className="status-filter-group" role="group" aria-label="Status filter">
          <Button
            type="button"
            className={!statusFilter ? "status-filter-pill status-filter-pill-active" : "status-filter-pill"}
            aria-pressed={!statusFilter}
            onClick={() => updateParam("status", "")}
          >
            {`All (${wholeRunTotal})`}
          </Button>
          {(meta?.system_statuses ?? []).map((st) => {
            const active = statusFilter === st.value;
            return (
              <Button
                key={st.value}
                type="button"
                className={active ? "status-filter-pill status-filter-pill-active" : "status-filter-pill"}
                aria-pressed={active}
                onClick={() => updateParam("status", st.value)}
              >
                {`${st.value} (${statusCounts[st.value] ?? 0})`}
              </Button>
            );
          })}
        </div>

        <FilterBar role="search" aria-label="Filter results">
          <div className="filter-field">
            <label className="form-label" htmlFor="filter-search">
              Search
            </label>
            <input
              id="filter-search"
              className="form-input"
              type="search"
              value={searchInput}
              onChange={(e) => handleSearchChange(e.target.value)}
              placeholder="File, title, supplier..."
            />
          </div>
          <FormField
            id="filter-lifecycle"
            label="Lifecycle"
            as="select"
            value={lifecycleFilter}
            onChange={(val) => updateParam("lifecycle", val)}
            fieldClassName="filter-field"
            inputClassName="form-input"
            options={[
              { value: "", label: "All lifecycles" },
              ...(meta?.lifecycle_values ?? []).map((lc) => ({
                value: lc,
                label: `${lc} (${lifecycleCounts[lc] ?? 0})`,
              })),
            ]}
          />
          <FormField
            id="filter-reason"
            label="Review reason"
            as="select"
            value={reasonFilter}
            onChange={(val) => updateParam("reason", val)}
            fieldClassName="filter-field"
            inputClassName="form-input"
            options={[
              { value: "", label: "All reasons" },
              ...(meta?.reasons ?? []).map((r) => ({
                value: r.check,
                label: r.label,
              })),
            ]}
          />
          <FormField
            id="filter-case-type"
            label="Case type"
            as="select"
            value={caseTypeFilter}
            onChange={(val) => updateParam("case_type", val)}
            fieldClassName="filter-field"
            inputClassName="form-input"
            options={[
              { value: "", label: "All" },
              ...(meta?.case_types ?? ["Repeat", "Possible repeat"]).map((ct) => ({
                value: ct,
                label: ct,
              })),
            ]}
          />
          <FormField
            id="filter-sort"
            label="Sort by"
            as="select"
            value={`${sortBy}:${order}`}
            disabled={groupByReason}
            onChange={(val) => {
              const [col, dir] = val.split(":");
              setSearchParams(
                (prev) => {
                  const next = new URLSearchParams(prev);
                  next.set("sort", col);
                  next.set("order", dir);
                  next.delete("page");
                  return next;
                },
                { replace: true },
              );
            }}
            fieldClassName="filter-field"
            inputClassName="form-input"
            options={[
              { value: "seq:asc", label: "Original order" },
              { value: "file_name:asc", label: "File name (A-Z)" },
              { value: "file_name:desc", label: "File name (Z-A)" },
              { value: "reason_count:desc", label: "Most reasons first" },
              { value: "system_status:asc", label: "Status" },
            ]}
          />
          <GroupByReasonSwitch
            id="results-group-by-reason"
            checked={groupByReason}
            onChange={(checked) => updateParam("group_by", checked ? "reason" : "")}
          />
          <FormActions>
            <Button type="button" variant="secondary" onClick={handleClearFilters}>
              Clear filters
            </Button>
          </FormActions>
        </FilterBar>
      </Card>
      ) : null}

      {loading ? <LoadingState title="Loading results..." nextStep="Fetching records for this run." /> : null}
      {error ? (
        <div className="upload-stack">
          <ErrorState title="Could not load results" message={error} nextStep="Return to Run history or adjust filters." />
          <FormActions>
            <LinkButton to="/runs">Run history</LinkButton>
          </FormActions>
        </div>
      ) : null}

      {!loading && data && (data.rows?.length ?? 0) === 0 ? (
        <div className="state-notice">
          <h2>{hasFilters ? "No rows match these filters" : "No records in this run yet"}</h2>
          <p>{hasFilters ? "Clear filters to view all records in this run." : "Records appear once extraction finishes."}</p>
          {hasFilters ? (
            <Button type="button" variant="secondary" onClick={handleClearFilters}>
              Clear filters
            </Button>
          ) : null}
        </div>
      ) : null}

      {data && (data.rows?.length ?? 0) > 0 ? (
        <>
          {groupByReason ? (
            <div className="reason-groups-stack">
              {reasonGroups.map((grp, idx) => {
                const headingId = `results-reason-group-${idx}`;
                return (
                  <section key={`${grp.reason_check}-${grp.reason}-${idx}`} className="reason-group-section" aria-labelledby={headingId}>
                    <ReasonGroupHeader
                      headingId={headingId}
                      reason={grp.reason}
                      count={grp.count}
                      mandatory={grp.mandatory}
                      continuesFromPrevious={grp.continues_from_previous}
                      continuesOnNext={grp.continues_on_next}
                    />
                    <Table
                      caption={grp.reason}
                      captionHidden
                      columns={columns}
                      rows={grp.records}
                      getRowKey={(row) => row.record_id}
                      onSelectRow={(row) => {
                        if (row.record_id) {
                          navigate(`/runs/${encodeURIComponent(runId)}/records/${encodeURIComponent(row.record_id)}`);
                        }
                      }}
                    />
                  </section>
                );
              })}
            </div>
          ) : (
            <Table
              caption="Run results"
              columns={columns}
              rows={data.rows ?? []}
              getRowKey={(row) => row.record_id}
              onSelectRow={(row) => {
                if (row.record_id) {
                  navigate(`/runs/${encodeURIComponent(runId)}/records/${encodeURIComponent(row.record_id)}`);
                }
              }}
            />
          )}
          <div className="table-footer-bar">
            <span className="mono-text">{`Showing ${data.offset + 1}-${data.offset + data.rows.length} of ${totalRows} (Page ${page + 1} of ${totalPages})`}</span>
            <FormActions>
              <Button type="button" variant="secondary" disabled={page <= 0} onClick={() => updateParam("page", String(page - 1))}>
                Previous page
              </Button>
              <Button
                type="button"
                variant="secondary"
                disabled={page + 1 >= totalPages}
                onClick={() => updateParam("page", String(page + 1))}
              >
                Next page
              </Button>
            </FormActions>
          </div>
        </>
      ) : null}
    </section>
  );
}
