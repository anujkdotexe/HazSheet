/** Plain words for the step names the server sends. */
const STEP_LABELS: Record<string, string> = {
  annotations_read: "Reading notes",
  record: "Building the record",
  case_memory: "Checking memory",
  early_stop: "Stopped early",
  extraction_done: "Finished extracting",
  file_error: "File error",
  in_progress: "In progress",
  judge_call: "Scoring",
  kit_record: "Building kit",
  model_call: "Asking model",
  model_check: "Checking model",
  page_limit_exceeded: "Too many pages",
  positions: "Finding highlights",
  preflight: "Reading PDF",
  rate_limit_stop: "Paused for rate limit",
  rate_limit_wait: "Waiting for rate limit",
  read_pdf: "Reading PDF",
  resume_skip: "Already done",
  review_reason: "Checking reasons",
  same_file: "Duplicate file",
  same_file_skip: "Duplicate file",
  session_start: "Starting",
  transient_retry: "Retrying connection",
  value_conversion: "Formatting values",
};

export function plainStepLabel(raw: string): string {
  const clean = raw.trim().toLowerCase();
  if (!clean) {
    return "In progress";
  }
  const mapped = STEP_LABELS[clean];
  if (mapped) {
    return mapped;
  }
  if (/_step_\d+$/.test(clean)) {
    return "Asking model";
  }
  if (!raw.includes("_")) {
    return raw;
  }
  const spaced = clean.replace(/_/g, " ");
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
}
