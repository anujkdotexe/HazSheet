import fs from "node:fs";
import path from "node:path";
import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { apiClient } from "../api/client";
import type { MetaResponse, RunResultsResponse } from "../api/types";
import { MOCK_META } from "../mocks/meta";
import { ResultsPage } from "../pages/ResultsPage";
import { RunHistoryPage } from "../pages/RunHistoryPage";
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

describe("Broken layout fixes", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("theme.css prevents status badge wrapping, uses table-layout auto, compact history actions, and responsive PDF canvas", () => {
    const css = fs.readFileSync(path.resolve(import.meta.dirname, "../styles/theme.css"), "utf8");
    expect(css).toMatch(/\.status-pill\s*\{[^}]*white-space:\s*nowrap/);
    expect(css).toMatch(/\.data-table\s*\{[^}]*table-layout:\s*auto/);
    expect(css).toMatch(/\.table-col-nowrap\s*\{[^}]*white-space:\s*nowrap/);
    expect(css).toMatch(/\.table-col-actions\s*\{[^}]*white-space:\s*nowrap/);
    expect(css).toMatch(/\.history-actions\s*\{[^}]*flex-wrap:\s*nowrap/);
    expect(css).toMatch(/\.pdf-page-stack\s+canvas\s*\{[^}]*max-width:\s*100%/);
  });

  it("ResultsPage limits default columns to file, title, supplier, status, lifecycle, reasons, edited and applies nowrap to status/lifecycle", async () => {
    const fullMeta: MetaResponse = {
      ...MOCK_META,
      fields: [
        { key: "title", results_key: "title", label: "Title", kind: "object", editable: true, mandatory: true, main_column: true },
        { key: "suppliers", results_key: "supplier", label: "Supplier", kind: "object_list", editable: true, mandatory: true, main_column: true },
        { key: "manufacturer", results_key: "manufacturer", label: "Manufacturer", kind: "object", editable: true, mandatory: false, main_column: true },
        { key: "jurisdiction", results_key: "jurisdiction", label: "Jurisdiction", kind: "object", editable: true, mandatory: false, main_column: true },
        { key: "language", results_key: "language", label: "Language", kind: "object", editable: true, mandatory: false, main_column: true },
        { key: "doc_type", results_key: "doc_type", label: "Doc type", kind: "object", editable: true, mandatory: false, main_column: true },
      ],
    };

    const res: RunResultsResponse = {
      run_id: "r1",
      total: 1,
      offset: 0,
      limit: 200,
      status_counts: { "Mock Ready": 1 },
      lifecycle_counts: { "Mock Unreviewed": 1 },
      rows: [
        {
          record_id: "rec_1",
          file_id: "f1",
          file_name: "sample.pdf",
          page_from: 1,
          page_to: 2,
          title: "Acetone",
          supplier: "Acme",
          manufacturer: "Maker",
          jurisdiction: "US",
          language: "English",
          doc_type: "SDS",
          system_status: "Mock Ready",
          lifecycle: "Mock Unreviewed",
          case_type: "normal",
          reason_count: 0,
          edited: false,
        },
      ],
    };
    vi.spyOn(apiClient, "getRunResults").mockResolvedValue(res);

    render(
      <MemoryRouter initialEntries={["/runs/r1/results"]}>
        <AppSessionContext.Provider value={buildSessionContext(fullMeta)}>
          <Routes>
            <Route path="/runs/:runId/results" element={<ResultsPage headingRef={{ current: null }} />} />
          </Routes>
        </AppSessionContext.Provider>
      </MemoryRouter>,
    );

    expect(await screen.findByText("Acetone")).toBeTruthy();
    const headers = screen.getAllByRole("columnheader").map((th) => th.textContent);
    expect(headers).toEqual(["File & Pages", "Title", "Supplier", "Manufacturer", "Status", "Lifecycle", "Case type", "Review Reasons", "Edited"]);
    expect(headers).toContain("Manufacturer");
    expect(headers).not.toContain("Jurisdiction");
    expect(screen.getByRole("columnheader", { name: "Status" }).className).toContain("table-col-nowrap");
  });

  it("RunHistoryPage marks Actions column with table-col-actions and compact history-actions", async () => {
    vi.spyOn(apiClient, "listRuns").mockResolvedValue({
      runs: [
        {
          run_id: "run_20261218_100000_abc",
          batch_id: "b1",
          status: "finished",
          message: "",
          file_count: 3,
          spend_usd: 0.12,
          spend_inr: 10,
          budget_usd: 5,
          created_at: "2026-12-18T10:00:00Z",
          updated_at: "2026-12-18T10:05:00Z",
          model_name: "local",
        },
      ],
    });

    render(
      <MemoryRouter initialEntries={["/runs"]}>
        <AppSessionContext.Provider value={buildSessionContext()}>
          <RunHistoryPage headingRef={{ current: null }} />
        </AppSessionContext.Provider>
      </MemoryRouter>,
    );

    expect(await screen.findByRole("button", { name: "Delete" })).toBeTruthy();
    expect(screen.getByRole("columnheader", { name: "Actions" }).className).toContain("table-col-actions");
    expect(document.querySelector(".history-actions")).toBeTruthy();
  });

  it("PageViewer renders compact single-line notice when no positions are saved", () => {
    const src = fs.readFileSync(path.resolve(import.meta.dirname, "../components/PageViewer.tsx"), "utf8");
    expect(src).toContain('<p className="muted-note">No saved quote positions.</p>');
    expect(src).not.toContain('<EmptyState\n          title="No saved quote positions"');
  });
});
