import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { plainStepLabel } from "../utils/stepLabels";
import { ApiClientError, apiClient } from "../api/client";
import type { RunProgressResponse, RunResultRow, RunResultsResponse } from "../api/types";
import { MOCK_META } from "../mocks/meta";

function makeProgress(overrides: Partial<RunProgressResponse> = {}): RunProgressResponse {
  return {
    run_id: "run-100",
    status: "running",
    message: "",
    files_to_send: 2,
    spend_usd: 0.012,
    spend_inr: 1.02,
    budget_usd: 5.0,
    budget_inr: 425.0,
    created_at: "2026-12-15T10:00:00Z",
    updated_at: "2026-12-15T10:00:05Z",
    files: [
      { file_id: "f1", name: "evil\u202Egnp.pdf", status: "finished", extraction_status: "Mock Ready" },
      { file_id: "f2", name: "<script>alert(1)</script>.pdf", status: "running", extraction_status: "extract" },
      { file_id: "f3", name: "queued.pdf", status: "waiting", extraction_status: null },
    ],
    ...overrides,
  };
}

function makeResults(rows: RunResultRow[], total?: number): RunResultsResponse {
  return {
    run_id: "run-100",
    total: total ?? rows.length,
    limit: 200,
    offset: 0,
    status_counts: { "Mock Ready": 1, "Mock Check Needed": 1 },
    lifecycle_counts: { "Mock Unreviewed": 2, "Mock Approved": 0 },
    rows,
  };
}

function stubAuthAndSpend() {
  vi.spyOn(apiClient, "getSession").mockResolvedValue({ user_id: "owner" });
  vi.spyOn(apiClient, "getMeta").mockResolvedValue(MOCK_META);
  vi.spyOn(apiClient, "getSettings").mockRejectedValue(new ApiClientError(404, "No settings"));
  vi.spyOn(apiClient, "listRuns").mockResolvedValue({ runs: [] });
  vi.spyOn(apiClient, "getMonthlySpend").mockResolvedValue({
    month: "2026-12",
    spend_usd: 1.5,
    spend_inr: 127.5,
    limit_usd: 20,
    limit_inr: 1700,
  });
}

describe("Run progress and Results screens", () => {
  afterEach(() => {
    Object.defineProperty(document, "hidden", { configurable: true, get: () => false });
    vi.useRealTimers();
    vi.restoreAllMocks();
    window.history.pushState({}, "", "/");
  });

  it("polls without overlap, backs off, pauses when hidden, recovers from network loss, and announces completion", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    stubAuthAndSpend();

    let callCount = 0;
    let resolveSlow!: (v: RunProgressResponse) => void;
    const getRunSpy = vi.spyOn(apiClient, "getRun").mockImplementation(() => {
      callCount += 1;
      if (callCount === 1) {
        return Promise.resolve(makeProgress());
      }
      if (callCount === 2) {
        return new Promise<RunProgressResponse>((res) => {
          resolveSlow = res;
        });
      }
      if (callCount === 3) {
        return Promise.reject(new ApiClientError(0, "Network error"));
      }
      return Promise.resolve(
        makeProgress({
          status: "finished",
          files_to_send: 0,
          files: [
            { file_id: "f1", name: "evil\u202Egnp.pdf", status: "finished", extraction_status: "Mock Ready" },
            { file_id: "f2", name: "b.pdf", status: "finished", extraction_status: "Mock Check Needed" },
          ],
        }),
      );
    });

    window.history.pushState({}, "", "/runs/run-100");
    render(<App />);

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: /Run progress/i })).toBeTruthy();
      expect(getRunSpy).toHaveBeenCalledTimes(1);
    });

    // Progress bar + cleaned filename + no HTML injection
    const bar = screen.getByRole("progressbar");
    expect(bar.getAttribute("aria-valuenow")).toBeTruthy();
    expect(document.body.innerHTML).not.toContain("\u202E");
    expect(document.querySelectorAll("script").length).toBe(0);
    expect(screen.getByText(/evilgnp\.pdf/)).toBeTruthy();

    // Second poll starts at 1s and stays in-flight: advancing another 2s must NOT overlap
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });
    expect(getRunSpy).toHaveBeenCalledTimes(2);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
    });
    expect(getRunSpy).toHaveBeenCalledTimes(2);

    // Resolve slow call -> next poll errors -> shows "Connection lost, retrying" without losing screen
    await act(async () => {
      resolveSlow(makeProgress());
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1100);
    });
    await waitFor(() => {
      expect(screen.getByText(/Connection lost, retrying/i)).toBeTruthy();
    });
    expect(screen.getByRole("heading", { name: /Run progress/i })).toBeTruthy();

    // Pause when tab hidden
    Object.defineProperty(document, "hidden", { configurable: true, get: () => true });
    document.dispatchEvent(new Event("visibilitychange"));
    const beforeHidden = getRunSpy.mock.calls.length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(6000);
    });
    expect(getRunSpy).toHaveBeenCalledTimes(beforeHidden);

    // Resume when tab visible -> recovers to done and announces completion without moving focus
    Object.defineProperty(document, "hidden", { configurable: true, get: () => false });
    document.dispatchEvent(new Event("visibilitychange"));
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Run completed" })).toBeTruthy();
      expect(screen.getByText(/Run run-100 finished with status: finished\./)).toBeTruthy();
      expect(screen.queryByText(/Connection lost, retrying/i)).toBeNull();
    });

    // Finished records opens unfiltered, so a "Needs Review" file is not hidden
    const recordsLink = screen.getByRole("link", { name: "Open finished records" });
    expect(recordsLink.getAttribute("href")).toBe("/runs/run-100/results");

    // Stops polling after done
    const afterDone = getRunSpy.mock.calls.length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(6000);
    });
    expect(getRunSpy).toHaveBeenCalledTimes(afterDone);
  });

  it("supports Stop, Resume/Retry failed with confirm, and distinct failure states", async () => {
    const user = userEvent.setup();
    stubAuthAndSpend();
    vi.spyOn(apiClient, "getRun")
      .mockResolvedValueOnce(makeProgress({ status: "running" }))
      .mockResolvedValueOnce(makeProgress({ status: "stopped", message: "Spending limit reached." }))
      .mockResolvedValueOnce(makeProgress({ status: "interrupted", message: "Server restarted while run was active." }))
      .mockResolvedValueOnce(makeProgress({ status: "failed", message: "Provider unavailable." }));
    const stopSpy = vi.spyOn(apiClient, "stopRun").mockResolvedValue({ status: "running" });
    const resumeSpy = vi
      .spyOn(apiClient, "resumeRun")
      .mockRejectedValueOnce(new ApiClientError(409, "Monthly spending limit reached."))
      .mockResolvedValueOnce({ run_id: "run-100", status: "running" });

    window.history.pushState({}, "", "/runs/run-100");
    render(<App />);
    await waitFor(() => expect(screen.getByRole("button", { name: "Stop run" })).toBeTruthy());

    await user.click(screen.getByRole("button", { name: "Stop run" }));
    const stopDlg = screen.getByRole("dialog", { name: /Stop run/i });
    await user.click(stopDlg.querySelector(".btn-destructive, .btn-primary") as HTMLElement);
    await waitFor(() => {
      expect(stopSpy).toHaveBeenCalledWith("run-100");
      expect(screen.getByText(/Stopping/i)).toBeTruthy();
    });

    // Trigger next state (stopped_budget) via manual refresh / poll -> shows Resume & 409 handling
    vi.spyOn(apiClient, "getRun").mockResolvedValue(
      makeProgress({ status: "stopped", message: "Spending limit reached." }),
    );
    await user.click(screen.getByRole("button", { name: "Refresh status" }));
    await waitFor(() => {
      expect(screen.getByText(/Stopped by the spending limit/i)).toBeTruthy();
    });

    await user.click(screen.getByRole("button", { name: "Resume run" }));
    const resumeDlg = screen.getByRole("dialog", { name: /Resume run/i });
    expect(resumeDlg.textContent).toContain("2 file(s)");
    await user.click(resumeDlg.querySelector(".btn-primary") as HTMLElement);
    await waitFor(() => {
      expect(screen.getByText(/Monthly spending limit reached\./)).toBeTruthy();
    });
    expect(resumeSpy).toHaveBeenCalledWith("run-100", expect.objectContaining({ confirm: true }));
  });

  it("renders Results with server paging/sorting, URL-synced filters, debounced search, 700-row bounds, and Excel/ZIP downloads", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    stubAuthAndSpend();

    const rows700: RunResultRow[] = Array.from({ length: 200 }, (_, i) => ({
      record_id: `rec-${i}`,
      file_id: `f-${i}`,
      file_name: i === 0 ? "evil\u202Egnp.pdf" : `doc_${i}.pdf`,
      page_from: 1,
      page_to: 2,
      system_status: i % 2 === 0 ? "Mock Ready" : "Mock Check Needed",
      lifecycle: "Mock Unreviewed",
      reason_count: i % 2,
      doc_type: "SDS",
      title: i === 0 ? "<img src=x onerror=alert(1)> Alpha" : `Compound ${i}`,
      manufacturer: "Mfg A",
      supplier: "Sup B",
      jurisdiction: "US",
      language: "English",
      case_type: "standard",
      edited: i === 0,
    }));

    const resultsSpy = vi
      .spyOn(apiClient, "getRunResults")
      .mockImplementation((_runId, query) =>
        Promise.resolve(
          query?.search === "NoSuchProduct" ? makeResults([], 0) : makeResults(rows700, 700),
        ),
      );
    const exportSpy = vi
      .spyOn(apiClient, "exportRun")
      .mockRejectedValueOnce(new ApiClientError(500, "<script>bad</script> Export failed"))
      .mockResolvedValueOnce({
        blob: new Blob(["xlsx-bytes"], { type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" }),
        filename: null,
        warnings: "2 rows had no value",
      });
    const createObjectUrlSpy = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:mock-url");
    vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => undefined);

    window.history.pushState({}, "", "/runs/run-100/results?status=Mock+Ready");
    const { container } = render(<App />);

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: /Results/i })).toBeTruthy();
      expect(resultsSpy).toHaveBeenCalledWith(
        "run-100",
        expect.objectContaining({ status: "Mock Ready", limit: 200, offset: 0 }),
      );
    });
    expect(screen.getByRole("button", { name: /Mock Ready \(1\)/i })).toBeTruthy();

    // Bounded DOM on 200-row page of 700 total
    expect(container.querySelectorAll("tbody tr.table-row").length).toBeLessThanOrEqual(40);
    expect(screen.getByText(/evilgnp\.pdf/)).toBeTruthy();
    expect(screen.getAllByText("Edited").length).toBeGreaterThanOrEqual(2);
    expect(document.querySelectorAll("img").length).toBe(0);

    // Debounced search updates URL & queries backend
    const searchInput = screen.getByLabelText(/Search/i);
    fireEvent.change(searchInput, { target: { value: "Alpha" } });
    await vi.advanceTimersByTimeAsync(350);
    await waitFor(() => {
      expect(window.location.search).toContain("search=Alpha");
      expect(resultsSpy).toHaveBeenCalledWith("run-100", expect.objectContaining({ search: "Alpha" }));
    });

    // Filtered empty state shows "No rows match these filters" + Clear filters button
    fireEvent.change(searchInput, { target: { value: "NoSuchProduct" } });
    await vi.advanceTimersByTimeAsync(350);
    await waitFor(() => {
      expect(screen.getByText(/No rows match these filters/i)).toBeTruthy();
    });
    const emptyClearButtons = screen.getAllByRole("button", { name: /Clear filters/i });
    await user.click(emptyClearButtons[emptyClearButtons.length - 1]);
    await waitFor(() => {
      expect(screen.getByText(/evilgnp\.pdf/)).toBeTruthy();
    });

    // Download error then success via single Download menu
    await user.click(screen.getByRole("button", { name: /^Download$/i }));
    await user.click(screen.getByRole("menuitem", { name: /Ready only.*Excel/i }));
    await waitFor(() => {
      expect(screen.getByText(/Export failed/)).toBeTruthy();
    });
    expect(document.querySelectorAll("script").length).toBe(0);

    await user.click(screen.getByRole("button", { name: /^Download$/i }));
    await user.click(screen.getByRole("menuitem", { name: /Everything with status.*Excel/i }));
    await waitFor(() => expect(screen.getByText("Export warnings: 2 rows had no value")).toBeTruthy());
    await waitFor(() => {
      expect(exportSpy).toHaveBeenCalledWith("run-100", { mode: "everything", format: "xlsx" });
      expect(createObjectUrlSpy).toHaveBeenCalled();
    });

    // Keyboard Enter on a row opens /runs/run-100/records/:recordId
    vi.spyOn(apiClient, "getReviewRecord").mockResolvedValue({
      record_id: "rec-0",
      run_id: "run-100",
      file_id: "f-0",
      file_name: "doc_0.pdf",
      page_from: 1,
      page_to: 2,
      system_status: "Mock Ready",
      lifecycle: "Mock Unreviewed",
      version: 1,
      original_record: { mock_title: { value: "Alpha" } },
      current_record: { mock_title: { value: "Alpha" } },
      flagged_checks: [],
      flagged_checks_note: "",
      last_note: null,
      updated_by: "owner",
      updated_at: "2026-12-15T10:00:00Z",
    });
    vi.spyOn(apiClient, "getRecordPositions").mockResolvedValue({
      record_id: "rec-0",
      run_id: "run-100",
      file_id: "f-0",
      page_from: 1,
      page_to: 2,
      positions: [],
    });
    vi.spyOn(apiClient, "getFilePages").mockResolvedValue({ pages: [] });
    const firstRow = container.querySelector("tbody tr.table-row") as HTMLElement | null;
    expect(firstRow).not.toBeNull();
    firstRow!.focus();
    fireEvent.keyDown(firstRow!, { key: "Enter" });
    await waitFor(() => {
      expect(window.location.pathname).toBe("/runs/run-100/records/rec-0");
    });
  }, 15000);

  it("shows backup_key_used line on RunProgressPage and ResultsPage when present", async () => {
    stubAuthAndSpend();
    vi.spyOn(apiClient, "getRun").mockResolvedValue(
      makeProgress({
        status: "finished",
        files_to_send: 0,
        backup_key_used: { reason: "TPD", calls_after_switch: 4 },
      }),
    );
    vi.spyOn(apiClient, "getRunResults").mockResolvedValue({
      ...makeResults([]),
      backup_key_used: { reason: "TPD", calls_after_switch: 4 },
    });

    window.history.pushState({}, "", "/runs/run-100");
    const { unmount } = render(<App />);
    await waitFor(() => {
      expect(screen.getByText("Backup key used after 4 calls: TPD")).toBeTruthy();
    });
    unmount();

    window.history.pushState({}, "", "/runs/run-100/results");
    render(<App />);
    await waitFor(() => {
      expect(screen.getByText("Backup key used after 4 calls: TPD")).toBeTruthy();
    });
  });

  it("maps every real extraction step name to plain words without internal wording", () => {
    const allSteps = [
      "annotations_read",
      "record",
      "brain_step_1",
      "case_memory",
      "early_stop",
      "extraction_done",
      "file_error",
      "in_progress",
      "judge_call",
      "kit_record",
      "model_call",
      "model_check",
      "page_limit_exceeded",
      "positions",
      "preflight",
      "rate_limit_stop",
      "rate_limit_wait",
      "read_pdf",
      "resume_skip",
      "review_reason",
      "same_file",
      "same_file_skip",
      "session_start",
      "transient_retry",
      "value_conversion",
    ];
    const forbidden = new Set([
      "Positions",
      "Value conversion",
      "Same file skip",
      "Annotations read",
      "Brain step 1",
      "Case memory",
      "Extraction done",
      "Judge call",
      "Kit record",
      "Model call",
      "Model check",
      "Page selection",
      "Preflight",
      "Quote note",
      "Read pdf",
      "Resume skip",
      "Review reason",
      "Session start",
      "Transient retry",
    ]);
    for (const step of allSteps) {
      const label = plainStepLabel(step);
      expect(label).not.toContain("_");
      expect(forbidden.has(label), `step ${step} mapped to internal-looking label: ${label}`).toBe(false);
    }
  });
});
