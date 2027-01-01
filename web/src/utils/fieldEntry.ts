import { cleanDisplayName } from "./filename";

/** One extracted value with its own evidence, such as one product number. */
export interface FieldItem {
  text: string;
  /** The entry's own label (such as "Catalogue No.") and its value without it. */
  name: string | null;
  /** The structured entry type (such as "Mfr Part Number" or "Mfr Alias"). */
  type?: string | null;
  value: string;
  asWritten: string | null;
  quote: string | null;
  page: number | null;
  basis: string | null;
}

export interface ParsedFieldEntry {
  value: string;
  items: FieldItem[];
}

/** Plain words for the codes a few fields store. Only bare codes are replaced, never an extracted value. */
const CODE_WORDS: Record<string, string> = {
  stated: "Stated on the sheet",
  section15_or_top: "Section 15 or top of the sheet",
  manufacturer_address: "Manufacturer address",
  regulation: "Regulation",
  address: "Address",
  revision: "Revision date",
  issue: "Issue date",
  creation: "Creation date",
  supersedes: "Supersedes date",
  "16-section": "16 sections",
  older: "Older format",
  unclear: "Unclear",
  single: "One document",
  several: "Several documents",
};

const asObject = (raw: unknown): Record<string, unknown> | null =>
  raw && typeof raw === "object" && !Array.isArray(raw) ? (raw as Record<string, unknown>) : null;

const textOf = (raw: unknown): string | null => (typeof raw === "string" && raw ? cleanDisplayName(raw) : null);

/** A boundary reason names only the pages to check, not the internal segment codes. */
export function plainReason(text: string): string {
  const segment = String.raw`\d+-\d+:\w+\([^)]*\)`;
  return text.replace(new RegExp(String.raw`\((?:${segment}(?:; )?)+\)`, "g"), (list) => {
    const unclear = [...list.matchAll(/(\d+)-(\d+):unclear\(/g)].map(([, from, to]) => ({ from, to }));
    if (unclear.length === 0) {
      return "";
    }
    const pages = unclear.map(({ from, to }) => (from === to ? from : `${from}-${to}`)).join(", ");
    const single = unclear.length === 1 && unclear[0].from === unclear[0].to;
    return `(check ${single ? "p." : "pp."} ${pages})`;
  });
}

function words(raw: unknown, isCode = false): string {
  if (raw === null || raw === undefined) {
    return "";
  }
  if (typeof raw === "boolean") {
    return raw ? "Yes" : "No";
  }
  const text = cleanDisplayName(String(raw));
  return isCode ? (CODE_WORDS[text] ?? text) : plainReason(text);
}

/** Read one list entry or single value; numbers and jurisdiction evidence nest their evidence under "value". */
function readItem(raw: unknown): FieldItem {
  const outer = asObject(raw);
  if (!outer) {
    return { text: words(raw, true), name: null, type: null, value: words(raw, true), asWritten: null, quote: null, page: null, basis: null };
  }
  const nested = asObject(outer.value);
  const inner = nested ?? outer;
  const value = words(inner.value ?? inner.text);
  const name = textOf(outer.label) ?? textOf(outer.type) ?? (outer.kind ? words(outer.kind, true).replace(" on the sheet", "") : null);
  return {
    text: name && value ? `${name.replace(/:$/, "")}: ${value}` : value,
    name: name ? name.replace(/:$/, "") : null,
    type: textOf(outer.type),
    value,
    asWritten: textOf(inner.as_written),
    quote: textOf(inner.quote),
    page: typeof inner.page === "number" ? inner.page : null,
    basis: textOf(inner.basis),
  };
}

export function formatFieldEntry(raw: unknown, fieldKey = ""): ParsedFieldEntry {
  const list = Array.isArray(raw) ? raw : raw === null || raw === undefined ? [] : [raw];
  const items = list.map(readItem).filter((item) => item.text);
  return {
    value: items.map((item) => item.text).join(fieldKey === "doubts" ? "; " : ", "),
    items,
  };
}

/** A list's edit draft holds one string per entry, so a comma inside a name stays in it. */
export function parseListDraft(draft: string): string[] {
  return draft ? (JSON.parse(draft) as string[]) : [];
}

/** The text put in the edit box for a stored field; for a list, its entries (see parseListDraft). */
export function rawFieldEditString(raw: unknown): string {
  if (raw === null || raw === undefined) {
    return "";
  }
  if (Array.isArray(raw)) {
    const entries = raw
      .map((item) => {
        const outer = asObject(item);
        if (!outer) {
          return String(item ?? "");
        }
        const nested = asObject(outer.value);
        const value = String((nested ? nested.value : outer.value) ?? "");
        return "type" in outer ? `${String(outer.type ?? "")}: ${value}`.trim() : value;
      })
      .filter(Boolean);
    return JSON.stringify(entries);
  }
  const obj = asObject(raw);
  if (obj) {
    return obj.value === null || obj.value === undefined ? "" : String(obj.value);
  }
  return String(raw);
}

/** The edit value that puts a stored field back as the model first gave it. */
export function restorePayload(kind: string, raw: unknown): unknown {
  const list = Array.isArray(raw) ? raw : [];
  if (kind === "object") {
    return asObject(raw)?.value ?? null;
  }
  if (kind === "object_list") {
    return list.map((item) => asObject(item)?.value ?? "");
  }
  if (kind === "number_list") {
    return list.map((item) => ({ type: asObject(item)?.type, value: asObject(asObject(item)?.value)?.value ?? null }));
  }
  return raw ?? null;
}
