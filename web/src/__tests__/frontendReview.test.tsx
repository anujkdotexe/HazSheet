import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { createRef } from "react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { ApiClientError, apiClient } from "../api/client";
import type { MetaResponse, ReviewRecord, RunProgressResponse } from "../api/types";
import { Dialog } from "../components/Dialog";
import { Table } from "../components/Table";
import { MOCK_META } from "../mocks/meta";
import { CompareRepeatPage } from "../pages/CompareRepeatPage";
import { DownloadsPage } from "../pages/DownloadsPage";
import { HelpPage } from "../pages/HelpPage";
import { NewRunPage } from "../pages/NewRunPage";
import { RecordDetailPage } from "../pages/RecordDetailPage";
import { ReviewQueuePage } from "../pages/ReviewQueuePage";
import { RunHistoryPage } from "../pages/RunHistoryPage";
import { RunProgressPage } from "../pages/RunProgressPage";
import { SearchRecordsPage } from "../pages/SearchRecordsPage";
import { AppSessionContext, type AppSessionContextValue } from "../state/useAppSession";
import { pendingDraftsStore } from "../utils/pendingDrafts";
import { formatEstimateCost } from "../utils/precheck";

vi.mock("../components/PageViewer", () => ({ PageViewer: () => <div>Mock viewer</div> }));

const META: MetaResponse = {
  ...MOCK_META,
  lifecycle_values: ["In review", "Approved", "Sent back"],
  finished_lifecycles: ["Approved", "Sent back"],
  lifecycle_roles: {
    approve: "Approved",
    send_back: "Sent back",
    non_sds: "Not an SDS",
    unresolved: "Left unresolved",
    exported: "Exported",
  },
  fields: [
    { key: "title", results_key: "title", label: "Product name", kind: "object", editable: true, mandatory: true, main_column: true },
    { key: "revision_date", results_key: "revision_date", label: "Revision date", kind: "object", editable: true, mandatory: false },
    { key: "has_exposure", label: "Has exposure scenario", kind: "boolean", editable: true, mandatory: false },
    { key: "starting_page", label: "Starting page", kind: "number", editable: true, mandatory: false },
  ],
  reasons: [],
};

function makeRecord(overrides: Partial<ReviewRecord> = {}): ReviewRecord {
  return {
    record_id: "rec-1",
    run_id: "run-1",
    file_id: "file-1",
    file_name: "made_up.pdf",
    page_from: 1,
    page_to: 2,
    system_status: "Mock Check Needed",
    lifecycle: "In review",
    is_read_only: false,
    allowed_transitions: ["Approved", "Sent back"],
    version: 1,
    original_record: {},
    current_record: { title: { value: "Made Up Solvent" } },
    flagged_checks: [],
    flagged_checks_note: "",
    last_note: null,
    updated_by: "owner",
    updated_at: "2026-12-15T10:00:00Z",
    events: [],
    ...overrides,
  };
}

function session(meta: MetaResponse = META): AppSessionContextValue {
  return {
    session: { user_id: "owner" },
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

function renderAt(path: string, route: string, element: React.ReactNode, value = session()) {
  return render(
    <AppSessionContext.Provider value={value}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path={route} element={element} />
        </Routes>
      </MemoryRouter>
    </AppSessionContext.Provider>,
  );
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

function openReviewApp(record: ReviewRecord, queue: ReviewRecord[] = [record]) {
  vi.spyOn(apiClient, "getSession").mockResolvedValue({ user_id: "owner" });
  vi.spyOn(apiClient, "getMeta").mockResolvedValue(META);
  vi.spyOn(apiClient, "getSettings").mockRejectedValue(new ApiClientError(500, "none"));
  vi.spyOn(apiClient, "listRuns").mockResolvedValue({ runs: [] });
  vi.spyOn(apiClient, "getReviewRecords").mockResolvedValue({ records: queue });
  vi.spyOn(apiClient, "getRecordPositions").mockResolvedValue({ positions: [] });
  vi.spyOn(apiClient, "getFilePages").mockResolvedValue({ pages: [] });
  window.history.pushState({}, "", `/runs/run-1/records/${record.record_id}`);
  return render(<App />);
}

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  pendingDraftsStore.clear();
  window.sessionStorage.clear();
  window.history.pushState({}, "", "/");
});

describe("shared components", () => {
  it("a button or link inside a table row does not also open the row", () => {
    const openRow = vi.fn();
    render(
      <Table
        caption="Made up"
        columns={[{ key: "a", header: "A", render: () => <a href="#compare">Compare</a> }]}
        rows={[{ id: "1" }]}
        getRowKey={(row) => row.id}
        onSelectRow={openRow}
      />,
    );
    fireEvent.click(screen.getByRole("link", { name: "Compare" }));
    expect(openRow).not.toHaveBeenCalled();
  });

  it("a busy dialog cannot be cancelled while its action is still running", () => {
    const close = vi.fn();
    render(
      <Dialog open title="Made up" busy onClose={close} onConfirm={vi.fn()} confirmLabel="Go">
        body
      </Dialog>,
    );
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(close).not.toHaveBeenCalled();
  });
});

describe("estimated cost", () => {
  it("is given in the spending cap's currency, with rupees beside it", () => {
    const base = { estimated_seconds: 5, cost_status: "estimated" } as never;
    expect(formatEstimateCost({ ...(base as object), cost_usd: 0.24, cost_inr: 20.4 } as never)).toBe(
      "about $0.24 (₹20)",
    );
    expect(formatEstimateCost({ ...(base as object), cost_usd: 0.001, cost_inr: 0.09 } as never)).toBe(
      "under $0.01 (under ₹1)",
    );
  });
});

describe("run progress", () => {
  it("keeps polling a running run after one server error", async () => {
    vi.useFakeTimers();
    const running = { run_id: "run-1", status: "running", files: [], budget_usd: null } as unknown as RunProgressResponse;
    const getRun = vi
      .spyOn(apiClient, "getRun")
      .mockResolvedValueOnce(running)
      .mockRejectedValueOnce(new ApiClientError(500, "Server error"))
      .mockResolvedValue(running);
    vi.spyOn(apiClient, "getMonthlySpend").mockRejectedValue(new ApiClientError(500, "none"));
    renderAt("/runs/run-1", "/runs/:runId", <RunProgressPage headingRef={createRef()} />);
    await act(() => vi.advanceTimersByTimeAsync(10_000));
    expect(getRun.mock.calls.length).toBeGreaterThan(2);
  });
});

describe("record detail", () => {
  const finished = makeRecord({ lifecycle: "Approved", allowed_transitions: ["In review"] });
  const open = (record: ReviewRecord) => {
    vi.spyOn(apiClient, "getReviewRecord").mockResolvedValue(record);
    renderAt(
      "/runs/run-1/records/rec-1/detail",
      "/runs/:runId/records/:recordId/detail",
      <RecordDetailPage />,
    );
  };

  it("leaves Ctrl+R to the browser instead of reopening the record", async () => {
    const transition = vi.spyOn(apiClient, "transitionLifecycle").mockResolvedValue(finished);
    open(finished);
    await screen.findByRole("button", { name: "Reopen" });
    fireEvent.keyDown(document.body, { key: "r", ctrlKey: true });
    expect(transition).not.toHaveBeenCalled();
  });

  it("says so when reopening fails", async () => {
    vi.spyOn(apiClient, "transitionLifecycle").mockRejectedValue(new ApiClientError(500, "Could not write"));
    open(finished);
    fireEvent.click(await screen.findByRole("button", { name: "Reopen" }));
    expect((await screen.findByRole("alert")).textContent).toContain("Could not write");
  });

  it("shows field names and values in plain words, never raw objects", async () => {
    open(
      makeRecord({
        flagged_checks: [{ check: "made_up_check", reason: "Check the date", field: "revision_date", cleared: false }],
        events: [
          {
            event_id: 1,
            user_id: "owner",
            event_type: "edit",
            field_name: "revision_date",
            old_value: { value: "01/02/2025", page: 1 },
            new_value: "01/03/2025",
            note: null,
            undone: false,
            created_at: "2026-12-18T12:00:00Z",
          },
        ],
      }),
    );
    expect(await screen.findByRole("cell", { name: "Revision date" })).toBeTruthy();
    expect(screen.getByText(/Edited revision date from 01\/02\/2025 to 01\/03\/2025/)).toBeTruthy();
    expect(document.body.textContent).not.toContain("{");
  });
});

describe("review record", () => {
  it("offers no decision on the previous record while the next one loads", async () => {
    const first = makeRecord();
    const second = makeRecord({ record_id: "rec-2", current_record: { title: { value: "Second" } } });
    const pending = deferred<ReviewRecord>();
    vi.spyOn(apiClient, "getReviewRecord").mockImplementation((id) =>
      id === "rec-1" ? Promise.resolve(first) : pending.promise,
    );
    openReviewApp(first, [first, second]);
    await screen.findByRole("button", { name: "Approve" });
    fireEvent.click(await screen.findByRole("button", { name: "Next" }));
    await screen.findByText("Loading record...");
    expect(screen.queryByRole("button", { name: "Approve" })).toBeNull();
    await act(async () => pending.resolve(second));
    expect(await screen.findByRole("button", { name: "Approve" })).toBeTruthy();
  });

  async function editRow(label: string) {
    fireEvent.click(await screen.findByText(/^Other details/));
    fireEvent.click(screen.getByRole("button", { name: label }));
    fireEvent.click(screen.getByRole("button", { name: `Edit ${label}` }));
  }

  it("does not turn an empty Yes or No field into No by pressing Save", async () => {
    vi.spyOn(apiClient, "getReviewRecord").mockResolvedValue(makeRecord());
    openReviewApp(makeRecord());
    await editRow("Has exposure scenario");
    expect((screen.getByRole("button", { name: "Save" }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole("combobox") as HTMLSelectElement).value).toBe("");
  });

  it("refuses a page number that is not a number instead of clearing the field", async () => {
    vi.spyOn(apiClient, "getReviewRecord").mockResolvedValue(makeRecord());
    const edit = vi.spyOn(apiClient, "editRecord").mockResolvedValue(makeRecord());
    openReviewApp(makeRecord());
    await editRow("Starting page");
    fireEvent.change(screen.getByRole("textbox", { name: "Edit Starting page" }), { target: { value: "three" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect((await screen.findByRole("alert")).textContent).toContain("Enter a page number");
    expect(edit).not.toHaveBeenCalled();
  });

  it("keeps Undo approval on screen and working while the next record loads", async () => {
    const first = makeRecord();
    const second = makeRecord({ record_id: "rec-2" });
    const approved = makeRecord({ lifecycle: "Approved", version: 2, allowed_transitions: ["In review"] });
    vi.spyOn(apiClient, "getReviewRecord").mockImplementation((id) =>
      id === "rec-1" ? Promise.resolve(first) : new Promise<ReviewRecord>(() => undefined),
    );
    const transition = vi
      .spyOn(apiClient, "transitionLifecycle")
      .mockResolvedValueOnce(approved)
      .mockResolvedValue(makeRecord({ version: 3 }));
    openReviewApp(first, [first, second]);
    fireEvent.click(await screen.findByRole("button", { name: "Approve" }));
    await screen.findByText("Loading record...");
    fireEvent.click(screen.getByRole("button", { name: "Undo approval" }));
    await waitFor(() => expect(window.location.pathname).toBe("/runs/run-1/records/rec-1"));
    expect(transition).toHaveBeenLastCalledWith("rec-1", { lifecycle: "In review", version: 2 });
    expect(await screen.findByRole("button", { name: "Approve" })).toBeTruthy();
  });

  it("keeps the same Undo approval button when the next record arrives", async () => {
    const first = makeRecord();
    const second = makeRecord({ record_id: "rec-2" });
    const next = deferred<ReviewRecord>();
    vi.spyOn(apiClient, "getReviewRecord").mockImplementation((id) =>
      id === "rec-1" ? Promise.resolve(first) : next.promise,
    );
    vi.spyOn(apiClient, "transitionLifecycle").mockResolvedValue(
      makeRecord({ lifecycle: "Approved", version: 2, allowed_transitions: ["In review"] }),
    );
    openReviewApp(first, [first, second]);
    fireEvent.click(await screen.findByRole("button", { name: "Approve" }));
    await screen.findByText("Loading record...");
    // A press that starts before the record arrives must still land on the button
    const undo = screen.getByRole("button", { name: "Undo approval" });
    undo.focus();
    await act(async () => next.resolve(second));
    await screen.findByRole("button", { name: "Approve" });
    expect(screen.getByRole("button", { name: "Undo approval" })).toBe(undo);
    expect(document.activeElement).toBe(undo);
  });

  it("sends Undo approval once however often it is clicked", async () => {
    vi.spyOn(apiClient, "getReviewRecord").mockResolvedValue(makeRecord());
    const pending = deferred<ReviewRecord>();
    const transition = vi
      .spyOn(apiClient, "transitionLifecycle")
      .mockResolvedValueOnce(makeRecord({ lifecycle: "Approved", version: 2, allowed_transitions: ["In review"] }))
      .mockReturnValue(pending.promise);
    openReviewApp(makeRecord());
    fireEvent.click(await screen.findByRole("button", { name: "Approve" }));
    const undo = await screen.findByRole("button", { name: "Undo approval" });
    fireEvent.click(undo);
    fireEvent.click(undo);
    expect(transition).toHaveBeenCalledTimes(2);
    await act(async () => pending.resolve(makeRecord({ version: 3 })));
  });
});

describe("review queue and compare", () => {
  it("strips internal segment codes from a reason", async () => {
    vi.spyOn(apiClient, "getReviewRecords").mockResolvedValue({
      records: [
        makeRecord({
          flagged_checks: [
            { check: "made_up", reason: "Boundaries are unclear (1-2:unclear(x))", cleared: false },
          ],
        }),
      ],
    });
    renderAt("/runs/run-1/review", "/runs/:runId/review", <ReviewQueuePage headingRef={createRef()} />);
    expect(await screen.findByText("Boundaries are unclear (check pp. 1-2)")).toBeTruthy();
  });

  it("ignores a held down decision key", async () => {
    const record = makeRecord();
    vi.spyOn(apiClient, "getCompareRecord").mockResolvedValue({
      record,
      other_record: null,
      other_file_missing_reason: "Not there",
    });
    vi.spyOn(apiClient, "getRecordPositions").mockResolvedValue({ positions: [] });
    vi.spyOn(apiClient, "getFilePages").mockResolvedValue({ pages: [] });
    const decide = vi.spyOn(apiClient, "setRepeatDecision").mockResolvedValue(record);
    renderAt(
      "/runs/run-1/records/rec-1/compare",
      "/runs/:runId/records/:recordId/compare",
      <CompareRepeatPage headingRef={createRef()} />,
    );
    await screen.findByRole("button", { name: "Mark repeat" });
    fireEvent.keyDown(window, { key: "r", repeat: true });
    expect(decide).not.toHaveBeenCalled();
  });
});

describe("lists and downloads", () => {
  const run = (id: string) =>
    ({
      run_id: id,
      status: "finished",
      file_count: 1,
      spend_usd: 0,
      budget_usd: null,
      created_at: "2026-12-01T10:00:00Z",
      model_name: "made-up",
    }) as never;

  it("names the sort order by what is sorted", async () => {
    vi.spyOn(apiClient, "searchRecords").mockResolvedValue({ rows: [], total: 0 } as never);
    renderAt("/records", "/records", <SearchRecordsPage />);
    fireEvent.change(await screen.findByLabelText("Sort by"), { target: { value: "file_name" } });
    const order = screen.getByLabelText("Order");
    expect(within(order).getByRole("option", { name: "A to Z" })).toBeTruthy();
    expect(within(order).queryByRole("option", { name: "Oldest first" })).toBeNull();
  });

  it("does not put one run's files into another run's re-run dialog", async () => {
    vi.spyOn(apiClient, "listRuns").mockResolvedValue({ runs: [run("run-a"), run("run-b")] });
    const slow = deferred<RunProgressResponse>();
    vi.spyOn(apiClient, "getRun").mockImplementation((id) =>
      id === "run-a"
        ? slow.promise
        : Promise.resolve({ files: [{ file_id: "b1", name: "b.pdf" }] } as unknown as RunProgressResponse),
    );
    renderAt("/runs", "/runs", <RunHistoryPage />);
    const [first, second] = await screen.findAllByRole("button", { name: "Re-run file" });
    fireEvent.click(first);
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    fireEvent.click(second);
    await screen.findByRole("option", { name: "b.pdf" });
    await act(async () => slow.resolve({ files: [{ file_id: "a1", name: "a.pdf" }] } as unknown as RunProgressResponse));
    expect(screen.queryByRole("option", { name: "a.pdf" })).toBeNull();
  });

  it("says so when the outcome filter fails to load", async () => {
    vi.spyOn(apiClient, "listRuns")
      .mockResolvedValueOnce({ runs: [run("run-a")] })
      .mockRejectedValue(new ApiClientError(500, "Filter failed"));
    renderAt("/runs", "/runs", <RunHistoryPage />);
    fireEvent.change(await screen.findByLabelText("Outcome"), {
      target: { value: META.run_statuses?.[0]?.value ?? "" },
    });
    expect((await screen.findByRole("alert")).textContent).toContain("Filter failed");
  });

  it("drops the last export's warnings when another run is chosen", async () => {
    vi.spyOn(apiClient, "listRuns").mockResolvedValue({ runs: [run("run-a"), run("run-b")] });
    vi.spyOn(apiClient, "listExports").mockResolvedValue({ exports: [] });
    vi.spyOn(apiClient, "exportRun").mockResolvedValue({
      blob: new Blob(["x"]),
      filename: "made_up.xlsx",
      warnings: "one record left out",
    });
    URL.createObjectURL = vi.fn(() => "blob:made-up");
    URL.revokeObjectURL = vi.fn();
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
    renderAt("/downloads", "/downloads", <DownloadsPage />);
    fireEvent.click((await screen.findAllByRole("button", { name: "Download Excel" }))[0]);
    await screen.findByText(/one record left out/);
    fireEvent.change(screen.getByLabelText("Run"), { target: { value: "run-b" } });
    expect(screen.queryByText(/one record left out/)).toBeNull();
  });

  it("clears the skipped ZIP names when a selection is started fresh", async () => {
    window.sessionStorage.setItem("sds_draft_batch_id", "batch-1");
    vi.spyOn(apiClient, "getMonthlySpend").mockRejectedValue(new ApiClientError(500, "none"));
    vi.spyOn(apiClient, "getBatch").mockResolvedValue({ files: [{ file_id: "f1" }] });
    vi.spyOn(apiClient, "precheckBatch").mockRejectedValue(new ApiClientError(500, "no check"));
    vi.spyOn(apiClient, "createBatch").mockResolvedValue({ batch_id: "batch-1" } as never);
    vi.spyOn(apiClient, "deleteBatch").mockResolvedValue({ deleted: true });
    vi.spyOn(apiClient, "uploadBatchZip").mockResolvedValue({
      batch_id: "batch-1",
      added: [],
      skipped: [{ name: "notes.txt", reason: "not_pdf" }],
    });
    renderAt("/runs/new", "/runs/new", <NewRunPage headingRef={createRef()} />);
    const startFresh = await screen.findByRole("button", { name: "Start fresh" });
    fireEvent.drop(screen.getByRole("region", { name: "Drop PDFs or ZIP here" }), {
      dataTransfer: { files: [new File(["x"], "made_up.zip")] },
    });
    await screen.findByText(/Skipped in ZIP/);
    fireEvent.click(startFresh);
    await waitFor(() => expect(screen.queryByText(/Skipped in ZIP/)).toBeNull());
  });

  it("moves focus to the Help heading like every other page", () => {
    const heading = createRef<HTMLHeadingElement>();
    renderAt("/help", "/help", <HelpPage headingRef={heading} />);
    expect(heading.current?.textContent).toBe("Help");
  });
});
