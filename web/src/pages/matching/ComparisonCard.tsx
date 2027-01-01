import type { DocumentCandidate, ReferenceResult } from "../../api/matchingTypes";
import { Card } from "../../components/Card";
import { StatusBadge } from "../../components/StatusBadge";
import { Table } from "../../components/Table";

function resultBadge(result: string) {
  return <StatusBadge value={result} tone={result === "agrees" ? "ready" : result === "not found" ? "unknown" : "review"} />;
}

function Candidate({ candidate }: { candidate: DocumentCandidate }) {
  const name = `${candidate.document_id} ${candidate.product_name}`;
  return (
    <details open={candidate.product !== "different"}>
      <summary>
        {name}. {candidate.summary}
      </summary>
      <Table
        caption={`Comparison with ${candidate.document_id}`}
        captionHidden
        columns={[
          { key: "label", header: "Detail", render: (e) => e.label },
          { key: "record", header: "This record", render: (e) => e.record_value },
          { key: "archive", header: "On record", render: (e) => e.archive_value },
          { key: "result", header: "Result", render: (e) => resultBadge(e.result) },
        ]}
        rows={candidate.evidence}
        getRowKey={(e) => e.label}
      />
    </details>
  );
}

export function ComparisonCard({ reference }: { reference: ReferenceResult }) {
  return (
    <Card>
      <h2 className="section-title">Documents</h2>
      <p>
        <StatusBadge value={reference.label} tone={reference.outcome === "unsure" ? "review" : "unknown"} />{" "}
        {reference.document_id}
      </p>
      <ul className="detail-list">
        {reference.reasons.map((reason) => (
          <li key={reason}>{reason}</li>
        ))}
      </ul>
      {reference.candidates.map((candidate) => (
        <Candidate key={candidate.document_id} candidate={candidate} />
      ))}
    </Card>
  );
}
