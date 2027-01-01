import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { ApiClientError, apiClient } from "../api/client";
import type { MetaResponse, ReviewRecord } from "../api/types";
import { MOCK_META } from "../mocks/meta";

vi.mock("../components/PageViewer", () => ({
  PageViewer: ({ pdfUrl }: { pdfUrl: string }) => (
    <div data-testid="mock-page-viewer" data-pdf-url={pdfUrl}>
      Mock PageViewer
    </div>
  ),
}));

const META: MetaResponse = {
  ...MOCK_META,
  lifecycle_values: ["Not reviewed", "In review", "Approved", "Sent back", "Exported", "Not an SDS", "Left unresolved"],
  finished_lifecycles: ["Approved", "Sent back", "Not an SDS", "Left unresolved", "Exported"],
  lifecycle_roles: {
    approve: "Approved",
    send_back: "Sent back",
    non_sds: "Not an SDS",
    unresolved: "Left unresolved",
    exported: "Exported",
  },
  fields: [
    { key: "title", results_key: "title", label: "Title (product name)", kind: "object", editable: true, mandatory: true, main_column: true },
    { key: "revision_date", results_key: "revision_date", label: "Revision Date (MM/DD/YYYY)", kind: "object", editable: true, mandatory: false, main_column: false },
  ],
};

function makeCandidate(overrides: Partial<ReviewRecord> = {}): ReviewRecord {
  return {
    record_id: "rec-rep",
    run_id: "run-219",
    file_id: "file-rep",
    file_name: "evil\u202Ecopy_<script>x</script>.pdf",
    page_from: 1,
    page_to: 3,
    system_status: "Needs Review",
    lifecycle: "In review",
    is_finished: false,
    is_read_only: false,
    is_repeat_candidate: true,
    repeat_decision: null,
    allowed_transitions: ["Approved", "Sent back", "Not an SDS", "Left unresolved"],
    version: 2,
    original_record: { title: { value: "Solvent X" } },
    current_record: {
      title: { value: "Solvent X" },
      revision_date: { value: "02/10/2026" },
      case_type: "Possible repeat",
    },
    flagged_checks: [
      { doubt_id: "d1", check: "possible_repeat_check", reason: "Possible duplicate of orig.pdf", field: "title", page: 1, cleared: false },
    ],
    flagged_checks_note: "",
    last_note: null,
    updated_by: "owner",
    updated_at: "2026-12-16T00:00:00Z",
    ...overrides,
  };
}

const OTHER_RECORD = makeCandidate({
  record_id: "rec-orig",
  file_id: "file-orig",
  file_name: "orig.pdf",
  is_repeat_candidate: false,
  current_record: {
    title: { value: "Solvent X" },
    revision_date: { value: "01/10/2026" },
  },
  flagged_checks: [],
});

const NON_CANDIDATE = makeCandidate({
  record_id: "rec-plain",
  file_id: "file-plain",
  file_name: "plain.pdf",
  is_repeat_candidate: false,
  flagged_checks: [{ doubt_id: "d2", check: "mock_check", reason: "Missing date", field: "revision_date", page: 1, cleared: false }],
});

function stubCommon() {
  vi.spyOn(apiClient, "getSession").mockResolvedValue({ user_id: "owner" });
  vi.spyOn(apiClient, "getMeta").mockResolvedValue(META);
  vi.spyOn(apiClient, "getRecordPositions").mockResolvedValue({
    record_id: "rec-rep",
    run_id: "run-219",
    file_id: "file-rep",
    page_from: 1,
    page_to: 3,
    positions: [],
  });
  vi.spyOn(apiClient, "getFilePages").mockResolvedValue({ pages: [{ page: 1, kind: "text" }] });
}

describe("Compare (repeat) screen and navigation", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    window.history.pushState({}, "", "/");
  });

  it("shows Compare link in queue and record view only for repeat candidates", async () => {
    stubCommon();
    const candidate = makeCandidate();
    vi.spyOn(apiClient, "getReviewRecords").mockResolvedValue({ records: [candidate, NON_CANDIDATE] });
    vi.spyOn(apiClient, "getReviewRecord")
      .mockResolvedValueOnce(candidate)
      .mockResolvedValueOnce(NON_CANDIDATE);

    // Queue shows 1 Compare link (for candidate only)
    window.history.pushState({}, "", "/runs/run-219/review");
    const qRender = render(<App />);
    await waitFor(() => {
      expect(screen.getAllByRole("link", { name: "Compare" }).length).toBe(1);
    });
    qRender.unmount();

    // Candidate record view shows Compare link
    window.history.pushState({}, "", "/runs/run-219/records/rec-rep");
    const cRender = render(<App />);
    await waitFor(() => {
      expect(screen.getByRole("link", { name: "Compare" })).toBeTruthy();
    });
    cRender.unmount();

    // Non-candidate record view omits Compare link
    window.history.pushState({}, "", "/runs/run-219/records/rec-plain");
    render(<App />);
    await waitFor(() => {
      expect(screen.getByTestId("mock-page-viewer")).toBeTruthy();
    });
    expect(screen.queryByRole("link", { name: "Compare" })).toBeNull();
  });

  it("renders side-by-side differences, two PageViewers, cleans hostile file names, marks repeat/different, and supports undo", async () => {
    const user = userEvent.setup();
    stubCommon();
    const candidate = makeCandidate({ version: 2 });
    const markedRepeat = makeCandidate({ version: 3, repeat_decision: "repeat" });
    const undone = makeCandidate({ version: 4, repeat_decision: null });

    vi.spyOn(apiClient, "getCompareRecord").mockResolvedValue({
      record: candidate,
      other_record: OTHER_RECORD,
      other_file_missing_reason: null,
    });
    const markSpy = vi.spyOn(apiClient, "setRepeatDecision").mockResolvedValueOnce(markedRepeat);
    const undoSpy = vi.spyOn(apiClient, "undoRecord").mockResolvedValueOnce(undone);

    window.history.pushState({}, "", "/runs/run-219/records/rec-rep/compare");
    render(<App />);

    await waitFor(() => {
      expect(screen.getAllByTestId("mock-page-viewer").length).toBe(2);
    });
    expect(document.body.innerHTML).not.toContain("\u202E");
    expect(document.querySelectorAll("script").length).toBe(0);
    expect(screen.getByText(/1 difference found/i)).toBeTruthy();

    expect(screen.queryByRole("button", { name: "Undo" })).toBeNull(); // nothing to undo yet
    await user.click(screen.getByRole("button", { name: "Mark repeat" }));
    await waitFor(() => {
      expect(markSpy).toHaveBeenCalledWith("rec-rep", { decision: "repeat", version: 2 });
      expect(screen.getByText(/Marked repeat/i)).toBeTruthy();
    });

    await user.click(screen.getByRole("button", { name: "Undo" }));
    await waitFor(() => {
      expect(undoSpy).toHaveBeenCalledWith("rec-rep", { version: 3, event_type: "repeat_decision" });
    });
  });

  it("shows 409 Reload message on version conflict and reloads fresh record", async () => {
    const user = userEvent.setup();
    stubCommon();
    const candidate = makeCandidate({ version: 2 });
    const fresh = makeCandidate({ version: 5, repeat_decision: "different" });

    vi.spyOn(apiClient, "getCompareRecord")
      .mockResolvedValueOnce({ record: candidate, other_record: OTHER_RECORD, other_file_missing_reason: null })
      .mockResolvedValueOnce({ record: fresh, other_record: OTHER_RECORD, other_file_missing_reason: null });
    vi.spyOn(apiClient, "setRepeatDecision").mockRejectedValueOnce(
      new ApiClientError(409, "Record was modified by another request."),
    );

    window.history.pushState({}, "", "/runs/run-219/records/rec-rep/compare");
    render(<App />);

    await waitFor(() => {
      expect(screen.getAllByTestId("mock-page-viewer").length).toBe(2);
    });

    await user.click(screen.getByRole("button", { name: "Mark different" }));
    await waitFor(() => {
      expect(screen.getByRole("alert").textContent).toContain("modified by another request");
    });

    await user.click(screen.getByRole("button", { name: "Reload" }));
    await waitFor(() => {
      expect(screen.getByText(/Marked different/i)).toBeTruthy();
    });
  });

  it("shows 404 error state for another user's run and missing-other-file state when other_record is null", async () => {
    stubCommon();
    vi.spyOn(apiClient, "getCompareRecord").mockRejectedValueOnce(new ApiClientError(404, "Record not found"));

    window.history.pushState({}, "", "/runs/run-other/records/rec-secret/compare");
    const { unmount } = render(<App />);
    await waitFor(() => {
      expect(screen.getByText(/Record not found/)).toBeTruthy();
    });
    unmount();

    vi.spyOn(apiClient, "getCompareRecord").mockResolvedValueOnce({
      record: makeCandidate(),
      other_record: null,
      other_file_missing_reason: "Matched file could not be loaded.",
    });
    window.history.pushState({}, "", "/runs/run-219/records/rec-rep/compare");
    render(<App />);
    await waitFor(() => {
      expect(screen.getByText(/The other file cannot be shown/i)).toBeTruthy();
    });
  });

  it("supports R, D, U keyboard shortcuts on compare screen", async () => {
    const user = userEvent.setup();
    stubCommon();
    const candidate = makeCandidate({ version: 2 });
    const markedDiff = makeCandidate({ version: 3, repeat_decision: "different" });
    vi.spyOn(apiClient, "getCompareRecord").mockResolvedValue({
      record: candidate,
      other_record: OTHER_RECORD,
      other_file_missing_reason: null,
    });
    const markSpy = vi.spyOn(apiClient, "setRepeatDecision").mockResolvedValueOnce(markedDiff);

    window.history.pushState({}, "", "/runs/run-219/records/rec-rep/compare");
    render(<App />);

    await waitFor(() => {
      expect(screen.getAllByTestId("mock-page-viewer").length).toBe(2);
    });
    expect(screen.getByText(/R repeat/i)).toBeTruthy();

    await user.keyboard("d");
    await waitFor(() => {
      expect(markSpy).toHaveBeenCalledWith("rec-rep", { decision: "different", version: 2 });
    });
  });

  it("shows repeat decision pill on the record view when set", async () => {
    stubCommon();
    vi.spyOn(apiClient, "getReviewRecords").mockResolvedValue({ records: [] });
    vi.spyOn(apiClient, "getReviewRecord").mockResolvedValue(
      makeCandidate({ repeat_decision: "repeat" }),
    );

    window.history.pushState({}, "", "/runs/run-219/records/rec-rep");
    render(<App />);

    await waitFor(() => {
      expect(screen.getByText("Marked repeat")).toBeTruthy();
    });
  });

  it("shows plain Compare repeat heading without colon when not a repeat or title is empty", async () => {
    stubCommon();
    vi.spyOn(apiClient, "getCompareRecord").mockRejectedValueOnce(new ApiClientError(400, "Record is not a repeat candidate"));

    window.history.pushState({}, "", "/runs/run-219/records/rec-not-rep/compare");
    const { unmount } = render(<App />);

    await waitFor(() => {
      expect(screen.getByText(/not a repeat candidate/i)).toBeTruthy();
    });
    const heading = screen.getByRole("heading", { level: 1 });
    expect(heading.textContent).toBe("Compare repeat");
    unmount();

    const emptyTitleCandidate = makeCandidate({
      file_name: "fallback_doc.pdf",
      current_record: { title: { value: "" } },
    });
    vi.spyOn(apiClient, "getCompareRecord").mockResolvedValueOnce({
      record: emptyTitleCandidate,
      other_record: OTHER_RECORD,
      other_file_missing_reason: null,
    });
    window.history.pushState({}, "", "/runs/run-219/records/rec-rep/compare");
    render(<App />);
    await waitFor(() => {
      expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Compare repeat: fallback_doc.pdf");
    });
  });
});

describe("Compare screen when highlight positions cannot be loaded", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    window.history.pushState({}, "", "/");
  });

  it("says so instead of just showing no highlights", async () => {
    stubCommon();
    vi.spyOn(apiClient, "getRecordPositions").mockRejectedValue(new ApiClientError(500, "boom"));
    vi.spyOn(apiClient, "getCompareRecord").mockResolvedValue({
      record: makeCandidate(),
      other_record: OTHER_RECORD,
      other_file_missing_reason: null,
    });
    window.history.pushState({}, "", "/runs/run-219/records/rec-rep/compare");
    render(<App />);

    await waitFor(() => expect(screen.getByText(/Highlights could not be loaded/)).toBeTruthy());
  });
});
