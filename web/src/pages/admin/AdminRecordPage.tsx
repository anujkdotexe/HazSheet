import { lazy, Suspense } from "react";
import { Link, useParams } from "react-router";
import { adminApi } from "../../api/client";
import type { RawPositionItem } from "../../components/pageViewerGeometry";
import { LoadingState } from "../../components/StateNotice";
import { useAppSession } from "../../state/useAppSession";
import { formatFieldEntry } from "../../utils/fieldEntry";
import { cleanDisplayName } from "../../utils/filename";
import { AdminHeader, type AdminPageProps } from "./AdminHeader";
import { LoadGate } from "./LoadGate";
import { useLoad } from "./useLoad";

const PageViewer = lazy(() => import("../../components/PageViewer").then((mod) => ({ default: mod.PageViewer })));

/** One record of another user: the PDF and the values, with nothing that can change either. */
export function AdminRecordPage({ headingRef }: AdminPageProps) {
  const { userId = "", recordId = "" } = useParams();
  const { meta } = useAppSession();
  const { data, error } = useLoad(`${userId}/${recordId}`, () => adminApi.getUserRecord(userId, recordId));

  if (!data) {
    return (
      <div className="upload-stack">
        <AdminHeader headingRef={headingRef} title={`Record of ${userId}`} />
        <LoadGate error={error} />
      </div>
    );
  }

  const { record } = data;
  const fields = meta?.fields ?? [];
  const values: Record<string, string> = {};
  for (const field of fields) {
    const { value } = formatFieldEntry(record.current_record?.[field.key], field.key);
    if (value) values[field.key] = value;
  }
  const fileUrl = adminApi.userFileUrl(userId, record.run_id, record.file_id);

  return (
    <div className="upload-stack review-page">
      <AdminHeader headingRef={headingRef} title={cleanDisplayName(record.file_name)} />
      <p className="muted-note">
        Read only. This view is logged. Owner: {userId}. {record.system_status}, {record.lifecycle}.{" "}
        <Link to={`/admin/users/${encodeURIComponent(userId)}/runs/${encodeURIComponent(record.run_id)}`}>
          Back to the run
        </Link>
      </p>
      <div className="review-split-grid review-panes">
        <section className="review-pdf-pane" aria-label="PDF source document">
          <Suspense fallback={<LoadingState title="Loading PDF viewer..." nextStep="Preparing page view." />}>
            <PageViewer
              key={record.record_id}
              firstPage={record.page_from}
              lastPage={record.page_to}
              pdfUrl={fileUrl}
              downloadUrl={fileUrl}
              positions={data.positions as unknown as RawPositionItem[]}
              fields={fields}
              fieldValues={values}
              pagesMeta={data.pages}
            />
          </Suspense>
        </section>
        <section className="review-fields-pane" aria-label="Extracted fields">
          <table className="data-table">
            <caption className="sr-only">Extracted fields</caption>
            <tbody>
              {fields
                .filter((field) => values[field.key])
                .map((field) => (
                  <tr key={field.key}>
                    <th scope="row">{field.label}</th>
                    <td>{values[field.key]}</td>
                  </tr>
                ))}
            </tbody>
          </table>
        </section>
      </div>
    </div>
  );
}
