import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import type { MetaResponse } from "../api/types";
import { MOCK_META } from "../mocks/meta";

type RouteHandler =
  | { status: number; body: unknown }
  | ((url: string, init?: RequestInit) => { status: number; body: unknown });

function makeMeta(): MetaResponse {
  return {
    ...MOCK_META,
    lifecycle_values: ["Not reviewed", "In review", "Approved", "Sent back", "Exported", "Not an SDS", "Left unresolved"],
    finished_lifecycles: ["Approved", "Sent back", "Not an SDS", "Left unresolved", "Exported"],
  };
}

function installMockFetch(routes: Record<string, RouteHandler>) {
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
    const method = (init?.method ?? "GET").toUpperCase();
    const path = url.replace(/^https?:\/\/[^/]+/, "").split("?")[0];
    const handler = routes[`${method} ${path}`];
    if (!handler) {
      return new Response(JSON.stringify({ detail: `Unhandled ${method} ${path}` }), {
        status: 404,
        headers: { "Content-Type": "application/json" },
      });
    }
    const res = typeof handler === "function" ? handler(url, init) : handler;
    return new Response(JSON.stringify(res.body), {
      status: res.status,
      headers: { "Content-Type": "application/json" },
    });
  });
}

describe("Screens: Search, Run history, Downloads, Quality", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("Search page filters records, shows no-results guidance, and resets filters", async () => {
    let searchCalls = 0;
    installMockFetch({
      "GET /api/session": { status: 200, body: { user_id: "owner" } },
      "GET /api/meta": { status: 200, body: makeMeta() },
      "GET /api/search": (url) => {
        searchCalls += 1;
        if (url.includes("q=nomatch")) {
          return { status: 200, body: { total: 0, limit: 50, offset: 0, rows: [] } };
        }
        return {
          status: 200,
          body: {
            total: 1,
            limit: 50,
            offset: 0,
            rows: [
              {
                record_id: "rec_1",
                run_id: "run_1",
                file_id: "file_1",
                file_name: "alpha.pdf",
                page_from: 1,
                page_to: 2,
                system_status: "Needs Review",
                lifecycle: "Not reviewed",
                reason_count: 1,
                doc_type: "SDS",
                title: "Alpha Solvent",
                manufacturer: "Acme",
                supplier: "ChemSupply",
                updated_at: "2026-12-16T10:00:00Z",
                run_created_at: "2026-12-16T09:50:00Z",
                run_status: "finished",
              },
            ],
          },
        };
      },
    });

    window.history.pushState({}, "", "/records");
    const user = userEvent.setup();
    render(<App />);

    await waitFor(() => expect(screen.getByRole("heading", { name: /Search records/i })).toBeTruthy());
    expect(screen.getByText(/Alpha Solvent/i)).toBeTruthy();

    const input = screen.getByLabelText(/^Search$/i);
    await user.type(input, "nomatch");
    await waitFor(() => expect(screen.getByText(/No matching records found/i)).toBeTruthy());
    expect(searchCalls).toBeGreaterThanOrEqual(2);

    await user.click(screen.getAllByRole("button", { name: /Reset filters/i })[0]);
    await waitFor(() => expect(screen.getByText(/Alpha Solvent/i)).toBeTruthy());
  });

  it("Run history supports delete with confirm/409 refusal, single-file rerun with replace_edits/409, and empty state", async () => {
    let runs = [
      {
        run_id: "run_1",
        batch_id: "b1",
        status: "finished",
        status_label: "Finished",
        message: "Run completed.",
        model_name: "gemini-3.8-flash",
        budget_usd: 1.5,
        spend_usd: 0.25,
        spend_inr: 21.25,
        created_at: "2026-12-16T10:00:00Z",
        updated_at: "2026-12-16T10:05:00Z",
        file_count: 1,
      },
    ];
    let rejectDeleteOnce = true;
    let rejectRerunOnce = true;

    installMockFetch({
      "GET /api/session": { status: 200, body: { user_id: "owner" } },
      "GET /api/meta": { status: 200, body: makeMeta() },
      "GET /api/runs": () => ({ status: 200, body: { runs } }),
      "GET /api/runs/run_1": {
        status: 200,
        body: {
          run_id: "run_1",
          status: "finished",
          message: "Run completed.",
          model_name: "gemini-3.8-flash",
          budget_usd: 1.5,
          spend_usd: 0.25,
          spend_inr: 21.25,
          files: [{ file_id: "f_1", name: "alpha.pdf", status: "done", extraction_status: "Needs Review" }],
        },
      },
      "POST /api/runs/run_1/files/f_1/rerun": () => {
        if (rejectRerunOnce) {
          rejectRerunOnce = false;
          return { status: 409, body: { detail: "Re-running this file would replace human edits." } };
        }
        return { status: 202, body: { run_id: "run_1", file_id: "f_1", status: "running" } };
      },
      "DELETE /api/runs/run_1": () => {
        if (rejectDeleteOnce) {
          rejectDeleteOnce = false;
          return { status: 409, body: { detail: "Cannot delete a running run." } };
        }
        runs = [];
        return { status: 200, body: { run_id: "run_1", deleted: true } };
      },
    });

    window.history.pushState({}, "", "/runs");
    const user = userEvent.setup();
    render(<App />);

    await waitFor(() => expect(screen.getByRole("heading", { name: /^Run history$/i })).toBeTruthy());
    expect(screen.getByText(/run_1/i)).toBeTruthy();

    // Open Re-run file dialog, see cost/edits notice, hit 409 refusal, then close
    await user.click(screen.getByRole("button", { name: /^Re-run file$/i }));
    await waitFor(() => expect(screen.getByRole("dialog")).toBeTruthy());
    const replaceCheckbox = screen.getByRole("checkbox", {
      name: /Replace human edits and review decisions on this file/i,
    }) as HTMLInputElement;
    expect(replaceCheckbox.checked).toBe(false);
    await user.click(screen.getByRole("button", { name: /Confirm re-run/i }));
    await waitFor(() => expect(screen.getByText(/Re-running this file would replace human edits\./i)).toBeTruthy());
    await user.click(replaceCheckbox);
    expect(
      screen.getByText(/Replacing edits permanently deletes human edits, lifecycle approvals, and earlier review decisions/i),
    ).toBeTruthy();
    await user.click(screen.getByRole("button", { name: /^Cancel$/i }));

    // Open Delete dialog, see removal notice, hit 409 refusal, then confirm -> empty state
    await user.click(screen.getByRole("button", { name: /^Delete$/i }));
    await waitFor(() => expect(screen.getByText(/monthly spend ledger keeps its amounts/i)).toBeTruthy());
    await user.click(screen.getByRole("button", { name: /Confirm delete/i }));
    await waitFor(() => expect(screen.getByText(/Cannot delete a running run\./i)).toBeTruthy());

    await user.click(screen.getByRole("button", { name: /Confirm delete/i }));
    await waitFor(() => expect(screen.getByText(/No runs yet/i)).toBeTruthy());
  });

  it("Downloads page shows Ready only & Everything with status, failed state, and saved exports on disk", async () => {
    installMockFetch({
      "GET /api/session": { status: 200, body: { user_id: "owner" } },
      "GET /api/meta": { status: 200, body: makeMeta() },
      "GET /api/runs": {
        status: 200,
        body: {
          runs: [
            {
              run_id: "run_1",
              batch_id: "b1",
              status: "finished",
              status_label: "Finished",
              message: "",
              model_name: "gemini-3.8-flash",
              budget_usd: null,
              spend_usd: 0.1,
              spend_inr: 8.5,
              created_at: "2026-12-16T10:00:00Z",
              updated_at: "2026-12-16T10:01:00Z",
              file_count: 1,
            },
          ],
        },
      },
      "GET /api/exports": {
        status: 200,
        body: {
          exports: [
            {
              run_id: "run_1",
              filename: "run_run_1_everything.xlsx",
              format: "xlsx",
              size_bytes: 2048,
              created_at: "2026-12-16T10:02:00Z",
              download_url: "/api/runs/run_1/exports/run_run_1_everything.xlsx",
            },
          ],
        },
      },
      "POST /api/runs/run_1/export": { status: 500, body: { detail: "Export build failed." } },
    });

    window.history.pushState({}, "", "/downloads");
    const user = userEvent.setup();
    render(<App />);

    await waitFor(() => expect(screen.getByRole("heading", { name: /^Downloads$/i })).toBeTruthy());
    expect(screen.getByRole("heading", { name: /^Ready only$/i })).toBeTruthy();
    expect(screen.getByRole("heading", { name: /^Ready, not yet approved$/i })).toBeTruthy();
    expect(screen.getByText(/Only records a person approved\./i)).toBeTruthy();
    expect(screen.getByRole("heading", { name: /Everything with status/i })).toBeTruthy();
    expect(screen.getByText(/run_run_1_everything\.xlsx/i)).toBeTruthy();

    await user.click(screen.getAllByRole("button", { name: /Download Excel/i })[0]);
    await waitFor(() => expect(screen.getByText(/Export build failed\./i)).toBeTruthy());
  });

  it("Quality page renders Not enough data state and period filter without invented accuracy", async () => {
    installMockFetch({
      "GET /api/session": { status: 200, body: { user_id: "owner" } },
      "GET /api/meta": { status: 200, body: makeMeta() },
      "GET /api/quality": (url) => {
        if (url.includes("period=7d")) {
          return {
            status: 200,
            body: {
              period: "7d",
              total_records: 2,
              not_enough_data: true,
              min_records_for_summary: 5,
              status_counts: { Ready: 1, "Needs Review": 1, "Not an SDS": 0, Failed: 0 },
              lifecycle_counts: {},
              edited_records_count: 0,
              approved_without_edit_count: 1,
              approved_with_edit_count: 0,
              sent_back_count: 0,
            },
          };
        }
        return {
          status: 200,
          body: {
            period: "all",
            total_records: 6,
            not_enough_data: false,
            min_records_for_summary: 5,
            status_counts: { Ready: 4, "Needs Review": 2, "Not an SDS": 0, Failed: 0 },
            lifecycle_counts: { Approved: 4, "In review": 2 },
            edited_records_count: 1,
            approved_without_edit_count: 3,
            approved_with_edit_count: 1,
            sent_back_count: 0,
          },
        };
      },
    });

    window.history.pushState({}, "", "/quality");
    const user = userEvent.setup();
    render(<App />);

    await waitFor(() => expect(screen.getByRole("heading", { name: /Quality and review outcomes/i })).toBeTruthy());
    expect(screen.getByText("6")).toBeTruthy();
    expect(screen.queryByText(/accuracy/i)).toBeNull();

    await user.selectOptions(screen.getByLabelText(/Period/i), "7d");
    await waitFor(() => expect(screen.getByText(/Not enough data/i)).toBeTruthy());
  });
});
