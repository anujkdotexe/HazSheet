import { plainReason } from "../utils/fieldEntry";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { pendingDraftsStore } from "../utils/pendingDrafts";
import { ApiClientError, apiClient } from "../api/client";
import type { MetaField, MetaResponse, ReviewRecord } from "../api/types";
import { MOCK_META } from "../mocks/meta";

// Like the real viewer, report the highlight's own key, which carries the list position.
vi.mock("../components/PageViewer", () => ({
  PageViewer: ({ onSelectField }: { onSelectField: (key: string) => void }) => (
    <button type="button" onClick={() => onSelectField("numbers[1]")}>
      Mock highlight
    </button>
  ),
}));

const field = (key: string, label: string, kind: string, editable = true): MetaField => ({
  key,
  results_key: key,
  label,
  kind,
  editable,
  mandatory: false,
  main_column: false,
});

// Deliberately out of order: the page has its own fixed order.
const META = {
  ...MOCK_META,
  lifecycle_roles: { approve: "Approved" },
  fields: [
    field("page_from", "Page From", "integer", false),
    field("page_to", "Page To", "integer", false),
    field("doc_type", "Doc Type", "text"),
    field("jurisdiction", "Jurisdiction", "object"),
    field("version_number", "Version", "object"),
    field("revision_date", "Revision Date", "object"),
    field("suppliers", "Supplier", "object_list"),
    field("manufacturers", "Manufacturer", "object_list"),
    field("numbers", "Numbers", "number_list"),
    field("title", "Product name", "object"),
    field("languages", "Language", "object_list"),
    field("has_exposure_scenario", "Exposure scenario", "boolean"),
    field("jurisdiction_source", "Jurisdiction source", "text", false),
    field("jurisdiction_evidence", "Jurisdiction evidence", "list", false),
    field("doubts", "Doubts", "list", false),
  ],
};

const value = (text: string, quote: string, page: number) => ({ value: text, as_written: text, quote, page, basis: "explicit" });

function record(overrides: Partial<ReviewRecord> = {}): ReviewRecord {
  const current = {
    doc_type: "SDS",
    title: value("Made Up Solvent", "Product: Made Up Solvent", 1),
    languages: [value("English", "Made Up", 1)],
    numbers: [
      { type: "Mfr Part Number", label: "Cat. No.", value: value("AA-1", "Cat. No. AA-1", 1) },
      { type: "Other Number", label: "Index No.", value: value("ZZ-9", "Index ZZ-9", 2) },
    ],
    manufacturers: [value("Made Up Works", "Made Up Works Ltd", 1)],
    suppliers: [],
    jurisdiction: value("Europe", "Directive 0/00/EC", 1),
    jurisdiction_source: "section15_or_top",
    jurisdiction_evidence: [{ kind: "regulation", value: value("Europe", "Made up regulation", 3) }],
    has_exposure_scenario: false,
    doubts: ["Made up note"],
  };
  return {
    record_id: "rec-1",
    run_id: "run-9",
    file_id: "file-1",
    file_name: "made_up.pdf",
    page_from: 1,
    page_to: 5,
    system_status: "Needs Review",
    lifecycle: "In review",
    is_read_only: false,
    allowed_transitions: ["Approved"],
    version: 3,
    original_record: current,
    current_record: current,
    flagged_checks: [],
    flagged_checks_note: "",
    last_note: null,
    updated_by: "owner",
    updated_at: "2026-12-19T10:00:00Z",
    ...overrides,
  };
}

function open(rec: ReviewRecord = record(), mockPositions = true, meta: MetaResponse = META) {
  vi.spyOn(apiClient, "getSession").mockResolvedValue({ user_id: "owner" });
  vi.spyOn(apiClient, "getMeta").mockResolvedValue(meta);
  vi.spyOn(apiClient, "getSettings").mockRejectedValue(new ApiClientError(404, "No settings"));
  vi.spyOn(apiClient, "getMonthlySpend").mockRejectedValue(new ApiClientError(404, "No spend"));
  vi.spyOn(apiClient, "getReviewRecords").mockResolvedValue({ records: [rec] });
  vi.spyOn(apiClient, "getReviewRecord").mockResolvedValue(rec);
  if (mockPositions) {
    vi.spyOn(apiClient, "getRecordPositions").mockRejectedValue(new ApiClientError(404, "None"));
  }
  vi.spyOn(apiClient, "getFilePages").mockResolvedValue({ pages: [] });
  window.history.pushState({}, "", "/runs/run-9/records/rec-1");
  return render(<App />);
}

const rowNames = (root: Element) =>
  Array.from(root.querySelectorAll("article .field-row-key")).map((el) => el.textContent);
const pane = () => screen.getByRole("region", { name: "Extracted fields" });
const details = () => pane().querySelector("details") as HTMLDetailsElement;
// A number row's button is named by the field and then each number's own label.
const key = (label: string) => screen.getByRole("button", { name: label === "Numbers" ? /^Numbers:/ : label });
const found = (label: string) => screen.findByRole("button", { name: label === "Numbers" ? /^Numbers:/ : label });
const row = (label: string) => key(label).closest("article") as HTMLElement;
const mainRows = () => rowNames(pane()).filter((name) => !rowNames(details()).includes(name));

describe("review record page layout", () => {
  afterEach(() => {
    pendingDraftsStore.clear();
    cleanup();
    vi.restoreAllMocks();
    window.history.pushState({}, "", "/");
  });

  it("lists the primary fields in a fixed order and puts the rest under closed Other details", async () => {
    open();
    await screen.findByRole("button", { name: "Product name" });
    expect(mainRows()).toEqual(["Product name", "Numbers: Mfr Part NumberOther Number", "Manufacturer", "Supplier", "Revision date", "Version", "Jurisdiction"]);
    expect(details().open).toBe(false);
    expect(details().querySelector("summary")?.textContent).toMatch(/^Other details/);
    expect(rowNames(details())).toContain("Model notes");
    expect(screen.queryByRole("button", { name: "Page From" })).toBeNull();
    expect(screen.queryByText(/Verified/)).toBeNull();
    expect(screen.getByText("SDS · English · pp. 1-5")).toBeTruthy();
    expect(within(row("Supplier")).getByText("Not found")).toBeTruthy();
  });

  it("shows nested values, and plain words for codes and true or false", async () => {
    open();
    await found("Numbers");
    // each number type is grouped on its own line
    expect(within(row("Numbers")).getByText("Mfr Part Number")).toBeTruthy();
    expect(within(row("Numbers")).getByText("AA-1")).toBeTruthy();
    expect(within(row("Numbers")).getByText("ZZ-9")).toBeTruthy();
    expect(within(row("Jurisdiction evidence")).getByText("Regulation: Europe")).toBeTruthy();
    expect(within(row("Jurisdiction source")).getByText("Section 15 or top of the sheet")).toBeTruthy();
    expect(within(row("Exposure scenario")).getByText("No")).toBeTruthy();
    expect(document.body.textContent).not.toContain("[object Object]");
  });

  it("shows quote and page only for the clicked row", async () => {
    const user = userEvent.setup();
    open();
    await found("Numbers");
    expect(screen.queryByText(/Quote:/)).toBeNull();
    await user.click(key("Numbers"));
    expect(within(row("Numbers")).getByText("Quote: Index ZZ-9")).toBeTruthy();
    expect(within(row("Numbers")).getByText("p. 2")).toBeTruthy();
    expect(screen.queryByText("Quote: Made Up Works Ltd")).toBeNull();
  });

  it("selects the row when the viewer reports one value of a list", async () => {
    const user = userEvent.setup();
    open();
    await found("Numbers");
    await user.click(screen.getByRole("button", { name: "Mock highlight" }));
    expect(key("Numbers").getAttribute("aria-pressed")).toBe("true");
    expect(within(row("Numbers")).getByText("Quote: Cat. No. AA-1")).toBeTruthy();
  });

  it("marks a flagged row where it is, and keeps other flags visible without opening anything", async () => {
    open(
      record({
        flagged_checks: [
          { doubt_id: "a", check: "mock_check", field: "Version", reason: "Version unclear" },
          { doubt_id: "b", check: "mock_check", field: "has_exposure_scenario", reason: "Scenario doubt" },
          { doubt_id: "c", check: "mock_check", field: "page_from", reason: "Boundary doubt" },
          { doubt_id: "d", check: "mock_check", reason: "Stopped by budget" },
          { doubt_id: "e", check: "mock_check", field: "Number", reason: "Number unlabelled" },
        ],
      }),
    );
    await screen.findByRole("button", { name: "Version" });
    expect(mainRows()).toEqual([
      "Product name", "Numbers: Mfr Part NumberOther Number", "Manufacturer", "Supplier", "Revision date", "Version", "Jurisdiction", "Exposure scenario",
    ]);
    expect(rowNames(details())).not.toContain("Exposure scenario");
    // flagged rows are coloured; the reason shows when the row is clicked
    for (const label of ["Version", "Numbers", "Exposure scenario"]) {
      expect(row(label).className).toContain("field-row-check");
    }
    expect(row("Manufacturer").className).not.toContain("field-row-check");
    expect(screen.queryByText("Version unclear")).toBeNull();
    fireEvent.click(key("Version"));
    expect(within(row("Version")).getAllByText("Version unclear")).toHaveLength(1);
    expect(screen.getByText(/Boundary doubt/)).toBeTruthy();
    expect(screen.getByText(/Stopped by budget/)).toBeTruthy();
    expect(screen.getByText("5 to check:")).toBeTruthy();
  });

  it("is operable by keyboard: J and K walk the visible rows and E edits", async () => {
    const user = userEvent.setup();
    open();
    await found("Numbers");
    await user.keyboard("jj");
    expect(key("Numbers").getAttribute("aria-pressed")).toBe("true");
    await user.keyboard("kk");
    expect(screen.getByRole("button", { name: "Jurisdiction" }).getAttribute("aria-pressed")).toBe("true");
    await user.keyboard("e");
    expect(screen.getByRole("textbox", { name: "Edit Jurisdiction" })).toBeTruthy();
  });

  it("selects on one click; the pencil on that row or a double click edits", async () => {
    const user = userEvent.setup();
    open();
    await found("Numbers");
    expect(screen.queryByRole("button", { name: /^Edit / })).toBeNull();
    await user.click(screen.getByRole("button", { name: "Version" }));
    expect(screen.queryByRole("textbox")).toBeNull();
    await user.click(screen.getByRole("button", { name: "Edit Version" }));
    expect(document.activeElement).toBe(screen.getByRole("textbox", { name: "Edit Version" }));
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    await user.dblClick(within(row("Supplier")).getByText("Not found"));
    expect(screen.getByRole("textbox", { name: "Edit Supplier 1" })).toBeTruthy();
  });

  it("says the position was not found only when a quote could not be located", async () => {
    const user = userEvent.setup();
    vi.spyOn(apiClient, "getRecordPositions").mockResolvedValue({
      record_id: "rec-1",
      positions: [{ field: "manufacturers[0]", page: 1, status: "not_found", places: [] }],
    } as never);
    open(record(), false);
    await screen.findByRole("button", { name: "Supplier" });
    await user.click(screen.getByRole("button", { name: "Supplier" }));
    expect(screen.queryByText(/Position not found/)).toBeNull();
    await user.click(screen.getByRole("button", { name: "Manufacturer" }));
    expect(within(row("Manufacturer")).getByText("Position not found for this field.")).toBeTruthy();
  });

  const edited = () => {
    const original = record().original_record;
    return record({
      current_record: {
        ...original,
        title: { ...value("Made Up Thinner", "Product: Made Up Solvent", 1) },
        numbers: [{ type: "Mfr Part Number", label: "Cat. No.", value: value("AA-2", "Cat. No. AA-1", 1) }],
      },
    });
  };

  it("groups numbers by type, puts synonyms under Mfr Alias, shows a shared quote once, and keeps per-entry editing", async () => {
    const user = userEvent.setup();
    const base = record();
    const groupedRec = record({
      current_record: {
        ...base.current_record,
        numbers: [
          { type: "Mfr Part Number", label: "Model Number", value: value("AA-1", "Model Number: AA-1, AA-2", 1) },
          { type: "Mfr Part Number", label: "Model Number", value: value("AA-2", "Model Number: AA-1, AA-2", 1) },
          { type: "Mfr Alias", label: "Synonyms", value: value("Alpha", "Synonyms: Alpha; Beta", 1) },
          { type: "Mfr Alias", label: "Trade Mark", value: value("Beta", "Synonyms: Alpha; Beta", 1) },
        ],
      },
    });
    open(groupedRec);
    await found("Numbers");
    const numRow = row("Numbers");
    expect(within(numRow).getAllByText("Mfr Part Number")).toHaveLength(1);
    expect(within(numRow).getAllByText("Mfr Alias").filter((el) => !el.classList.contains("sr-only"))).toHaveLength(1);
    expect(within(numRow).queryByText("Model Number")).toBeNull();
    expect(within(numRow).queryByText("Synonyms")).toBeNull();
    expect(within(numRow).getByText("AA-1, AA-2")).toBeTruthy();
    expect(within(numRow).getByText("Alpha, Beta")).toBeTruthy();

    await user.click(key("Numbers"));
    expect(within(numRow).getAllByText("Quote: Model Number: AA-1, AA-2")).toHaveLength(1);
    expect(within(numRow).getAllByText("Quote: Synonyms: Alpha; Beta")).toHaveLength(1);
    expect(within(numRow).queryByText("Model Number: AA-1")).toBeNull();
    expect(within(numRow).queryByText("Synonyms: Alpha")).toBeNull();
    expect(within(numRow).queryByText(/^As written:/)).toBeNull();

    await user.click(screen.getByRole("button", { name: "Edit Numbers" }));
    expect(within(numRow).getByText("Old value: Mfr Part Number: AA-1, AA-2; Mfr Alias: Alpha, Beta")).toBeTruthy();
    expect(within(numRow).queryByText(/Old value:.*Model Number/)).toBeNull();
    expect(screen.getByRole("textbox", { name: "Edit Numbers 1" })).toBeTruthy();
    expect(screen.getByRole("textbox", { name: "Edit Numbers 4" })).toBeTruthy();
  });

  it("marks edited rows and restores the model's value in one click", async () => {
    const user = userEvent.setup();
    const edit = vi.spyOn(apiClient, "editRecord").mockResolvedValue(record({ version: 4 }));
    open(edited());
    await found("Numbers");
    expect(within(row("Product name")).getByText("edited")).toBeTruthy();
    expect(within(row("Supplier")).queryByText("edited")).toBeNull();
    await user.click(screen.getByRole("button", { name: "Restore Numbers" }));
    expect(edit).toHaveBeenCalledWith("rec-1", {
      field: "numbers",
      value: [{ type: "Mfr Part Number", value: "AA-1" }, { type: "Other Number", value: "ZZ-9" }],
      version: 3,
    });
  });

  it("lists the edits to confirm before approving, and approves at once without edits", async () => {
    const user = userEvent.setup();
    const approve = vi.spyOn(apiClient, "transitionLifecycle").mockResolvedValue(record({ lifecycle: "Approved" }));
    const view = open(edited());
    await found("Numbers");
    await user.keyboard("{Shift>}a{/Shift}");
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByText("Product name: Made Up Solvent -> Made Up Thinner")).toBeTruthy();
    await user.click(within(dialog).getByRole("button", { name: "Go back" }));
    expect(approve).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Approve" }));
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Approve" }));
    expect(approve).toHaveBeenCalledTimes(1);
    view.unmount();
    approve.mockClear();
    open();
    await user.click(await screen.findByRole("button", { name: "Approve" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(approve).toHaveBeenCalledTimes(1);
  });
});

describe("boundary reason wording", () => {
  it("names the unclear pages instead of showing internal codes", () => {
    const raw =
      "SDS boundaries are unclear (1-1:sds(initial_sds); 2-2:unclear(header_footer_change); 3-5:sds(sds_start_after_gap))";
    expect(plainReason(raw)).toBe("SDS boundaries are unclear (check p. 2)");
    expect(plainReason("Unclear boundaries (1-4:unclear(a, b); 6-7:unclear(c))")).toBe(
      "Unclear boundaries (check pp. 1-4, 6-7)",
    );
    expect(plainReason("Ordinary reason (see page 2)")).toBe("Ordinary reason (see page 2)");
  });
});

describe("review record page: wording, list editing and unsaved text", () => {
  afterEach(() => {
    pendingDraftsStore.clear();
    cleanup();
    vi.restoreAllMocks();
    window.history.pushState({}, "", "/");
  });

  const flagged = () =>
    record({
      flagged_checks: [
        { doubt_id: "a", check: "mock_must", field: "Version", reason: "Version unclear" },
        { doubt_id: "b", check: "mock_may", field: "Jurisdiction", reason: "Quote unclear" },
      ],
    });

  async function startEdit(user: ReturnType<typeof userEvent.setup>, label: string) {
    await user.click(await screen.findByRole("button", { name: label }));
    await user.click(screen.getByRole("button", { name: `Edit ${label}` }));
  }

  it("says what to do on a flagged row instead of internal terms", async () => {
    open(flagged(), true, { ...META, reasons: [{ check: "mock_must", label: "Must", mandatory: true }] });
    await screen.findByRole("button", { name: "Version" });
    expect(screen.queryByText("Approval needs a note")).toBeNull();
    fireEvent.click(key("Version"));
    expect(within(row("Version")).getByText("Approval needs a note")).toBeTruthy();
    fireEvent.click(key("Jurisdiction"));
    expect(screen.queryByText("Approval needs a note")).toBeNull();
    expect(within(row("Jurisdiction")).getByText("Quote unclear")).toBeTruthy();
    expect(pane().textContent).not.toMatch(/Mandatory|Clearable/);
  });

  it("edits a list one entry per box, so a comma stays inside a name", async () => {
    const user = userEvent.setup();
    const edit = vi.spyOn(apiClient, "editRecord").mockResolvedValue(record({ version: 4 }));
    open();
    await startEdit(user, "Manufacturer");
    await user.click(screen.getByRole("button", { name: "Add entry" }));
    const second = screen.getByRole("textbox", { name: "Edit Manufacturer 2" });
    expect(document.activeElement).toBe(second);
    await user.type(second, "Made Up Parts, Inc.");
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(edit).toHaveBeenLastCalledWith("rec-1", {
      field: "manufacturers",
      value: ["Made Up Works", "Made Up Parts, Inc."],
      version: 3,
    });
  });

  it("removes a list entry and keeps the other numbers as typed pairs", async () => {
    const user = userEvent.setup();
    const edit = vi.spyOn(apiClient, "editRecord").mockResolvedValue(record({ version: 4 }));
    open();
    await user.click(await found("Numbers"));
    await user.click(screen.getByRole("button", { name: "Edit Numbers" }));
    await user.click(screen.getByRole("button", { name: "Remove Numbers 1" }));
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(edit).toHaveBeenLastCalledWith("rec-1", {
      field: "numbers",
      value: [{ type: "Other Number", value: "ZZ-9" }],
      version: 3,
    });
  });

  it.each(["Approve", "Send back", "Undo", "Queue"])("asks before %s drops typed text", async (action) => {
    const user = userEvent.setup();
    const move = vi.spyOn(apiClient, "transitionLifecycle").mockResolvedValue(record({ version: 4 }));
    const undo = vi.spyOn(apiClient, "undoRecord").mockResolvedValue(record({ version: 4 }));
    open(record({ allowed_transitions: ["Approved", "Sent back"] }), true, {
      ...META,
      lifecycle_roles: { approve: "Approved", send_back: "Sent back" },
    });
    await startEdit(user, "Version");
    await user.type(screen.getByRole("textbox", { name: "Edit Version" }), "7");
    if (action === "Undo") {
      await user.click(screen.getByRole("button", { name: "More" }));
    }
    const control =
      action === "Queue"
        ? screen.getByRole("link", { name: /Queue/ })
        : screen.getByRole(action === "Undo" ? "menuitem" : "button", { name: action });
    await user.click(control);
    const dialog = screen.getByRole("dialog", { name: "Unsaved text in Version" });
    expect(move).not.toHaveBeenCalled();
    expect(undo).not.toHaveBeenCalled();
    expect(window.location.pathname).toBe("/runs/run-9/records/rec-1");
    await user.click(within(dialog).getByRole("button", { name: "Keep editing" }));
    expect((screen.getByRole("textbox", { name: "Edit Version" }) as HTMLInputElement).value).toBe("7");
  });

  it("saves or discards the typed text from that question", async () => {
    const user = userEvent.setup();
    const edit = vi.spyOn(apiClient, "editRecord").mockResolvedValue(record({ version: 4 }));
    open();
    await startEdit(user, "Version");
    await user.type(screen.getByRole("textbox", { name: "Edit Version" }), "7");
    await user.click(screen.getByRole("button", { name: "Approve" }));
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Save" }));
    expect(edit).toHaveBeenCalledWith("rec-1", { field: "version_number", value: "7", version: 3 });

    await startEdit(user, "Product name");
    await user.type(screen.getByRole("textbox", { name: "Edit Product name" }), " X");
    await user.click(screen.getByRole("button", { name: "Approve" }));
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Discard" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.queryByRole("textbox")).toBeNull();
    expect(edit).toHaveBeenCalledTimes(1);
  });

  it("asks before another row replaces the editor, and warns before the page is closed", async () => {
    const user = userEvent.setup();
    open();
    await startEdit(user, "Version");
    const before = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(before);
    expect(before.defaultPrevented).toBe(false);
    await user.type(screen.getByRole("textbox", { name: "Edit Version" }), "7");
    const after = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(after);
    expect(after.defaultPrevented).toBe(true);
    await user.dblClick(within(row("Supplier")).getByText("Not found"));
    expect(screen.getByRole("dialog", { name: "Unsaved text in Version" })).toBeTruthy();
    expect(screen.queryByRole("textbox", { name: "Edit Supplier 1" })).toBeNull();
  });

  it("brings the typed text back after leaving with the browser's back button", async () => {
    const user = userEvent.setup();
    const view = open();
    await startEdit(user, "Version");
    await user.type(screen.getByRole("textbox", { name: "Edit Version" }), "7");
    view.unmount();
    render(<App />);
    const box = (await screen.findByRole("textbox", { name: "Edit Version" })) as HTMLInputElement;
    expect(box.value).toBe("7");
    await user.click(screen.getByRole("button", { name: "Cancel" }));
  });
});

describe("review record page: one screen", () => {
  afterEach(() => {
    pendingDraftsStore.clear();
    cleanup();
    vi.restoreAllMocks();
    window.history.pushState({}, "", "/");
  });

  it("names what to check in one line, and each item opens its row or page", async () => {
    const user = userEvent.setup();
    open(
      record({
        flagged_checks: [
          { doubt_id: "j", check: "mock_check", field: "Jurisdiction", reason: "Quote unclear" },
          { doubt_id: "a", check: "mock_check", field: "Revision Date", reason: "No revision date" },
          {
            doubt_id: "b",
            check: "mock_check",
            reason: "SDS boundaries are unclear (1-1:sds(a); 2-2:unclear(b); 3-5:sds(c))",
          },
        ],
      }),
    );
    const line = await screen.findByRole("group", { name: "Things to check" });
    expect(line.textContent).toBe("3 to check:revision datejurisdictionpage 2 boundary");
    await user.click(within(line).getByRole("button", { name: "revision date" }));
    expect(key("Revision date").getAttribute("aria-pressed")).toBe("true");
    expect(within(line).getByRole("button", { name: "page 2 boundary" })).toBeTruthy();
  });

  it("keeps the less common decisions under More, and shows several names on their own lines", async () => {
    const user = userEvent.setup();
    const two = record();
    two.current_record.manufacturers = [value("Made Up Works, Ltd", "q", 1), value("Other Works", "q", 1)];
    open(two);
    await found("Numbers");
    expect(Array.from(row("Manufacturer").querySelectorAll(".field-line"), (el) => el.textContent)).toEqual([
      "Made Up Works, Ltd",
      "Other Works",
    ]);
    expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "More" }));
    expect(screen.getByRole("menuitem", { name: "Undo" })).toBeTruthy();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("menu")).toBeNull();
  });

  it("uses short plain words on the to-check line without trailing (Document) or requires review", async () => {
    open(
      record({
        flagged_checks: [
          {
            doubt_id: "d1",
            check: "boundary_several_check",
            field: "Document",
            reason: "Multiple SDS in one file (SDS 2 of 2, pages 10-16); requires review",
          },
          {
            doubt_id: "d2",
            check: "kit_component_check",
            field: "Document",
            reason: "Part of a kit (component 2 of 2); requires review",
          },
          {
            doubt_id: "d3",
            check: "kit_record_check",
            field: "Document",
            reason: "Kit record derived from 2 components; requires review",
          },
        ],
      }),
    );
    const line = await screen.findByRole("group", { name: "Things to check" });
    expect(line.textContent).toBe("3 to check:kit summarymultiple SDSkit component");
    expect(line.textContent).not.toContain("(Document)");
    expect(line.textContent).not.toContain("requires review");
  });
});
