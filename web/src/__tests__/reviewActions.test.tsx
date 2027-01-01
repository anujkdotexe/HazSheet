import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { pendingDraftsStore } from "../utils/pendingDrafts";
import { ApiClientError, apiClient } from "../api/client";
import type { MetaResponse, ReviewRecord } from "../api/types";
import { MOCK_META } from "../mocks/meta";

vi.mock("../components/PageViewer", () => ({
  PageViewer: ({
    pdfUrl,
    selectedField,
  }: {
    pdfUrl: string;
    selectedField?: string | null;
  }) => (
    <div data-testid="mock-page-viewer" data-pdf-url={pdfUrl} data-selected-field={selectedField ?? ""}>
      Mock PageViewer
    </div>
  ),
}));

const META: MetaResponse = {
  ...MOCK_META,
  lifecycle_values: ["Not reviewed", "In review", "Approved", "Sent back", "Exported", "Not an SDS", "Left unresolved"],
  finished_lifecycles: ["Approved", "Sent back", "Not an SDS", "Left unresolved", "Exported"],
  lifecycle_roles: {
    approve: "Approved",
    send_back: "Sent back",
    non_sds: "Not an SDS",
    unresolved: "Left unresolved",
    exported: "Exported",
  },
  fields: [
    { key: "title", results_key: "title", label: "Title (product name)", kind: "object", editable: true, mandatory: true, main_column: true },
    { key: "suppliers", results_key: "supplier", label: "Supplier", kind: "object_list", editable: true, mandatory: true, main_column: true },
    { key: "revision_date", results_key: "revision_date", label: "Revision Date (MM/DD/YYYY)", kind: "object", editable: true, mandatory: false, main_column: false },
  ],
  reasons: [
    { check: "mock_check", label: "Mock reason", mandatory: false },
    { check: "mock_mandatory_check", label: "Mandatory check failed", mandatory: true },
  ],
};

/** The less common decisions sit under More. */
async function chooseMore(user: ReturnType<typeof userEvent.setup>, name: string) {
  await user.click(screen.getByRole("button", { name: "More" }));
  await user.click(screen.getByRole("menuitem", { name }));
}

/** Select the row, then press its pencil. */
async function pencil(user: ReturnType<typeof userEvent.setup>, card: HTMLElement) {
  await user.click(within(card).getByRole("button", { name: /^Product name$/ }));
  await user.click(within(card).getByRole("button", { name: /^Edit/ }));
}

/** Approve a record that carries edits: the button, then the confirmation of those edits. */
async function approveWithEdits(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole("button", { name: "Approve" }));
  await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Approve" }));
}

function makeRecord(overrides: Partial<ReviewRecord> = {}): ReviewRecord {
  return {
    record_id: "rec-1",
    run_id: "run-9",
    file_id: "file-1",
    file_name: "sample.pdf",
    page_from: 1,
    page_to: 3,
    system_status: "Mock Check Needed",
    lifecycle: "In review",
    is_read_only: false,
    allowed_transitions: ["Approved", "Sent back", "Not an SDS", "Left unresolved"],
    version: 3,
    original_record: {
      title: { value: "Original Title" },
      suppliers: [{ value: "Original Supplier" }],
      revision_date: { value: "01/01/2025" },
    },
    current_record: {
      title: { value: "Solvent Alpha", page: 1, basis: "explicit" },
      suppliers: [{ value: "Original Supplier", page: 1 }],
      revision_date: { value: "01/01/2025", page: 1 },
    },
    flagged_checks: [
      { doubt_id: "d1", check: "mock_check", reason: "Title check", field: "Title", page: 1, cleared: false },
    ],
    flagged_checks_note: "",
    last_note: null,
    updated_by: "owner",
    updated_at: "2026-12-15T10:00:00Z",
    ...overrides,
  };
}

const NEXT_RECORD = makeRecord({
  record_id: "rec-2",
  file_id: "file-2",
  file_name: "next_file.pdf",
  version: 1,
  current_record: { title: { value: "Next Product", page: 1 } },
});

function stubRecordEnv(record: ReviewRecord, queue: ReviewRecord[] = [record, NEXT_RECORD]) {
  vi.spyOn(apiClient, "getSession").mockResolvedValue({ user_id: "owner" });
  vi.spyOn(apiClient, "getMeta").mockResolvedValue(META);
  vi.spyOn(apiClient, "getReviewRecords").mockResolvedValue({ records: queue });
  vi.spyOn(apiClient, "getReviewRecord").mockResolvedValue(record);
  vi.spyOn(apiClient, "getRecordPositions").mockResolvedValue({
    record_id: record.record_id,
    run_id: record.run_id,
    file_id: record.file_id,
    page_from: record.page_from,
    page_to: record.page_to,
    positions: [],
  });
  vi.spyOn(apiClient, "getFilePages").mockResolvedValue({ pages: [{ page: 1, kind: "text" }] });
}

describe("Review record actions", () => {
  afterEach(() => {
    pendingDraftsStore.clear();
    vi.restoreAllMocks();
    window.history.pushState({}, "", "/");
  });

  it("edit sends version and shows new value", async () => {
    const user = userEvent.setup();
    const initial = makeRecord({ version: 3 });
    const updated = makeRecord({
      version: 4,
      lifecycle: "In review",
      current_record: {
        ...initial.current_record,
        title: { value: "Solvent Beta", page: 1, basis: "explicit" },
      },
      flagged_checks: [],
    });
    stubRecordEnv(initial);
    const editSpy = vi.spyOn(apiClient, "editRecord").mockResolvedValueOnce(updated);

    window.history.pushState({}, "", "/runs/run-9/records/rec-1");
    render(<App />);

    await waitFor(() => {
      expect(screen.getByTestId("mock-page-viewer")).toBeTruthy();
    });

    const titleCard = screen.getByRole("button", { name: /^Product name$/ }).closest("article") as HTMLElement;
    await pencil(user, titleCard);

    const input = within(titleCard).getByRole("textbox");
    await user.clear(input);
    await user.type(input, "Solvent \u202EBeta");
    await user.click(within(titleCard).getByRole("button", { name: "Save" }));

    await waitFor(() => {
      expect(editSpy).toHaveBeenCalledWith("rec-1", {
        field: "title",
        value: "Solvent \u202EBeta",
        version: 3,
      });
    });

    const updatedCard = screen.getByRole("button", { name: /^Product name$/ }).closest("article") as HTMLElement;
    expect(within(updatedCard).getByText("Solvent Beta")).toBeTruthy();
    expect(document.body.innerHTML).not.toContain("\u202E");
  });

  it("409 reload message", async () => {
    const user = userEvent.setup();
    const initial = makeRecord({ version: 3 });
    const latest = makeRecord({
      version: 5,
      current_record: {
        ...initial.current_record,
        title: { value: "Fresh Server Title", page: 1 },
      },
    });
    stubRecordEnv(initial);
    vi.spyOn(apiClient, "getReviewRecord")
      .mockResolvedValueOnce(initial)
      .mockResolvedValueOnce(latest);
    vi.spyOn(apiClient, "editRecord").mockRejectedValueOnce(
      new ApiClientError(409, "Record was modified by another request."),
    );

    window.history.pushState({}, "", "/runs/run-9/records/rec-1");
    render(<App />);

    await waitFor(() => {
      expect(screen.getByTestId("mock-page-viewer")).toBeTruthy();
    });

    const titleCard = screen.getByRole("button", { name: /^Product name$/ }).closest("article") as HTMLElement;
    await pencil(user, titleCard);
    const input = within(titleCard).getByRole("textbox");
    await user.clear(input);
    await user.type(input, "Conflicting Edit");
    await user.click(within(titleCard).getByRole("button", { name: "Save" }));

    await waitFor(() => {
      expect(screen.getByText(/Record was modified by another request/i)).toBeTruthy();
    });
    const reloadBtn = screen.getByRole("button", { name: "Reload" });
    await user.click(reloadBtn);

    await waitFor(() => {
      const reloadedCard = screen.getByRole("button", { name: /^Product name$/ }).closest("article") as HTMLElement;
      expect(within(reloadedCard).getByText("Fresh Server Title")).toBeTruthy();
    });
  });

  it("422 message at field", async () => {
    const user = userEvent.setup();
    const initial = makeRecord({ version: 3 });
    stubRecordEnv(initial);
    vi.spyOn(apiClient, "editRecord").mockRejectedValueOnce(
      new ApiClientError(422, "title exceeds maximum length of 500"),
    );

    window.history.pushState({}, "", "/runs/run-9/records/rec-1");
    render(<App />);

    await waitFor(() => {
      expect(screen.getByTestId("mock-page-viewer")).toBeTruthy();
    });

    const titleCard = screen.getByRole("button", { name: /^Product name$/ }).closest("article") as HTMLElement;
    await pencil(user, titleCard);
    await user.click(within(titleCard).getByRole("button", { name: "Save" }));

    await waitFor(() => {
      expect(within(titleCard).getByRole("alert").textContent).toContain("title exceeds maximum length of 500");
    });
  });

  it("double click sends once", async () => {
    const user = userEvent.setup();
    const initial = makeRecord({ version: 3 });
    let resolveEdit!: (value: ReviewRecord) => void;
    const pendingPromise = new Promise<ReviewRecord>((res) => {
      resolveEdit = res;
    });
    stubRecordEnv(initial);
    const editSpy = vi.spyOn(apiClient, "editRecord").mockReturnValueOnce(pendingPromise);

    window.history.pushState({}, "", "/runs/run-9/records/rec-1");
    render(<App />);

    await waitFor(() => {
      expect(screen.getByTestId("mock-page-viewer")).toBeTruthy();
    });

    const titleCard = screen.getByRole("button", { name: /^Product name$/ }).closest("article") as HTMLElement;
    await pencil(user, titleCard);
    const saveBtn = within(titleCard).getByRole("button", { name: "Save" });
    await user.dblClick(saveBtn);

    expect(editSpy).toHaveBeenCalledTimes(1);
    expect((screen.getByRole("button", { name: "Approve" }) as HTMLButtonElement).disabled).toBe(true);

    resolveEdit(makeRecord({ version: 4 }));
    await waitFor(() => {
      expect((screen.getByRole("button", { name: "Approve" }) as HTMLButtonElement).disabled).toBe(false);
    });
  });

  it("undo", async () => {
    const user = userEvent.setup();
    const initial = makeRecord({
      version: 4,
      current_record: {
        title: { value: "Edited Title", page: 1 },
        suppliers: [{ value: "Original Supplier", page: 1 }],
        revision_date: { value: "01/01/2025", page: 1 },
      },
    });
    const undone = makeRecord({
      version: 5,
      current_record: {
        title: { value: "Restored Title", page: 1 },
        suppliers: [{ value: "Original Supplier", page: 1 }],
        revision_date: { value: "01/01/2025", page: 1 },
      },
    });
    stubRecordEnv(initial);
    const undoSpy = vi.spyOn(apiClient, "undoRecord").mockResolvedValueOnce(undone);

    window.history.pushState({}, "", "/runs/run-9/records/rec-1");
    render(<App />);

    await waitFor(() => {
      expect(screen.getByTestId("mock-page-viewer")).toBeTruthy();
    });

    await chooseMore(user, "Undo");

    await waitFor(() => {
      expect(undoSpy).toHaveBeenCalledWith("rec-1", { version: 4 });
    });
    const restoredCard = screen.getByRole("button", { name: /^Product name$/ }).closest("article") as HTMLElement;
    expect(within(restoredCard).getByText("Restored Title")).toBeTruthy();
  });

  it("approve goes to the next record", async () => {
    const user = userEvent.setup();
    const initial = makeRecord({ version: 3 });
    const approved = makeRecord({ version: 4, lifecycle: "Approved", allowed_transitions: ["In review", "Sent back"] });
    stubRecordEnv(initial, [initial, NEXT_RECORD]);
    vi.spyOn(apiClient, "getReviewRecord")
      .mockResolvedValueOnce(initial)
      .mockResolvedValueOnce(NEXT_RECORD);
    const lifecycleSpy = vi.spyOn(apiClient, "transitionLifecycle").mockResolvedValueOnce(approved);

    window.history.pushState({}, "", "/runs/run-9/records/rec-1");
    render(<App />);

    await waitFor(() => {
      expect(screen.getByTestId("mock-page-viewer")).toBeTruthy();
    });

    await approveWithEdits(user);

    await waitFor(() => {
      expect(lifecycleSpy).toHaveBeenCalledWith("rec-1", { lifecycle: "Approved", version: 3 });
      expect(window.location.pathname).toBe("/runs/run-9/records/rec-2");
    });

    // The page moved on: the approval can still be taken back
    lifecycleSpy.mockResolvedValueOnce(initial);
    await user.click(screen.getByRole("button", { name: "Undo approval" }));
    await waitFor(() => {
      expect(lifecycleSpy).toHaveBeenLastCalledWith("rec-1", { lifecycle: "In review", version: 4 });
    });
  });

  it("exported record read only", async () => {
    const exported = makeRecord({
      lifecycle: "Exported",
      is_read_only: true,
      allowed_transitions: ["In review"],
      version: 6,
    });
    stubRecordEnv(exported, [exported]);

    window.history.pushState({}, "", "/runs/run-9/records/rec-1");
    render(<App />);

    await waitFor(() => {
      expect(screen.getByTestId("mock-page-viewer")).toBeTruthy();
    });

    expect(screen.getByText("Exported")).toBeTruthy();
    expect(screen.getByText(/Exported records are read-only/i)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Approve" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Send back" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
    expect(screen.queryByRole("button", { name: /^Edit/ })).toBeNull();
  });

  it("hides lifecycle actions that are not in backend allowed_transitions", async () => {
    const partial = makeRecord({
      lifecycle: "Approved",
      is_read_only: false,
      allowed_transitions: ["Sent back"],
      version: 4,
    });
    stubRecordEnv(partial, [partial]);

    window.history.pushState({}, "", "/runs/run-9/records/rec-1");
    render(<App />);

    await waitFor(() => {
      expect(screen.getByTestId("mock-page-viewer")).toBeTruthy();
    });

    expect(screen.getByRole("button", { name: "Send back" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Approve" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Mark non SDS" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Leave unresolved" })).toBeNull();
  });

  it("typed text kept on 401", async () => {
    const user = userEvent.setup();
    const initial = makeRecord({ record_id: "rec-401", version: 3 });
    stubRecordEnv(initial, [initial]);
    vi.spyOn(apiClient, "editRecord").mockRejectedValueOnce(new ApiClientError(401, "Session expired"));

    window.history.pushState({}, "", "/runs/run-9/records/rec-401");
    const { unmount } = render(<App />);

    await waitFor(() => {
      expect(screen.getByTestId("mock-page-viewer")).toBeTruthy();
    });

    const titleCard = screen.getByRole("button", { name: /^Product name$/ }).closest("article") as HTMLElement;
    await pencil(user, titleCard);
    const input = within(titleCard).getByRole("textbox");
    await user.clear(input);
    await user.type(input, "Unsaved Draft After 401");
    await user.click(within(titleCard).getByRole("button", { name: "Save" }));

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "HazSheet" })).toBeTruthy();
      expect(screen.getByText(/Your session expired/i)).toBeTruthy();
    });
    unmount();

    // Return to the same record after signing back in: typed text is still preserved
    stubRecordEnv(initial, [initial]);
    window.history.pushState({}, "", "/runs/run-9/records/rec-401");
    render(<App />);
    await waitFor(() => {
      expect(screen.getByTestId("mock-page-viewer")).toBeTruthy();
    });
    const reloadedTitleCard = screen.getByRole("button", { name: /^Product name$/ }).closest("article") as HTMLElement;
    const restoredInput = within(reloadedTitleCard).getByRole("textbox") as HTMLInputElement;
    expect(restoredInput.value).toBe("Unsaved Draft After 401");
    await user.click(within(reloadedTitleCard).getByRole("button", { name: "Cancel" }));
  });

  it("shortcuts do not fire in inputs", async () => {
    const user = userEvent.setup();
    const initial = makeRecord({ version: 3 });
    stubRecordEnv(initial);
    const lifecycleSpy = vi.spyOn(apiClient, "transitionLifecycle").mockResolvedValue(initial);
    const undoSpy = vi.spyOn(apiClient, "undoRecord").mockResolvedValue(initial);

    window.history.pushState({}, "", "/runs/run-9/records/rec-1");
    render(<App />);

    await waitFor(() => {
      expect(screen.getByTestId("mock-page-viewer")).toBeTruthy();
    });
    expect(screen.queryByText(/J\/K fields/i)).toBeNull(); // shortcuts are listed in Help only

    const titleCard = screen.getByRole("button", { name: /^Product name$/ }).closest("article") as HTMLElement;
    await pencil(user, titleCard);
    const input = within(titleCard).getByRole("textbox") as HTMLInputElement;
    await user.type(input, "ajku");

    expect(lifecycleSpy).not.toHaveBeenCalled();
    expect(undoSpy).not.toHaveBeenCalled();
    expect(input.value).toContain("ajku");

    // Escape cancels inline edit
    fireEvent.keyDown(input, { key: "Escape" });
    expect(within(titleCard).queryByRole("textbox")).toBeNull();
  });

  it("dialogs confirm and cancel", async () => {
    const user = userEvent.setup();
    const initial = makeRecord({ version: 3 });
    const notSds = makeRecord({ version: 4, lifecycle: "Not an SDS" });
    const unresolved = makeRecord({ version: 5, lifecycle: "Left unresolved" });
    stubRecordEnv(initial, [initial, NEXT_RECORD]);
    const lifecycleSpy = vi
      .spyOn(apiClient, "transitionLifecycle")
      .mockResolvedValueOnce(notSds)
      .mockResolvedValueOnce(unresolved);

    window.history.pushState({}, "", "/runs/run-9/records/rec-1");
    render(<App />);

    await waitFor(() => {
      expect(screen.getByTestId("mock-page-viewer")).toBeTruthy();
    });

    // Cancel Leave unresolved -> no API call
    await chooseMore(user, "Leave unresolved");
    const dialogCancel = screen.getByRole("dialog");
    await user.click(within(dialogCancel).getByRole("button", { name: "Cancel" }));
    expect(lifecycleSpy).not.toHaveBeenCalled();

    // Confirm Mark non SDS -> calls lifecycle with "Not an SDS"
    await chooseMore(user, "Mark non SDS");
    const dialogNotSds = screen.getByRole("dialog");
    await user.click(within(dialogNotSds).getByRole("button", { name: "Mark non SDS" }));
    await waitFor(() => {
      expect(lifecycleSpy).toHaveBeenCalledWith("rec-1", { lifecycle: "Not an SDS", version: 3 });
    });
  });

  it("excludes finished lifecycles from review queue count and list", async () => {
    const approvedRec = makeRecord({ record_id: "rec-done", lifecycle: "Approved", is_finished: true });
    const sentBackRec = makeRecord({ record_id: "rec-sb", lifecycle: "Sent back", is_finished: true });
    stubRecordEnv(approvedRec, [approvedRec, sentBackRec]);

    window.history.pushState({}, "", "/runs/run-9/review");
    const { container } = render(<App />);

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: /Review queue finished/i })).toBeTruthy();
    });
    expect(screen.getByRole("heading", { name: /Review queue: 0 records left/i })).toBeTruthy();
    expect(container.querySelectorAll("tbody tr.table-row").length).toBe(0);
  });

  it("skips finished lifecycles when walking Next and after approve", async () => {
    const user = userEvent.setup();
    const activeRec = makeRecord({ record_id: "rec-1", lifecycle: "In review", version: 3 });
    const finishedNext = makeRecord({ record_id: "rec-done", lifecycle: "Approved", is_finished: true });
    const unfinishedLater = makeRecord({ record_id: "rec-3", lifecycle: "Not reviewed", version: 1 });
    stubRecordEnv(activeRec, [activeRec, finishedNext, unfinishedLater]);
    vi.spyOn(apiClient, "getReviewRecord")
      .mockResolvedValueOnce(activeRec)
      .mockResolvedValueOnce(unfinishedLater);
    vi.spyOn(apiClient, "transitionLifecycle").mockResolvedValueOnce({
      ...activeRec,
      version: 4,
      lifecycle: "Approved",
      is_finished: true,
    });

    window.history.pushState({}, "", "/runs/run-9/records/rec-1");
    render(<App />);

    await waitFor(() => {
      expect(screen.getByTestId("mock-page-viewer")).toBeTruthy();
    });

    // Next skips rec-done (Approved) and goes straight to rec-3 (Not reviewed)
    await approveWithEdits(user);
    await waitFor(() => {
      expect(window.location.pathname).toBe("/runs/run-9/records/rec-3");
    });
  });

  it("keeps dialog open with inline error and focuses note field when request is refused", async () => {
    const user = userEvent.setup();
    const initial = makeRecord({ version: 3 });
    stubRecordEnv(initial, [initial]);
    vi.spyOn(apiClient, "transitionLifecycle")
      .mockRejectedValueOnce(
        new ApiClientError(400, "Approving a record with a mandatory review reason requires a note.", "note_required"),
      )
      .mockRejectedValueOnce(
        new ApiClientError(400, "Approving a record with a mandatory review reason requires a note.", "note_required"),
      )
      .mockResolvedValueOnce(makeRecord({ version: 4, lifecycle: "Approved" }));

    window.history.pushState({}, "", "/runs/run-9/records/rec-1");
    render(<App />);

    await waitFor(() => {
      expect(screen.getByTestId("mock-page-viewer")).toBeTruthy();
    });

    await approveWithEdits(user);
    const dialog = await screen.findByRole("dialog");
    const noteBox = within(dialog).getByRole("textbox") as HTMLTextAreaElement;
    await user.type(noteBox, "   ");

    await user.click(within(dialog).getByRole("button", { name: "Approve" }));

    await waitFor(() => {
      const openDialog = screen.getByRole("dialog");
      expect(within(openDialog).getByRole("alert").textContent).toContain("requires a note");
      expect(document.activeElement).toBe(noteBox);
      expect(noteBox.value).toBe("   ");
    });

    await user.clear(noteBox);
    await user.type(noteBox, "Verified against PDF");
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Approve" }));

    await waitFor(() => {
      expect(screen.queryByRole("dialog")).toBeNull();
    });
  });
});
