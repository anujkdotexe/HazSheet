import type { RefObject } from "react";
import { Link, useParams } from "react-router";
import { matchingApi } from "../../api/client";
import type { Filing, MatchingView } from "../../api/matchingTypes";
import { Card } from "../../components/Card";
import { FormActions } from "../../components/FormActions";
import { LinkButton } from "../../components/LinkButton";
import { PageHeader } from "../../components/PageHeader";
import { cleanDisplayName } from "../../utils/filename";
import { LoadGate } from "../admin/LoadGate";
import { useLoad } from "../admin/useLoad";
import { ComparisonCard } from "./ComparisonCard";
import { FilingForm } from "./FilingForm";

function FiledCard({ filing }: { filing: Filing }) {
  return (
    <Card>
      <h2 className="section-title">Filed</h2>
      <p role="status">
        {filing.verified
          ? `Filed under document ${filing.document_id} and checked after creation.`
          : `Filed under document ${filing.document_id}, but a check after creation failed.`}
      </p>
      <ul className="detail-list">
        {filing.checks.map((c) => (
          <li key={c.check}>
            {c.ok ? "Passed" : "Failed"}: {c.check}
          </li>
        ))}
      </ul>
    </Card>
  );
}

function RecordCard({ view }: { view: MatchingView }) {
  const v = view.values;
  const rows: Array<[string, string]> = [
    ["Product name", v.title],
    ["Company", v.company_names.join(", ")],
    ["Article number", v.article_numbers.join(", ")],
    ["SDS number", v.sds_numbers.join(", ")],
    ["Revision date", v.revision_date],
    ["Country", v.jurisdiction],
    ["Language", v.language],
  ];
  return (
    <Card>
      <h2 className="section-title">This record</h2>
      <p>{rows.map(([label, value]) => `${label}: ${value || "Not found"}`).join(". ")}</p>
    </Card>
  );
}

function KitPartsCard({ kit }: { kit: NonNullable<MatchingView["kit"]> }) {
  return (
    <Card>
      <h2 className="section-title">Parts of this kit</h2>
      <ul className="detail-list">
        {kit.parts.map((part) => (
          <li key={part.record_id}>
            <Link to={`/archive/records/${encodeURIComponent(part.record_id)}`}>{part.name}</Link>
            {`: ${part.state}${part.document_id ? ` as ${part.document_id}` : ""}. `}
            {`Revision date: ${part.revision_date || "Not found"}.`}
          </li>
        ))}
      </ul>
    </Card>
  );
}

export function FilingPage({ headingRef }: { headingRef?: RefObject<HTMLHeadingElement | null> }) {
  const { recordId = "" } = useParams();
  // A record not yet compared with the archive is compared when its page opens; the proposal is then kept.
  const { data, error, reload } = useLoad(recordId, async () => {
    const view = await matchingApi.getMatching(recordId);
    return view.filing || view.reference || view.blocked_reason ? view : matchingApi.compare(recordId);
  });

  return (
    <div className="upload-stack">
      <PageHeader>
        <h1 ref={headingRef} tabIndex={-1} className="page-title">
          Compare and file
        </h1>
        <FormActions>
          <LinkButton to="/archive">Archive</LinkButton>
          {data ? <LinkButton to={`/runs/${data.run_id}/records/${recordId}`}>Open record</LinkButton> : null}
        </FormActions>
      </PageHeader>
      {!data ? (
        <LoadGate error={error} />
      ) : (
        <>
          <p className="muted-note">{cleanDisplayName(data.file_name)}</p>
          <RecordCard view={data} />
          {data.kit ? <KitPartsCard kit={data.kit} /> : null}
                    {data.text_note ? <p className="muted-note">{data.text_note}</p> : null}
          {data.blocked_reason && !data.reference && !data.filing ? <p role="status">{data.blocked_reason}</p> : null}
          {data.filing ? <FiledCard filing={data.filing} /> : null}
          {data.reference ? (
            <>
              <ComparisonCard reference={data.reference} />
              <FilingForm key={data.record_id} view={data} onFiled={reload} />
            </>
          ) : null}
        </>
      )}
    </div>
  );
}
