import type { KeyboardEvent } from "react";
import type { MetaField, ReviewRecord } from "../api/types";
import { parseListDraft, plainReason, type ParsedFieldEntry } from "../utils/fieldEntry";
import { cleanDisplayName } from "../utils/filename";
import { Button } from "./Button";
import { FormField } from "./FormField";
import { Icon } from "./Icon";

export interface ReviewFieldCardProps {
  field: MetaField;
  isFlagged: boolean;
  isSelected: boolean;
  isEditing: boolean;
  isReadOnly: boolean;
  busy: boolean;
  cur: ParsedFieldEntry;
  orig: ParsedFieldEntry;
  checks: ReadonlyArray<ReviewRecord["flagged_checks"][number]>;
  hasMand: boolean;
  missingPos: boolean;
  isEdited: boolean;
  onRestore: (field: MetaField) => void;
  draftValue: string;
  fieldError: string | null;
  onSelectField: (fieldKey: string) => void;
  onStartEditing: (fieldKey: string) => void;
  onDraftChange: (value: string) => void;
  onSaveField: (field: MetaField) => void;
  onCancelEditing: () => void;
}

const toChoices = (values: string[]) => values.map((value) => ({ value, label: value }));
const BOOLEAN_CHOICES = [
  { value: "true", label: "Yes" },
  { value: "false", label: "No" },
];
const CHOICES_BY_KEY: Record<string, { value: string; label: string }[] | undefined> = {
  doc_type: toChoices(["SDS", "TDS", "PDS", "Certificate", "Other"]),
  container: toChoices(["Single", "Kit"]),
};

/** Numbers are shown under their type name, in the order the types first appear. */
function groupByType(items: ParsedFieldEntry["items"], fallback: string): [string, ParsedFieldEntry["items"]][] {
  const groups = new Map<string, ParsedFieldEntry["items"]>();
  for (const item of items) {
    const label = item.type ?? item.name ?? fallback;
    const bucket = groups.get(label);
    if (bucket) {
      bucket.push(item);
    } else {
      groups.set(label, [item]);
    }
  }
  return Array.from(groups.entries());
}

export function ReviewFieldCard({
  field,
  isFlagged,
  isSelected,
  isEditing,
  isReadOnly,
  busy,
  cur,
  orig,
  checks,
  hasMand,
  missingPos,
  isEdited,
  onRestore,
  draftValue,
  fieldError,
  onSelectField,
  onStartEditing,
  onDraftChange,
  onSaveField,
  onCancelEditing,
}: ReviewFieldCardProps) {
  const several = cur.items.length > 1;
  const choices = field.kind === "boolean" ? BOOLEAN_CHOICES : CHOICES_BY_KEY[field.key];
  const noChoice = Boolean(choices) && !choices?.some((choice) => choice.value === draftValue);
  const isList = field.kind === "object_list" || field.kind === "number_list";
  const listEntries = isList && isEditing ? parseListDraft(draftValue) : [];
  const entries = listEntries.length > 0 ? listEntries : [""];
  const setEntries = (next: string[]) => onDraftChange(JSON.stringify(next));
  const onEditKey = (event: KeyboardEvent) => {
    if (event.key === "Enter") {
      event.preventDefault();
      onSaveField(field);
    } else if (event.key === "Escape") {
      event.preventDefault();
      onCancelEditing();
    }
  };
  const cardClasses = [
    "field-row",
    isSelected ? "field-row-selected" : "",
    isFlagged ? (hasMand ? "field-row-note" : "field-row-check") : "",
  ]
    .filter(Boolean)
    .join(" ");

  const canEdit = !isReadOnly && field.editable !== false;
  // A click or double click on the row itself; its own buttons and inputs handle theirs.
  const onRow = (target: EventTarget) => !(target as HTMLElement).closest("button, input, select, textarea, label");

  const expanded = isSelected || isEditing;
  // Numbers group by type name ("Mfr Part Number", "Mfr Alias", etc.) rather than stacking sheet labels.
  const numberGroups = (field.kind === "number_list" ? groupByType(cur.items, field.label) : []).map(
    ([label, items]) => ({ label, values: items.map((item) => item.value) }),
  );
  const lines = numberGroups.length > 0 ? numberGroups.map((g) => g.values.join(", ")) : cur.items.map((item) => item.text);
  const formatGroupedSummary = (items: typeof cur.items): string =>
    groupByType(items, field.label)
      .map(([label, group]) => `${label}: ${group.map((item) => item.value).join(", ")}`)
      .join("; ");
  const oldValueText = numberGroups.length > 0 ? formatGroupedSummary(cur.items) : cur.value || "Not found";
  const origValueText = field.kind === "number_list" && orig.items.length > 0 ? formatGroupedSummary(orig.items) : orig.value;

  return (
    <article
      data-field={field.key}
      className={cardClasses}
      onClick={(event) => {
        if (onRow(event.target) && !isSelected) {
          onSelectField(field.key);
        }
      }}
      onDoubleClick={(event) => {
        if (onRow(event.target) && canEdit && !isEditing) {
          onStartEditing(field.key);
        }
      }}
    >
      <div className="field-row-main">
        {numberGroups.length > 0 ? (
          <div className="field-row-grouped">
            {numberGroups.map((group, idx) => (
              <div key={group.label} className="field-row-group">
                {idx === 0 ? (
                  <Button
                    type="button"
                    className="field-row-key field-row-key-inline"
                    aria-pressed={isSelected}
                    onClick={() => onSelectField(field.key)}
                  >
                    <span className="sr-only">{`${field.label}: `}</span>
                    <span>{group.label}</span>
                    {numberGroups.slice(1).map((rest) => (
                      <span key={rest.label} className="sr-only">
                        {rest.label}
                      </span>
                    ))}
                  </Button>
                ) : (
                  <span className="field-row-group-key" aria-hidden="true" onClick={() => onSelectField(field.key)}>
                    {group.label}
                  </span>
                )}
                <span className="field-row-value">{group.values.join(", ")}</span>
              </div>
            ))}
          </div>
        ) : (
          <>
            <Button
              type="button"
              className="field-row-key"
              aria-pressed={isSelected}
              onClick={() => onSelectField(field.key)}
            >
              {field.label}
            </Button>
            <span className={cur.value ? "field-row-value" : "field-row-value muted-text"}>
              {lines.length > 0
                ? lines.map((line, idx) => (
                    <span key={`${line}-${idx}`} className="field-line">
                      {line}
                    </span>
                  ))
                : "Not found"}
            </span>
          </>
        )}
        <span className="field-row-tools">
          {isFlagged ? <span className="sr-only">Flagged</span> : null}
          {isEdited ? <span className="state-pill state-pill-queued">edited</span> : null}
          {isEdited && canEdit && !isEditing ? (
            <Button
              type="button"
              variant="link"
              aria-label={`Restore ${field.label}`}
              disabled={busy}
              onClick={() => onRestore(field)}
            >
              Restore
            </Button>
          ) : null}
          {isSelected && canEdit && !isEditing ? (
            <Button
              type="button"
              variant="secondary"
              className="field-row-pencil"
              aria-label={`Edit ${field.label}`}
              title="Edit"
              disabled={busy}
              onClick={() => onStartEditing(field.key)}
            >
              <Icon name="edit" size="sm" />
            </Button>
          ) : null}
        </span>
      </div>

      {expanded
        ? checks.map((ch, idx) => (
            <div key={ch.doubt_id ?? `${ch.check ?? "chk"}-${idx}`} className={hasMand ? "notice-rejected" : "notice-amber"}>
              {plainReason(cleanDisplayName(ch.reason || ch.check || "Flagged for review"))}
            </div>
          ))
        : null}
      {expanded && hasMand ? <div className="notice-rejected">Approval needs a note</div> : null}

      {isEditing ? (
        <div className="field-inline-edit">
          <div className="field-card-meta">{`Old value: ${oldValueText}`}</div>
          <div className="field-inline-row">
            {choices ? (
              <FormField
                autoFocus
                id={`edit-${field.key}`}
                label={`Edit ${field.label}`}
                ariaLabel={`Edit ${field.label}`}
                as="select"
                value={noChoice ? "" : draftValue}
                disabled={busy}
                onChange={onDraftChange}
                fieldClassName="upload-stack"
                inputClassName="field-inline-input"
                options={noChoice ? [{ value: "", label: "Choose", disabled: true }, ...choices] : choices}
              />
            ) : isList ? (
              <div className="field-list-edit">
                {entries.map((entry, idx) => (
                  <div key={idx} className="field-inline-row">
                    <input
                      type="text"
                      // the first box when editing opens, and each box as it is added
                      autoFocus={idx === 0 || entry === ""}
                      aria-label={`Edit ${field.label} ${idx + 1}`}
                      placeholder={field.kind === "number_list" ? "Type: number" : undefined}
                      className="field-inline-input"
                      value={entry}
                      disabled={busy}
                      onChange={(e) => setEntries(entries.map((old, i) => (i === idx ? e.target.value : old)))}
                      onKeyDown={onEditKey}
                    />
                    <Button
                      type="button"
                      variant="link"
                      aria-label={`Remove ${field.label} ${idx + 1}`}
                      disabled={busy}
                      onClick={() => setEntries(entries.filter((_, i) => i !== idx))}
                    >
                      Remove
                    </Button>
                  </div>
                ))}
                <Button type="button" variant="link" disabled={busy} onClick={() => setEntries([...entries, ""])}>
                  Add entry
                </Button>
              </div>
            ) : (
              <input
                type="text"
                autoFocus
                aria-label={`Edit ${field.label}`}
                className="field-inline-input"
                value={draftValue}
                disabled={busy}
                onChange={(e) => onDraftChange(e.target.value)}
                onKeyDown={onEditKey}
              />
            )}
            <Button type="button" variant="primary" disabled={busy || noChoice} onClick={() => onSaveField(field)}>
              Save
            </Button>
            <Button type="button" variant="secondary" disabled={busy} onClick={onCancelEditing}>
              Cancel
            </Button>
          </div>
          {fieldError ? (
            <div role="alert" className="notice-rejected">
              {fieldError}
            </div>
          ) : null}
        </div>
      ) : null}

      {expanded && origValueText && origValueText !== oldValueText ? (
        <div className="field-card-meta">{`Original value: ${origValueText}`}</div>
      ) : null}

      {isSelected && field.kind === "number_list"
        ? (() => {
            const groups = groupByType(cur.items, field.label);
            return groups.map(([groupLabel, groupItems]) => {
              const shownQuotes = new Set<string>();
              const shownAsWritten = new Set<string>();
              const metaEntries = groupItems.flatMap((item, idx) => {
                const basis = item.basis && item.basis !== "explicit" ? item.basis : null;
                const quoteKey = item.quote ? `${item.page ?? ""}\0${item.quote}` : null;
                const duplicateQuote = quoteKey !== null && shownQuotes.has(quoteKey);
                if (quoteKey !== null) {
                  shownQuotes.add(quoteKey);
                }
                const showPage = item.page !== null && !duplicateQuote;
                const showQuote = Boolean(item.quote) && !duplicateQuote;
                const diffAsWritten =
                  item.asWritten && item.asWritten !== item.value && !shownAsWritten.has(item.asWritten)
                    ? item.asWritten
                    : null;
                if (diffAsWritten) {
                  shownAsWritten.add(diffAsWritten);
                }
                if (!showPage && !showQuote && !diffAsWritten && !basis) {
                  return [];
                }
                return [
                  <div key={`${groupLabel}-${idx}`}>
                    {showPage ? <div>{`p. ${item.page}`}</div> : null}
                    {showQuote ? <div>{`Quote: ${item.quote}`}</div> : null}
                    {diffAsWritten ? <div>{`As written: ${diffAsWritten}`}</div> : null}
                    {basis ? <div>{`Basis: ${basis}`}</div> : null}
                  </div>,
                ];
              });
              if (metaEntries.length === 0) {
                return null;
              }
              return (
                <div key={groupLabel} className="field-card-meta">
                  {groups.length > 1 ? <div>{groupLabel}</div> : null}
                  {metaEntries}
                </div>
              );
            });
          })()
        : null}

      {isSelected && field.kind !== "number_list"
        ? (() => {
            const shownQuotes = new Set<string>();
            return cur.items.map((item, idx) => {
              const basis = item.basis && item.basis !== "explicit" ? item.basis : null;
              const quoteKey = item.quote ? `${item.page ?? ""}\0${item.quote}` : null;
              const duplicateQuote = quoteKey !== null && shownQuotes.has(quoteKey);
              if (quoteKey !== null) {
                shownQuotes.add(quoteKey);
              }
              const showPage = item.page !== null && !duplicateQuote;
              const showQuote = Boolean(item.quote) && !duplicateQuote;
              if (!showPage && !showQuote && !item.asWritten && !basis) {
                return null;
              }
              return (
                <div key={`${item.text}-${idx}`} className="field-card-meta">
                  {several ? <div>{item.text}</div> : null}
                  {showPage ? <div>{`p. ${item.page}`}</div> : null}
                  {showQuote ? <div>{`Quote: ${item.quote}`}</div> : null}
                  {item.asWritten ? <div>{`As written: ${item.asWritten}`}</div> : null}
                  {basis ? <div>{`Basis: ${basis}`}</div> : null}
                </div>
              );
            });
          })()
        : null}

      {missingPos ? <div className="notice-amber">Position not found for this field.</div> : null}
    </article>
  );
}
