import fs from "node:fs";
import path from "node:path";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AppFrame } from "../App";
import { ApiClientError, apiClient } from "../api/client";
import type { SettingsResponse } from "../api/types";
import { MOCK_META } from "../mocks/meta";
import { NewRunPage } from "../pages/NewRunPage";
import { RecordDetailPage } from "../pages/RecordDetailPage";
import { ResultsPage } from "../pages/ResultsPage";
import { RunProgressPage } from "../pages/RunProgressPage";
import { AppSessionProvider } from "../state/AppSessionContext";
import { AppSessionContext, type AppSessionContextValue } from "../state/useAppSession";

function buildSessionContext(overrides: Partial<AppSessionContextValue> = {}): AppSessionContextValue {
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
    ...overrides,
  };
}

const DEFAULT_SETTINGS: SettingsResponse = {
  display: { text_size: "small", theme: "light", high_contrast: false },
  model_profile: "gemini",
  default_profile: "gemini",
  default_run_budget_usd: null,
  monthly_limit_usd: null,
  stored_monthly_limit_usd: null,
  env_monthly_limit_usd: null,
  capped_by_env: false,
  monthly_limit_note: null,
  available_profiles: [],
  active_model_name: null,
  has_pricing: false,
  pricing_warning: null,
};

describe("Audit fixes", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("NewRunPage restores staged batch from URL ?batch=... after reload without browser storage", async () => {
    vi.spyOn(apiClient, "getMonthlySpend").mockResolvedValue({
      month: "2026-06",
      spend_usd: 0,
      spend_inr: 0,
      limit_usd: null,
      limit_inr: null,
    });
    vi.spyOn(apiClient, "getBatch").mockResolvedValue({
      batch_id: "batch_reload_1",
      created_at: "2026-06-01T10:00:00Z",
      file_count: 1,
      total_bytes: 1024,
      has_list: false,
    });
    vi.spyOn(apiClient, "precheckBatch").mockResolvedValue({
      batch_id: "batch_reload_1",
      file_count: 1,
      files_to_run: 1,
      files: [
        {
          file_id: "f1",
          name: "restored.pdf",
          size_bytes: 1024,
          pages: 2,
          over_page_limit: false,
          password_protected: false,
          damaged: false,
          scan_pages: 0,
          doubtful_pages: 0,
          text_pages: 2,
          listed_twice: false,
          duplicate_name: false,
          duplicate_content: false,
          will_run: true,
          reason: null,
        },
      ],
      estimate: {
        rough: true,
        files_to_run: 1,
        estimated_input_tokens: 500,
        estimated_output_tokens: 200,
        model: "gemini-mock",
        currency: "USD",
        cost_status: "estimated",
        cost_usd: 0.01,
        cost_inr: 0.85,
        estimated_seconds: 5,
        note: "Rough estimate.",
      },
      list_summary: null,
    });

    const setDraftRun = vi.fn();
    render(
      <MemoryRouter initialEntries={["/runs/new?batch=batch_reload_1"]}>
        <AppSessionContext.Provider value={buildSessionContext({ setDraftRun })}>
          <NewRunPage headingRef={{ current: null }} />
        </AppSessionContext.Provider>
      </MemoryRouter>,
    );

    expect(await screen.findByText("restored.pdf")).toBeTruthy();
    expect(window.localStorage.length).toBe(0);
    expect(window.sessionStorage.length).toBe(0);
  });

  it("AppFrame announces failed/stopped runs once, ignores old finished runs on initial load, and stops polling on sign out", async () => {
    vi.useFakeTimers();
    try {
      vi.spyOn(apiClient, "getSession").mockResolvedValue({ user_id: "alice" });
      vi.spyOn(apiClient, "getMeta").mockResolvedValue(MOCK_META);
      vi.spyOn(apiClient, "getSettings").mockResolvedValue(DEFAULT_SETTINGS);
      vi.spyOn(apiClient, "signOut").mockResolvedValue({ signed_out: true });

      const listRunsSpy = vi
        .spyOn(apiClient, "listRuns")
        .mockResolvedValueOnce({
          runs: [
            {
              run_id: "run_old_finished",
              batch_id: "b0",
              created_at: "2026-06-01T10:00:00Z",
              updated_at: "2026-06-01T10:05:00Z",
              status: "finished",
              message: "Done",
              model_name: "m",
              file_count: 1,
              spend_usd: 0,
              spend_inr: 0,
              budget_usd: null,
            },
            {
              run_id: "run_fail_1",
              batch_id: "b1",
              created_at: "2026-06-01T14:30:00Z",
              updated_at: "2026-06-01T14:30:00Z",
              status: "running",
              message: "Running",
              model_name: "m",
              file_count: 1,
              spend_usd: 0,
              spend_inr: 0,
              budget_usd: null,
            },
          ],
        })
        .mockResolvedValueOnce({
          runs: [
            {
              run_id: "run_old_finished",
              batch_id: "b0",
              created_at: "2026-06-01T10:00:00Z",
              updated_at: "2026-06-01T10:05:00Z",
              status: "finished",
              message: "Done",
              model_name: "m",
              file_count: 1,
              spend_usd: 0,
              spend_inr: 0,
              budget_usd: null,
            },
            {
              run_id: "run_fail_1",
              batch_id: "b1",
              created_at: "2026-06-01T14:30:00Z",
              updated_at: "2026-06-01T14:31:00Z",
              status: "failed",
              message: "Failed",
              model_name: "m",
              file_count: 1,
              spend_usd: 0,
              spend_inr: 0,
              budget_usd: null,
            },
          ],
        });

      render(
        <MemoryRouter initialEntries={["/help"]}>
          <AppSessionProvider>
            <Routes>
              <Route path="*" element={<AppFrame />} />
            </Routes>
          </AppSessionProvider>
        </MemoryRouter>,
      );

      await act(async () => {
        await vi.advanceTimersByTimeAsync(100);
      });
      // Old finished run must NOT trigger notice on load.
      expect(screen.queryByRole("status")).toBeNull();

      await act(async () => {
        await vi.advanceTimersByTimeAsync(5200);
      });
      const status = screen.getByRole("status");
      expect(status.textContent).toContain("run_fail_1");
      expect(status.textContent?.toLowerCase()).toContain("failed");

      // Sign out stops polling and clears the notice.
      await act(async () => {
        fireEvent.click(screen.getByRole("button", { name: "Sign out" }));
      });
      const callsAfterSignOut = listRunsSpy.mock.calls.length;
      await act(async () => {
        await vi.advanceTimersByTimeAsync(10500);
      });
      expect(listRunsSpy.mock.calls.length).toBe(callsAfterSignOut);
    } finally {
      vi.useRealTimers();
    }
  });

  it("RunProgressPage, ResultsPage, and RecordDetailPage show clear deleted-run guidance with Run history link on 404", async () => {
    vi.spyOn(apiClient, "getRun").mockRejectedValue(new ApiClientError(404, "Run not found"));
    vi.spyOn(apiClient, "getRunResults").mockRejectedValue(new ApiClientError(404, "Run not found"));
    vi.spyOn(apiClient, "getReviewRecord").mockRejectedValue(new ApiClientError(404, "Record not found"));

    const ctx = buildSessionContext();
    render(
      <MemoryRouter initialEntries={["/runs/deleted_run"]}>
        <AppSessionContext.Provider value={ctx}>
          <Routes>
            <Route path="/runs/:runId" element={<RunProgressPage headingRef={{ current: null }} />} />
          </Routes>
        </AppSessionContext.Provider>
      </MemoryRouter>,
    );
    expect(await screen.findByText(/may have been deleted/i)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Run history" }).getAttribute("href")).toBe("/runs");

    render(
      <MemoryRouter initialEntries={["/runs/deleted_run/results"]}>
        <AppSessionContext.Provider value={ctx}>
          <Routes>
            <Route path="/runs/:runId/results" element={<ResultsPage headingRef={{ current: null }} />} />
          </Routes>
        </AppSessionContext.Provider>
      </MemoryRouter>,
    );
    await waitFor(() => {
      expect(screen.getAllByText(/may have been deleted/i).length).toBeGreaterThanOrEqual(2);
    });

    render(
      <MemoryRouter initialEntries={["/runs/deleted_run/records/rec_deleted/detail"]}>
        <AppSessionContext.Provider value={ctx}>
          <Routes>
            <Route
              path="/runs/:runId/records/:recordId/detail"
              element={<RecordDetailPage headingRef={{ current: null }} />}
            />
          </Routes>
        </AppSessionContext.Provider>
      </MemoryRouter>,
    );
    await waitFor(() => {
      expect(screen.getAllByText(/may have been deleted/i).length).toBeGreaterThanOrEqual(3);
    });
  });

  it("theme.css avoids fixed table-row height and allows dialog scroll/wrap at 150% text", () => {
    const css = fs.readFileSync(path.resolve(import.meta.dirname, "../styles/theme.css"), "utf8");
    expect(css).not.toMatch(/\.table-row\s*\{[^}]*(?<!-)height\s*:\s*44px/);
    expect(css).toMatch(/\.dialog-panel\s*\{[^}]*overflow-y\s*:\s*auto/);
    expect(css).toMatch(/\.dialog-actions\s*\{[^}]*flex-wrap\s*:\s*wrap/);
  });
});
