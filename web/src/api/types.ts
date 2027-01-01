export type ThemeName = "light" | "dark" | "high-contrast";
export type TextSizeScale = "100";

export interface ApiError {
  status: number;
  message: string;
  code?: string;
}

export interface MetaField {
  key: string;
  results_key?: string;
  label: string;
  kind: string;
  editable: boolean;
  mandatory: boolean;
  main_column?: boolean;
}

export interface MetaSystemStatus {
  value: string;
  order: number;
  tone?: string;
}

export interface MetaRunStatus {
  value: string;
  label: string;
}

export interface MetaReason {
  check: string;
  label: string;
  mandatory: boolean;
}

export interface MetaLimits {
  max_pages_per_file: number;
  max_files_per_batch: number;
  max_file_bytes: number;
  max_batch_bytes: number;
  max_list_names: number;
  max_list_file_bytes: number;
  max_zip_file_bytes: number;
  max_zip_entries: number;
  max_zip_uncompressed_bytes: number;
}

export interface MetaSettings {
  monthly_limit_configured: boolean;
  monthly_limit_usd: number | null;
  default_budget_usd: number | null;
}

export interface MetaResponse {
  fields: MetaField[];
  system_statuses: MetaSystemStatus[];
  run_statuses?: MetaRunStatus[];
  lifecycle_values: string[];
  finished_lifecycles?: string[];
  lifecycle_roles?: {
    approve?: string;
    send_back?: string;
    non_sds?: string;
    unresolved?: string;
    exported?: string;
  };
  uploads?: {
    pdf_extensions: string[];
    zip_extensions: string[];
    list_extensions: string[];
  };
  reasons: MetaReason[];
  unknown_reason_is_mandatory?: boolean;
  case_types?: string[];
  limits: MetaLimits;
  settings: MetaSettings;
}

export interface AddedFileRecord {
  file_id: string;
  name: string;
  size_bytes: number;
  sha256: string;
}

export interface PrecheckFileReport {
  file_id: string;
  name: string;
  size_bytes: number;
  pages: number | null;
  over_page_limit: boolean;
  password_protected: boolean;
  damaged: boolean;
  scan_pages: number;
  doubtful_pages: number;
  text_pages: number;
  listed_twice: boolean;
  duplicate_name: boolean;
  duplicate_content: boolean;
  will_run: boolean;
  reason: string | null;
}

export interface PrecheckListSummary {
  list_file_name: string;
  listed_count: number;
  not_found: string[];
  multiple_matches: Array<{ name: string; match_count: number }>;
  skipped_files: string[];
}

export type PrecheckCostStatus = "estimated" | "unknown";

export interface PrecheckEstimate {
  host?: string;
  provider?: string;
  is_local?: boolean;
  rough: boolean;
  note: string;
  files_to_run: number;
  estimated_input_tokens: number;
  estimated_output_tokens: number;
  estimated_seconds: number;
  model: string | null;
  currency: string;
  cost_status: PrecheckCostStatus;
  cost_usd: number | "unknown";
  cost_inr: number | "unknown";
}

export interface PrecheckResponse {
  sample_run?: boolean;
  default_budget_usd?: number | null;
  batch_id: string;
  file_count: number;
  files_to_run: number;
  files: PrecheckFileReport[];
  list_summary: PrecheckListSummary | null;
  estimate: PrecheckEstimate;
}

export interface HealthResponse {
  status: string;
}

export type UserRole = "admin" | "user";

export interface SessionInfo {
  user_id: string;
  role?: UserRole;
}

export interface AdminUser {
  user_id: string;
  role: UserRole;
  active: boolean;
  last_signin_at: string | null;
  files_month: number;
  spend_month_usd: number;
  spend_month_inr: number;
  spend_has_unknown: boolean;
}

export interface AdminOverview {
  files_processed: number;
  records_total: number;
  records_ready: number;
  ready_share: number | null;
  records_waiting: number;
  monthly_spend: Partial<MonthlySpendResponse> & { error?: string };
}

export interface ActivityEntry {
  entry_id: number;
  at: string;
  actor: string;
  action: string;
  target_user: string | null;
  run_id: string | null;
  record_id: string | null;
  file_id: string | null;
  detail: string | null;
}

export interface ActivityQuery {
  action?: string;
  user?: string;
  date_from?: string;
  date_to?: string;
  limit?: number;
  offset?: number;
}

export interface AdminRunSummary {
  run_id: string;
  status: string;
  created_at: string;
  file_count: number;
}

export interface AdminRunDetail {
  run_id: string;
  status: string;
  created_at: string;
  files: Array<{ file_id: string; name: string }>;
  records: Array<{
    record_id: string;
    file_id: string;
    file_name: string;
    page_from: number;
    page_to: number;
    system_status: string;
    lifecycle: string;
  }>;
}

export interface AdminRecordDetail {
  record: ReviewRecord;
  positions: Array<Record<string, unknown>>;
  pages: Array<{ page: number; kind: string }>;
}

export interface BatchSummary {
  batch_id: string;
  created_at: string;
  file_count: number;
  total_bytes: number;
  has_list: boolean;
}

export interface RunStartPayload {
  confirm: boolean;
  budget_usd?: number | null;
  no_cap?: boolean;
}

export interface RunFileProgress {
  file_id: string;
  name: string;
  status: string;
  extraction_status: string | null;
}

export interface BackupKeyUsedInfo {
  reason: string;
  calls_after_switch: number;
}

export interface RunProgressResponse {
  from_cache?: boolean;
  needs_no_cap?: boolean;
  run_id: string;
  batch_id?: string;
  status: string;
  message: string;
  model_name?: string;
  files_total?: number;
  files_done?: number;
  files_to_send: number;
  spend_usd: number | string | null;
  spend_inr: number | string | null;
  budget_usd: number | null;
  budget_inr: number | null;
  backup_key_used?: BackupKeyUsedInfo | null;
  created_at?: string;
  updated_at?: string;
  files: RunFileProgress[];
}

export interface RunSummaryItem {
  needs_no_cap?: boolean;
  run_id: string;
  batch_id: string;
  status: string;
  message: string;
  model_name: string;
  budget_usd: number | null;
  created_at: string;
  updated_at: string;
  file_count: number;
  spend_usd: number | string;
  spend_inr: number | string;
}

export interface ReasonGroup<T> {
  reason_check: string;
  reason: string;
  mandatory: boolean;
  count: number;
  continues_from_previous?: boolean;
  continues_on_next?: boolean;
  records: T[];
}

export interface RunResultRow {
  record_id: string;
  file_id: string;
  file_name: string;
  page_from: number;
  page_to: number;
  system_status: string;
  lifecycle: string;
  reason_count: number;
  primary_reason_check?: string;
  primary_reason?: string;
  primary_reason_mandatory?: boolean;
  doc_type: string;
  title: string;
  manufacturer: string;
  supplier: string;
  jurisdiction: string;
  language: string;
  case_type: string;
  edited: boolean;
}

export interface RunResultsQuery {
  status?: string;
  lifecycle?: string;
  reason?: string;
  case_type?: string;
  search?: string;
  sort?: string;
  order?: "asc" | "desc";
  group_by?: "reason";
  limit?: number;
  offset?: number;
}

export interface RunResultsResponse {
  run_id: string;
  total: number;
  limit: number;
  offset: number;
  status_counts: Record<string, number>;
  lifecycle_counts: Record<string, number>;
  backup_key_used?: BackupKeyUsedInfo | null;
  rows: RunResultRow[];
  groups?: ReasonGroup<RunResultRow>[];
}

export interface MonthlySpendResponse {
  month: string;
  spend_usd: number | string;
  spend_inr: number | string;
  limit_usd: number | null;
  limit_inr: number | null;
  call_count?: number;
  estimated_call_count?: number;
  estimated_share?: number;
  month_timezone?: string;
  note?: string;
  recording_started_at?: string | null;
  unknown_cost_call_count?: number;
}

export interface ReviewRecord {
  record_id: string;
  run_id: string;
  file_id: string;
  file_name: string;
  page_from: number;
  page_to: number;
  system_status: string;
  lifecycle: string;
  is_finished?: boolean;
  is_read_only?: boolean;
  is_repeat_candidate?: boolean;
  approve_blocked_reason?: string | null;
  case_type?: string;
  repeat_decision?: "repeat" | "different" | null;
  allowed_transitions?: string[];
  version: number;
  original_record: Record<string, unknown>;
  current_record: Record<string, unknown>;
  flagged_checks: Array<{
    check?: string;
    reason?: string;
    field?: string;
    page?: number | null;
    doubt_id?: string;
    cleared?: boolean;
  }>;
  flagged_checks_note: string;
  primary_reason_check?: string;
  primary_reason?: string;
  primary_reason_mandatory?: boolean;
  last_note: string | null;
  rerun_conflict?: boolean;
  rerun_removed?: boolean;
  rerun_record?: Record<string, unknown> | null;
  rerun_at?: string | null;
  unit_key?: string;
  user_id?: string;
  updated_by: string;
  updated_at: string;
  events?: Array<{
    event_id: number;
    event_type: string;
    field_name: string | null;
    old_value: unknown;
    new_value: unknown;
    note: string | null;
    user_id: string;
    created_at: string;
    undone: boolean;
  }>;
}

export interface CompareRecordsResponse {
  record: ReviewRecord;
  other_record: ReviewRecord | null;
  other_file_missing_reason: string | null;
}

export interface ExportRequestPayload {
  mode: "ready_only" | "ready_unapproved" | "everything";
  format: "xlsx" | "zip";
}

export interface HomeRunItem {
  needs_no_cap?: boolean;
  run_id: string;
  batch_id: string;
  status: string;
  status_label?: string;
  message: string;
  model_name: string;
  budget_usd: number | null;
  spend_usd: number | "unknown";
  spend_inr: number | "unknown";
  files_done?: number;
  files_total?: number;
  created_at: string;
  updated_at: string;
  file_count: number;
}

export interface HomeWaitingRecord {
  record_id: string;
  run_id: string;
  file_id: string;
  file_name: string;
  page_from: number;
  page_to: number;
  title: string;
  lifecycle: string;
  flagged_reasons: string[];
  updated_at: string;
}

export interface HomeFailedFile {
  record_id: string;
  run_id: string;
  file_id: string;
  file_name: string;
  reason: string;
  updated_at: string;
}

export interface HomeResponse {
  waiting_for_review_count: number;
  waiting_records?: HomeWaitingRecord[];
  failed_files_count: number;
  failed_files?: HomeFailedFile[];
  running_runs: HomeRunItem[];
  recent_runs: HomeRunItem[];
  monthly_spend: MonthlySpendResponse;
}

export interface SearchRecordItem {
  record_id: string;
  run_id: string;
  file_id: string;
  file_name: string;
  page_from: number;
  page_to: number;
  system_status: string;
  lifecycle: string;
  reason_count: number;
  doc_type: string;
  title: string;
  manufacturer: string;
  supplier: string;
  updated_at: string;
  run_created_at: string;
  run_status: string;
}

export interface SearchResponse {
  total: number;
  limit: number;
  offset: number;
  rows: SearchRecordItem[];
}

export interface SavedExportItem {
  run_id: string;
  filename: string;
  format: string;
  size_bytes: number;
  created_at: string;
  download_url: string;
}

export interface QualityResponse {
  period: string;
  total_records: number;
  not_enough_data: boolean;
  min_records_for_summary: number;
  status_counts: Record<string, number>;
  lifecycle_counts: Record<string, number>;
  edited_records_count: number;
  approved_without_edit_count: number;
  approved_with_edit_count: number;
  sent_back_count: number;
}

export interface SettingsDisplay {
  text_size: string;
  theme: "light" | "dark";
  high_contrast: boolean;
}

export interface SettingsModelProfile {
  profile: string;
  model_name: string | null;
  configured: boolean;
  has_pricing: boolean;
  pricing_warning: string | null;
}

export interface SettingsResponse {
  display: SettingsDisplay;
  model_profile: string | null;
  default_profile: string | null;
  default_run_budget_usd: number | null;
  monthly_limit_usd: number | null;
  stored_monthly_limit_usd: number | null;
  env_monthly_limit_usd: number | null;
  capped_by_env: boolean;
  monthly_limit_note: string | null;
  available_profiles: SettingsModelProfile[];
  active_model_name: string | null;
  has_pricing: boolean;
  pricing_warning: string | null;
}

export interface UpdateSettingsPayload {
  text_size?: "small";
  theme?: "light" | "dark";
  high_contrast?: boolean;
  model_profile?: string | null;
  clear_model_profile?: boolean;
  default_run_budget_usd?: number | null;
  clear_default_run_budget?: boolean;
  monthly_limit_usd?: number | null;
  clear_monthly_limit?: boolean;
}

export interface DeleteDataResponse {
  deleted_runs: number;
  monthly_ledger_preserved: boolean;
}

export interface Lesson {
  id: string;
  version: number;
  status: "proposed" | "active" | "disabled";
  situation: { field: string; language: string | null };
  field_label: string;
  what_to_do: string;
  example: string;
  scope: string;
  approver: string | null;
}

export interface SampleFile {
  id: string;
  title: string;
  description: string;
  file_name: string;
}

export interface PublicSite {
  public: boolean;
  samples?: SampleFile[];
  limits?: {
    max_files_per_run: number;
    max_file_bytes: number;
    max_pages_per_file: number;
    runs_per_visitor_per_day: number;
    data_ttl_minutes: number;
  };
}
