import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import type { MetaResponse } from "../api/types";
import { MOCK_META } from "../mocks/meta";
import { largestRemainderPercentages } from "../utils/percentages";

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

describe("QualityPage stale/shares and SignInPage hardcoded footer", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });
  it("computes largest-remainder shares summing to 100 (or 0 when total is 0)", () => {
    expect(largestRemainderPercentages([1, 1, 1])).toEqual([34, 33, 33]);
    expect(largestRemainderPercentages([1, 1, 1]).reduce((a, b) => a + b, 0)).toBe(100);

    expect(largestRemainderPercentages([2, 3, 5])).toEqual([20, 30, 50]);
    expect(largestRemainderPercentages([2, 3, 5]).reduce((a, b) => a + b, 0)).toBe(100);

    expect(largestRemainderPercentages([0, 0, 0], 0)).toEqual([0, 0, 0]);
    expect(largestRemainderPercentages([7])).toEqual([100]);
  });

  it("clears previous period numbers on QualityPage when switching period fails", async () => {
    installMockFetch({
      "GET /api/session": { status: 200, body: { user_id: "owner" } },
      "GET /api/meta": { status: 200, body: makeMeta() },
      "GET /api/quality": (url) => {
        if (url.includes("period=7d")) {
          return { status: 500, body: { detail: "Quality query failed." } };
        }
        return {
          status: 200,
          body: {
            period: "all",
            total_records: 3,
            not_enough_data: false,
            min_records_for_summary: 5,
            status_counts: { Ready: 1, "Needs Review": 1, "Not an SDS": 1, Failed: 0 },
            lifecycle_counts: { Approved: 2, "In review": 1 },
            edited_records_count: 1,
            approved_without_edit_count: 1,
            approved_with_edit_count: 1,
            sent_back_count: 0,
          },
        };
      },
    });

    window.history.pushState({}, "", "/quality");
    const user = userEvent.setup();
    render(<App />);

    await waitFor(() => expect(screen.getByRole("heading", { name: "Counts by status" })).toBeTruthy());
    expect(screen.getByText("34%")).toBeTruthy();

    await user.selectOptions(screen.getByLabelText("Period"), "7d");
    await waitFor(() => expect(screen.getByText("Could not load quality counts")).toBeTruthy());
    expect(screen.queryByText("Counts by status")).toBeNull();
    expect(screen.queryByText("34%")).toBeNull();
    expect(screen.getByRole("button", { name: "Retry" })).toBeTruthy();
  });

  it("renders SignInPage without hardcoded v1.0 or Single account text", async () => {
    installMockFetch({
      "GET /api/session": { status: 401, body: { detail: "Not signed in." } },
    });

    window.history.pushState({}, "", "/signin");
    render(<App />);

    await waitFor(() => expect(screen.getByRole("heading", { name: "HazSheet" })).toBeTruthy());
    expect(screen.queryByText("v1.0")).toBeNull();
    expect(screen.queryByText("Single account")).toBeNull();
  });
});
