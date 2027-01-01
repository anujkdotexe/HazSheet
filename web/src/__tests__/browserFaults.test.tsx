import fs from "node:fs";
import path from "node:path";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiClientError, apiClient } from "../api/client";
import type { MetaResponse, ReviewRecord } from "../api/types";
import { MOCK_META } from "../mocks/meta";
import { CompareRepeatPage } from "../pages/CompareRepeatPage";
import { HelpPage } from "../pages/HelpPage";
import { RecordDetailPage } from "../pages/RecordDetailPage";
import { ResultsPage } from "../pages/ResultsPage";
import { RunProgressPage } from "../pages/RunProgressPage";
import { AppSessionContext, type AppSessionContextValue } from "../state/useAppSession";

function buildSessionContext(meta: MetaResponse = MOCK_META): AppSessionContextValue {
  return {
    session: { user_id: "alice" },
    sessionLoading: false,
    sessionNotice: null,
    publicSite: null,
    startVisit: async () => {},
    meta,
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

describe("Browser-found faults", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("CompareRepeatPage excludes internal origin/conversion fields and formats jurisdiction_source as plain words without [object Object]", async () => {
    const metaWithInternals: MetaResponse = {
      ...MOCK_META,
      fields: [
        { key: "title", label: "Product name", kind: "object", editable: true, mandatory: true },
        { key: "jurisdiction_source", label: "Jurisdiction source", kind: "text", editable: false, mandatory: false },
        { key: "doubt_origins", label: "Doubt origins", kind: "list", editable: false, mandatory: false },
        { key: "review_origins", label: "Review origins", kind: "list", editable: false, mandatory: false },
        { key: "conversion_events", label: "Conversion events", kind: "list", editable: false, mandatory: false },
      ],
    };

    const recA: ReviewRecord = {
      record_id: "rec_a",
      run_id: "run_1",
      file_id: "f1",
      file_name: "a.pdf",
      page_from: 1,
      page_to: 1,
      system_status: "Mock Check Needed",
      lifecycle: "Mock Unreviewed",
      is_finished: false,
      is_read_only: false,
      version: 1,
      is_repeat_candidate: true,
      repeat_decision: null,
      flagged_checks: [],
      flagged_checks_note: "",
      original_record: {},
      last_note: null,
      updated_by: "alice",
      updated_at: "2026-06-01T10:00:00Z",
      current_record: {
        title: { value: "Alpha" },
        jurisdiction_source: "section15_or_top",
        doubt_origins: [{ field: "title" }],
        review_origins: [{ check: "x" }],
        conversion_events: [{ step: "ocr" }],
      },
      events: [],
    };
    const recB: ReviewRecord = {
      ...recA,
      record_id: "rec_b",
      file_id: "f2",
      file_name: "b.pdf",
      current_record: {
        title: { value: "Beta" },
        jurisdiction_source: "section15_or_top",
        doubt_origins: [{ field: "other" }],
        review_origins: [{ check: "y" }],
        conversion_events: [{ step: "other" }],
      },
    };

    vi.spyOn(apiClient, "getCompareRecord").mockResolvedValue({
      record: recA,
      other_record: recB,
      other_file_missing_reason: null,
    });
    vi.spyOn(apiClient, "getRecordPositions").mockResolvedValue({ positions: [] });
    vi.spyOn(apiClient, "getFilePages").mockResolvedValue({ pages: [] });

    render(
      <MemoryRouter initialEntries={["/runs/run_1/records/rec_a/compare"]}>
        <AppSessionContext.Provider value={buildSessionContext(metaWithInternals)}>
          <Routes>
            <Route
              path="/runs/:runId/records/:recordId/compare"
              element={<CompareRepeatPage headingRef={{ current: null }} />}
            />
          </Routes>
        </AppSessionContext.Provider>
      </MemoryRouter>,
    );

    expect(await screen.findByText("1 difference found")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Show all fields" }));
    expect(screen.queryByText("Doubt origins")).toBeNull();
    expect(screen.queryByText("Review origins")).toBeNull();
    expect(screen.queryByText("Conversion events")).toBeNull();
    expect(screen.queryByText(/\[object Object\]/)).toBeNull();
    expect(screen.queryByText("section15_or_top")).toBeNull();
    expect(screen.getAllByText(/Section 15 or top/i).length).toBeGreaterThanOrEqual(2);
  });

  it("HelpPage Review reasons table omits raw check IDs and RecordDetailPage formats repeat_decision events as plain sentences in two-column layout", async () => {
    const metaWithCheck: MetaResponse = {
      ...MOCK_META,
      reasons: [
        { check: "boundary_excluded_pages_check", label: "Pages excluded at document boundary", mandatory: false },
      ],
    };
    render(
      <MemoryRouter initialEntries={["/help"]}>
        <AppSessionContext.Provider value={buildSessionContext(metaWithCheck)}>
          <HelpPage />
        </AppSessionContext.Provider>
      </MemoryRouter>,
    );

    expect(screen.getByText("Pages excluded at document boundary")).toBeTruthy();
    expect(screen.queryByText("boundary_excluded_pages_check")).toBeNull();

    vi.spyOn(apiClient, "getReviewRecord").mockResolvedValue({
      record_id: "rec_1",
      run_id: "run_1",
      file_id: "f1",
      file_name: "sample.pdf",
      page_from: 1,
      page_to: 1,
      system_status: "Mock Check Needed",
      lifecycle: "Mock Unreviewed",
      is_finished: false,
      is_read_only: false,
      version: 2,
      flagged_checks: [],
      flagged_checks_note: "",
      original_record: {},
      last_note: null,
      updated_by: "alice",
      updated_at: "2026-06-01T10:00:00Z",
      current_record: { title: { value: "Alpha" } },
      events: [
        {
          event_id: 1,
          event_type: "repeat_decision",
          field_name: "repeat_decision",
          old_value: null,
          new_value: "repeat",
          note: null,
          user_id: "alice",
          created_at: "2026-06-01T10:00:00Z",
          undone: false,
        },
      ],
    });

    const { container } = render(
      <MemoryRouter initialEntries={["/runs/run_1/records/rec_1/detail"]}>
        <AppSessionContext.Provider value={buildSessionContext()}>
          <Routes>
            <Route
              path="/runs/:runId/records/:recordId/detail"
              element={<RecordDetailPage headingRef={{ current: null }} />}
            />
          </Routes>
        </AppSessionContext.Provider>
      </MemoryRouter>,
    );

    expect(await screen.findByText(/Marked as repeat/i)).toBeTruthy();
    expect(screen.queryByText(/repeat_decision from/i)).toBeNull();
    expect(container.querySelector(".detail-two-col")).toBeTruthy();
  });

  it("ResultsPage hides filter pills and zero counts when a run is deleted/unknown (404)", async () => {
    vi.spyOn(apiClient, "getRunResults").mockRejectedValue(new ApiClientError(404, "Run not found"));

    render(
      <MemoryRouter initialEntries={["/runs/missing_run/results"]}>
        <AppSessionContext.Provider value={buildSessionContext()}>
          <Routes>
            <Route path="/runs/:runId/results" element={<ResultsPage headingRef={{ current: null }} />} />
          </Routes>
        </AppSessionContext.Provider>
      </MemoryRouter>,
    );

    expect(await screen.findByText(/may have been deleted/i)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Run history" }).getAttribute("href")).toBe("/runs");
    expect(screen.queryByRole("group", { name: "Status filter" })).toBeNull();
    expect(screen.queryByLabelText("Search")).toBeNull();
  });

  it("RunProgressPage hides Resume run on a finished run with 0 files_to_send", async () => {
    vi.spyOn(apiClient, "getRun").mockResolvedValue({
      run_id: "run_done",
      status: "finished",
      message: "Completed",
      files_total: 1,
      files_done: 1,
      files_to_send: 0,
      spend_usd: 0.02,
      spend_inr: 1.7,
      budget_usd: 1.0,
      budget_inr: 85,
      files: [{ file_id: "f1", name: "a.pdf", status: "done", extraction_status: "Ready" }],
    });
    vi.spyOn(apiClient, "getMonthlySpend").mockResolvedValue({
      month: "2026-06",
      spend_usd: 0.02,
      spend_inr: 1.7,
      limit_usd: null,
      limit_inr: null,
    });

    render(
      <MemoryRouter initialEntries={["/runs/run_done"]}>
        <AppSessionContext.Provider value={buildSessionContext()}>
          <Routes>
            <Route path="/runs/:runId" element={<RunProgressPage headingRef={{ current: null }} />} />
          </Routes>
        </AppSessionContext.Provider>
      </MemoryRouter>,
    );

    await waitFor(() => {
      expect(screen.getByText(/a\.pdf/)).toBeTruthy();
    });
    expect(screen.queryByRole("button", { name: "Resume run" })).toBeNull();
  });

  it("theme.css styles notice links with --accent-primary and defines two-col detail and single-row history actions", () => {
    const css = fs.readFileSync(path.resolve(import.meta.dirname, "../styles/theme.css"), "utf8");
    expect(css).toMatch(/\.state-notice a[\s\S]*color:\s*var\(--accent-primary\)/);
    expect(css).toContain(".detail-two-col");
    expect(css).toContain(".history-actions");
  });
});
