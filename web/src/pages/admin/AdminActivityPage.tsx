import { useState } from "react";
import { adminApi } from "../../api/client";
import type { ActivityEntry } from "../../api/types";
import { Button } from "../../components/Button";
import { FilterBar } from "../../components/FilterBar";
import { FormActions } from "../../components/FormActions";
import { FormField } from "../../components/FormField";
import { Table } from "../../components/Table";
import { formatLocalDate } from "../../utils/format";
import { AdminHeader, type AdminPageProps } from "./AdminHeader";
import { LoadGate } from "./LoadGate";
import { useLoad } from "./useLoad";

const PAGE_SIZE = 50;

const ACTION_LABELS: Record<string, string> = {
  sign_in: "Signed in",
  sign_in_failed: "Failed sign in",
  user_added: "User added",
  user_disabled: "User disabled",
  user_enabled: "User enabled",
  password_reset: "Password reset",
  role_changed: "Role changed",
  tuning_permission_changed: "Tuning permission changed",
  approval: "Approval",
  review_decision: "Review decision",
  edit: "Edit",
  export: "Export",
  deletion: "Deletion",
  admin_view: "Admin viewed",
  record_prepared: "Record prepared",
  record_filed: "Record filed",
  run_started: "Run started",
  run_stop_requested: "Run stop requested",
  run_resumed: "Run resumed",
  file_rerun: "File run again",
};

const ACTION_OPTIONS = [
  { value: "", label: "All actions" },
  ...Object.entries(ACTION_LABELS).map(([value, label]) => ({ value, label })),
];

function itemText(entry: ActivityEntry): string {
  const parts = [
    entry.run_id ? `run ${entry.run_id}` : null,
    entry.record_id ? `record ${entry.record_id}` : null,
    entry.file_id && !entry.record_id ? `file ${entry.file_id}` : null,
  ];
  return parts.filter(Boolean).join(", ");
}

export function AdminActivityPage({ headingRef }: AdminPageProps) {
  const [filters, setFilters] = useState({ action: "", user: "", date_from: "", date_to: "" });
  const [offset, setOffset] = useState(0);
  const query = { ...filters, limit: PAGE_SIZE, offset };
  const { data, error } = useLoad(JSON.stringify(query), () => adminApi.getActivity(query));

  function setFilter(key: keyof typeof filters, value: string) {
    setOffset(0);
    setFilters((prev) => ({ ...prev, [key]: value }));
  }

  return (
    <div className="upload-stack">
      <AdminHeader headingRef={headingRef} title="Activity log" />
      <FilterBar>
        <FormField
          id="log-action"
          label="Action"
          as="select"
          value={filters.action}
          onChange={(v) => setFilter("action", v)}
          options={ACTION_OPTIONS}
          fieldClassName="filter-field"
        />
        <FormField
          id="log-user"
          label="User name"
          value={filters.user}
          onChange={(v) => setFilter("user", v)}
          fieldClassName="filter-field"
        />
        <FormField
          id="log-from"
          label="From"
          type="date"
          value={filters.date_from}
          onChange={(v) => setFilter("date_from", v)}
          fieldClassName="filter-field"
        />
        <FormField
          id="log-to"
          label="To"
          type="date"
          value={filters.date_to}
          onChange={(v) => setFilter("date_to", v)}
          fieldClassName="filter-field"
        />
      </FilterBar>
      {!data ? (
        <LoadGate error={error} />
      ) : (
        <>
          <Table
            caption="Activity log"
            captionHidden
            columns={[
              { key: "at", header: "When", render: (e) => formatLocalDate(e.at) },
              { key: "actor", header: "Who", render: (e) => e.actor },
              { key: "action", header: "Action", render: (e) => ACTION_LABELS[e.action] ?? e.action },
              { key: "target", header: "About user", render: (e) => e.target_user ?? "" },
              { key: "detail", header: "Detail", render: (e) => e.detail ?? "" },
              { key: "item", header: "Item", render: itemText },
            ]}
            rows={data.entries}
            getRowKey={(e) => String(e.entry_id)}
            emptyTitle="No entries"
            emptyNextStep="Change the filters."
          />
          <FormActions>
            <Button type="button" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}>
              Newer
            </Button>
            <Button type="button" disabled={offset + PAGE_SIZE >= data.total} onClick={() => setOffset(offset + PAGE_SIZE)}>
              Older
            </Button>
            <span className="muted-note">{`${data.total} entries`}</span>
          </FormActions>
        </>
      )}
    </div>
  );
}
