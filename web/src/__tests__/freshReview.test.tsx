import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { ApiClientError, apiClient } from "../api/client";
import type { ReviewRecord } from "../api/types";
import { MOCK_META } from "../mocks/meta";

vi.mock("../components/PageViewer", () => ({ PageViewer: () => <div data-testid="mock-page-viewer" /> }));

const META = {
  ...MOCK_META,
  lifecycle_values: ["Not reviewed", "In review", "Approved", "Exported"],
  finished_lifecycles: ["Approved", "Exported"],
  lifecycle_roles: { ...MOCK_META.lifecycle_roles, approve: "Approved" },
};

function record(overrides: Partial<ReviewRecord> = {}): ReviewRecord {
  return {
    record_id: "rec-1",
    run_id: "run-9",
    file_id: "file-1",
    file_name: "made_up.pdf",
    page_from: 1,
    page_to: 1,
    system_status: "Needs Review",
    lifecycle: "In review",
    is_read_only: false,
    allowed_transitions: ["Approved", "In review"],
    version: 3,
    original_record: { title: { value: "Made Up" } },
    current_record: { title: { value: "Made Up", page: 1 } },
    flagged_checks: [],
    flagged_checks_note: "",
    last_note: null,
    updated_by: "owner",
    updated_at: "2026-12-19T10:00:00Z",
    ...overrides,
  };
}

function open(path: string, rows: ReviewRecord[] = [record()]) {
  vi.spyOn(apiClient, "getSession").mockResolvedValue({ user_id: "owner" });
  vi.spyOn(apiClient, "getMeta").mockResolvedValue(META);
  vi.spyOn(apiClient, "getSettings").mockRejectedValue(new ApiClientError(404, "No settings"));
  vi.spyOn(apiClient, "getMonthlySpend").mockRejectedValue(new ApiClientError(404, "No spend"));
  vi.spyOn(apiClient, "getReviewRecords").mockResolvedValue({ records: rows });
  vi.spyOn(apiClient, "getReviewRecord").mockResolvedValue(rows[0]);
  vi.spyOn(apiClient, "getRecordPositions").mockRejectedValue(new ApiClientError(404, "None"));
  vi.spyOn(apiClient, "getFilePages").mockResolvedValue({ pages: [{ page: 1, kind: "text" }] });
  window.history.pushState({}, "", path);
  render(<App />);
}

const RUN = {
  run_id: "run-9",
  batch_id: "b1",
  status: "stopped",
  message: "Run stopped by user.",
  model_name: "made-up",
  files_to_send: 1,
  spend_usd: 0,
  spend_inr: 0,
  budget_usd: null,
  budget_inr: null,
  created_at: "2026-12-19T10:00:00Z",
  updated_at: "2026-12-19T10:00:00Z",
  needs_no_cap: true,
  files: [{ file_id: "file-1", name: "made_up.pdf", status: "finished", extraction_status: "Ready" }],
};

const confirmButton = (name: string) => screen.getByRole("button", { name }) as HTMLButtonElement;

describe("fresh review fixes", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    window.history.pushState({}, "", "/");
  });

  it("re-runs without a cap only after the tick, and forgets the tick on close", async () => {
    const user = userEvent.setup();
    vi.spyOn(apiClient, "listRuns").mockResolvedValue({
      runs: [{ ...RUN, file_count: 1, status: "finished" }],
    });
    vi.spyOn(apiClient, "getRun").mockResolvedValue(RUN);
    const rerun = vi.spyOn(apiClient, "rerunFile").mockResolvedValue({ run_id: "run-9", file_id: "file-1", status: "running" });
    open("/runs");
    await user.click(await screen.findByRole("button", { name: "Re-run file" }));
    await waitFor(() => expect(screen.getByRole("checkbox", { name: /limit/i })).toBeTruthy());
    expect(confirmButton("Confirm re-run").disabled).toBe(true);
    await user.click(screen.getByRole("checkbox", { name: /limit/i }));
    expect(confirmButton("Confirm re-run").disabled).toBe(false);
    fireEvent.keyDown(document.body, { key: "Escape" });
    await user.click(screen.getByRole("button", { name: "Re-run file" }));
    expect((screen.getByRole("checkbox", { name: /limit/i }) as HTMLInputElement).checked).toBe(false);
    expect(rerun).not.toHaveBeenCalled();
  });

  it("forgets the no-cap tick when the Resume dialog closes", async () => {
    const user = userEvent.setup();
    vi.spyOn(apiClient, "getRun").mockResolvedValue(RUN);
    open("/runs/run-9");
    await user.click((await screen.findAllByRole("button", { name: "Resume run" }))[0]);
    await user.click(screen.getByRole("checkbox", { name: /limit/i }));
    fireEvent.keyDown(document.body, { key: "Escape" });
    await user.click(screen.getAllByRole("button", { name: "Resume run" })[0]);
    expect((screen.getByRole("checkbox", { name: /limit/i }) as HTMLInputElement).checked).toBe(false);
  });

  it("recognises an earlier run's spending-limit message", async () => {
    vi.spyOn(apiClient, "getRun").mockResolvedValue({ ...RUN, message: "Run stopped: spending limit reached." });
    open("/runs/run-9");
    expect((await screen.findAllByText(/Stopped by the spending limit/)).length).toBeGreaterThan(0);
  });

  it("keeps Undo approval after the last record in the queue", async () => {
    const user = userEvent.setup();
    const lifecycle = vi
      .spyOn(apiClient, "transitionLifecycle")
      .mockResolvedValueOnce(record({ version: 4, lifecycle: "Approved", allowed_transitions: ["In review"] }))
      .mockResolvedValueOnce(record({ version: 5 }));
    open("/runs/run-9/records/rec-1");
    await user.click(await screen.findByRole("button", { name: "Approve" }));
    await user.click(await screen.findByRole("button", { name: "Undo approval" }));
    expect(lifecycle).toHaveBeenLastCalledWith("rec-1", { lifecycle: "In review", version: 4 });
    expect(await screen.findByRole("button", { name: "Approve" })).toBeTruthy();
  });

  it("shows a newer re-run result on the record page and sends the choice", async () => {
    const user = userEvent.setup();
    const resolve = vi.spyOn(apiClient, "resolveRerun").mockResolvedValue(record({ version: 4 }));
    open("/runs/run-9/records/rec-1", [record({ rerun_conflict: true, rerun_record: { title: { value: "New" } } })]);
    expect(await screen.findByRole("button", { name: "Take the new result" })).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Keep my version" }));
    expect(resolve).toHaveBeenCalledWith("rec-1", { choice: "keep", version: 3 });
    await waitFor(() => expect(screen.queryByRole("button", { name: "Keep my version" })).toBeNull());
  });

  it("lists an approved row with a newer result in the review queue", async () => {
    open("/runs/run-9/review", [record({ lifecycle: "Approved", is_finished: true, rerun_conflict: true })]);
    expect(await screen.findByText("Newer re-run result: decide on the record page")).toBeTruthy();
  });
});
