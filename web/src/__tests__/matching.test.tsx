import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { apiClient, matchingApi } from "../api/client";
import type { MatchingView } from "../api/matchingTypes";
import { MOCK_META } from "../mocks/meta";

const VIEW: MatchingView = {
  record_id: "r1",
  run_id: "run_made_up",
  file_name: "made_up.pdf",
  lifecycle: "Approved",
  values: {
    title: "Invented Sealer",
    article_numbers: ["ZZ-1"],
    sds_numbers: [],
    company_names: ["Imaginary Polymers SA"],
    jurisdiction: "France",
    language: "English",
    revision_date: "",
    version: "",
  },
  blocked_reason: null,
  filing: null,
  text_note: null,
  reference: {
    outcome: "no_match",
    label: "No match",
    reasons: ["No document on record shares the product name or a number."],
    document_id: null,
    candidates: [],
  },
  companies: [
    {
      name: "Imaginary Polymers SA",
      also_printed: [],
      outcome: "new",
      summary: "Nothing in the archive agrees. This may be a new company.",
      candidates: [],
      printed_lines: [],
      printed_domains: [],
      printed_phones: [],
    },
  ],
  actions: [
    { value: "link_existing", label: "Link to a document on record" },
    { value: "new_document", label: "Add as a new document" },
  ],
  allowed_documents: [],
  allowed_products: [],
};

function open(path: string, view: MatchingView = VIEW) {
  vi.spyOn(apiClient, "getSession").mockResolvedValue({ user_id: "made-up-person", role: "user" });
  vi.spyOn(apiClient, "getMeta").mockResolvedValue(MOCK_META);
  vi.spyOn(apiClient, "listRuns").mockResolvedValue({ runs: [] });
  vi.spyOn(matchingApi, "getMatching").mockResolvedValue(view);
  window.history.pushState({}, "", path);
  render(<App />);
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("compare and file screen", () => {
  it("preselects nothing and creates only after the prepared record is approved", async () => {
    const prepare = vi.spyOn(matchingApi, "prepare").mockResolvedValue({
      action: "new_document",
      summary: ["Create document D-0004."],
      document_id: "D-0004",
      token: "t".repeat(64),
    });
    const create = vi.spyOn(matchingApi, "create").mockResolvedValue({} as never);
    open("/archive/records/r1");
    const user = userEvent.setup();

    const button = await screen.findByRole("button", { name: "Prepare record" });
    expect((button as HTMLButtonElement).disabled).toBe(true);
    const action = screen.getByLabelText("What to do");
    expect((action as HTMLSelectElement).value).toBe("");
    // Linking is not offered when no document can be this one.
    expect(screen.queryByRole("option", { name: "Link to a document on record" })).toBeNull();
    await user.selectOptions(action, "new_document");
    await user.selectOptions(screen.getByLabelText("Company on record for Imaginary Polymers SA"), "new");
    await user.type(screen.getByLabelText("City"), "Exampleville");
    expect((button as HTMLButtonElement).disabled).toBe(false);
    await user.click(button);

    await screen.findByText("Create document D-0004.");
    expect(create).not.toHaveBeenCalled();
    expect(prepare.mock.calls[0][1]).toMatchObject({ action: "new_document" });
    await user.click(screen.getByRole("button", { name: "Approve and create" }));
    await waitFor(() => expect(create).toHaveBeenCalledWith("r1", prepare.mock.calls[0][1], "t".repeat(64)));
  });

  it("drops the prepared record when a choice changes", async () => {
    vi.spyOn(matchingApi, "prepare").mockResolvedValue({
      action: "new_document",
      summary: ["Create document D-0004."],
      document_id: "D-0004",
      token: "t".repeat(64),
    });
    open("/archive/records/r1", VIEW);
    const user = userEvent.setup();
    await user.selectOptions(await screen.findByLabelText("What to do"), "new_document");
    const company = screen.getByLabelText("Company on record for Imaginary Polymers SA");
    await user.selectOptions(company, "new");
    await user.click(screen.getByRole("button", { name: "Prepare record" }));
    await screen.findByRole("button", { name: "Approve and create" });
    await user.type(screen.getByLabelText("City"), "A");
    expect(screen.queryByRole("button", { name: "Approve and create" })).toBeNull();
  });

  const KNOWN: MatchingView = {
    ...VIEW,
    can_add_address: true,
    companies: [
      {
        ...VIEW.companies[0],
        outcome: "check",
        candidates: [
          { company_id: "C-0001", name: "Imaginary Polymers SA", level: "check", summary: "", signals: [] },
        ],
      },
    ],
  };

  it("sends a new address for a company on record only when the person says it moved", async () => {
    const prepare = vi.spyOn(matchingApi, "prepare").mockResolvedValue({
      action: "new_document",
      summary: ["Create document D-0004."],
      document_id: "D-0004",
      token: "t".repeat(64),
    });
    open("/archive/records/r1", KNOWN);
    const user = userEvent.setup();
    await user.selectOptions(await screen.findByLabelText("What to do"), "new_document");
    const company = screen.getByLabelText("Company on record for Imaginary Polymers SA");
    await user.selectOptions(company, "C-0001");
    expect(screen.queryByLabelText("City")).toBeNull();
    await user.click(screen.getByRole("checkbox", { name: /has a new address/ }));
    await user.type(screen.getByLabelText("City"), "Exampleville");
    await user.click(screen.getByRole("button", { name: "Prepare record" }));
    await waitFor(() => expect(prepare).toHaveBeenCalled());
    expect(prepare.mock.calls[0][1].companies[0]).toMatchObject({ company_id: "C-0001", city: "Exampleville" });

    // Choosing again clears what was typed, so no address is added without being asked for.
    await user.selectOptions(company, "new");
    await user.selectOptions(company, "C-0001");
    await user.click(screen.getByRole("button", { name: "Prepare record" }));
    await waitFor(() => expect(prepare).toHaveBeenCalledTimes(2));
    expect(prepare.mock.calls[1][1].companies[0].city).toBe("");
  });

  it("shows the warning of a prepared revision", async () => {
    vi.spyOn(matchingApi, "prepare").mockResolvedValue({
      action: "new_document",
      summary: ["Add this revision to document D-0001."],
      warning: "The comparison was unsure. Check that this belongs to document D-0001 before you approve.",
      document_id: "D-0001",
      token: "t".repeat(64),
    });
    open("/archive/records/r1", KNOWN);
    const user = userEvent.setup();
    await user.selectOptions(await screen.findByLabelText("What to do"), "new_document");
    await user.selectOptions(screen.getByLabelText("Company on record for Imaginary Polymers SA"), "C-0001");
    await user.click(screen.getByRole("button", { name: "Prepare record" }));
    expect((await screen.findByRole("alert")).textContent).toContain("Warning: The comparison was unsure.");
  });

  it("shows why a record cannot be filed and keeps the choices locked", async () => {
    open("/archive/records/r1", { ...VIEW, blocked_reason: "Approve the record in review first." });
    expect(await screen.findByText("Approve the record in review first.")).toBeTruthy();
    expect((screen.getByLabelText("What to do") as HTMLSelectElement).disabled).toBe(true);
  });

  it("lists the parts of a kit with their documents and links to each", async () => {
    open("/archive/records/r1", {
      ...VIEW,
      blocked_reason: "Approve and file every part of this kit first.",
      kit: {
        parts: [
          { record_id: "a", name: "Invented Sealer Part A", state: "Filed", document_id: "D-0004", revision_date: "01/02/2024" },
          { record_id: "b", name: "Invented Sealer Part B", state: "Not filed yet", document_id: "", revision_date: "" },
        ],
      },
    });
    const first = await screen.findByRole("link", { name: "Invented Sealer Part A" });
    expect(first.getAttribute("href")).toBe("/archive/records/a");
    expect(first.closest("li")?.textContent).toContain("Filed as D-0004. Revision date: 01/02/2024.");
    const second = screen.getByRole("link", { name: "Invented Sealer Part B" });
    expect(second.closest("li")?.textContent).toContain("Not filed yet. Revision date: Not found.");
  });
});

describe("a record not yet compared", () => {
  it("is compared when its page opens", async () => {
    const compare = vi.spyOn(matchingApi, "compare").mockResolvedValue(VIEW);
    open("/archive/records/r1", { ...VIEW, reference: null, companies: [] });
    expect(await screen.findByRole("button", { name: "Prepare record" })).toBeTruthy();
    expect(compare).toHaveBeenCalledWith("r1");
  });

  it("is not compared while it cannot be filed", async () => {
    const compare = vi.spyOn(matchingApi, "compare");
    open("/archive/records/r1", {
      ...VIEW, reference: null, companies: [], blocked_reason: "Approve the record in review first.",
    });
    expect(await screen.findByText("Approve the record in review first.")).toBeTruthy();
    expect(compare).not.toHaveBeenCalled();
  });
});

describe("archive screen", () => {
  it("lists approved records with their state", async () => {
    vi.spyOn(matchingApi, "getArchive").mockResolvedValue({
      records: [{ record_id: "r1", file_name: "made_up.pdf", title: "Invented Sealer", document_id: null, verified: null }],
      documents: [],
      companies: [],
    });
    open("/archive");
    const link = await screen.findByRole("link", { name: "made_up.pdf" });
    expect(link.getAttribute("href")).toBe("/archive/records/r1");
    expect(screen.getByText("Not filed")).toBeTruthy();
  });

  it("shows which documents a kit document holds", async () => {
    vi.spyOn(matchingApi, "getArchive").mockResolvedValue({
      records: [],
      documents: [{
        document_id: "D-0006", product_id: "P-0006", product_name: "Invented Sealer", article_numbers: [],
        company_names: [], parts: ["Part A", "Part B"], component_ids: ["D-0004", "D-0005"], sds_numbers: [],
        jurisdiction: "France", language: "English", revisions: [],
      }],
      companies: [],
    });
    open("/archive");
    expect(await screen.findByText("Invented Sealer (kit of D-0004, D-0005)")).toBeTruthy();
  });
});
