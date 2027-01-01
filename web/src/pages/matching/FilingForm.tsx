import { useState } from "react";
import { ApiClientError, matchingApi } from "../../api/client";
import type { CompanyChoice, FilingAction, FilingChoices, MatchingView, PreparedFiling } from "../../api/matchingTypes";
import { Button } from "../../components/Button";
import { Card } from "../../components/Card";
import { FormActions } from "../../components/FormActions";
import { FormField } from "../../components/FormField";
import { CompanyCard } from "./CompanyCard";

const emptyChoice = (name: string): CompanyChoice => ({
  name,
  company_id: "",
  website: "",
  street: "",
  city: "",
  postcode: "",
  country: "",
});

/** The person's choices for one record. Nothing is preselected. */
export function FilingForm({ view, onFiled }: { view: MatchingView; onFiled: () => void }) {
  const [action, setAction] = useState<FilingAction | "">("");
  const [documentId, setDocumentId] = useState("");
  const [productId, setProductId] = useState("");
  const [companies, setCompanies] = useState<CompanyChoice[]>(() =>
    view.companies.map((m) => emptyChoice(m.name)),
  );
  const [prepared, setPrepared] = useState<PreparedFiling | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const needsDocument = action === "link_existing" || action === "add_revision";
  const needsCompanies = action === "add_revision" || action === "new_document";
  const complete =
    action !== "" &&
    (!needsDocument || documentId !== "") &&
    (!needsCompanies || companies.every((c) => c.company_id !== ""));

  function choices(): FilingChoices {
    return {
      action: action as FilingAction,
      document_id: needsDocument ? documentId : "",
      product_id: action === "new_document" ? productId : "",
      companies: needsCompanies ? companies : [],
    };
  }

  /** Any change makes the prepared record out of date. */
  function change<T>(set: (value: T) => void) {
    return (value: T) => {
      set(value);
      setPrepared(null);
      setError(null);
    };
  }

  async function run(work: () => Promise<void>) {
    setBusy(true);
    setError(null);
    try {
      await work();
    } catch (err) {
      setPrepared(null);
      setError(err instanceof ApiClientError ? err.message : "Could not do that.");
    } finally {
      setBusy(false);
    }
  }

  const locked = busy || view.blocked_reason !== null;

  return (
    <>
      {view.companies.map((match, index) => (
        <CompanyCard
          key={match.name}
          id={`company-${index}`}
          match={match}
          choice={companies[index]}
          disabled={locked}
          canAddAddress={view.can_add_address === true}
          onChange={change((choice: CompanyChoice) =>
            setCompanies((all) => all.map((c, i) => (i === index ? choice : c))),
          )}
        />
      ))}
      <Card>
        <h2 className="section-title">Your decision</h2>
        {view.blocked_reason ? <p role="status">{view.blocked_reason}</p> : null}
        <FormField
          id="filing-action"
          label="What to do"
          as="select"
          value={action}
          disabled={locked}
          onChange={change((v: string) => setAction(v as FilingAction | ""))}
          options={[
            { value: "", label: "Choose" },
            ...(view.actions ?? []).filter(
              (a) => a.value === "new_document" || (view.allowed_documents ?? []).length > 0,
            ),
          ]}
        />
        {needsDocument ? (
          <FormField
            id="filing-document"
            label="Document on record"
            as="select"
            value={documentId}
            disabled={locked}
            onChange={change(setDocumentId)}
            options={[
              { value: "", label: "Choose" },
              ...(view.reference?.candidates ?? [])
                .filter((c) => (view.allowed_documents ?? []).includes(c.document_id))
                .map((c) => ({ value: c.document_id, label: `${c.document_id} ${c.product_name}` })),
            ]}
          />
        ) : null}
        {action === "new_document" && (view.allowed_products ?? []).length > 0 ? (
          <FormField
            id="filing-product"
            label="Product"
            as="select"
            value={productId}
            disabled={locked}
            onChange={change(setProductId)}
            options={[
              { value: "", label: "A new product" },
              ...(view.allowed_products ?? []).map((id) => ({ value: id, label: id })),
            ]}
          />
        ) : null}
        {error ? (
          <p className="form-error" role="alert">
            {error}
          </p>
        ) : null}
        <FormActions>
          <Button
            variant={prepared ? "secondary" : "primary"}
            busy={busy}
            disabled={locked || !complete}
            onClick={() => void run(async () => setPrepared(await matchingApi.prepare(view.record_id, choices())))}
          >
            Prepare record
          </Button>
        </FormActions>
        {prepared ? (
          <>
            <h3>Prepared record</h3>
            {prepared.warning ? (
              <p className="form-error" role="alert">
                Warning: {prepared.warning}
              </p>
            ) : null}
            <ul className="detail-list">
              {prepared.summary.map((line) => (
                <li key={line}>{line}</li>
              ))}
            </ul>
            <FormActions>
              <Button
                variant="primary"
                busy={busy}
                onClick={() =>
                  void run(async () => {
                    await matchingApi.create(view.record_id, choices(), prepared.token);
                    onFiled();
                  })
                }
              >
                Approve and create
              </Button>
            </FormActions>
          </>
        ) : null}
      </Card>
    </>
  );
}
