import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AppFrame } from "../App";
import { apiClient } from "../api/client";
import type { SettingsResponse } from "../api/types";
import { Navigation } from "../components/Navigation";
import { MOCK_META } from "../mocks/meta";
import { DownloadsPage } from "../pages/DownloadsPage";
import { HelpPage } from "../pages/HelpPage";
import { NewRunPage } from "../pages/NewRunPage";
import { RunHistoryPage } from "../pages/RunHistoryPage";
import { SettingsPage } from "../pages/SettingsPage";
import { AppSessionProvider } from "../state/AppSessionContext";
import { AppSessionContext, type AppSessionContextValue } from "../state/useAppSession";
import { APP_SHORTCUTS } from "../utils/shortcuts";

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
  default_run_budget_usd: 1.5,
  monthly_limit_usd: 20,
  stored_monthly_limit_usd: 25,
  env_monthly_limit_usd: 20,
  capped_by_env: true,
  monthly_limit_note: "Capped by SDS_MONTHLY_LIMIT_USD in .env/environment.",
  available_profiles: [
    {
      profile: "gemini",
      model_name: "gemini-mock",
      configured: true,
      has_pricing: true,
      pricing_warning: null,
    },
    {
      profile: "custom",
      model_name: "custom-unpriced",
      configured: true,
      has_pricing: false,
      pricing_warning: "Model 'custom-unpriced' has no listed price; a per-run budget cannot be enforced.",
    },
    {
      profile: "local",
      model_name: null,
      configured: false,
      has_pricing: false,
      pricing_warning: null,
    },
  ],
  active_model_name: "gemini-mock",
  has_pricing: true,
  pricing_warning: null,
};

describe("Screens and polish", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("SettingsPage applies display changes immediately, saves profile/budgets, shows env cap & pricing warning, and requires confirm to delete data", async () => {
    const setTheme = vi.fn();
    const setTextSize = vi.fn();
    vi.spyOn(apiClient, "getSettings").mockResolvedValue(DEFAULT_SETTINGS);
    const updateSpy = vi.spyOn(apiClient, "updateSettings").mockResolvedValue({
      ...DEFAULT_SETTINGS,
      display: { text_size: "small", theme: "dark", high_contrast: false },
      model_profile: "custom",
      pricing_warning: "Model 'custom-unpriced' has no listed price; a per-run budget cannot be enforced.",
      default_run_budget_usd: 3.25,
    });
    const deleteSpy = vi.spyOn(apiClient, "deleteAllData").mockResolvedValue({
      deleted_runs: 2,
      monthly_ledger_preserved: true,
    });

    const ctx = buildSessionContext({ setTheme, setTextSize });

    render(
      <MemoryRouter initialEntries={["/settings"]}>
        <AppSessionContext.Provider value={ctx}>
          <SettingsPage />
        </AppSessionContext.Provider>
      </MemoryRouter>,
    );

    expect(await screen.findByRole("heading", { name: "Settings" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Model" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Spending limits" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Stored data" })).toBeTruthy();
    expect(screen.queryByText(/Manage your display preferences/i)).toBeNull();
    expect(screen.getByText(/Capped by SDS_MONTHLY_LIMIT_USD/i)).toBeTruthy();
    expect(screen.queryByText(/sk-|AIza|SECRET/i)).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Dark" }));
    expect(setTheme).toHaveBeenCalledWith("dark");
    expect(screen.queryByRole("button", { name: "125%" })).toBeNull();
    expect(screen.queryByRole("button", { name: "150%" })).toBeNull();

    fireEvent.change(screen.getByLabelText("Model profile"), { target: { value: "custom" } });
    expect(await screen.findByText(/has no listed price/i)).toBeTruthy();

    fireEvent.change(screen.getByLabelText("Default run limit (USD)"), { target: { value: "3.25" } });
    fireEvent.click(screen.getByRole("button", { name: "Save settings" }));

    await waitFor(() => {
      expect(updateSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          model_profile: "custom",
          default_run_budget_usd: 3.25,
        }),
      );
    });

    fireEvent.click(screen.getByRole("button", { name: "Delete data" }));
    const confirmBtn = screen.getByRole("button", { name: "Yes, delete all data" }) as HTMLButtonElement;
    expect(confirmBtn.disabled).toBe(true);

    fireEvent.change(screen.getByLabelText(/Type DELETE to confirm/i), { target: { value: "DELETE" } });
    expect(confirmBtn.disabled).toBe(false);
    fireEvent.click(confirmBtn);

    await waitFor(() => {
      expect(deleteSpy).toHaveBeenCalledWith(true);
    });
    expect(await screen.findByText("Deleted 2 runs. The monthly spend record was kept.")).toBeTruthy();
  });

  it("HelpPage renders meta statuses, lifecycles, reasons, first-use guide, and matches the shared keyboard shortcut table", () => {
    const ctx = buildSessionContext();
    render(
      <MemoryRouter initialEntries={["/help"]}>
        <AppSessionContext.Provider value={ctx}>
          <HelpPage />
        </AppSessionContext.Provider>
      </MemoryRouter>,
    );

    expect(screen.getByRole("heading", { name: "Help" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Getting started" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Statuses" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Lifecycle" })).toBeTruthy();
    expect(screen.getByText(/Excel or ZIP/i)).toBeTruthy();
    expect(screen.queryByText(/Excel or JSON/i)).toBeNull();

    for (const st of MOCK_META.system_statuses) {
      expect(screen.getByText(st.value)).toBeTruthy();
    }
    for (const lc of MOCK_META.lifecycle_values) {
      expect(screen.getByText(lc)).toBeTruthy();
    }
    for (const reason of MOCK_META.reasons) {
      expect(screen.getByText(reason.label)).toBeTruthy();
    }
    for (const shortcut of APP_SHORTCUTS) {
      expect(screen.getByText(shortcut.action)).toBeTruthy();
    }
  });

  it("Navigation includes Settings and Help links and a collapsible menu toggle for narrow viewports", () => {
    render(
      <MemoryRouter initialEntries={["/"]}>
        <Navigation
          items={[
            { to: "/", label: "Home" },
            { to: "/settings", label: "Settings" },
            { to: "/help", label: "Help" },
          ]}
        />
      </MemoryRouter>,
    );

    const toggle = screen.getByRole("button", { name: /Menu/i });
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    expect(screen.getByRole("link", { name: "Settings" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "Help" })).toBeTruthy();
  });

  it("RunHistoryPage displays status label from meta.run_statuses, formatted date/time, secondary run_id, and plurals", async () => {
    vi.spyOn(apiClient, "listRuns").mockResolvedValue({
      runs: [
        {
          run_id: "run_mock_01",
          batch_id: "batch_mock_01",
          created_at: "2026-06-01T14:30:00Z",
          updated_at: "2026-06-01T14:35:00Z",
          status: "finished",
          message: "Completed",
          model_name: "gemini-mock",
          file_count: 1,
          spend_usd: 0.12,
          spend_inr: 10,
          budget_usd: 1.0,
        },
      ],
    });

    const ctx = buildSessionContext();
    render(
      <MemoryRouter initialEntries={["/runs"]}>
        <AppSessionContext.Provider value={ctx}>
          <RunHistoryPage />
        </AppSessionContext.Provider>
      </MemoryRouter>,
    );

    expect(await screen.findByText("Mock Finished", { selector: "span" })).toBeTruthy();
    expect(screen.getByText("run_mock_01")).toBeTruthy();
    expect(screen.getByText("1 file")).toBeTruthy();
  });

  it("NewRunPage right-aligns Action column and shows Ready in green when precheck is ok", async () => {
    vi.spyOn(apiClient, "getMonthlySpend").mockResolvedValue({
      month: "2026-06",
      spend_usd: 0,
      spend_inr: 0,
      limit_usd: null,
      limit_inr: null,
    });
    vi.spyOn(apiClient, "getBatch").mockResolvedValue({
      batch_id: "batch_1",
      created_at: "2026-06-01T10:00:00Z",
      file_count: 1,
      files: [{ file_id: "f1", name: "sample.pdf", size_bytes: 1024, sha256: "abc" }],
    });
    vi.spyOn(apiClient, "precheckBatch").mockResolvedValue({
      batch_id: "batch_1",
      file_count: 1,
      files_to_run: 1,
      files: [
        {
          file_id: "f1",
          name: "sample.pdf",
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

    const ctx = buildSessionContext({ draftRun: { batchId: "batch_1", budgetInput: "" } });
    render(
      <MemoryRouter initialEntries={["/runs/new"]}>
        <AppSessionContext.Provider value={ctx}>
          <NewRunPage headingRef={{ current: null }} />
        </AppSessionContext.Provider>
      </MemoryRouter>,
    );

    const readyCell = await screen.findByText("Ready", { selector: "span.notice-ready" });
    expect(readyCell).toBeTruthy();
    expect(screen.getByText("about $0.01 (₹1)")).toBeTruthy();
    const actionHeader = screen.getByRole("columnheader", { name: "Action" });
    expect(actionHeader.className).toContain("table-col-right");
  });

  it("App announces finished active runs in a non-focus-stealing live status notice", async () => {
    vi.useFakeTimers();
    try {
      vi.spyOn(apiClient, "getSession").mockResolvedValue({ user_id: "alice" });
      vi.spyOn(apiClient, "getMeta").mockResolvedValue(MOCK_META);
      vi.spyOn(apiClient, "getSettings").mockResolvedValue(DEFAULT_SETTINGS);

      const listRunsSpy = vi
        .spyOn(apiClient, "listRuns")
        .mockResolvedValueOnce({
          runs: [
            {
              run_id: "run_active_1",
              batch_id: "batch_1",
              created_at: "2026-06-01T14:30:00Z",
              updated_at: "2026-06-01T14:30:00Z",
              status: "running",
              message: "Running",
              model_name: "gemini-mock",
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
              run_id: "run_active_1",
              batch_id: "batch_1",
              created_at: "2026-06-01T14:30:00Z",
              updated_at: "2026-06-01T14:31:00Z",
              status: "finished",
              message: "Finished",
              model_name: "gemini-mock",
              file_count: 1,
              spend_usd: 0.05,
              spend_inr: 4,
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
      await act(async () => {
        await vi.advanceTimersByTimeAsync(5200);
      });

      expect(listRunsSpy).toHaveBeenCalled();
      expect(screen.getByRole("status").textContent).toContain("run_active_1");
      expect(document.documentElement.getAttribute("data-text-size")).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it("DownloadsPage hides empty run selector and disabled buttons when there are no runs, and shows New run guidance", async () => {
    vi.spyOn(apiClient, "listRuns").mockResolvedValue({ runs: [] });
    vi.spyOn(apiClient, "listExports").mockResolvedValue({ exports: [] });

    render(
      <MemoryRouter initialEntries={["/downloads"]}>
        <AppSessionContext.Provider value={buildSessionContext()}>
          <DownloadsPage headingRef={{ current: null }} />
        </AppSessionContext.Provider>
      </MemoryRouter>,
    );

    expect(await screen.findByText(/Start a run first/i)).toBeTruthy();
    expect(screen.getByRole("link", { name: "New run" }).getAttribute("href")).toBe("/runs/new");
    expect(screen.queryByLabelText("Run")).toBeNull();
    expect(screen.queryByRole("button", { name: "Download Excel" })).toBeNull();
    expect(screen.queryByText(/Generate an export above/i)).toBeNull();
  });
});
