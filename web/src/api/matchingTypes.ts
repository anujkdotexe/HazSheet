export interface MatchingSignal {
  label: string;
  result: string;
  archive_value: string;
}

export interface CompanyCandidate {
  company_id: string;
  name: string;
  level: "proposed" | "check" | "weak";
  summary: string;
  signals: MatchingSignal[];
}

export interface CompanyMatch {
  name: string;
  also_printed: string[];
  outcome: "proposed" | "choose" | "check" | "weak" | "new";
  summary: string;
  candidates: CompanyCandidate[];
  printed_lines: string[];
  printed_domains: string[];
  printed_phones: string[];
}

export interface MatchingEvidence {
  label: string;
  result: string;
  record_value: string;
  archive_value: string;
}

export interface DocumentCandidate {
  document_id: string;
  product_id: string;
  product_name: string;
  product: "same" | "different" | "unclear";
  summary: string;
  latest_revision_date: string;
  evidence: MatchingEvidence[];
}

export interface ReferenceResult {
  outcome: "existing_document" | "new_revision" | "no_match" | "unsure";
  label: string;
  reasons: string[];
  document_id: string | null;
  candidates: DocumentCandidate[];
}

export interface FilingCheck {
  check: string;
  ok: boolean;
}

export interface Filing {
  record_id: string;
  action: string;
  document_id: string;
  product_id: string;
  company_ids: string[];
  created_ids: string[];
  checks: FilingCheck[];
  verified: boolean;
  filed_by: string;
  filed_at: string;
}

export interface MatchingView {
  record_id: string;
  run_id: string;
  file_name: string;
  lifecycle: string;
  values: {
    title: string;
    article_numbers: string[];
    sds_numbers: string[];
    company_names: string[];
    jurisdiction: string;
    language: string;
    revision_date: string;
    version: string;
    parts?: string[];
  };
  blocked_reason: string | null;
  filing: Filing | null;
  reference: ReferenceResult | null;
  companies: CompanyMatch[];
  text_note: string | null;
  actions?: Array<{ value: FilingAction; label: string }>;
  allowed_documents?: string[];
  allowed_products?: string[];
  can_add_address?: boolean;
  kit?: { parts: KitPart[] };
}

export interface KitPart {
  record_id: string;
  name: string;
  state: string;
  document_id: string;
  revision_date: string;
}

export type FilingAction = "link_existing" | "add_revision" | "new_document";

export interface CompanyChoice {
  name: string;
  company_id: string;
  website: string;
  street: string;
  city: string;
  postcode: string;
  country: string;
}

export interface FilingChoices {
  action: FilingAction;
  document_id: string;
  product_id: string;
  companies: CompanyChoice[];
}

export interface PreparedFiling {
  action: FilingAction;
  summary: string[];
  warning?: string;
  document_id: string;
  token: string;
}

export interface ArchiveRecordRow {
  record_id: string;
  file_name: string;
  title: string;
  document_id: string | null;
  verified: boolean | null;
}

export interface ArchiveDocument {
  document_id: string;
  product_id: string;
  product_name: string;
  article_numbers: string[];
  company_names: string[];
  parts?: string[];
  component_ids?: string[];
  filed_by?: string;
  sds_numbers: string[];
  jurisdiction: string;
  language: string;
  revisions: Array<{ revision_date: string; version: string; file_name: string }>;
}

export interface ArchiveCompany {
  company_id: string;
  name: string;
  website: string;
  phones: string[];
  addresses: Array<{ street: string; city: string; postcode: string; country: string }>;
  filed_by?: string;
}

export interface ArchiveOverview {
  records: ArchiveRecordRow[];
  documents: ArchiveDocument[];
  companies: ArchiveCompany[];
  shared?: boolean;
}
