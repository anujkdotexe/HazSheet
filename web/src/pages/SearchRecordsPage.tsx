import { useCallback, useEffect, useRef, useState, type RefObject } from "react";
import { Link } from "react-router";
import { ApiClientError, apiClient } from "../api/client";
import type { SearchResponse } from "../api/types";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { FilterBar } from "../components/FilterBar";
import { FormActions } from "../components/FormActions";
import { FormField } from "../components/FormField";
import { LinkButton } from "../components/LinkButton";
import { PageHeader } from "../components/PageHeader";
import { EmptyState, ErrorState, LoadingState } from "../components/StateNotice";
import { StatusBadge } from "../components/StatusBadge";
import { Table } from "../components/Table";
import { useAppSession } from "../state/useAppSession";
import { cleanDisplayName } from "../utils/filename";
import { formatLocalDate, formatRunLabel } from "../utils/format";
import { useDebouncedCallback } from "../utils/useDebouncedCallback";

export function SearchRecordsPage({ headingRef }: { headingRef?: RefObject<HTMLHeadingElement | null> }) {
  const { meta } = useAppSession();
  const [query, setQuery] = useState("");
  const [debouncedQuery, setDebouncedQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [lifecycleFilter, setLifecycleFilter] = useState("");
  const [sortBy, setSortBy] = useState("updated_at");
  const [order, setOrder] = useState("desc");
  const [offset, setOffset] = useState(0);
  const limit = 50;

  const [data, setData] = useState<SearchResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const requestSeqRef = useRef(0);

  const { debounced: scheduleQueryChange, cancel: cancelQueryDebounce } = useDebouncedCallback((val: string) => {
    setDebouncedQuery(val);
    setOffset(0);
  }, 250);

  const loadSearch = useCallback(async () => {
    const seq = ++requestSeqRef.current;
    setLoading(true);
    setError(null);
    try {
      const res = await apiClient.searchRecords({
        q: debouncedQuery.trim() || undefined,
        status: statusFilter || undefined,
        lifecycle: lifecycleFilter || undefined,
        sort: sortBy,
        order,
        limit,
        offset,
      });
      if (seq === requestSeqRef.current) {
        setData(res);
      }
    } catch (err) {
      if (seq === requestSeqRef.current) {
        setData(null);
        setError(err instanceof ApiClientError ? err.message : "Failed to search records.");
      }
    } finally {
      if (seq === requestSeqRef.current) {
        setLoading(false);
      }
    }
  }, [debouncedQuery, statusFilter, lifecycleFilter, sortBy, order, offset]);

  useEffect(() => {
    let cancelled = false;
    const seq = ++requestSeqRef.current;
    apiClient
      .searchRecords({
        q: debouncedQuery.trim() || undefined,
        status: statusFilter || undefined,
        lifecycle: lifecycleFilter || undefined,
        sort: sortBy,
        order,
        limit,
        offset,
      })
      .then((res) => {
        if (!cancelled && seq === requestSeqRef.current) {
          setData(res);
          setError(null);
          setLoading(false);
        }
      })
      .catch((err) => {
        if (!cancelled && seq === requestSeqRef.current) {
          setData(null);
          setError(err instanceof ApiClientError ? err.message : "Failed to search records.");
          setLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [debouncedQuery, statusFilter, lifecycleFilter, sortBy, order, offset]);

  const resetFilters = () => {
    cancelQueryDebounce();
    setQuery("");
    setDebouncedQuery("");
    setStatusFilter("");
    setLifecycleFilter("");
    setSortBy("updated_at");
    setOrder("desc");
    setOffset(0);
  };

  if (loading && !data) {
    return <LoadingState title="Loading records..." nextStep="Searching across your runs." />;
  }

  if (error && !data) {
    return (
      <div className="upload-stack">
        <ErrorState title="Could not search records" message={error} nextStep="Retry loading records." />
        <FormActions>
          <Button type="button" onClick={() => void loadSearch()}>
            Retry
          </Button>
        </FormActions>
      </div>
    );
  }

  const rows = data?.rows ?? [];
  const total = data?.total ?? 0;

  return (
    <div className="upload-stack">
      <PageHeader>
        <h1 ref={headingRef} tabIndex={-1} className="page-title">
          Search records
        </h1>
        <LinkButton to="/downloads">Downloads</LinkButton>
      </PageHeader>

      <Card aria-label="Search filters">
        <FilterBar>
          <div className="filter-field">
            <label htmlFor="search-q">Search</label>
            <input
              id="search-q"
              type="search"
              value={query}
              placeholder="Product, file, supplier, or run"
              onChange={(e) => {
                const nextVal = e.target.value;
                setQuery(nextVal);
                scheduleQueryChange(nextVal);
              }}
            />
          </div>
          <FormField
            id="search-status"
            label="Status"
            as="select"
            value={statusFilter}
            onChange={(val) => {
              setStatusFilter(val);
              setOffset(0);
            }}
            fieldClassName="filter-field"
            inputClassName="form-input"
            options={[
              { value: "", label: "All" },
              ...(meta?.system_statuses ?? []).map((st) => ({ value: st.value, label: st.value })),
            ]}
          />
          <FormField
            id="search-lifecycle"
            label="Lifecycle"
            as="select"
            value={lifecycleFilter}
            onChange={(val) => {
              setLifecycleFilter(val);
              setOffset(0);
            }}
            fieldClassName="filter-field"
            inputClassName="form-input"
            options={[
              { value: "", label: "All" },
              ...(meta?.lifecycle_values ?? []).map((lc) => ({ value: lc, label: lc })),
            ]}
          />
          <FormField
            id="search-sort"
            label="Sort by"
            as="select"
            value={sortBy}
            onChange={(val) => {
              setSortBy(val);
              setOffset(0);
            }}
            fieldClassName="filter-field"
            inputClassName="form-input"
            options={[
              { value: "updated_at", label: "Updated" },
              { value: "file_name", label: "File name" },
              { value: "system_status", label: "Status" },
              { value: "lifecycle", label: "Lifecycle" },
              { value: "run_id", label: "Run" },
            ]}
          />
          <FormField
            id="search-order"
            label="Order"
            as="select"
            value={order}
            onChange={(val) => {
              setOrder(val);
              setOffset(0);
            }}
            fieldClassName="filter-field"
            inputClassName="form-input"
            options={[
              { value: "desc", label: sortBy === "updated_at" ? "Newest first" : "Z to A" },
              { value: "asc", label: sortBy === "updated_at" ? "Oldest first" : "A to Z" },
            ]}
          />
          <FormActions>
            <Button type="button" onClick={resetFilters}>
              Reset filters
            </Button>
          </FormActions>
        </FilterBar>
      </Card>

      {error ? (
        <div className="state-notice state-notice-error" role="alert">
          {error}
        </div>
      ) : null}

      <Card aria-labelledby="search-results-heading">
        <PageHeader>
          <h2 id="search-results-heading" className="section-title">
            Records ({total})
          </h2>
        </PageHeader>
        {rows.length === 0 ? (
          <div className="upload-stack">
            <EmptyState
              title="No matching records found"
              nextStep="Reset filters or try a different search term."
            />
            <FormActions>
              <Button type="button" onClick={resetFilters}>
                Reset filters
              </Button>
              <LinkButton to="/help">Help guide</LinkButton>
            </FormActions>
          </div>
        ) : (
          <Table
            caption="Search records"
            captionHidden
            columns={[
              {
                key: "record",
                header: "Product and file",
                className: "table-col-product",
                render: (rec) => (
                  <div>
                    <div>{cleanDisplayName(rec.title || rec.file_name) || "Untitled record"}</div>
                    <div className="muted-note">
                      {cleanDisplayName(rec.file_name) || "File unavailable"}
                      {typeof rec.page_from === "number" && typeof rec.page_to === "number"
                        ? ` (pp. ${rec.page_from}-${rec.page_to})`
                        : ""}
                    </div>
                  </div>
                ),
              },
              {
                key: "supplier",
                header: "Supplier",
                className: "table-col-supplier",
                render: (rec) => cleanDisplayName(rec.supplier || "—"),
              },
              {
                key: "status",
                header: "Status",
                className: "table-col-nowrap",
                render: (rec) => <StatusBadge value={rec.system_status} systemStatuses={meta?.system_statuses} />,
              },
              {
                key: "lifecycle",
                header: "Lifecycle",
                className: "table-col-nowrap",
                render: (rec) => <StatusBadge value={rec.lifecycle} />,
              },
              {
                key: "run",
                header: "Run",
                className: "table-col-nowrap",
                render: (rec) => (
                  <Link to={`/runs/${rec.run_id}/results`} title={rec.run_id}>
                    {formatRunLabel(rec.run_id, rec.run_created_at)}
                  </Link>
                ),
              },
              {
                key: "updated",
                header: "Updated",
                className: "table-col-secondary",
                render: (rec) => formatLocalDate(rec.updated_at),
              },
              {
                key: "actions",
                header: "Actions",
                className: "table-col-actions",
                render: (rec) => (
                  <FormActions>
                    <LinkButton to={`/runs/${rec.run_id}/records/${rec.record_id}`}>Review</LinkButton>
                    <LinkButton to={`/runs/${rec.run_id}/records/${rec.record_id}/detail`}>Detail</LinkButton>
                  </FormActions>
                ),
              },
            ]}
            rows={rows}
            getRowKey={(rec) => rec.record_id}
          />
        )}

        {total > limit ? (
          <FormActions>
            <Button type="button" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - limit))}>
              Previous
            </Button>
            <Button
              type="button"
              disabled={offset + limit >= total}
              onClick={() => setOffset(offset + limit)}
            >
              Next
            </Button>
          </FormActions>
        ) : null}
      </Card>
    </div>
  );
}
