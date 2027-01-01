import type { RefObject } from "react";
import { Link } from "react-router";
import { matchingApi } from "../../api/client";
import { Card } from "../../components/Card";
import { PageHeader } from "../../components/PageHeader";
import { Table } from "../../components/Table";
import { cleanDisplayName } from "../../utils/filename";
import { LoadGate } from "../admin/LoadGate";
import { useLoad } from "../admin/useLoad";

function productText(d: { product_name: string; parts?: string[]; component_ids?: string[] }): string {
  if (d.component_ids?.length) {
    return `${d.product_name} (kit of ${d.component_ids.join(", ")})`;
  }
  return d.parts?.length ? `${d.product_name} (kit: ${d.parts.join(", ")})` : d.product_name;
}

function filedText(documentId: string | null, verified: boolean | null): string {
  if (!documentId) {
    return "Not filed";
  }
  return verified ? documentId : `${documentId}, check failed`;
}

export function ArchivePage({ headingRef }: { headingRef?: RefObject<HTMLHeadingElement | null> }) {
  const { data, error } = useLoad("archive", matchingApi.getArchive);

  return (
    <div className="upload-stack">
      <PageHeader>
        <h1 ref={headingRef} tabIndex={-1} className="page-title">
          Archive
        </h1>
      </PageHeader>
      <p className="muted-note">
        A made up archive for trying referencing and filing.{" "}
        {data ? (data.shared ? "Everyone on the team sees these entries." : "Only you see your entries.") : null}
      </p>
      {!data ? (
        <LoadGate error={error} />
      ) : (
        <>
          <Card>
            <h2 className="section-title">Approved records</h2>
            <Table
              caption="Approved records"
              captionHidden
              columns={[
                {
                  key: "file",
                  header: "File",
                  render: (r) => (
                    <Link to={`/archive/records/${encodeURIComponent(r.record_id)}`}>
                      {cleanDisplayName(r.file_name)}
                    </Link>
                  ),
                },
                { key: "title", header: "Product", render: (r) => r.title },
                { key: "filed", header: "Filed as", render: (r) => filedText(r.document_id, r.verified) },
              ]}
              rows={data.records}
              getRowKey={(r) => r.record_id}
              emptyTitle="No approved records"
              emptyNextStep="Approve a record in review, then compare it here."
            />
          </Card>
          <Card>
            <h2 className="section-title">Documents on record</h2>
            <Table
              caption="Documents on record"
              captionHidden
              columns={[
                { key: "id", header: "ID", render: (d) => d.document_id },
                {
                  key: "product",
                  header: "Product",
                  render: productText,
                },
                { key: "company", header: "Company", render: (d) => d.company_names.join(", ") },
                { key: "numbers", header: "Numbers", render: (d) => [...d.article_numbers, ...d.sds_numbers].join(", ") },
                { key: "place", header: "Country", render: (d) => d.jurisdiction },
                { key: "dates", header: "Revision dates", render: (d) => d.revisions.map((r) => r.revision_date || "No date").join(", ") },
                { key: "by", header: "Filed by", render: (d) => d.filed_by ?? "" },
              ]}
              rows={data.documents}
              getRowKey={(d) => d.document_id}
            />
          </Card>
          <Card>
            <h2 className="section-title">Companies on record</h2>
            <Table
              caption="Companies on record"
              captionHidden
              columns={[
                { key: "id", header: "ID", render: (c) => c.company_id },
                { key: "name", header: "Name", render: (c) => c.name },
                { key: "website", header: "Website", render: (c) => c.website },
                {
                  key: "address",
                  header: "Address",
                  render: (c) =>
                    c.addresses.map((a) => [a.street, a.city, a.postcode, a.country].filter(Boolean).join(", ")).join("; "),
                },
                { key: "phone", header: "Phone", render: (c) => c.phones.join(", ") },
                { key: "by", header: "Filed by", render: (c) => c.filed_by ?? "" },
              ]}
              rows={data.companies}
              getRowKey={(c) => c.company_id}
            />
          </Card>
        </>
      )}
    </div>
  );
}
