import { Link, useParams } from "react-router";
import { adminApi } from "../../api/client";
import { Table } from "../../components/Table";
import { formatLocalDate, formatRunLabel } from "../../utils/format";
import { cleanDisplayName } from "../../utils/filename";
import { AdminHeader, type AdminPageProps } from "./AdminHeader";
import { LoadGate } from "./LoadGate";
import { useLoad } from "./useLoad";

const READ_ONLY_NOTE = "Read only. This view is logged.";

const userPath = (userId: string) => `/admin/users/${encodeURIComponent(userId)}`;

export function AdminUserRunsPage({ headingRef }: AdminPageProps) {
  const { userId = "" } = useParams();
  const { data, error } = useLoad(userId, () => adminApi.listUserRuns(userId));

  return (
    <div className="upload-stack">
      <AdminHeader headingRef={headingRef} title={`Runs of ${userId}`} />
      <p className="muted-note">{READ_ONLY_NOTE}</p>
      {!data ? (
        <LoadGate error={error} />
      ) : (
        <Table
          caption={`Runs of ${userId}`}
          captionHidden
          columns={[
            {
              key: "run",
              header: "Started",
              render: (r) => (
                <Link to={`${userPath(userId)}/runs/${encodeURIComponent(r.run_id)}`}>
                  {formatRunLabel(r.run_id, r.created_at)}
                </Link>
              ),
            },
            { key: "status", header: "Status", render: (r) => r.status },
            { key: "files", header: "Files", render: (r) => r.file_count },
          ]}
          rows={data.runs}
          getRowKey={(r) => r.run_id}
          emptyTitle="No runs"
          emptyNextStep="This user has no saved runs."
        />
      )}
    </div>
  );
}

export function AdminRunPage({ headingRef }: AdminPageProps) {
  const { userId = "", runId = "" } = useParams();
  const { data, error } = useLoad(`${userId}/${runId}`, () => adminApi.getUserRun(userId, runId));

  return (
    <div className="upload-stack">
      <AdminHeader headingRef={headingRef} title={`Run of ${userId}`} />
      <p className="muted-note">
        {READ_ONLY_NOTE} {data ? `Started ${formatLocalDate(data.created_at)}. Files: ${data.files.length}.` : null}{" "}
        <Link to={userPath(userId)}>All runs</Link>
      </p>
      {!data ? (
        <LoadGate error={error} />
      ) : (
        <Table
          caption="Records"
          captionHidden
          columns={[
            {
              key: "file",
              header: "File",
              render: (r) => (
                <Link to={`${userPath(userId)}/records/${encodeURIComponent(r.record_id)}`}>
                  {cleanDisplayName(r.file_name)}
                </Link>
              ),
            },
            { key: "pages", header: "Pages", render: (r) => `${r.page_from} to ${r.page_to}` },
            { key: "status", header: "Status", render: (r) => r.system_status },
            { key: "review", header: "Review", render: (r) => r.lifecycle },
          ]}
          rows={data.records}
          getRowKey={(r) => r.record_id}
          emptyTitle="No records"
          emptyNextStep="Nothing has been saved for this run."
        />
      )}
    </div>
  );
}
