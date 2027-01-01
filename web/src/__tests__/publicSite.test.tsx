import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import App from "../App";
import { apiClient } from "../api/client";

function reply(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

describe("public site", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("shows the homepage, not a sign in form, to someone signed out", async () => {
    window.history.pushState({}, "", "/");
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) =>
        String(url).endsWith("/api/public")
          ? reply({
              public: true,
              limits: {
                max_files_per_run: 1,
                max_file_bytes: 2097152,
                max_pages_per_file: 5,
                runs_per_visitor_per_day: 3,
                data_ttl_minutes: 60,
              },
            })
          : reply({ detail: "Not authenticated" }, 401),
      ),
    );
    render(<App />);
    expect(await screen.findByRole("button", { name: "Try the demo" })).toBeTruthy();
    expect(screen.queryByLabelText(/Password/)).toBeNull();
    expect(screen.getByText(/one PDF of up to 5 pages and 2 MB/)).toBeTruthy();
  });

  it("sends a visitor's own key only with the run request, and only when there is one", async () => {
    const calls: [string, RequestInit][] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init: RequestInit) => {
        calls.push([url, init]);
        return reply({ run_id: "r", status: "running" }, 202);
      }),
    );
    await apiClient.startRun("b", { confirm: true, budget_usd: null }, "made-up-key");
    await apiClient.startRun("b", { confirm: true, budget_usd: null });
    expect(new Headers(calls[0][1].headers).get("X-Gemini-Key")).toBe("made-up-key");
    expect(calls[0][1].body).not.toContain("made-up-key");
    expect(new Headers(calls[1][1].headers).has("X-Gemini-Key")).toBe(false);
  });
});
