import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { apiClient } from "../api/client";
import type { MetaResponse, QualityResponse } from "../api/types";
import {
  EstimatePanel,
  ReviewDecisionToolbar,
  ReviewFieldCard,
  UploadDropZone,
} from "../components";
import { MOCK_META } from "../mocks/meta";
import { HelpPage } from "../pages/HelpPage";
import { NewRunPage } from "../pages/NewRunPage";
import { QualityPage } from "../pages/QualityPage";
import { SignInPage } from "../pages/SignInPage";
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

describe("C-items and R5 component splits", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("exports R5 split components (UploadDropZone, EstimatePanel, ReviewDecisionToolbar, ReviewFieldCard)", () => {
    expect(UploadDropZone).toBeTypeOf("function");
    expect(EstimatePanel).toBeTypeOf("function");
    expect(ReviewDecisionToolbar).toBeTypeOf("function");
    expect(ReviewFieldCard).toBeTypeOf("function");
  });

  it("SignInPage displays a concise description of the app", () => {
    render(
      <MemoryRouter>
        <AppSessionContext.Provider value={buildSessionContext()}>
          <SignInPage headingRef={{ current: null }} />
        </AppSessionContext.Provider>
      </MemoryRouter>,
    );
    expect(screen.getByText(/Extract, review, and export safety data sheets/i)).toBeTruthy();
  });

  it("NewRunPage renders compact empty EstimatePanel and visible File list hint before upload", async () => {
    vi.spyOn(apiClient, "getMonthlySpend").mockResolvedValue({
      month: "2026-12",
      spend_usd: 0,
      spend_inr: 0,
      limit_usd: null,
      limit_inr: null,
    });

    render(
      <MemoryRouter>
        <AppSessionContext.Provider value={buildSessionContext()}>
          <NewRunPage headingRef={{ current: null }} />
        </AppSessionContext.Provider>
      </MemoryRouter>,
    );

    expect(await screen.findByText(/Upload PDFs or a ZIP archive to calculate pages, time, and cost/i)).toBeTruthy();
    expect(screen.getByRole("heading", { name: /File list \(0\)/i })).toBeTruthy();
    expect(screen.queryByText("Default")).toBeNull();
  });

  it("QualityPage hides zero rows and renders share percentages and bars", async () => {
    vi.spyOn(apiClient, "getQuality").mockResolvedValue({
      period: "all",
      total_records: 10,
      not_enough_data: false,
      min_records_for_summary: 5,
      edited_records_count: 2,
      approved_without_edit_count: 5,
      approved_with_edit_count: 2,
      sent_back_count: 1,
      status_counts: { "Mock Ready": 7, "Mock Check Needed": 3, Failed: 0 },
      lifecycle_counts: { "Mock Unreviewed": 10, "Mock Approved": 0 },
    } satisfies QualityResponse);

    render(
      <MemoryRouter>
        <AppSessionContext.Provider value={buildSessionContext()}>
          <QualityPage headingRef={{ current: null }} />
        </AppSessionContext.Provider>
      </MemoryRouter>,
    );

    expect(await screen.findByText("70%")).toBeTruthy();
    expect(screen.getByText("30%")).toBeTruthy();
    expect(screen.getByText("100%")).toBeTruthy();
    expect(screen.queryByText("Failed")).toBeNull();
    expect(screen.queryByText("Mock Approved")).toBeNull();
  });

  it("HelpPage groups review reasons by whether approval needs a note and filters by search", () => {
    const meta: MetaResponse = {
      ...MOCK_META,
      reasons: [
        { check: "c1", label: "Missing product title", mandatory: true },
        { check: "c2", label: "Weak supplier quote", mandatory: false },
      ],
    };

    render(
      <MemoryRouter>
        <AppSessionContext.Provider value={buildSessionContext(meta)}>
          <HelpPage />
        </AppSessionContext.Provider>
      </MemoryRouter>,
    );

    expect(screen.getByText("Approval needs a note (1)")).toBeTruthy();
    expect(screen.getByText("Check this (1)")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Search reasons"), { target: { value: "Missing" } });
    expect(screen.getByText("Approval needs a note (1)")).toBeTruthy();
    expect(screen.getByText("Check this (0)")).toBeTruthy();
  });
});
