import type { MetaResponse } from "../api/types";

/** Clearly made-up metadata for Vitest and local component development only. */
export const MOCK_META: MetaResponse = {
  fields: [
    { key: "mock_title", results_key: "title", label: "Mock Product Name", kind: "object", editable: true, mandatory: true, main_column: true },
    { key: "mock_supplier", results_key: "supplier", label: "Mock Supplier", kind: "object_list", editable: true, mandatory: true, main_column: true },
    { key: "mock_date", results_key: "revision_date", label: "Mock Revision Date", kind: "object", editable: true, mandatory: false, main_column: false },
  ],
  system_statuses: [
    { value: "Mock Ready", order: 0, tone: "ready" },
    { value: "Mock Check Needed", order: 1, tone: "review" },
  ],
  run_statuses: [
    { value: "running", label: "Mock Running" },
    { value: "finished", label: "Mock Finished" },
    { value: "stopped", label: "Mock Stopped" },
    { value: "failed", label: "Mock Failed" },
    { value: "interrupted", label: "Mock Interrupted" },
  ],
  lifecycle_values: ["Mock Unreviewed", "Mock Approved"],
  uploads: {
    pdf_extensions: [".pdf"],
    zip_extensions: [".zip"],
    list_extensions: [".xlsx"],
  },
  reasons: [
    { check: "mock_check", label: "Mock reason for local development", mandatory: false },
  ],
  case_types: ["Repeat", "Possible repeat"],
  limits: {
    max_pages_per_file: 30,
    max_files_per_batch: 200,
    max_file_bytes: 52428800,
    max_batch_bytes: 524288000,
    max_list_names: 500,
    max_list_file_bytes: 5242880,
    max_zip_file_bytes: 104857600,
    max_zip_entries: 500,
    max_zip_uncompressed_bytes: 524288000,
  },
  settings: {
    monthly_limit_configured: false,
    monthly_limit_usd: null,
    default_budget_usd: null,
  },
};
