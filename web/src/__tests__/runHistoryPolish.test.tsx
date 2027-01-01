import fs from "node:fs";
import path from "node:path";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { apiClient } from "../api/client";
import type { ReviewRecord } from "../api/types";
import { MOCK_META } from "../mocks/meta";
import { ReviewRecordPage } from "../pages/ReviewRecordPage";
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

describe("O1/O2 polish and 800px Run history", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("theme.css keeps compact history-actions in one row and gives PDF viewer quiet margin and soft highlights (O2)", () => {
    const css = fs.readFileSync(path.resolve(import.meta.dirname, "../styles/theme.css"), "utf8");
    expect(css).toMatch(/\.history-actions\s*\{[^}]*flex-wrap:\s*nowrap/);
    expect(css).toMatch(/\.pdf-canvas-area\s*\{[^}]*padding:\s*0\.5rem/);
    expect(css).toMatch(/\.pdf-canvas-area\s*\{[^}]*background-color:\s*var\(--bg-surface-low\)/);
    expect(css).toMatch(/\.highlight-rect\s*\{[^}]*fill-opacity:\s*0\.24/);
    expect(css).toMatch(/\.panel-card\s*\{[^}]*box-shadow:\s*var\(--shadow-sm\)/);
  });

  it("ReviewFieldCard hides monospace page and internal quote/asWritten/original details until the row is clicked (O1)", async () => {
    const rec: ReviewRecord = {
      record_id: "rec1",
      run_id: "r1",
      file_id: "",
      file_name: "doc.pdf",
      page_from: 1,
      page_to: 1,
      system_status: "Mock Check Needed",
      lifecycle: "Mock Unreviewed",
      flagged_checks: [{ check: "mock_check", field: "mock_title", reason: "Check title", page: 1 }],
      flagged_checks_note: "",
      original_record: { mock_title: { value: "Old Acetone", page: 1 } },
      current_record: {
        mock_title: {
          value: "Acetone",
          as_written: "ACETONE PURE",
          quote: "Product name: ACETONE PURE",
          basis: "explicit",
          page: 2,
        },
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
        <AppSessionContext.Provider value={buildSessionContext()}>
          <Routes>
            <Route path="/runs/:runId/records/:recordId" element={<ReviewRecordPage headingRef={{ current: null }} />} />
          </Routes>
        </AppSessionContext.Provider>
      </MemoryRouter>,
    );

    expect((await screen.findAllByText("Acetone")).length).toBeGreaterThanOrEqual(1);
        expect(screen.queryByText("p. 2")).toBeNull();
    expect(screen.queryByText(/As written:/)).toBeNull();
    expect(screen.queryByText(/Quote:/)).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Mock Product Name" }));
    expect(screen.getByText("p. 2")).toBeTruthy();
    expect(screen.getByText(/As written: ACETONE PURE/)).toBeTruthy();
    expect(screen.getByText(/Quote: Product name: ACETONE PURE/)).toBeTruthy();
    expect(screen.getByText("Check title")).toBeTruthy();
  });
});
