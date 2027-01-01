import { fireEvent, render, screen, waitFor } from "@testing-library/react";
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
    system_status: "Ready",
    lifecycle: "Not reviewed",
    reason_count: 0,
    doc_type: "SDS",
    title: "MadeUp Solvent",
    manufacturer: "MadeUp Mfg",
    supplier: "MadeUp Sup",
    jurisdiction: "United States",
    language: "English",
    case_type: "",
    edited: false,
    ...overrides,
  };
}

function makeReviewRecord(overrides: Partial<ReviewRecord> & { record_id: string }): ReviewRecord {
  return {
    run_id: "run-238",
    file_id: "f1",
    file_name: "sample.pdf",
    page_from: 1,
    page_to: 2,
    system_status: "Needs Review",
    lifecycle: "Not reviewed",
    version: 1,
    original_record: {},
    current_record: { title: { value: "MadeUp Solvent" } },
    flagged_checks: [{ check: "mock_check", reason: "Mock reason for local development" }],
    flagged_checks_note: "",
    last_note: null,
    updated_by: "alice",
    updated_at: "2026-12-18T00:00:00Z",
    case_type: "",
    ...overrides,
  };
}

describe("Case type column and Results filter", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("ResultsPage shows Case type column, leaves empty blank, and filters by case_type", async () => {
    const rowRepeat = makeResultRow({
      record_id: "r-1",
      file_name: "rep.pdf",
      title: "Repeat Solvent",
      case_type: "Repeat",
    });
    const rowPlain = makeResultRow({
      record_id: "r-2",
      file_name: "plain.pdf",
      title: "Plain Cleaner",
      case_type: "",
    });

    const respAll: RunResultsResponse = {
      run_id: "run-238",
      total: 2,
      limit: 200,
      offset: 0,
      status_counts: { Ready: 2 },
      lifecycle_counts: { "Not reviewed": 2 },
      rows: [rowRepeat, rowPlain],
    };
    const respFiltered: RunResultsResponse = {
      ...respAll,
      total: 1,
      rows: [rowRepeat],
    };

    const spy = vi.spyOn(apiClient, "getRunResults").mockImplementation(async (_runId, query) => {
      return query?.case_type === "Repeat" ? respFiltered : respAll;
    });

    render(
      <AppSessionContext.Provider value={buildSessionContext()}>
        <MemoryRouter initialEntries={["/runs/run-238/results"]}>
          <Routes>
            <Route path="/runs/:runId/results" element={<ResultsPage headingRef={{ current: null }} />} />
          </Routes>
        </MemoryRouter>
      </AppSessionContext.Provider>,
    );

    expect(await screen.findByText("Repeat Solvent")).toBeTruthy();
    expect(screen.getByRole("columnheader", { name: "Case type" })).toBeTruthy();
    expect(screen.getByText("Repeat", { selector: ".reason-chip" })).toBeTruthy();

    const plainRow = screen.getByText("Plain Cleaner").closest("tr") as HTMLTableRowElement;
    expect(plainRow.querySelector(".table-col-case-type")?.textContent).toBe("");

    const select = screen.getByLabelText("Case type") as HTMLSelectElement;
    expect(Array.from(select.options).map((o) => o.text)).toEqual(["All", "Repeat", "Possible repeat"]);

    fireEvent.change(select, { target: { value: "Repeat" } });
    await waitFor(() => {
      expect(spy).toHaveBeenLastCalledWith(
        "run-238",
        expect.objectContaining({ case_type: "Repeat" }),
      );
    });
    expect(screen.queryByText("Plain Cleaner")).toBeNull();
    expect(screen.queryAllByRole("checkbox")).toHaveLength(0);
  });

  it("ReviewQueuePage shows Case type column and leaves empty blank", async () => {
    const recPossible = makeReviewRecord({
      record_id: "q-1",
      file_name: "pos.pdf",
      current_record: { title: { value: "Possible Repeat Item" }, case_type: "Possible repeat" },
      case_type: "Possible repeat",
    });
    const recEmpty = makeReviewRecord({
      record_id: "q-2",
      file_name: "empty.pdf",
      current_record: { title: { value: "Standard Item" } },
      case_type: "",
    });

    vi.spyOn(apiClient, "getReviewRecords").mockResolvedValue({ records: [recPossible, recEmpty] });

    render(
      <AppSessionContext.Provider value={buildSessionContext()}>
        <MemoryRouter initialEntries={["/runs/run-238/review"]}>
          <Routes>
            <Route path="/runs/:runId/review" element={<ReviewQueuePage headingRef={{ current: null }} />} />
          </Routes>
        </MemoryRouter>
      </AppSessionContext.Provider>,
    );

    expect(await screen.findByText("Possible Repeat Item")).toBeTruthy();
    expect(screen.getByRole("columnheader", { name: "Case type" })).toBeTruthy();
    expect(screen.getByText("Possible repeat", { selector: ".reason-chip" })).toBeTruthy();

    const emptyRow = screen.getByText("Standard Item").closest("tr") as HTMLTableRowElement;
    expect(emptyRow.querySelector(".table-col-case-type")?.textContent).toBe("");
    expect(screen.queryAllByRole("checkbox")).toHaveLength(0);
  });
});
