import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { apiClient } from "../api/client";
import type { SearchResponse } from "../api/types";
import { MOCK_META } from "../mocks/meta";
import { SearchRecordsPage } from "../pages/SearchRecordsPage";
import { AppSessionContext, type AppSessionContextValue } from "../state/useAppSession";

function makeSessionValue(): AppSessionContextValue {
  return {
    session: { user_id: "u1" },
    sessionLoading: false,
    sessionNotice: null,
    publicSite: null,
    startVisit: async () => {},
    meta: MOCK_META,
    metaError: null,
    theme: "light",
    textSize: "100",
    draftRun: { batchId: null, budgetInput: "" },
    setTheme: vi.fn(),
    setTextSize: vi.fn(),
    setDraftRun: vi.fn(),
    clearDraftRun: vi.fn(),
    signIn: vi.fn(async () => undefined),
    signOut: vi.fn(async () => undefined),
    refreshMeta: vi.fn(async () => undefined),
  };
}

function makeSearchResponse(title: string, recordId: string): SearchResponse {
  return {
    total: 1,
    limit: 50,
    offset: 0,
    rows: [
      {
        record_id: recordId,
        run_id: "run-1",
        file_id: "f1",
        file_name: `${recordId}.pdf`,
        page_from: 1,
        page_to: 2,
        system_status: "Ready",
        lifecycle: "Approved",
        reason_count: 0,
        doc_type: "SDS",
        title,
        manufacturer: "Acme",
        supplier: "Acme",
        updated_at: "2026-12-19T00:00:00Z",
        run_created_at: "2026-12-19T00:00:00Z",
        run_status: "finished",
      },
    ],
  };
}

describe("SearchRecordsPage", () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("debounces search input so typing multiple characters triggers only one request", async () => {
    vi.useFakeTimers();
    const spy = vi.spyOn(apiClient, "searchRecords").mockResolvedValue(makeSearchResponse("Initial", "rec-0"));

    render(
      <MemoryRouter>
        <AppSessionContext.Provider value={makeSessionValue()}>
          <SearchRecordsPage />
        </AppSessionContext.Provider>
      </MemoryRouter>,
    );

    await act(async () => {
      await Promise.resolve();
    });
    expect(spy).toHaveBeenCalledTimes(1);

    const input = screen.getByLabelText("Search");
    fireEvent.change(input, { target: { value: "a" } });
    fireEvent.change(input, { target: { value: "ab" } });
    fireEvent.change(input, { target: { value: "abc" } });

    // Before debounce elapses, no extra request is sent.
    expect(spy).toHaveBeenCalledTimes(1);

    await act(async () => {
      vi.advanceTimersByTime(300);
      await Promise.resolve();
    });

    expect(spy).toHaveBeenCalledTimes(2);
    expect(spy.mock.calls[1][0].q).toBe("abc");
  });

  it("ignores stale slower responses so an older response cannot overwrite a newer one", async () => {
    let resolveSlow!: (val: SearchResponse) => void;
    const slowPromise = new Promise<SearchResponse>((resolve) => {
      resolveSlow = resolve;
    });

    const spy = vi
      .spyOn(apiClient, "searchRecords")
      .mockResolvedValueOnce(makeSearchResponse("Initial", "rec-init"))
      .mockReturnValueOnce(slowPromise)
      .mockResolvedValueOnce(makeSearchResponse("Newest Status", "rec-newest"));

    render(
      <MemoryRouter>
        <AppSessionContext.Provider value={makeSessionValue()}>
          <SearchRecordsPage />
        </AppSessionContext.Provider>
      </MemoryRouter>,
    );

    await waitFor(() => {
      expect(screen.getByText("Initial")).toBeTruthy();
    });

    const statusSelect = screen.getByLabelText("Status");
    fireEvent.change(statusSelect, { target: { value: "Mock Ready" } });
    fireEvent.change(statusSelect, { target: { value: "Mock Check Needed" } });

    await waitFor(() => {
      expect(screen.getByText("Newest Status")).toBeTruthy();
    });

    await act(async () => {
      resolveSlow(makeSearchResponse("Stale Ready", "rec-stale"));
    });

    expect(spy).toHaveBeenCalledTimes(3);
    expect(screen.getByText("Newest Status")).toBeTruthy();
    expect(screen.queryByText("Stale Ready")).toBeNull();
  });
});
