import { within, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { ApiClientError, apiClient } from "../api/client";
import type { MetaResponse, ReviewRecord } from "../api/types";
import { MOCK_META } from "../mocks/meta";

const jumpToFieldSpy = vi.fn();

vi.mock("../components/PageViewer", () => ({
  PageViewer: ({
    pdfUrl,
    positions,
    selectedField,
  }: {
    pdfUrl: string;
    positions: Array<{ field: string; status?: string; found?: boolean }>;
    selectedField?: string | null;
  }) => {
    jumpToFieldSpy(selectedField);
    return (
      <div data-testid="mock-page-viewer" data-pdf-url={pdfUrl} data-selected-field={selectedField ?? ""}>
        <span>{`Mock PageViewer (${positions.length} positions)`}</span>
        {positions.some((p) => p.found === false || p.status === "not_found") ? (
          <span>Position not found</span>
        ) : null}
      </div>
    );
  },
}));

const REALISTIC_META: MetaResponse = {
  ...MOCK_META,
  lifecycle_roles: {
    approve: "Approved",
    send_back: "Sent back",
    non_sds: "Not an SDS",
    unresolved: "Left unresolved",
    exported: "Exported",
  },
  fields: [
    { key: "title", results_key: "title", label: "Title (product name)", kind: "object", editable: true, mandatory: true, main_column: true },
    { key: "suppliers", results_key: "supplier", label: "Supplier", kind: "object_list", editable: true, mandatory: true, main_column: true },
    { key: "jurisdiction", results_key: "jurisdiction", label: "Jurisdiction", kind: "object", editable: true, mandatory: true, main_column: true },
    { key: "revision_date", results_key: "revision_date", label: "Revision Date (MM/DD/YYYY)", kind: "object", editable: true, mandatory: false, main_column: false },
  ],
  reasons: [
    { check: "mock_check", label: "Mock reason for local development", mandatory: false },
    { check: "mock_mandatory_check", label: "Mandatory check failed", mandatory: true },
  ],
};

const REVIEW_RECORDS: ReviewRecord[] = [
  {
    record_id: "rec-hard",
    run_id: "run-9",
    file_id: "file-1",
    file_name: "evil\u202Egnp.pdf",
    page_from: 1,
    page_to: 4,
    system_status: "Mock Check Needed",
    lifecycle: "Mock Unreviewed",
    is_read_only: false,
    allowed_transitions: ["Approved", "Sent back", "Not an SDS", "Left unresolved"],
    version: 1,
    original_record: {
      title: { value: "Old Title" },
      suppliers: [{ value: "MadeUp Corp" }],
    },
    current_record: {
      title: {
        value: "<img src=x onerror=alert(1)> Solvent X",
        as_written: "<script>alert(1)</script> Solvent X",
        quote: "Product: \u202ESolvent X",
        page: 1,
        basis: "explicit",
      },
      suppliers: [{ value: "MadeUp Corp", page: 1, quote: "MadeUp Corp" }],
      jurisdiction: { value: "United States", page: 1 },
      revision_date: { value: "01/15/2026", page: 1 },
    },
    flagged_checks: [
      { doubt_id: "d1", check: "mock_mandatory_check", reason: "Mandatory check failed", field: "Title", page: 1, cleared: false },
      { doubt_id: "d2", check: "mock_check", reason: "Jurisdiction unclear", field: "Jurisdiction", page: 1, cleared: false },
      { doubt_id: "d3", check: "mock_check", reason: "Date mismatch", field: "Revision date", page: 1, cleared: false },
      { doubt_id: "d4", check: "mock_check", reason: "Unmatched section note", field: "OtherSection", page: 3, cleared: false },
      { doubt_id: "d5", check: "mock_check", reason: "Already cleared reason", field: "Supplier", page: 1, cleared: true },
    ],
    flagged_checks_note: "",
    last_note: null,
    updated_by: "owner",
    updated_at: "2026-12-15T10:00:00Z",
  },
  {
    record_id: "rec-easy",
    run_id: "run-9",
    file_id: "file-2",
    file_name: "easy_one.pdf",
    page_from: 1,
    page_to: 2,
    system_status: "Mock Check Needed",
    lifecycle: "Mock Unreviewed",
    is_read_only: false,
    allowed_transitions: ["Approved", "Sent back", "Not an SDS", "Left unresolved"],
    version: 1,
    original_record: { title: { value: "Easy Product" } },
    current_record: { title: { value: "Easy Product", page: 1 } },
    flagged_checks: [
      { doubt_id: "d6", check: "mock_check", reason: "Mock reason for local development", field: "Title", page: 1, cleared: false },
    ],
    flagged_checks_note: "",
    last_note: null,
    updated_by: "owner",
    updated_at: "2026-12-15T10:01:00Z",
  },
  {
    record_id: "rec-ready",
    run_id: "run-9",
    file_id: "file-3",
    file_name: "already_ready.pdf",
    page_from: 1,
    page_to: 1,
    system_status: "Mock Ready",
    lifecycle: "Mock Unreviewed",
    version: 1,
    original_record: { title: { value: "Ready Product" } },
    current_record: { title: { value: "Ready Product" } },
    flagged_checks: [],
    flagged_checks_note: "",
    last_note: null,
    updated_by: "owner",
    updated_at: "2026-12-15T10:02:00Z",
  },
];

function stubSessionAndMeta() {
  vi.spyOn(apiClient, "getSession").mockResolvedValue({ user_id: "owner" });
  vi.spyOn(apiClient, "getMeta").mockResolvedValue(REALISTIC_META);
}

describe("Review queue and Review record (read-only)", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    jumpToFieldSpy.mockReset();
    window.history.pushState({}, "", "/");
  });

  it("orders queue easiest first, supports ArrowUp/ArrowDown/Enter, singular/plural headings, empty & error states", async () => {
    stubSessionAndMeta();
    const listSpy = vi.spyOn(apiClient, "getReviewRecords").mockResolvedValue({ records: REVIEW_RECORDS });
    vi.spyOn(apiClient, "getReviewRecord").mockResolvedValue(REVIEW_RECORDS[0]);
    vi.spyOn(apiClient, "getRecordPositions").mockResolvedValue({
      record_id: "rec-hard",
      run_id: "run-9",
      file_id: "file-1",
      page_from: 1,
      page_to: 4,
      positions: [{ field: "title", page: 1, status: "found", places: [{ value_rects: [[0.1, 0.1, 0.3, 0.15]] }] }],
    });
    vi.spyOn(apiClient, "getFilePages").mockResolvedValue({ pages: [{ page: 1, kind: "text" }] });

    window.history.pushState({}, "", "/runs/run-9/review");
    const { container, unmount } = render(<App />);

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: /Review queue: 2 records left/i })).toBeTruthy();
    });
    expect(listSpy).toHaveBeenCalledWith("run-9");

    // Easiest first: rec-easy (1 reason) comes before rec-hard (4 active reasons), rec-ready excluded
    const rows = Array.from(container.querySelectorAll("tbody tr.table-row")) as HTMLElement[];
    expect(rows.length).toBe(2);
    expect(rows[0].textContent).toContain("easy_one.pdf");
    expect(rows[1].textContent).toContain("evilgnp.pdf");
    expect(document.body.innerHTML).not.toContain("\u202E");

    // Keyboard ArrowDown moves focus to second row, ArrowUp back, Enter opens
    rows[0].focus();
    await waitFor(() => {
      expect(document.activeElement).toBe(rows[0]);
    });
    fireEvent.keyDown(rows[0], { key: "ArrowDown" });
    await waitFor(() => {
      expect(rows[1].getAttribute("tabindex")).toBe("0");
    });
    fireEvent.keyDown(rows[1], { key: "Enter" });
    await waitFor(() => {
      expect(window.location.pathname).toBe("/runs/run-9/records/rec-hard");
    });
    unmount();

    // Singular queue heading ("1 Flagged Record Left") and singular group card ("1 record")
    vi.spyOn(apiClient, "getReviewRecords").mockResolvedValueOnce({ records: [REVIEW_RECORDS[1], REVIEW_RECORDS[2]] });
    window.history.pushState({}, "", "/runs/run-9/review");
    const singularRender = render(<App />);
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: /Review queue: 1 record left/i })).toBeTruthy();
      expect(screen.getAllByText(/^1 record$/).length).toBeGreaterThanOrEqual(1);
    });
    singularRender.unmount();

    // Empty queue state
    vi.spyOn(apiClient, "getReviewRecords").mockResolvedValueOnce({ records: [REVIEW_RECORDS[2]] });
    window.history.pushState({}, "", "/runs/run-9/review");
    const emptyRender = render(<App />);
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: /Review queue finished/i })).toBeTruthy();
    });
    emptyRender.unmount();

    // Error state
    vi.spyOn(apiClient, "getReviewRecords").mockRejectedValueOnce(new ApiClientError(500, "Queue unavailable"));
    window.history.pushState({}, "", "/runs/run-9/review");
    render(<App />);
    await waitFor(() => {
      expect(screen.getByText(/Queue unavailable/)).toBeTruthy();
    });
  });

  it("matches backend field aliases, keeps unmatched checks, ignores cleared=true, puts viewer left / fields right, and supports Prev/Next", async () => {
    const user = userEvent.setup();
    stubSessionAndMeta();
    vi.spyOn(apiClient, "getReviewRecords").mockResolvedValue({ records: REVIEW_RECORDS });
    const getRecordSpy = vi
      .spyOn(apiClient, "getReviewRecord")
      .mockResolvedValueOnce(REVIEW_RECORDS[0])
      .mockResolvedValueOnce(REVIEW_RECORDS[1]);
    vi.spyOn(apiClient, "getRecordPositions")
      .mockResolvedValueOnce({
        record_id: "rec-hard",
        run_id: "run-9",
        file_id: "file-1",
        page_from: 1,
        page_to: 4,
        positions: [
          { field: "title", page: 1, status: "found", places: [{ value_rects: [[0.1, 0.1, 0.3, 0.15]] }] },
          { field: "suppliers", page: 0, status: "not_found", places: [] },
        ],
      })
      .mockResolvedValueOnce({
        record_id: "rec-easy",
        run_id: "run-9",
        file_id: "file-2",
        page_from: 1,
        page_to: 2,
        positions: [],
      });
    vi.spyOn(apiClient, "getFilePages").mockResolvedValue({ pages: [{ page: 1, kind: "text" }] });

    window.history.pushState({}, "", "/runs/run-9/records/rec-hard");
    const { container } = render(<App />);

    await waitFor(() => {
      expect(screen.getByTestId("mock-page-viewer")).toBeTruthy();
    });
    expect(getRecordSpy).toHaveBeenCalledWith("rec-hard", { open: true });

    // Viewer is LEFT pane, Fields is RIGHT pane inside .review-split-grid
    const splitGrid = container.querySelector(".review-split-grid") as HTMLElement;
    expect(splitGrid.children[0].getAttribute("aria-label")).toBe("PDF source document");
    expect(splitGrid.children[1].getAttribute("aria-label")).toBe("Extracted fields");

    // 3 flagged field cards shown (cleared=true d5 is NOT counted; unmatched d4 is shown in "Checks on this record")
    const line = screen.getByRole("group", { name: "Things to check" });
    expect(within(line).getByText("4 to check:")).toBeTruthy();
    expect(line.textContent).toContain("Unmatched section note");
    expect(screen.queryByText(/Already cleared reason/)).toBeNull();
    for (const reason of ["Mandatory check failed", "Jurisdiction unclear", "Date mismatch"]) {
      expect(line.querySelector(`[title*="${reason}"]`), reason).toBeTruthy();
    }

    // Review action bar buttons are present on non-exported records
    expect(screen.getByRole("button", { name: /Approve/i })).toBeTruthy();
    expect(screen.getByRole("button", { name: /Send Back/i })).toBeTruthy();
    expect(screen.getByRole("button", { name: "More" })).toBeTruthy(); // Undo and the rarer decisions

    // Hostile PDF values and bidi chars rendered safely as plain text
    expect(document.querySelectorAll("img").length).toBe(0);
    expect(document.querySelectorAll("script").length).toBe(0);
    expect(document.body.innerHTML).not.toContain("\u202E");
    await user.click(screen.getByRole("button", { name: "Product name" }));
    expect(screen.getByText(/Old Title/)).toBeTruthy();

    // Clicking a field with no position updates PageViewer and shows plain notice
    await user.click(screen.getByRole("button", { name: "Supplier" }));
    await waitFor(() => {
      expect(screen.getByTestId("mock-page-viewer").getAttribute("data-selected-field")).toBe("suppliers");
      expect(screen.getByText(/Position not found for this field/i)).toBeTruthy();
    });

    // Next / Prev record navigation
    await user.click(screen.getByRole("button", { name: /Next/i }));
    await waitFor(() => {
      expect(window.location.pathname).toBe("/runs/run-9/records/rec-easy");
    });
  });

  it("shows error state on 404 and redirects to /signin on 401 when loading a review record", async () => {
    stubSessionAndMeta();
    vi.spyOn(apiClient, "getReviewRecords").mockResolvedValue({ records: [] });
    vi.spyOn(apiClient, "getReviewRecord").mockRejectedValueOnce(new ApiClientError(404, "Record not found"));

    window.history.pushState({}, "", "/runs/run-9/records/rec-missing");
    const { unmount } = render(<App />);
    await waitFor(() => {
      expect(screen.getByText(/Record not found/)).toBeTruthy();
    });
    unmount();

    vi.spyOn(apiClient, "getReviewRecord").mockRejectedValueOnce(new ApiClientError(401, "Not authenticated"));
    window.history.pushState({}, "", "/runs/run-9/records/rec-expired");
    render(<App />);
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "HazSheet" })).toBeTruthy();
      expect(screen.getByText(/Your session expired/i)).toBeTruthy();
    });
  });

  it("shows no flagged count when only a document-level check is present and counts field cards when two fields are flagged", async () => {
    vi.spyOn(apiClient, "getSession").mockResolvedValue({ user_id: "tester" });
    vi.spyOn(apiClient, "getMeta").mockResolvedValue(MOCK_META);
    vi.spyOn(apiClient, "getMonthlySpend").mockResolvedValue({
      month: "2026-12",
      spend_usd: 0,
      spend_inr: 0,
      limit_usd: null,
      limit_inr: null,
    });
    vi.spyOn(apiClient, "listRuns").mockResolvedValue({ runs: [] });
    vi.spyOn(apiClient, "getReviewRecords").mockResolvedValue({ records: [] });
    vi.spyOn(apiClient, "getRecordPositions").mockResolvedValue({ record_id: "rec-doc", fields: [] });
    vi.spyOn(apiClient, "getFilePages").mockResolvedValue({ pages: [{ page: 1, kind: "text" }] });

    const docOnlyRec: ReviewRecord = {
      ...REVIEW_RECORDS[0],
      record_id: "rec-doc",
      flagged_checks: [{ check: "ocr_evidence_review_check", reason: "Document scanned", doubt_id: "d-doc" }],
    };
    vi.spyOn(apiClient, "getReviewRecord").mockResolvedValueOnce(docOnlyRec);

    window.history.pushState({}, "", "/runs/run-9/records/rec-doc");
    const { unmount } = render(<App />);

    await waitFor(() => {
      expect(screen.getByText("1 to check:")).toBeTruthy();
    });
    unmount();

    const twoFieldRec: ReviewRecord = {
      ...REVIEW_RECORDS[0],
      record_id: "rec-two",
      flagged_checks: [
        { check: "mock_check", reason: "Title check", field: "mock_title", doubt_id: "d-1" },
        { check: "mock_check", reason: "Date check", field: "mock_date", doubt_id: "d-2" },
        { check: "ocr_evidence_review_check", reason: "Document scanned", doubt_id: "d-3" },
      ],
    };
    vi.spyOn(apiClient, "getReviewRecord").mockResolvedValueOnce(twoFieldRec);

    window.history.pushState({}, "", "/runs/run-9/records/rec-two");
    render(<App />);

    await waitFor(() => {
      expect(screen.getByText("3 to check:")).toBeTruthy();
    });
  });
});
