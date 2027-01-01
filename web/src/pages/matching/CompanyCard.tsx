import { useState } from "react";
import type { CompanyChoice, CompanyMatch } from "../../api/matchingTypes";
import { Card } from "../../components/Card";
import { FormField } from "../../components/FormField";

const NEW_COMPANY = "new";
const ADDRESS_FIELDS = [
  ["website", "Website"],
  ["street", "Street"],
  ["city", "City"],
  ["postcode", "Postcode"],
  ["country", "Country"],
] as const;
const NEW_ADDRESS_FIELDS = ADDRESS_FIELDS.filter(([key]) => key !== "website");
const NO_ADDRESS = { website: "", street: "", city: "", postcode: "", country: "" };

interface CompanyCardProps {
  id: string;
  match: CompanyMatch;
  choice: CompanyChoice;
  onChange: (choice: CompanyChoice) => void;
  disabled: boolean;
  canAddAddress: boolean;
}

export function CompanyCard({ id, match, choice, onChange, disabled, canAddAddress }: CompanyCardProps) {
  const [moved, setMoved] = useState(false);
  const existing = choice.company_id !== "" && choice.company_id !== NEW_COMPANY;
  const fields = choice.company_id === NEW_COMPANY ? ADDRESS_FIELDS : existing && moved ? NEW_ADDRESS_FIELDS : [];
  const printed = match.printed_lines.join("\n");
  return (
    <Card>
      <h2 className="section-title">Company: {match.name}</h2>
      <p>{match.summary}</p>
      {match.candidates.map((candidate) => (
        <div key={candidate.company_id}>
          <strong>
            {candidate.company_id} {candidate.name}
          </strong>
          <p className="muted-note">
            {candidate.summary}{" "}
            {candidate.signals.map((s) => `${s.label} ${s.result}${s.archive_value ? ` (${s.archive_value})` : ""}`).join(". ")}
          </p>
        </div>
      ))}
      {printed ? (
        <details>
          <summary>Lines read from the file</summary>
          <pre className="muted-note">{printed}</pre>
        </details>
      ) : null}
      <FormField
        id={`${id}-company`}
        label={`Company on record for ${match.name}`}
        as="select"
        value={choice.company_id}
        disabled={disabled}
        onChange={(company_id) => {
          setMoved(false);
          onChange({ ...choice, ...NO_ADDRESS, company_id });
        }}
        options={[
          { value: "", label: "Choose" },
          ...match.candidates.map((c) => ({ value: c.company_id, label: `${c.company_id} ${c.name}` })),
          { value: NEW_COMPANY, label: "Create a new company" },
        ]}
      />
      {canAddAddress && existing ? (
        <label className="checkbox-row">
          <input
            type="checkbox"
            checked={moved}
            disabled={disabled}
            onChange={(event) => {
              setMoved(event.target.checked);
              onChange({ ...choice, ...NO_ADDRESS });
            }}
          />
          This company has a new address. Add it and keep the old one.
        </label>
      ) : null}
      {fields.map(([key, label]) => (
        <FormField
          key={key}
          id={`${id}-${key}`}
          label={label}
          value={choice[key]}
          disabled={disabled}
          onChange={(value) => onChange({ ...choice, [key]: value })}
        />
      ))}
    </Card>
  );
}
