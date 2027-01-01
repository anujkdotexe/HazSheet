import fs from "node:fs";
import path from "node:path";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { apiClient } from "../api/client";
import type { MetaResponse, ReviewRecord, RunProgressResponse, RunResultsResponse } from "../api/types";
import { MOCK_META } from "../mocks/meta";
import { CompareRepeatPage } from "../pages/CompareRepeatPage";
import { HomePage } from "../pages/HomePage";
import { ResultsPage } from "../pages/ResultsPage";
import { ReviewRecordPage } from "../pages/ReviewRecordPage";
import { RunProgressPage } from "../pages/RunProgressPage";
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

describe("Screen-by-screen B-items", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("theme.css includes stronger table header contrast and row hover", () => {
    const css = fs.readFileSync(path.resolve(import.meta.dirname, "../styles/theme.css"), "utf8");
    expect(css).toMatch(/\.data-table thead th\s*\{[^}]*background-color:\s*var\(--bg-surface-muted\)/);
    expect(css).toMatch(/\.data-table tbody tr:hover\s*\{/);
  });

  it("HomePage bolds product title and collapses multiple reasons into first chip + '+N more' with hover title", async () => {
    vi.spyOn(apiClient, "getHome").mockResolvedValue({
      waiting_for_review_count: 1,
      waiting_records: [
        {
          record_id: "rec1",
          run_id: "run_1",
          file_id: "f1",
          title: "Acetone Pro",
          file_name: "acetone.pdf",
          page_from: 1,
          page_to: 3,
          lifecycle: "Mock Unreviewed",
          flagged_reasons: ["Reason One", "Reason Two", "Reason Three"],
          updated_at: "2026-12-18T10:00:00Z",
        },
      ],
      failed_files_count: 0,
      failed_files: [],
      running_runs: [],
      recent_runs: [],
      monthly_spend: { month: "2026-12", spend_usd: 0, spend_inr: 0, limit_usd: null, limit_inr: null },
    });

    render(
      <MemoryRouter initialEntries={["/"]}>
        <AppSessionContext.Provider value={buildSessionContext()}>
          <HomePage headingRef={{ current: null }} />
        </AppSessionContext.Provider>
      </MemoryRouter>,
    );

    const strongTitle = await screen.findByText("Acetone Pro");
    expect(strongTitle.tagName).toBe("STRONG");
    expect(screen.getByText("Reason One")).toBeTruthy();
    const moreChip = screen.getByText("+2 more");
    expect(moreChip.getAttribute("title")).toContain("Reason Two");
    expect(moreChip.getAttribute("title")).toContain("Reason Three");
  });

  it("RunProgressPage hides unknown spend, uses StatTiles, StatusBadge for file state/detail, and LinkButtons", async () => {
    const progress: RunProgressResponse = {
      run_id: "run_20261218_100000",
      status: "done",
      message: "",
      model_name: "local",
      budget_usd: null,
      budget_inr: null,
      spend_usd: null as unknown as number,
      spend_inr: null as unknown as number,
      created_at: "2026-12-18T10:00:00Z",
      updated_at: "2026-12-18T10:01:00Z",
      files_total: 1,
      files_done: 1,
      files_to_send: 0,
      files: [
        {
          file_id: "f1",
          name: "doc.pdf",
          status: "finished",
          extraction_status: "Mock Check Needed",
        },
      ],
    };
    vi.spyOn(apiClient, "getRun").mockResolvedValue(progress);
    vi.spyOn(apiClient, "getMonthlySpend").mockRejectedValue(new Error("no spend"));

    render(
      <MemoryRouter initialEntries={["/runs/run_20261218_100000"]}>
        <AppSessionContext.Provider value={buildSessionContext()}>
          <Routes>
            <Route path="/runs/:runId" element={<RunProgressPage headingRef={{ current: null }} />} />
          </Routes>
        </AppSessionContext.Provider>
      </MemoryRouter>,
    );

    expect(await screen.findByText("doc.pdf")).toBeTruthy();
    expect(screen.queryByText(/unknown \(unknown\)/i)).toBeNull();
    expect(screen.getByText("Mock Check Needed").closest(".status-pill")).toBeTruthy();
    expect(screen.getByRole("link", { name: "Open Results" }).className).toContain("btn");
    expect(screen.getByRole("link", { name: "Start another run" }).className).toContain("btn");
  });

  it("ResultsPage groups downloads into one Download menu button and sets Open review queue as primary", async () => {
    const res: RunResultsResponse = {
      run_id: "r1",
      total: 0,
      offset: 0,
      limit: 200,
      status_counts: {},
      lifecycle_counts: {},
      rows: [],
    };
    vi.spyOn(apiClient, "getRunResults").mockResolvedValue(res);

    render(
      <MemoryRouter initialEntries={["/runs/r1/results"]}>
        <AppSessionContext.Provider value={buildSessionContext()}>
          <Routes>
            <Route path="/runs/:runId/results" element={<ResultsPage headingRef={{ current: null }} />} />
          </Routes>
        </AppSessionContext.Provider>
      </MemoryRouter>,
    );

    const queueLink = await screen.findByRole("link", { name: "Open review queue" });
    expect(queueLink.className).toContain("btn-primary");
    expect(screen.queryByRole("button", { name: "Ready only (Excel)" })).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: /^Download$/i }));
    expect(screen.getByRole("menuitem", { name: "Ready only (Excel)" })).toBeTruthy();
    expect(screen.getByRole("menuitem", { name: "Everything with status (ZIP)" })).toBeTruthy();
  });

  it("ReviewRecordPage keeps internal and empty fields under Other details and leaves out the explicit basis", async () => {
    const metaWithInternal: MetaResponse = {
      ...MOCK_META,
      fields: [
        { key: "title", results_key: "title", label: "Title", kind: "object", editable: true, mandatory: true, main_column: true },
        { key: "kit_id", results_key: "kit_id", label: "Kit ID", kind: "object", editable: false, mandatory: false, main_column: false },
        { key: "empty_opt", results_key: "empty_opt", label: "Empty Optional", kind: "object", editable: true, mandatory: false, main_column: false },
      ],
    };
    const rec: ReviewRecord = {
      record_id: "rec1",
      run_id: "r1",
      file_id: "",
      file_name: "doc.pdf",
      page_from: 1,
      page_to: 1,
      system_status: "Mock Ready",
      lifecycle: "Mock Unreviewed",
      flagged_checks: [],
      flagged_checks_note: "",
      original_record: {},
      current_record: {
        title: { value: "Acetone", basis: "explicit", page: 1 },
        kit_id: { value: "KIT-99" },
      },
      is_repeat_candidate: false,
      repeat_decision: null,
      is_read_only: false,
      is_finished: false,
      version: 1,
      last_note: null,
      updated_by: "alice",
      updated_at: "2026-12-18T10:00:00Z",
      events: [],
    };
    vi.spyOn(apiClient, "getReviewRecord").mockResolvedValue(rec);
    vi.spyOn(apiClient, "getRecordPositions").mockResolvedValue({
      record_id: "rec1",
      run_id: "r1",
      file_id: "",
      page_from: 1,
      page_to: 1,
      positions: [],
    });

    render(
      <MemoryRouter initialEntries={["/runs/r1/records/rec1"]}>
        <AppSessionContext.Provider value={buildSessionContext(metaWithInternal)}>
          <Routes>
            <Route path="/runs/:runId/records/:recordId" element={<ReviewRecordPage headingRef={{ current: null }} />} />
          </Routes>
        </AppSessionContext.Provider>
      </MemoryRouter>,
    );

    expect((await screen.findAllByText("Acetone")).length).toBeGreaterThanOrEqual(1);
    expect(screen.queryByText(/Basis: explicit/)).toBeNull();
    const details = screen.getByText(/^Other details/).closest("details") as HTMLDetailsElement;
    expect(details.open).toBe(false);
    expect(details.textContent).toContain("Kit ID");
    expect(details.textContent).toContain("Empty Optional");

    fireEvent.click(screen.getByRole("button", { name: "Product name" }));
    expect(screen.getByText("p. 1")).toBeTruthy();
    expect(screen.queryByText(/Basis: explicit/)).toBeNull();
  });

  it("CompareRepeatPage defaults to Differences only and places previews above Field differences", async () => {
    const rec1: ReviewRecord = {
      record_id: "rec1",
      run_id: "r1",
      file_id: "",
      file_name: "a.pdf",
      page_from: 1,
      page_to: 1,
      system_status: "Mock Check Needed",
      lifecycle: "Mock Unreviewed",
      flagged_checks: [],
      flagged_checks_note: "",
      original_record: {},
      current_record: { mock_title: { value: "Acetone" }, mock_supplier: { value: "Alpha" } },
      is_repeat_candidate: true,
      repeat_decision: null,
      is_read_only: false,
      is_finished: false,
      version: 1,
      last_note: null,
      updated_by: "alice",
      updated_at: "2026-12-18T10:00:00Z",
      events: [],
    };
    const rec2: ReviewRecord = {
      ...rec1,
      record_id: "rec2",
      file_name: "b.pdf",
      current_record: { mock_title: { value: "Acetone" }, mock_supplier: { value: "Beta" } },
    };
    vi.spyOn(apiClient, "getCompareRecord").mockResolvedValue({
      record: rec1,
      other_record: rec2,
      other_file_missing_reason: null,
    });
    vi.spyOn(apiClient, "getRecordPositions").mockResolvedValue({
      record_id: "rec1",
      run_id: "r1",
      file_id: "",
      page_from: 1,
      page_to: 1,
      positions: [],
    });

    render(
      <MemoryRouter initialEntries={["/runs/r1/records/rec1/compare"]}>
        <AppSessionContext.Provider value={buildSessionContext()}>
          <Routes>
            <Route path="/runs/:runId/records/:recordId/compare" element={<CompareRepeatPage headingRef={{ current: null }} />} />
          </Routes>
        </AppSessionContext.Provider>
      </MemoryRouter>,
    );

    expect(await screen.findByRole("heading", { name: "Field differences" })).toBeTruthy();
    // Same field (Mock Product Name) is hidden by default; differing field (Mock Supplier) is shown
    expect(screen.getByText("Mock Supplier")).toBeTruthy();
    expect(screen.queryByText("Mock Product Name")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Show all fields" }));
    expect(screen.getByText("Mock Product Name")).toBeTruthy();
  });
});
