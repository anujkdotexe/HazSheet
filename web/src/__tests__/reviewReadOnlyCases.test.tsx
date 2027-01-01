import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { ApiClientError, apiClient } from "../api/client";
import type { MetaResponse, ReviewRecord } from "../api/types";
import { MOCK_META } from "../mocks/meta";

vi.mock("../components/PageViewer", () => ({
  PageViewer: ({
    pdfUrl,
    positions,
    selectedField,
  }: {
    pdfUrl: string;
    positions: Array<{ field: string; status?: string; found?: boolean }>;
    selectedField?: string | null;
  }) => (
    <div data-testid="mock-page-viewer" data-pdf-url={pdfUrl} data-selected-field={selectedField ?? ""}>
      <span>{`Mock PageViewer (${positions.length} positions)`}</span>
      {positions.some((p) => p.found === false || p.status === "not_found") ? (
        <span>Position not found</span>
      ) : null}
    </div>
  ),
}));

const REALISTIC_META: MetaResponse = {
  ...MOCK_META,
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

const RECORDS: ReviewRecord[] = [
  {
    record_id: "rec-hard",
    run_id: "run-9",
    file_id: "file-1",
    file_name: "evil\u202Egnp.pdf",
    page_from: 1,
    page_to: 4,
    system_status: "Mock Check Needed",
    lifecycle: "Mock Unreviewed",
    version: 1,
    original_record: { title: { value: "Old Title" }, suppliers: [{ value: "MadeUp Corp" }] },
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

function stubRecordPage(record: ReviewRecord = RECORDS[0]) {
  stubSessionAndMeta();
  vi.spyOn(apiClient, "getReviewRecords").mockResolvedValue({ records: RECORDS });
  const getRecordSpy = vi.spyOn(apiClient, "getReviewRecord").mockResolvedValue(record);
  vi.spyOn(apiClient, "getRecordPositions").mockResolvedValue({
    record_id: record.record_id,
    run_id: record.run_id,
    file_id: record.file_id,
    page_from: record.page_from,
    page_to: record.page_to,
    positions: [
      { field: "title", page: 1, status: "found", places: [{ value_rects: [[0.1, 0.1, 0.3, 0.15]] }] },
      { field: "suppliers", page: 0, status: "not_found", places: [] },
    ],
  });
  vi.spyOn(apiClient, "getFilePages").mockResolvedValue({ pages: [{ page: 1, kind: "text" }] });
  return { getRecordSpy };
}

describe("Review read-only regression cases", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    window.history.pushState({}, "", "/");
  });

  it("matches backend field aliases (Title, Jurisdiction, Revision date, Supplier) to metadata fields", async () => {
    const aliasRecord: ReviewRecord = {
      ...RECORDS[0],
      flagged_checks: [
        { doubt_id: "d1", check: "mock_mandatory_check", reason: "Mandatory check failed", field: "Title", page: 1, cleared: false },
        { doubt_id: "d2", check: "mock_check", reason: "Jurisdiction unclear", field: "Jurisdiction", page: 1, cleared: false },
        { doubt_id: "d3", check: "mock_check", reason: "Date mismatch", field: "Revision date", page: 1, cleared: false },
        { doubt_id: "d4", check: "mock_check", reason: "Supplier alias check", field: "Supplier", page: 1, cleared: false },
      ],
    };
    const { getRecordSpy } = stubRecordPage(aliasRecord);

    window.history.pushState({}, "", "/runs/run-9/records/rec-hard");
    render(<App />);

    await waitFor(() => {
      expect(screen.getByTestId("mock-page-viewer")).toBeTruthy();
    });
    expect(getRecordSpy).toHaveBeenCalledWith("rec-hard", { open: true });
    expect(screen.getByText("4 to check:")).toBeTruthy();
    expect(document.querySelector('.review-warning [title*="Supplier alias check"]')).toBeTruthy();
  });

  it("renders unmatched active checks in the warning line", async () => {
    stubRecordPage(RECORDS[0]);

    window.history.pushState({}, "", "/runs/run-9/records/rec-hard");
    render(<App />);

    await waitFor(() => {
      expect(screen.getByText("4 to check:")).toBeTruthy();
    });
    expect(screen.getByRole("group", { name: "Things to check" }).textContent).toContain("Unmatched section note");
  });

  it("excludes cleared=true checks from active flagged counts and reasons", async () => {
    stubRecordPage(RECORDS[0]);

    window.history.pushState({}, "", "/runs/run-9/records/rec-hard");
    render(<App />);

    await waitFor(() => {
      expect(screen.getByText("4 to check:")).toBeTruthy();
    });
    expect(screen.queryByText(/Already cleared reason/)).toBeNull();
  });

  it("renders the PDF PageViewer on the left and Extracted fields on the right", async () => {
    stubRecordPage(RECORDS[0]);

    window.history.pushState({}, "", "/runs/run-9/records/rec-hard");
    const { container } = render(<App />);

    await waitFor(() => {
      expect(screen.getByTestId("mock-page-viewer")).toBeTruthy();
    });

    const splitGrid = container.querySelector(".review-split-grid") as HTMLElement;
    expect(splitGrid.children[0].getAttribute("aria-label")).toBe("PDF source document");
    expect(splitGrid.children[1].getAttribute("aria-label")).toBe("Extracted fields");
  });

  it("uses singular and plural headings and counts in the review queue", async () => {
    stubSessionAndMeta();
    vi.spyOn(apiClient, "getReviewRecords").mockResolvedValueOnce({ records: [RECORDS[1], RECORDS[2]] });

    window.history.pushState({}, "", "/runs/run-9/review");
    render(<App />);

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: /Review queue: 1 record left/i })).toBeTruthy();
      expect(screen.getAllByText(/^1 record$/).length).toBeGreaterThanOrEqual(1);
    });
  });

  it("supports ArrowUp, ArrowDown, and Enter keyboard navigation in the review queue", async () => {
    stubRecordPage(RECORDS[0]);

    window.history.pushState({}, "", "/runs/run-9/review");
    const { container } = render(<App />);

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: /Review queue: 2 records left/i })).toBeTruthy();
    });

    const rows = Array.from(container.querySelectorAll("tbody tr.table-row")) as HTMLElement[];
    rows[0].focus();
    fireEvent.keyDown(rows[0], { key: "ArrowDown" });
    await waitFor(() => {
      expect(rows[1].getAttribute("tabindex")).toBe("0");
    });

    fireEvent.keyDown(rows[1], { key: "ArrowUp" });
    await waitFor(() => {
      expect(rows[0].getAttribute("tabindex")).toBe("0");
    });

    fireEvent.keyDown(rows[0], { key: "ArrowDown" });
    await waitFor(() => {
      expect(rows[1].getAttribute("tabindex")).toBe("0");
    });
    fireEvent.keyDown(rows[1], { key: "Enter" });
    await waitFor(() => {
      expect(window.location.pathname).toBe("/runs/run-9/records/rec-hard");
    });
  });

  it("navigates between records with Next and Prev buttons", async () => {
    const user = userEvent.setup();
    stubSessionAndMeta();
    vi.spyOn(apiClient, "getReviewRecords").mockResolvedValue({ records: RECORDS });
    vi.spyOn(apiClient, "getReviewRecord")
      .mockResolvedValueOnce(RECORDS[0])
      .mockResolvedValueOnce(RECORDS[1])
      .mockResolvedValueOnce(RECORDS[0]);
    vi.spyOn(apiClient, "getRecordPositions").mockResolvedValue({
      record_id: "rec-hard",
      run_id: "run-9",
      file_id: "file-1",
      page_from: 1,
      page_to: 4,
      positions: [],
    });
    vi.spyOn(apiClient, "getFilePages").mockResolvedValue({ pages: [{ page: 1, kind: "text" }] });

    window.history.pushState({}, "", "/runs/run-9/records/rec-hard");
    render(<App />);

    await waitFor(() => {
      expect(screen.getByTestId("mock-page-viewer")).toBeTruthy();
    });

    await user.click(screen.getByRole("button", { name: /Next/i }));
    await waitFor(() => {
      expect(window.location.pathname).toBe("/runs/run-9/records/rec-easy");
    });

    await user.click(screen.getByRole("button", { name: /Prev/i }));
    await waitFor(() => {
      expect(window.location.pathname).toBe("/runs/run-9/records/rec-hard");
    });
  });

  it("shows position not found notice when clicking a field without PDF coordinates", async () => {
    const user = userEvent.setup();
    stubRecordPage(RECORDS[0]);

    window.history.pushState({}, "", "/runs/run-9/records/rec-hard");
    render(<App />);

    await waitFor(() => {
      expect(screen.getByTestId("mock-page-viewer")).toBeTruthy();
    });

    await user.click(screen.getByRole("button", { name: /Supplier/i }));
    await waitFor(() => {
      expect(screen.getByTestId("mock-page-viewer").getAttribute("data-selected-field")).toBe("suppliers");
      expect(screen.getByText(/Position not found for this field/i)).toBeTruthy();
    });
  });

  it("strips bidi control characters and renders hostile PDF text safely", async () => {
    stubRecordPage(RECORDS[0]);

    window.history.pushState({}, "", "/runs/run-9/records/rec-hard");
    render(<App />);

    await waitFor(() => {
      expect(screen.getByTestId("mock-page-viewer")).toBeTruthy();
    });

    expect(document.querySelectorAll("img").length).toBe(0);
    expect(document.querySelectorAll("script").length).toBe(0);
    expect(document.body.innerHTML).not.toContain("\u202E");
    fireEvent.click(screen.getByRole("button", { name: "Product name" }));
    expect(screen.getByText(/Old Title/)).toBeTruthy();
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
});
