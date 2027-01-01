import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import type { MetaResponse, ReviewRecord } from "../api/types";
import { MOCK_META } from "../mocks/meta";

type RouteHandler =
  | { status: number; body: unknown }
  | (() => { status: number; body: unknown });

function makeMeta(): MetaResponse {
  return {
    ...MOCK_META,
    lifecycle_values: ["Not reviewed", "In review", "Approved", "Sent back", "Exported", "Not an SDS", "Left unresolved"],
    finished_lifecycles: ["Approved", "Sent back", "Not an SDS", "Left unresolved", "Exported"],
  };
}

function makeReviewRecord(overrides: Partial<ReviewRecord> = {}): ReviewRecord {
  return {
    record_id: "rec_detail_1",
    run_id: "run_1",
    file_id: "file_1",
    file_name: "sample.pdf",
    page_from: 1,
    page_to: 3,
    system_status: "Needs Review",
    lifecycle: "Approved",
    is_read_only: false,
    version: 1,
    original_record: {
      doc_type: "SDS",
      title: { value: "Test Solvent", as_written: "Test Solvent", page: 1, quote: "Test Solvent", basis: "explicit" },
    },
    current_record: {
      doc_type: "SDS",
      title: { value: "Test Solvent", as_written: "Test Solvent", page: 1, quote: "Test Solvent", basis: "explicit" },
    },
    flagged_checks: [],
    flagged_checks_note: "Checks not listed here are not shown as passed.",
    last_note: null,
    updated_by: "owner",
    updated_at: "2026-12-16T10:00:00Z",
    events: [],
    ...overrides,
  };
}

function installMockFetch(routes: Record<string, RouteHandler>) {
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.pathname : input.url;
    const method = (init?.method ?? "GET").toUpperCase();
    const path = url.replace(/^https?:\/\/[^/]+/, "").split("?")[0];
    const handler = routes[`${method} ${path}`];
    if (!handler) {
      return new Response(JSON.stringify({ detail: `Unhandled ${method} ${path}` }), {
        status: 404,
        headers: { "Content-Type": "application/json" },
      });
    }
    const res = typeof handler === "function" ? handler() : handler;
    return new Response(JSON.stringify(res.body), {
      status: res.status,
      headers: { "Content-Type": "application/json" },
    });
  });
}

function makeHomeEmpty() {
  return {
    waiting_for_review_count: 0,
    waiting_records: [],
    failed_files_count: 0,
    failed_files: [],
    running_runs: [],
    recent_runs: [],
    monthly_spend: {
      month: "2026-12",
      month_timezone: "local",
      spend_usd: 0,
      spend_inr: 0,
      limit_usd: null,
      limit_inr: null,
      call_count: 0,
    },
  };
}

function makeHomePopulated() {
  return {
    waiting_for_review_count: 6,
    waiting_records: [
      {
        record_id: "rec_wait_1",
        run_id: "run_active_1",
        file_id: "file_1",
        file_name: "epoxy_kit.pdf",
        page_from: 1,
        page_to: 12,
        title: "Epoxy Resin Kit",
        lifecycle: "In review",
        flagged_reasons: ["Revision date mismatch"],
        updated_at: "2026-12-16T10:01:00Z",
      },
    ],
    failed_files_count: 2,
    failed_files: [
      {
        record_id: "rec_fail_1",
        run_id: "run_active_1",
        file_id: "file_2",
        file_name: "corrupt_scan.pdf",
        reason: "Model response invalid",
        updated_at: "2026-12-16T10:01:00Z",
      },
    ],
    running_runs: [
      {
        run_id: "run_active_1",
        batch_id: "b1",
        status: "running",
        status_label: "Running",
        message: "",
        model_name: "gemini-3.8-flash",
        budget_usd: 2.0,
        spend_usd: 0.45,
        spend_inr: 38.25,
        files_done: 2,
        files_total: 4,
        created_at: "2026-12-16T10:00:00Z",
        updated_at: "2026-12-16T10:01:00Z",
        file_count: 4,
      },
    ],
    recent_runs: [
      {
        run_id: "run_active_1",
        batch_id: "b1",
        status: "running",
        status_label: "Running",
        message: "",
        model_name: "gemini-3.8-flash",
        budget_usd: 2.0,
        spend_usd: 0.45,
        spend_inr: 38.25,
        created_at: "2026-12-16T10:00:00Z",
        updated_at: "2026-12-16T10:01:00Z",
        file_count: 4,
      },
    ],
    monthly_spend: {
      month: "2026-12",
      month_timezone: "local",
      spend_usd: 1.5,
      spend_inr: 127.5,
      limit_usd: 2.0,
      limit_inr: 170.0,
      call_count: 3,
    },
  };
}

describe("Home and Record Detail pages", () => {
  beforeEach(() => {
    window.history.pushState({}, "", "/");
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders Home as landing page with nav item and useful first-use empty state", async () => {
    installMockFetch({
      "GET /api/session": { status: 200, body: { user_id: "owner" } },
      "GET /api/meta": { status: 200, body: makeMeta() },
      "GET /api/home": { status: 200, body: makeHomeEmpty() },
    });

    render(<App />);
    await waitFor(() => expect(screen.getByRole("heading", { name: /^Home$/i })).toBeTruthy());
    expect(screen.getByRole("link", { name: /^Home$/i })).toBeTruthy();
    expect(screen.getAllByRole("link", { name: /^New run$/i }).length).toBeGreaterThan(0);
    expect(screen.getByText(/Start your first run/i)).toBeTruthy();
  });

  it("renders populated Home summary with running spend vs budget, month spend, and error retry", async () => {
    let calls = 0;
    installMockFetch({
      "GET /api/session": { status: 200, body: { user_id: "owner" } },
      "GET /api/meta": { status: 200, body: makeMeta() },
      "GET /api/home": () => {
        calls += 1;
        if (calls === 1) {
          return { status: 500, body: { detail: "Store unavailable" } };
        }
        return { status: 200, body: makeHomePopulated() };
      },
    });

    const user = userEvent.setup();
    render(<App />);
    await waitFor(() => expect(screen.getByText(/Store unavailable/i)).toBeTruthy());
    await user.click(screen.getByRole("button", { name: /Retry/i }));

    await waitFor(() => expect(screen.getByText("6 waiting for review")).toBeTruthy());
    expect(screen.getByRole("link", { name: /Start reviewing \(6\)/i }).getAttribute("href")).toBe(
      "/runs/run_active_1/review",
    );
    expect(screen.getByRole("heading", { name: /Records waiting for review/i })).toBeTruthy();
    expect(screen.getByText(/Epoxy Resin Kit/i)).toBeTruthy();
    expect(screen.getByText(/Revision date mismatch/i)).toBeTruthy();
    expect(screen.getByRole("heading", { name: /Runs in progress/i })).toBeTruthy();
    expect(screen.getByRole("heading", { name: /Failed files/i })).toBeTruthy();
    expect(screen.getByText(/corrupt_scan\.pdf/i)).toBeTruthy();
    expect(screen.getByText(/Model response invalid/i)).toBeTruthy();
    expect(screen.getAllByText(/\$0\.45 \/ \$2\.00/).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/\$1\.50 \/ \$2\.00/).length).toBeGreaterThan(0);
    expect(screen.getAllByText("Running").length).toBeGreaterThan(0);
  });

  it("renders Record Detail with flagged checks disclaimer, hostile text escaped, history, and reopen with 409 conflict", async () => {
    const rec = makeReviewRecord({
      record_id: "rec_detail_1",
      run_id: "run_1",
      lifecycle: "Approved",
      version: 3,
      last_note: "<script>alert(1)</script>Checked against section 1",
      flagged_checks: [
        {
          check: "quote_mismatch",
          reason: "Quote not found on page 1",
          field: "title",
          page: 1,
        },
      ],
      flagged_checks_note: "Checks not listed here are not shown as passed.",
      allowed_transitions: ["In review", "Sent back"],
      events: [
        {
          event_id: 1,
          event_type: "edit",
          field_name: "title",
          old_value: "Old <b>Title</b>",
          new_value: "New Title",
          note: null,
          user_id: "owner",
          created_at: "2026-12-16T11:00:00Z",
          undone: false,
        },
        {
          event_id: 2,
          event_type: "lifecycle",
          field_name: null,
          old_value: "In review",
          new_value: "Approved",
          note: "Verified",
          user_id: "owner",
          created_at: "2026-12-16T11:05:00Z",
          undone: false,
        },
      ],
    });

    let conflictOnce = true;
    let getCalls = 0;
    const reopened = {
      ...rec,
      lifecycle: "In review",
      version: 4,
      allowed_transitions: ["Approved", "Sent back", "Not an SDS", "Left unresolved"],
    };

    installMockFetch({
      "GET /api/session": { status: 200, body: { user_id: "owner" } },
      "GET /api/meta": { status: 200, body: makeMeta() },
      "GET /api/records/rec_detail_1": () => {
        getCalls += 1;
        if (getCalls >= 2) {
          return { status: 200, body: { ...rec, version: 3 } };
        }
        return { status: 200, body: rec };
      },
      "POST /api/records/rec_detail_1/lifecycle": () => {
        if (conflictOnce) {
          conflictOnce = false;
          return { status: 409, body: { detail: "Record changed elsewhere." } };
        }
        return { status: 200, body: reopened };
      },
    });

    window.history.pushState({}, "", "/runs/run_1/records/rec_detail_1/detail");
    const user = userEvent.setup();
    render(<App />);

    await waitFor(() => expect(screen.getByRole("heading", { name: /Test Solvent/i })).toBeTruthy());
    expect(screen.getByText(/Checks not listed here are not shown as passed\./i)).toBeTruthy();
    expect(screen.getByText(/Quote not found on page 1/i)).toBeTruthy();
    expect(screen.queryByText(/quote_mismatch:/i)).toBeNull();
    expect(screen.getByText(/<script>alert\(1\)<\/script>Checked against section 1/)).toBeTruthy();
    expect(screen.getByText(/Old <b>Title<\/b>/)).toBeTruthy();
    expect(screen.getByRole("link", { name: /Open original file/i }).getAttribute("href")).toBe(
      "/api/runs/run_1/files/file_1",
    );

    // Keyboard 'r' triggers Reopen -> hits 409 conflict -> Reload -> click Reopen succeeds
    await user.keyboard("r");
    await waitFor(() => expect(screen.getByText(/Record changed elsewhere\./i)).toBeTruthy());
    await user.click(screen.getByRole("button", { name: /^Reload$/i }));
    await waitFor(() => expect(screen.queryByText(/Record changed elsewhere\./i)).toBeNull());

    await user.click(screen.getByRole("button", { name: /^Reopen$/i }));
    await waitFor(() => expect(screen.getByText(/Record reopened for review\./i)).toBeTruthy());
  });
});
