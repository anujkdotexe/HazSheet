import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { ApiClientError, apiClient } from "../api/client";
import type { ReviewRecord, RunProgressResponse } from "../api/types";
import { MOCK_META } from "../mocks/meta";

vi.mock("../components/PageViewer", () => ({ PageViewer: () => <div data-testid="mock-page-viewer" /> }));

const MANDATORY_CHECK = "title_presence_check";

const META = {
  ...MOCK_META,
  fields: [
    ...MOCK_META.fields,
    { key: "manufacturers", results_key: "manufacturer", label: "Manufacturer", kind: "object_list", editable: true, mandatory: false, main_column: true },
  ],
  reasons: [
    ...MOCK_META.reasons,
    { check: MANDATORY_CHECK, label: "Title missing", mandatory: true },
  ],
  lifecycle_values: ["Not reviewed", "In review", "Approved", "Exported"],
  finished_lifecycles: ["Approved", "Exported"],
  lifecycle_roles: { ...MOCK_META.lifecycle_roles, approve: "Approved" },
};

function makeRecord(overrides: Partial<ReviewRecord> = {}): ReviewRecord {
  return {
    record_id: "rec-1",
    run_id: "run-9",
    file_id: "file-1",
    file_name: "made_up.pdf",
    page_from: 1,
    page_to: 1,
    system_status: "Needs Review",
    lifecycle: "In review",
    is_read_only: false,
    allowed_transitions: ["Approved", "In review"],
    version: 3,
    original_record: { mock_title: { value: "Made Up" } },
    current_record: { mock_title: { value: "Edited Title", page: 1 } },
    flagged_checks: [{ check: MANDATORY_CHECK, field: "Mock Product Name", reason: "Title needs note" }],
    flagged_checks_note: "",
    last_note: null,
    updated_by: "owner",
    updated_at: "2026-12-19T10:00:00Z",
    ...overrides,
  };
}

function setupCommonMocks() {
  vi.spyOn(apiClient, "getSession").mockResolvedValue({ user_id: "owner" });
  vi.spyOn(apiClient, "getMeta").mockResolvedValue(META);
  vi.spyOn(apiClient, "getSettings").mockRejectedValue(new ApiClientError(404, "No settings"));
  vi.spyOn(apiClient, "getMonthlySpend").mockRejectedValue(new ApiClientError(404, "No spend"));
}

describe("Batch 3 UI fixes", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    window.sessionStorage.clear();
    window.localStorage.clear();
    window.history.pushState({}, "", "/");
  });

  it("1. New run keeps unfinished selection with kept notice and Start fresh, and never restores a started batch", async () => {
    const user = userEvent.setup();
    setupCommonMocks();
    window.sessionStorage.setItem("sds_draft_batch_id", "batch_draft");
    vi.spyOn(apiClient, "getBatch").mockResolvedValue({
      batch_id: "batch_draft",
      created_at: "2026-12-20T08:00:00Z",
      started: false,
      files: [{ file_id: "f1", name: "kept_sample.pdf", size_bytes: 1200, sha256: "abc", uploaded_at: "2026-12-20T08:00:00Z" }],
      list_file: null,
    } as never);
    vi.spyOn(apiClient, "precheckBatch").mockResolvedValue({
      batch_id: "batch_draft",
      total_files: 1,
      valid_files: 1,
      error_files: 0,
      files_to_run: 1,
      has_list_file: false,
      estimate: { estimated_seconds: 10, cost_usd: 0.01, cost_inr: 0.85, model_name: "made-up" },
      files: [{ file_id: "f1", name: "kept_sample.pdf", status: "ok", pages: 2, chars: 500, ocr_pages: 0, warnings: [] }],
    } as never);
    const delSpy = vi.spyOn(apiClient, "deleteBatch").mockResolvedValue({ deleted: true });

    window.history.pushState({}, "", "/runs/new");
    render(<App />);

    expect(await screen.findByText(/unfinished selection was kept/i)).toBeTruthy();
    expect(screen.getByText("kept_sample.pdf")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: /start fresh/i }));
    expect(delSpy).toHaveBeenCalledWith("batch_draft");
    expect(window.sessionStorage.getItem("sds_draft_batch_id")).toBeNull();
    expect(screen.queryByText("kept_sample.pdf")).toBeNull();

    // Started batch must never come back
    cleanup();
    vi.restoreAllMocks();
    setupCommonMocks();
    window.sessionStorage.setItem("sds_draft_batch_id", "batch_started");
    vi.spyOn(apiClient, "getBatch").mockResolvedValue({
      batch_id: "batch_started",
      created_at: "2026-12-20T08:00:00Z",
      started: true,
      files: [{ file_id: "f2", name: "already_started.pdf", size_bytes: 1200, sha256: "def", uploaded_at: "2026-12-20T08:00:00Z" }],
      list_file: null,
    } as never);
    const precheckSpy = vi.spyOn(apiClient, "precheckBatch");
    window.history.pushState({}, "", "/runs/new?batch=batch_started");
    render(<App />);
    await waitFor(() => expect(window.sessionStorage.getItem("sds_draft_batch_id")).toBeNull());
    expect(screen.queryByText("already_started.pdf")).toBeNull();
    expect(precheckSpy).not.toHaveBeenCalled();
  });

  it("1b. A stored batch that was already started is not asked about again, and new uploads stay", async () => {
    const user = userEvent.setup();
    setupCommonMocks();
    window.sessionStorage.setItem("sds_draft_batch_id", "batch_started");
    const getSpy = vi.spyOn(apiClient, "getBatch").mockImplementation(async (id: string) => {
      await new Promise((resolve) => setTimeout(resolve, 50)); // slower than a render, as a server is
      return { batch_id: id, started: id === "batch_started", files: [], list_file: null } as never;
    });
    vi.spyOn(apiClient, "precheckBatch").mockRejectedValue(new ApiClientError(500, "no check"));
    vi.spyOn(apiClient, "createBatch").mockResolvedValue({ batch_id: "batch_new" } as never);
    const uploadSpy = vi
      .spyOn(apiClient, "uploadBatchFiles")
      .mockResolvedValue({ batch_id: "batch_new", added: [{ file_id: "f9" }] } as never);

    window.history.pushState({}, "", "/runs/new");
    render(<App />);
    await waitFor(() => expect(getSpy).toHaveBeenCalled(), { timeout: 4000 });
    await new Promise((resolve) => setTimeout(resolve, 600)); // long enough for every early request to answer
    // From storage, from the draft and from the address, all before the first answer; then never again
    const asked = getSpy.mock.calls.length;
    expect(asked).toBeLessThanOrEqual(3);
    await new Promise((resolve) => setTimeout(resolve, 300));
    expect(getSpy.mock.calls.length).toBe(asked);
    expect(window.sessionStorage.getItem("sds_draft_batch_id")).toBeNull();
    expect(window.location.search).toBe("");

    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    await user.upload(input, new File(["x"], "fresh.pdf", { type: "application/pdf" }));
    await waitFor(() => expect(uploadSpy).toHaveBeenCalled());
    expect(uploadSpy.mock.calls[0][0]).toBe("batch_new");
    expect(screen.getByText("fresh.pdf")).toBeTruthy();
  });

  it("2. Progress page clears stopped notice on resume, keeps polling, and ticks elapsed while running", async () => {
    const user = userEvent.setup();
    setupCommonMocks();
    const stoppedRun: RunProgressResponse = {
      run_id: "run-9",
      batch_id: "b1",
      status: "stopped",
      message: "Run stopped by user.",
      model_name: "made-up",
      files_to_send: 1,
      spend_usd: 0,
      spend_inr: 0,
      budget_usd: null,
      budget_inr: null,
      created_at: new Date(Date.now() - 12_000).toISOString(),
      updated_at: new Date(Date.now() - 12_000).toISOString(),
      needs_no_cap: true,
      files: [{ file_id: "f1", name: "a.pdf", status: "not_done", extraction_status: "Not Done" }],
    };
    const runningRun: RunProgressResponse = {
      ...stoppedRun,
      status: "running",
      message: "",
      files: [{ file_id: "f1", name: "a.pdf", status: "running", extraction_status: "extract_step" }],
    };
    vi.spyOn(apiClient, "getRun").mockResolvedValueOnce(stoppedRun).mockResolvedValue(runningRun);
    vi.spyOn(apiClient, "resumeRun").mockResolvedValue({ run_id: "run-9", status: "running" });

    window.history.pushState({}, "", "/runs/run-9");
    render(<App />);
    expect(await screen.findByText("Run stopped")).toBeTruthy();

    await user.click(screen.getByRole("button", { name: "Resume run" }));
    await user.click(screen.getByRole("checkbox", { name: /limit/i }));
    await user.click(screen.getByRole("button", { name: "Confirm and continue" }));

    await waitFor(() => expect(screen.queryByText("Run stopped")).toBeNull());
    // Elapsed should reflect ~12s (not 0s from updated_at === created_at)
    expect(screen.queryByText("0s")).toBeNull();
  });

  it("2b. A queued run says it is waiting and can be stopped", async () => {
    setupCommonMocks();
    vi.spyOn(apiClient, "getRun").mockResolvedValue({
      run_id: "run-9",
      batch_id: "b1",
      status: "running",
      message: "Waiting for the run ahead of it to finish. It starts by itself.",
      model_name: "made-up",
      files_to_send: 1,
      spend_usd: 0,
      spend_inr: 0,
      budget_usd: null,
      budget_inr: null,
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
      needs_no_cap: true,
      files: [{ file_id: "f1", name: "a.pdf", status: "waiting", extraction_status: "" }],
    });
    window.history.pushState({}, "", "/runs/run-9");
    render(<App />);
    expect(await screen.findByText("Waiting for another run")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Stop run" })).toBeTruthy();
  });

  it("3 & 6. Approve with edit on flagged record uses one dialog, and approved notice is inside fields pane (not above split grid)", async () => {
    const user = userEvent.setup();
    setupCommonMocks();
    const rec = makeRecord();
    vi.spyOn(apiClient, "getReviewRecords").mockResolvedValue({ records: [rec] });
    vi.spyOn(apiClient, "getReviewRecord").mockResolvedValue(rec);
    vi.spyOn(apiClient, "getRecordPositions").mockRejectedValue(new ApiClientError(404, "None"));
    vi.spyOn(apiClient, "getFilePages").mockResolvedValue({ pages: [{ page: 1, kind: "text" }] });
    const transitionSpy = vi.spyOn(apiClient, "transitionLifecycle").mockResolvedValue(
      makeRecord({ version: 4, lifecycle: "Approved", allowed_transitions: ["In review"] }),
    );

    window.history.pushState({}, "", "/runs/run-9/records/rec-1");
    render(<App />);

    await user.click(await screen.findByRole("button", { name: "Approve" }));
    // One dialog with BOTH the edit summary and the Note textarea
    const dialog = screen.getByRole("dialog");
    expect(dialog).toBeTruthy();
    expect(screen.getByText(/Mock Product Name: Made Up -> Edited Title/)).toBeTruthy();
    const noteBox = screen.getByLabelText("Note");
    await user.type(noteBox, "Verified against PDF");
    await user.click(within(dialog).getByRole("button", { name: "Approve" }));

    await waitFor(() => expect(transitionSpy).toHaveBeenCalledTimes(1));
    expect(transitionSpy).toHaveBeenCalledWith("rec-1", expect.objectContaining({ lifecycle: "Approved", note: "Verified against PDF" }));

    const notice = await screen.findByText(/Approved made_up\.pdf/);
    const fieldsPane = screen.getByLabelText("Extracted fields");
    expect(fieldsPane.contains(notice)).toBe(true);
  });

  it("5. Results table includes Manufacturer column", async () => {
    setupCommonMocks();
    vi.spyOn(apiClient, "getRunResults").mockResolvedValue({
      run_id: "run-9",
      total: 1,
      rows: [
        {
          record_id: "rec-1",
          file_name: "made_up.pdf",
          page_from: 1,
          page_to: 1,
          title: "Alpha Cleaner",
          manufacturer: "Acme Mfg Ltd",
          supplier: "Acme Supply Ltd",
          system_status: "Ready",
          lifecycle: "In review",
          case_type: "Single",
          review_reasons: [],
          edited_fields_count: 0,
        },
      ],
    } as never);

    window.history.pushState({}, "", "/runs/run-9/results");
    render(<App />);
    expect(await screen.findByRole("columnheader", { name: /Manufacturer/i })).toBeTruthy();
    expect(screen.getByText("Acme Mfg Ltd")).toBeTruthy();
  });

  it("7. Re-run dialog puts explanation before the no-cap tick", async () => {
    const user = userEvent.setup();
    setupCommonMocks();
    const run = {
      run_id: "run-9",
      batch_id: "b1",
      status: "finished",
      message: "",
      model_name: "made-up",
      file_count: 1,
      files_to_send: 0,
      spend_usd: 0,
      spend_inr: 0,
      budget_usd: null,
      budget_inr: null,
      created_at: "2026-12-19T10:00:00Z",
      updated_at: "2026-12-19T10:00:00Z",
      needs_no_cap: true,
      files: [{ file_id: "file-1", name: "made_up.pdf", status: "finished", extraction_status: "Ready" }],
    };
    vi.spyOn(apiClient, "listRuns").mockResolvedValue({ runs: [run] });
    vi.spyOn(apiClient, "getRun").mockResolvedValue(run);

    window.history.pushState({}, "", "/runs");
    render(<App />);
    await user.click(await screen.findByRole("button", { name: "Re-run file" }));
    const explanation = await screen.findByText(/Re-running sends the selected file/i);
    const checkbox = screen.getByRole("checkbox", { name: /limit/i });
    const order = explanation.compareDocumentPosition(checkbox);
    expect(Boolean(order & Node.DOCUMENT_POSITION_FOLLOWING)).toBe(true);
  });
});
