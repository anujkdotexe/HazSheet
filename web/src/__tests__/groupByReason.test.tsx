import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { apiClient } from "../api/client";
import type { MetaResponse, ReviewRecord, RunResultRow, RunResultsResponse } from "../api/types";
import { MOCK_META } from "../mocks/meta";
import { ResultsPage } from "../pages/ResultsPage";
import { ReviewQueuePage } from "../pages/ReviewQueuePage";
import { AppSessionContext, type AppSessionContextValue } from "../state/useAppSession";

function buildSessionContext(metaOverride?: MetaResponse): AppSessionContextValue {
  return {
    session: { user_id: "alice" },
    sessionLoading: false,
    sessionNotice: null,
    publicSite: null,
    startVisit: async () => {},
    meta: metaOverride ?? MOCK_META,
    metaError: null,
    refreshMeta: vi.fn().mockResolvedValue(undefined),
    theme: "light",
    textSize: "100",
    setTheme: vi.fn(),
    setTextSize: vi.fn(),
    signIn: vi.fn().mockResolvedValue(undefined),
    signOut: vi.fn().mockResolvedValue(undefined),
    draftRun: { batchId: null, budgetInput: "" },
    setDraftRun: vi.fn(),
    clearDraftRun: vi.fn(),
  };
}

function makeResultRow(overrides: Partial<RunResultRow> & { record_id: string }): RunResultRow {
  return {
    file_id: "f1",
    file_name: "sample.pdf",
    page_from: 1,
    page_to: 2,
    system_status: "Needs Review",
    lifecycle: "Not reviewed",
    reason_count: 1,
    primary_reason_check: "mandatory_missing",
    primary_reason: "A mandatory field is missing",
    primary_reason_mandatory: true,
    doc_type: "SDS",
    title: "MadeUp Solvent",
    manufacturer: "MadeUp Mfg",
    supplier: "MadeUp Sup",
    jurisdiction: "United States",
    language: "English",
    case_type: "standard",
    edited: false,
    ...overrides,
  };
}

function makeReviewRecord(overrides: Partial<ReviewRecord> & { record_id: string }): ReviewRecord {
  return {
    run_id: "run-234",
    file_id: "f1",
    file_name: "sample.pdf",
    page_from: 1,
    page_to: 2,
    system_status: "Needs Review",
    lifecycle: "Not reviewed",
    version: 1,
    original_record: {},
    current_record: { title: { value: "MadeUp Solvent" } },
    flagged_checks: [{ check: "mandatory_missing", reason: "A mandatory field is missing" }],
    flagged_checks_note: "",
    last_note: null,
    updated_by: "alice",
    updated_at: "2026-12-18T00:00:00Z",
    ...overrides,
  };
}

describe("Group by review reason on Results and ReviewQueue", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("ResultsPage defaults ungrouped, toggles group_by=reason with headings/counts/mandatory mark, and keeps no bulk UI", async () => {
    const row1 = makeResultRow({
      record_id: "rec-1",
      file_name: "alpha.pdf",
      title: "Alpha Primer",
      primary_reason_check: "mandatory_missing",
      primary_reason: "A mandatory field is missing",
      primary_reason_mandatory: true,
    });
    const row2 = makeResultRow({
      record_id: "rec-2",
      file_name: "beta.pdf",
      title: "Beta Cleaner",
      system_status: "Ready",
      reason_count: 0,
      primary_reason_check: "",
      primary_reason: "No flagged reasons",
      primary_reason_mandatory: false,
    });

    const ungrouped: RunResultsResponse = {
      run_id: "run-234",
      total: 2,
      limit: 200,
      offset: 0,
      status_counts: { Ready: 1, "Needs Review": 1 },
      lifecycle_counts: { "Not reviewed": 2 },
      rows: [row1, row2],
    };

    const grouped: RunResultsResponse = {
      ...ungrouped,
      groups: [
        {
          reason_check: "mandatory_missing",
          reason: "A mandatory field is missing",
          mandatory: true,
          count: 1,
          records: [row1],
        },
        {
          reason_check: "",
          reason: "No flagged reasons",
          mandatory: false,
          count: 1,
          records: [row2],
        },
      ],
    };

    const spy = vi.spyOn(apiClient, "getRunResults").mockImplementation(async (_runId, query) => {
      return query?.group_by === "reason" ? grouped : ungrouped;
    });

    render(
      <AppSessionContext.Provider value={buildSessionContext()}>
        <MemoryRouter initialEntries={["/runs/run-234/results"]}>
          <Routes>
            <Route path="/runs/:runId/results" element={<ResultsPage headingRef={{ current: null }} />} />
          </Routes>
        </MemoryRouter>
      </AppSessionContext.Provider>,
    );

    expect(await screen.findByText("Alpha Primer")).toBeTruthy();
    const toggle = screen.getByRole("switch", { name: /Group by reason/i }) as HTMLInputElement;
    expect(toggle.checked).toBe(false);
    expect(screen.queryByRole("heading", { name: "No flagged reasons" })).toBeNull();

    fireEvent.click(toggle);

    expect(await screen.findByRole("heading", { name: "A mandatory field is missing" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "No flagged reasons" })).toBeTruthy();
    expect(screen.getAllByText("1 record")).toHaveLength(2);
    expect(screen.getByText("Approval needs a note", { selector: ".reason-chip" })).toBeTruthy();
    expect(spy).toHaveBeenLastCalledWith(
      "run-234",
      expect.objectContaining({ group_by: "reason" }),
    );
    // No selection checkboxes or bulk approval buttons
    expect(screen.queryAllByRole("checkbox")).toHaveLength(0);
    expect(screen.queryByRole("button", { name: /approve selected|bulk/i })).toBeNull();
  });

  it("ResultsPage handles empty and error states cleanly when grouped", async () => {
    vi.spyOn(apiClient, "getRunResults").mockResolvedValue({
      run_id: "run-empty",
      total: 0,
      limit: 200,
      offset: 0,
      status_counts: {},
      lifecycle_counts: {},
      rows: [],
      groups: [],
    });

    render(
      <AppSessionContext.Provider value={buildSessionContext()}>
        <MemoryRouter initialEntries={["/runs/run-empty/results?group_by=reason"]}>
          <Routes>
            <Route path="/runs/:runId/results" element={<ResultsPage headingRef={{ current: null }} />} />
          </Routes>
        </MemoryRouter>
      </AppSessionContext.Provider>,
    );

    expect(await screen.findByText("No rows match these filters")).toBeTruthy();
  });

  it("ReviewQueuePage defaults ungrouped and groups visible queue by primary reason with switch", async () => {
    const mandMeta = {
      check: "mandatory_missing",
      label: "A mandatory field is missing",
      mandatory: true,
    };
    const optMeta = {
      check: "model_doubt",
      label: "Model flagged uncertainty on a field",
      mandatory: false,
    };
    const testMeta: MetaResponse = {
      ...MOCK_META,
      reasons: [mandMeta, optMeta],
    };
    const rec1 = makeReviewRecord({
      record_id: "q-1",
      file_name: "one.pdf",
      current_record: { title: { value: "Queue Mandatory Item" } },
      flagged_checks: [{ check: mandMeta.check, reason: mandMeta.label }],
    });
    const rec2 = makeReviewRecord({
      record_id: "q-2",
      file_name: "two.pdf",
      current_record: { title: { value: "Queue Optional Item" } },
      flagged_checks: [{ check: optMeta.check, reason: optMeta.label }],
    });

    vi.spyOn(apiClient, "getReviewRecords").mockResolvedValue({ records: [rec1, rec2] });

    render(
      <AppSessionContext.Provider value={buildSessionContext(testMeta)}>
        <MemoryRouter initialEntries={["/runs/run-234/review"]}>
          <Routes>
            <Route path="/runs/:runId/review" element={<ReviewQueuePage headingRef={{ current: null }} />} />
          </Routes>
        </MemoryRouter>
      </AppSessionContext.Provider>,
    );

    expect(await screen.findByText("Queue Mandatory Item")).toBeTruthy();
    const toggle = screen.getByRole("switch", { name: /Group by reason/i }) as HTMLInputElement;
    expect(toggle.checked).toBe(false);

    fireEvent.click(toggle);

    expect(await screen.findByRole("heading", { name: mandMeta.label })).toBeTruthy();
    expect(screen.getByRole("heading", { name: optMeta.label })).toBeTruthy();
    expect(screen.getAllByText("1 record").length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText("Approval needs a note", { selector: ".reason-chip" })).toBeTruthy();

    // Filter cards still work with grouping enabled
    fireEvent.click(screen.getByRole("button", { name: /Approval needs a note/i }));
    expect(screen.getByRole("heading", { name: mandMeta.label })).toBeTruthy();
    expect(screen.queryByRole("heading", { name: optMeta.label })).toBeNull();
    expect(screen.queryAllByRole("checkbox")).toHaveLength(0);
  });

  it("ResultsPage shows whole-set group total and continued note when group spans pages", async () => {
    const rowA = makeResultRow({
      record_id: "rec-a",
      file_name: "a.pdf",
      title: "Alpha Spanning",
      primary_reason_check: "mandatory_missing",
      primary_reason: "A mandatory field is missing",
      primary_reason_mandatory: true,
    });
    const rowB = makeResultRow({
      record_id: "rec-b",
      file_name: "b.pdf",
      title: "Beta Spanning",
      primary_reason_check: "model_doubt",
      primary_reason: "Model flagged uncertainty on a field",
      primary_reason_mandatory: false,
    });

    vi.spyOn(apiClient, "getRunResults").mockResolvedValue({
      run_id: "run-span",
      total: 8,
      limit: 200,
      offset: 0,
      status_counts: { "Needs Review": 8 },
      lifecycle_counts: { "Not reviewed": 8 },
      rows: [rowA, rowB],
      groups: [
        {
          reason_check: "mandatory_missing",
          reason: "A mandatory field is missing",
          mandatory: true,
          count: 5,
          continues_from_previous: true,
          continues_on_next: false,
          records: [rowA],
        },
        {
          reason_check: "model_doubt",
          reason: "Model flagged uncertainty on a field",
          mandatory: false,
          count: 3,
          continues_from_previous: false,
          continues_on_next: true,
          records: [rowB],
        },
      ],
    });

    render(
      <AppSessionContext.Provider value={buildSessionContext()}>
        <MemoryRouter initialEntries={["/runs/run-span/results?group_by=reason"]}>
          <Routes>
            <Route path="/runs/:runId/results" element={<ResultsPage headingRef={{ current: null }} />} />
          </Routes>
        </MemoryRouter>
      </AppSessionContext.Provider>,
    );

    expect(await screen.findByText("5 records")).toBeTruthy();
    expect(screen.getByText("continued from previous page")).toBeTruthy();
    expect(screen.getByText("3 records")).toBeTruthy();
    expect(screen.getByText("continues on next page")).toBeTruthy();
  });
});
