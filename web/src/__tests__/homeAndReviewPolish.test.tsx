import fs from "node:fs";
import path from "node:path";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { apiClient, ApiClientError } from "../api/client";
import type { MetaResponse, ReviewRecord } from "../api/types";
import { MOCK_META } from "../mocks/meta";
import { HomePage } from "../pages/HomePage";
import { ReviewRecordPage } from "../pages/ReviewRecordPage";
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

/** Select the title row and return its pencil. */
const titleEdit = () => {
  const select = screen.getByRole("button", { name: "Mock Product Name" });
  fireEvent.click(select);
  return within(select.closest("article") as HTMLElement).getByRole("button", { name: "Edit Mock Product Name" });
};

describe("Home overview and Review record Stitch-plus polish", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("theme.css uses thin soft scrollbar in pdf-canvas-area, two-column Home that stacks when narrow, and single-row review-title-row above 1100px", () => {
    const css = fs.readFileSync(path.resolve(import.meta.dirname, "../styles/theme.css"), "utf8");
    expect(css).toMatch(/\.pdf-canvas-area\s*\{[^}]*scrollbar-width:\s*thin/);
    expect(css).toMatch(/\.home-split\s*\{[^}]*grid-template-columns:\s*minmax\(0, 2fr\) minmax\(0, 1fr\)/);
    expect(css).toMatch(/@media\s*\(max-width:\s*1100px\)\s*\{\s*\.home-split\s*\{[^}]*grid-template-columns:\s*minmax\(0, 1fr\)/);
    expect(css).toMatch(/\.stat-tile-grid\s*\{[^}]*width:\s*100%/);
    expect(css).toMatch(/\.review-title-row\s*>\s*:last-child\s*\{[^}]*margin-left:\s*auto/);
    expect(css).toMatch(/@media\s*\(max-width:\s*1100px\)\s*\{\s*\.review-title-row\s*\{[^}]*flex-wrap:\s*wrap/);
  });

  it("HomePage hides empty/zero tiles (no active run, 0 failed files, null spend) and keeps Start reviewing primary", async () => {
    vi.spyOn(apiClient, "getHome").mockResolvedValue({
      waiting_for_review_count: 2,
      waiting_records: [
        {
          record_id: "rec1",
          run_id: "run_1",
          file_id: "f1",
          title: "Acetone",
          file_name: "a.pdf",
          page_from: 1,
          page_to: 1,
          lifecycle: "Mock Unreviewed",
          flagged_reasons: ["Check"],
          updated_at: "2026-12-18T10:00:00Z",
        },
      ],
      failed_files_count: 0,
      failed_files: [],
      running_runs: [],
      recent_runs: [],
      monthly_spend: {
        month: "2026-12",
        spend_usd: null as unknown as number,
        spend_inr: null as unknown as number,
        limit_usd: null,
        limit_inr: null,
      },
    });

    render(
      <MemoryRouter initialEntries={["/"]}>
        <AppSessionContext.Provider value={buildSessionContext()}>
          <HomePage headingRef={{ current: null }} />
        </AppSessionContext.Provider>
      </MemoryRouter>,
    );

    const startReviewLink = await screen.findByRole("link", { name: /Start reviewing \(2\)/i });
    expect(startReviewLink.className).toContain("btn-primary");
    expect(screen.getByText("Records waiting")).toBeTruthy();
    expect(screen.queryByText("Active run")).toBeNull();
    expect(screen.queryByText("Failed files", { selector: ".stat-tile-label" })).toBeNull();
    expect(screen.queryByText("Spend against limit")).toBeNull();
  });

  it("ReviewRecordPage omits Accept on flagged cards, puts More/Send back/Approve/Prev/Next in title row, supports inline Edit Save/Cancel, normal-font filename, and keeps mandatory note check", async () => {
    const meta: MetaResponse = {
      ...MOCK_META,
      reasons: [{ check: "mand_check", label: "Mandatory check", mandatory: true }],
      lifecycle_roles: { approve: "Approved", send_back: "Sent back", non_sds: "Not an SDS", unresolved: "Left unresolved" },
    };

    const rec: ReviewRecord = {
      record_id: "rec1",
      run_id: "r1",
      file_id: "",
      file_name: "safety_sheet.pdf",
      page_from: 1,
      page_to: 2,
      system_status: "Mock Check Needed",
      lifecycle: "Mock Unreviewed",
      allowed_transitions: ["Approved", "Sent back"],
      flagged_checks: [{ check: "mand_check", field: "mock_title", reason: "Mandatory check", page: 1 }],
      flagged_checks_note: "",
      original_record: {},
      current_record: { mock_title: { value: "Acetone", page: 1 } },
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
      page_to: 2,
      positions: [],
    });
    const editSpy = vi.spyOn(apiClient, "editRecord").mockResolvedValue({
      ...rec,
      version: 2,
      current_record: { mock_title: { value: "Acetone", page: 1 } },
    });
    vi.spyOn(apiClient, "transitionLifecycle").mockRejectedValue(
      new ApiClientError(422, "A note is required for a mandatory reason."),
    );

    render(
      <MemoryRouter initialEntries={["/runs/r1/records/rec1"]}>
        <AppSessionContext.Provider value={buildSessionContext(meta)}>
          <Routes>
            <Route path="/runs/:runId/records/:recordId" element={<ReviewRecordPage headingRef={{ current: null }} />} />
          </Routes>
        </AppSessionContext.Provider>
      </MemoryRouter>,
    );

    expect(await screen.findByText("pp. 1-2")).toBeTruthy();
    expect(screen.queryByText("safety_sheet.pdf")).toBeNull(); // the PDF pane has no file-name line
    expect(screen.queryByRole("button", { name: "Accept" })).toBeNull();

    const titleRow = document.querySelector(".review-title-row");
    expect(titleRow).toBeTruthy();
    expect(titleRow?.contains(screen.getByRole("button", { name: "More" }))).toBe(true);
    expect(titleRow?.contains(screen.getByRole("button", { name: "Send back" }))).toBe(true);
    expect(titleRow?.contains(screen.getByRole("button", { name: "Approve" }))).toBe(true);
    expect(titleRow?.contains(screen.getByRole("button", { name: "Prev" }))).toBe(true);
    expect(titleRow?.contains(screen.getByRole("button", { name: "Next" }))).toBe(true);

    // Inline Edit -> Cancel does not call editRecord; Save calls editRecord
    fireEvent.click(titleEdit());
    const input = screen.getByLabelText("Edit Mock Product Name");
    fireEvent.change(input, { target: { value: "Acetone Lab" } });
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(editSpy).toHaveBeenCalledTimes(0);

    fireEvent.click(titleEdit());
    fireEvent.change(screen.getByLabelText("Edit Mock Product Name"), { target: { value: "Acetone Lab" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(editSpy).toHaveBeenCalledWith("rec1", { field: "mock_title", value: "Acetone Lab", version: 1 });
    });

    // Mandatory note rule still enforced via existing lifecycle dialog path
    fireEvent.click(screen.getByRole("button", { name: "Send back" }));
    const dlg = screen.getByRole("dialog");
    fireEvent.click(dlg.querySelector(".btn-primary") as HTMLElement);
    expect(await screen.findByText(/A note is required for a mandatory reason\./)).toBeTruthy();
  });

  it("ignores repeat/bare 'a'/editing/dialog, approves once with Shift+A, and opens note dialog on code='note_required'", async () => {
    const meta = {
      ...MOCK_META,
      lifecycle_roles: { approve: "Mock Approved", send_back: "Mock Sent back", not_an_sds: "Mock Not an SDS", leave_unresolved: "Mock Left unresolved", exported: "Mock Exported" },
    };
    const rec = {
      record_id: "rec2",
      run_id: "r1",
      file_id: "f1",
      file_name: "doc.pdf",
      page_from: 1,
      page_to: 1,
      system_status: "Mock Ready",
      lifecycle: "Mock Unreviewed",
      is_read_only: false,
      allowed_transitions: ["Mock Approved", "Mock Sent back"],
      version: 1,
      original_record: { mock_title: { value: "Acetone", quote: "Acetone", page: 1 } },
      current_record: { mock_title: { value: "Acetone", quote: "Acetone", page: 1 } },
      flagged_checks: [],
      flagged_checks_note: "",
      last_note: null,
      updated_by: "owner",
      updated_at: "2026-12-16T00:00:00Z",
    };

    vi.spyOn(apiClient, "getReviewRecord").mockResolvedValue(rec as never);
    vi.spyOn(apiClient, "getFilePages").mockResolvedValue({ run_id: "r1", file_id: "f1", file_name: "doc.pdf", page_count: 1, pages: [{ page: 1, width: 612, height: 792, kind: "text" }] });
    vi.spyOn(apiClient, "getRecordPositions").mockResolvedValue({ record_id: "rec2", run_id: "r1", file_id: "f1", page_from: 1, page_to: 1, positions: [] });
    const lifecycleSpy = vi
      .spyOn(apiClient, "transitionLifecycle")
      .mockRejectedValueOnce(new ApiClientError(400, "Mandatory check blocked.", "note_required"))
      .mockRejectedValueOnce(new ApiClientError(400, "Contains word note without code."))
      .mockResolvedValue({ ...rec, lifecycle: "Mock Approved", version: 2 } as never);

    render(
      <MemoryRouter initialEntries={["/runs/r1/records/rec2"]}>
        <AppSessionContext.Provider value={buildSessionContext(meta)}>
          <Routes>
            <Route path="/runs/:runId/records/:recordId" element={<ReviewRecordPage headingRef={{ current: null }} />} />
          </Routes>
        </AppSessionContext.Provider>
      </MemoryRouter>,
    );

    await screen.findByText("pp. 1-1");

    // Bare 'a' and key repeat must be ignored
    fireEvent.keyDown(window, { key: "a", shiftKey: false });
    fireEvent.keyDown(window, { key: "A", shiftKey: true, repeat: true });
    expect(lifecycleSpy).toHaveBeenCalledTimes(0);

    // While editing a field, Shift+A must be ignored
    fireEvent.click(titleEdit());
    fireEvent.keyDown(window, { key: "A", shiftKey: true });
    expect(lifecycleSpy).toHaveBeenCalledTimes(0);
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));

    // Shift+A fires approve; server code='note_required' opens dialog even without "note" in message
    fireEvent.keyDown(window, { key: "A", shiftKey: true });
    await waitFor(() => {
      expect(lifecycleSpy).toHaveBeenCalledTimes(1);
    });
    expect(await screen.findByRole("dialog")).toBeTruthy();
    expect(screen.getByText("Approve with note")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));

    // Without code='note_required', message containing "note" must NOT open note dialog
    fireEvent.keyDown(window, { key: "A", shiftKey: true });
    await waitFor(() => {
      expect(lifecycleSpy).toHaveBeenCalledTimes(2);
    });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(await screen.findByText("Contains word note without code.")).toBeTruthy();

    // Third Shift+A succeeds once
    fireEvent.keyDown(window, { key: "A", shiftKey: true });
    await waitFor(() => {
      expect(lifecycleSpy).toHaveBeenCalledTimes(3);
    });
  });
});
