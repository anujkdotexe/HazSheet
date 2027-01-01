import type { ReactNode } from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { apiClient } from "../api/client";
import type { QualityResponse, ReviewRecord, RunResultsResponse } from "../api/types";
import { ErrorBoundary } from "../components/ErrorBoundary";
import { buildHighlightEntries, normalizeFractionRect, type RawPositionItem } from "../components/pageViewerGeometry";
import { MOCK_META } from "../mocks/meta";
import { HomePage } from "../pages/HomePage";
import { QualityPage } from "../pages/QualityPage";
import { RecordDetailPage } from "../pages/RecordDetailPage";
import { ResultsPage } from "../pages/ResultsPage";
import { ReviewQueuePage } from "../pages/ReviewQueuePage";
import { AppSessionContext, type AppSessionContextValue } from "../state/useAppSession";

function buildSessionContext(): AppSessionContextValue {
  return {
    session: { user_id: "alice" },
    sessionLoading: false,
    sessionNotice: null,
    publicSite: null,
    startVisit: async () => {},
    meta: MOCK_META,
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

function CrashOnce({ shouldThrow }: { shouldThrow: boolean }): ReactNode {
  if (shouldThrow) {
    throw new Error("Unexpected render crash");
  }
  return <div>Recovered page</div>;
}

function ChunkCrash({ shouldThrow }: { shouldThrow: boolean }): ReactNode {
  if (shouldThrow) {
    throw new TypeError("Failed to fetch dynamically imported module: https://127.0.0.1/assets/PageViewer-old.js");
  }
  return null;
}

describe("Error boundary, chunk fallback, and null/partial record safety", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("ErrorBoundary shows plain fallback with Reload and Home buttons and resets on navigation", () => {
    const onReload = vi.fn();
    const { rerender } = render(
      <MemoryRouter initialEntries={["/runs/r1/records/rec1"]}>
        <div>App Frame</div>
        <ErrorBoundary resetKey="/runs/r1/records/rec1" onReload={onReload}>
          <CrashOnce shouldThrow />
        </ErrorBoundary>
      </MemoryRouter>,
    );

    expect(screen.getByText("App Frame")).toBeTruthy();
    expect(screen.getByRole("alert").textContent).toContain("Something went wrong on this page.");
    const reloadBtn = screen.getByRole("button", { name: "Reload" });
    expect(screen.getByRole("link", { name: "Home" }).getAttribute("href")).toBe("/");

    fireEvent.click(reloadBtn);
    expect(onReload).toHaveBeenCalledTimes(1);

    rerender(
      <MemoryRouter initialEntries={["/"]}>
        <div>App Frame</div>
        <ErrorBoundary resetKey="/" onReload={onReload}>
          <CrashOnce shouldThrow={false} />
        </ErrorBoundary>
      </MemoryRouter>,
    );
    expect(screen.getByText("Recovered page")).toBeTruthy();
  });

  it("ErrorBoundary shows app updated message with Reload button on failed lazy chunk import", () => {
    const onReload = vi.fn();
    render(
      <MemoryRouter>
        <ErrorBoundary resetKey="/runs/r1/records/rec1" onReload={onReload}>
          <ChunkCrash shouldThrow />
        </ErrorBoundary>
      </MemoryRouter>,
    );

    expect(screen.getByRole("alert").textContent).toContain("The app was updated. Reload the page.");
    fireEvent.click(screen.getByRole("button", { name: "Reload" }));
    expect(onReload).toHaveBeenCalledTimes(1);
  });

  it("handles null/partial/failed records safely across RecordDetailPage, ReviewQueuePage, ResultsPage, HomePage, and QualityPage", async () => {
    const partialRecord: ReviewRecord = {
      record_id: "rec_partial",
      run_id: "run_partial",
      file_id: "",
      file_name: null as unknown as string,
      page_from: null as unknown as number,
      page_to: null as unknown as number,
      system_status: "UNKNOWN_STATUS",
      lifecycle: "new",
      flagged_checks: null as unknown as [],
      flagged_checks_note: "",
      original_record: {},
      current_record: {},
      is_repeat_candidate: false,
      repeat_decision: null,
      is_read_only: false,
      is_finished: false,
      version: 1,
      last_note: null,
      updated_by: null as unknown as string,
      updated_at: "2026-06-01T00:00:00Z",
      events: [],
    };

    vi.spyOn(apiClient, "getReviewRecord").mockResolvedValue(partialRecord);
    const { unmount: unmountDetail } = render(
      <MemoryRouter initialEntries={["/runs/run_partial/records/rec_partial/detail"]}>
        <AppSessionContext.Provider value={buildSessionContext()}>
          <Routes>
            <Route path="/runs/:runId/records/:recordId/detail" element={<RecordDetailPage />} />
          </Routes>
        </AppSessionContext.Provider>
      </MemoryRouter>,
    );
    expect(await screen.findByText("Untitled record")).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Open original file" })).toBeNull();
    unmountDetail();

    vi.spyOn(apiClient, "getReviewRecords").mockResolvedValue({ records: [partialRecord] });
    const { unmount: unmountQueue } = render(
      <MemoryRouter initialEntries={["/runs/run_partial/review"]}>
        <AppSessionContext.Provider value={buildSessionContext()}>
          <Routes>
            <Route path="/runs/:runId/review" element={<ReviewQueuePage headingRef={{ current: null }} />} />
          </Routes>
        </AppSessionContext.Provider>
      </MemoryRouter>,
    );
    expect(await screen.findByText("Review queue: 1 record left")).toBeTruthy();
    unmountQueue();

    const partialResults: RunResultsResponse = {
      run_id: "run_partial",
      total: 1,
      offset: 0,
      limit: 200,
      status_counts: {},
      lifecycle_counts: {},
      rows: [
        {
          record_id: "rec_partial",
          file_id: "",
          file_name: null as unknown as string,
          page_from: null as unknown as number,
          page_to: null as unknown as number,
          title: { value: "Solvent X" } as unknown as string,
          doc_type: null as unknown as string,
          supplier: ["Acme Corp"] as unknown as string,
          manufacturer: null as unknown as string,
          jurisdiction: null as unknown as string,
          language: null as unknown as string,
          system_status: "UNKNOWN_STATUS",
          lifecycle: "new",
          case_type: "normal",
          reason_count: 0,
          edited: false,
        },
      ],
    };
    vi.spyOn(apiClient, "getRunResults").mockResolvedValue(partialResults);
    const { unmount: unmountResults } = render(
      <MemoryRouter initialEntries={["/runs/run_partial/results"]}>
        <AppSessionContext.Provider value={buildSessionContext()}>
          <Routes>
            <Route path="/runs/:runId/results" element={<ResultsPage headingRef={{ current: null }} />} />
          </Routes>
        </AppSessionContext.Provider>
      </MemoryRouter>,
    );
    expect(await screen.findByText("File unavailable")).toBeTruthy();
    expect(screen.queryByText("[object Object]")).toBeNull();
    unmountResults();

    vi.spyOn(apiClient, "getHome").mockResolvedValue({
      waiting_for_review_count: 1,
      waiting_records: [
        {
          record_id: "rec_partial",
          run_id: "run_partial",
          file_id: "",
          title: null as unknown as string,
          file_name: null as unknown as string,
          page_from: null as unknown as number,
          page_to: null as unknown as number,
          lifecycle: "new",
          flagged_reasons: null as unknown as string[],
          updated_at: "2026-06-01T00:00:00Z",
        },
      ],
      failed_files_count: 0,
      failed_files: [],
      running_runs: [],
      recent_runs: [],
      monthly_spend: { month: "2026-06", spend_usd: 0, spend_inr: 0, limit_usd: null, limit_inr: null },
    });
    const { unmount: unmountHome } = render(
      <MemoryRouter initialEntries={["/"]}>
        <AppSessionContext.Provider value={buildSessionContext()}>
          <HomePage headingRef={{ current: null }} />
        </AppSessionContext.Provider>
      </MemoryRouter>,
    );
    expect(await screen.findByText("Untitled record")).toBeTruthy();
    unmountHome();

    vi.spyOn(apiClient, "getQuality").mockResolvedValue({
      period: "30d",
      total_records: 5,
      not_enough_data: false,
      min_records_for_summary: 5,
      edited_records_count: 1,
      approved_without_edit_count: 2,
      approved_with_edit_count: 1,
      sent_back_count: 0,
      status_counts: null as unknown as Record<string, number>,
      lifecycle_counts: null as unknown as Record<string, number>,
    } satisfies QualityResponse);
    render(
      <MemoryRouter initialEntries={["/quality"]}>
        <AppSessionContext.Provider value={buildSessionContext()}>
          <QualityPage headingRef={{ current: null }} />
        </AppSessionContext.Provider>
      </MemoryRouter>,
    );
    expect(await screen.findByText("Counts by status")).toBeTruthy();
  });

  it("pageViewerGeometry handles null/malformed rects and positions without crashing", () => {
    expect(normalizeFractionRect(null)).toBeNull();
    const malformed = [
      null,
      { field: null, page: 1, status: "found" },
      { field: "title", page: 1, status: "found", places: [{ value_rects: [null, [0.1, 0.1, 0.4, 0.2]] }] },
    ] as unknown as RawPositionItem[];

    const result = buildHighlightEntries(malformed, MOCK_META.fields, { title: "Sample" }, 2);
    expect(result.highlights).toHaveLength(1);
    expect(result.highlights[0]?.rects).toEqual([[0.1, 0.1, 0.4, 0.2]]);
  });
});
