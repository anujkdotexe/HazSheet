import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { ApiClientError, apiClient } from "../api/client";
import type { PrecheckResponse } from "../api/types";
import { MOCK_META } from "../mocks/meta";

const MOCK_PRECHECK: PrecheckResponse = {
  batch_id: "batch-1",
  file_count: 2,
  files_to_run: 1,
  files: [
    {
      file_id: "f-over",
      name: "over_limit.pdf",
      size_bytes: 1024,
      pages: 35,
      over_page_limit: true,
      password_protected: false,
      damaged: false,
      scan_pages: 0,
      doubtful_pages: 0,
      text_pages: 35,
      listed_twice: false,
      duplicate_name: false,
      duplicate_content: false,
      will_run: false,
      reason: "Over page limit (35 > 30)",
    },
    {
      file_id: "f-ok",
      name: "good.pdf",
      size_bytes: 512,
      pages: 2,
      over_page_limit: false,
      password_protected: false,
      damaged: false,
      scan_pages: 0,
      doubtful_pages: 0,
      text_pages: 2,
      listed_twice: false,
      duplicate_name: false,
      duplicate_content: false,
      will_run: true,
      reason: null,
    },
  ],
  list_summary: {
    list_file_name: "list.xlsx",
    listed_count: 2,
    not_found: ["missing_doc.pdf"],
    multiple_matches: [{ name: "dup_doc.pdf", match_count: 2 }],
    skipped_files: ["extra_unlisted.pdf"],
  },
  estimate: {
    rough: true,
    note: "Rough estimate only for default mode.",
    files_to_run: 1,
    estimated_input_tokens: 1500,
    estimated_output_tokens: 900,
    estimated_seconds: 4.5,
    model: "fake-model",
    provider: "Google",
    is_local: false,
    currency: "INR",
    cost_status: "estimated",
    cost_usd: 0.0012,
    cost_inr: 0.1,
  },
};

function stubSpend() {
  return vi.spyOn(apiClient, "getMonthlySpend").mockResolvedValue({
    month: "2026-12",
    spend_usd: 1.5,
    spend_inr: 127.5,
    limit_usd: 20,
    limit_inr: 1700,
  });
}

describe("Sign-in, AppFrame, 401 expiry, and New run", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    window.history.pushState({}, "", "/");
    window.localStorage.clear();
    window.sessionStorage.clear();
  });

  it("shows plain sign-in on first visit (startup 401), never shows Fake model badge, storage clean, and 401 expiry recovery", async () => {
    const user = userEvent.setup();
    let authed = false;

    vi.spyOn(window, "fetch").mockImplementation(async (input) => {
      const url = typeof input === "string" ? input : input instanceof Request ? input.url : String(input);
      if (url.endsWith("/api/session")) {
        if (!authed) {
          return new Response(JSON.stringify({ detail: "Not authenticated" }), {
            status: 401,
            headers: { "content-type": "application/json" },
          });
        }
        return new Response(JSON.stringify({ user_id: "owner" }), {
          status: 200,
          headers: { "content-type": "application/json" },
        });
      }
      if (url.endsWith("/api/meta")) {
        if (!authed) {
          return new Response(JSON.stringify({ detail: "Not authenticated" }), {
            status: 401,
            headers: { "content-type": "application/json" },
          });
        }
        return new Response(JSON.stringify(MOCK_META), {
          status: 200,
          headers: { "content-type": "application/json" },
        });
      }
      return new Response(JSON.stringify({}), { status: 200, headers: { "content-type": "application/json" } });
    });

    stubSpend();
    vi.spyOn(apiClient, "signIn").mockImplementation(async (pw) => {
      if (pw !== "CorrectPass123!") {
        throw new ApiClientError(401, "Invalid credentials.");
      }
      authed = true;
      return { user_id: "owner" };
    });
    vi.spyOn(apiClient, "signOut").mockImplementation(async () => {
      authed = false;
      return { signed_out: true };
    });

    window.history.pushState({}, "", "/runs/new");
    render(<App />);

    // First visit: plain Sign in screen, brand h1 "HazSheet", NO navigation, NO Sign in link, NO expiry message, NO "Not authenticated" alert.
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "HazSheet" })).toBeTruthy();
    });
    expect(screen.queryByRole("heading", { name: "Sign in" })).toBeNull();
    expect(screen.queryByRole("navigation")).toBeNull();
    expect(screen.queryByRole("link", { name: /Sign in/i })).toBeNull();
    expect(screen.queryByRole("button", { name: "Display" })).toBeNull();
    expect(screen.queryByText(/Your session expired/i)).toBeNull();
    expect(screen.queryByText(/Not authenticated/i)).toBeNull();
    await waitFor(() => {
      expect(document.title).toContain("Sign in");
    });
    expect(document.activeElement).toBe(screen.getByRole("heading", { name: "HazSheet" }));

    const pwInput = screen.getByLabelText("Password") as HTMLInputElement;
    expect(pwInput.type).toBe("password");
    expect(pwInput.autocomplete).toBe("current-password");

    // Wrong password shows plain error
    await user.type(pwInput, "WrongPass");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    await waitFor(() => {
      expect(screen.getByRole("alert").textContent).toContain("Invalid credentials.");
    });

    vi.spyOn(apiClient, "getHome").mockResolvedValue({
      waiting_for_review_count: 0,
      failed_files_count: 0,
      running_runs: [],
      recent_runs: [],
      monthly_spend: { month: "2026-12", spend_usd: 0, spend_inr: 0, limit_usd: null, limit_inr: null },
    });
    // Correct password -> / (Home), then navigate to /runs/new, no Fake model badge
    await user.clear(pwInput);
    await user.type(pwInput, "CorrectPass123!");
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: /^Home$/i })).toBeTruthy();
      expect(document.title).toContain("Home");
    });
    await user.click(screen.getAllByRole("link", { name: /^New run$/i })[0]);

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: /New Run/i })).toBeTruthy();
      expect(document.title).toContain("New run");
    });
    expect(document.activeElement).toBe(screen.getByRole("heading", { name: /New Run/i }));
    expect(screen.queryByText("Fake model")).toBeNull();
    expect(screen.getByText(/owner/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Sign out" }).className).toContain("btn-link");
    expect(screen.getByRole("button", { name: "Add files" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Start run" })).toBeTruthy();
    const fileInputs = Array.from(document.querySelectorAll('input[type="file"]')) as HTMLInputElement[];
    expect(fileInputs.map((el) => el.getAttribute("accept"))).toEqual([".pdf", null, ".zip", ".xlsx"]); // null: the folder picker
    // Cap value cell is inside the Pre-Run Estimate card
    const estimateCard = screen.getByRole("article", { name: /Estimate/i });
    expect(estimateCard.contains(screen.getByLabelText(/Spending cap/i))).toBe(true);
    expect(window.localStorage.length).toBe(0);
    expect(window.sessionStorage.length).toBe(0);

    // Type draft budget, then simulate 401 expiry -> redirects to sign-in with expiry message & empty storage
    const budgetInput = screen.getByLabelText(/Spending cap/i) as HTMLInputElement;
    await user.type(budgetInput, "12.5");

    vi.spyOn(apiClient, "createBatch").mockRejectedValueOnce(new ApiClientError(401, "Not authenticated"));
    const pdfFile = new File(["%PDF-1.4"], "alpha.pdf", { type: "application/pdf" });
    const fileInput = document.querySelector('input[type="file"][multiple]') as HTMLInputElement;
    fireEvent.change(fileInput, { target: { files: [pdfFile] } });

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "HazSheet" })).toBeTruthy();
      expect(screen.getByText(/Your session expired/i)).toBeTruthy();
    });
    expect(window.localStorage.length).toBe(0);
    expect(window.sessionStorage.length).toBe(0);

    // Re-sign in lands on Home, navigate back to /runs/new and preserve unsent in-memory draft budget
    await user.type(screen.getByLabelText("Password"), "CorrectPass123!");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: /^Home$/i })).toBeTruthy();
    });
    await user.click(screen.getAllByRole("link", { name: /^New run$/i })[0]);
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: /New Run/i })).toBeTruthy();
    });
    expect((screen.getByLabelText(/Spending cap/i) as HTMLInputElement).value).toBe("12.5");

    // Sign out
    await user.click(screen.getByRole("button", { name: "Sign out" }));
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "HazSheet" })).toBeTruthy();
    });
  });

  it("hides raw file inputs from accessibility tree and supports keyboard flow", async () => {
    const user = userEvent.setup();
    vi.spyOn(apiClient, "getSession").mockResolvedValue({ user_id: "owner" });
    vi.spyOn(apiClient, "getMeta").mockResolvedValue(MOCK_META);
    stubSpend();

    window.history.pushState({}, "", "/runs/new");
    render(<App />);
    await waitFor(() => expect(screen.getByRole("heading", { name: /New Run/i })).toBeTruthy());

    expect(screen.queryByText("Fake model")).toBeNull();

    // Only the 4 visible upload buttons exist in the accessibility tree; hidden <input type="file"> are not exposed.
    expect(screen.queryByLabelText(/Choose PDF files/i)).toBeNull();
    expect(screen.queryByLabelText(/Choose ZIP archive/i)).toBeNull();
    expect(screen.queryByLabelText(/Choose Excel list/i)).toBeNull();
    const browseBtn = screen.getByRole("button", { name: "Browse files" });
    const chooseFolderBtn = screen.getByRole("button", { name: "Choose folder" });
    const chooseZipBtn = screen.getByRole("button", { name: "Choose ZIP" });
    const chooseListBtn = screen.getByRole("button", { name: "Choose Excel list" });

    browseBtn.focus();
    expect(document.activeElement).toBe(browseBtn);
    await user.tab();
    expect(document.activeElement).toBe(chooseFolderBtn);
    await user.tab();
    expect(document.activeElement).toBe(chooseZipBtn);
    await user.tab();
    expect(document.activeElement).toBe(chooseListBtn);
  });

  it("enforces upload concurrency <= 3, distinguishes 4xx Dismiss vs 5xx Retry, cleans hostile names, and verifies confirm dialog + 409", async () => {
    const user = userEvent.setup();
    vi.spyOn(apiClient, "getSession").mockResolvedValue({ user_id: "owner" });
    vi.spyOn(apiClient, "getMeta").mockResolvedValue(MOCK_META);
    stubSpend();
    vi.spyOn(apiClient, "createBatch").mockResolvedValue({
      batch_id: "batch-1",
      created_at: "2026-12-15T00:00:00Z",
      file_count: 0,
      total_bytes: 0,
      has_list: false,
    });

    let activeUploads = 0;
    let maxConcurrent = 0;
    let fail503Once = true;
    vi.spyOn(apiClient, "uploadBatchFiles").mockImplementation(async (_batchId, files, signal) => {
      activeUploads += 1;
      maxConcurrent = Math.max(maxConcurrent, activeUploads);
      await new Promise((resolve, reject) => {
        const timer = setTimeout(resolve, 25);
        signal?.addEventListener("abort", () => {
          clearTimeout(timer);
          reject(new DOMException("Aborted", "AbortError"));
        });
      });
      activeUploads -= 1;
      const f = files[0];
      if (f.name === "bad_refusal.pdf") {
        throw new ApiClientError(400, "<img src=x onerror=alert(1)> file is not a valid PDF");
      }
      if (fail503Once && f.name === "retry_503.pdf") {
        fail503Once = false;
        throw new ApiClientError(503, "Temporary service unavailable");
      }
      return {
        batch_id: "batch-1",
        added: [{ file_id: `id-${f.name}`, name: f.name, size_bytes: f.size }],
      };
    });
    const removeSpy = vi.spyOn(apiClient, "removeBatchFile").mockResolvedValue({ deleted: true, file_id: "id-f1.pdf" });
    vi.spyOn(apiClient, "precheckBatch").mockResolvedValue(MOCK_PRECHECK);
    const startSpy = vi
      .spyOn(apiClient, "startRun")
      .mockRejectedValueOnce(new ApiClientError(409, "<script>alert(1)</script> Monthly limit reached."))
      .mockResolvedValueOnce({ run_id: "run-42", status: "running" });

    window.history.pushState({}, "", "/runs/new");
    render(<App />);
    await waitFor(() => expect(screen.getByRole("heading", { name: /New Run/i })).toBeTruthy());

    const longName = `${"L".repeat(300)}.pdf`;
    const batchFiles = [
      new File(["%PDF"], "bad_refusal.pdf", { type: "application/pdf" }),
      new File(["%PDF"], "retry_503.pdf", { type: "application/pdf" }),
      new File(["%PDF"], "f1.pdf", { type: "application/pdf" }),
      new File(["%PDF"], "evil\u202Egnp.pdf", { type: "application/pdf" }),
      new File(["%PDF"], "zero\u200Bwidth.pdf", { type: "application/pdf" }),
      new File(["%PDF"], "<script>xss</script>.pdf", { type: "application/pdf" }),
      new File(["%PDF"], longName, { type: "application/pdf" }),
    ];
    const fileInput = document.querySelector('input[type="file"][multiple]') as HTMLInputElement;
    fireEvent.change(fileInput, { target: { files: batchFiles } });

    await waitFor(
      () => {
        expect(screen.getByText(/Temporary service unavailable/)).toBeTruthy();
        expect(screen.getByText(/file is not a valid PDF/)).toBeTruthy();
        expect(screen.getByText(/Over page limit \(35 > 30\)/)).toBeTruthy();
      },
      { timeout: 3000 },
    );
    // One merged file list (no separate "Upload queue" heading)
    expect(screen.queryByRole("heading", { name: /Upload queue/i })).toBeNull();
    expect(screen.getByRole("heading", { name: /File list/i })).toBeTruthy();

    // Concurrency never exceeded 3
    expect(maxConcurrent).toBeLessThanOrEqual(3);
    expect(maxConcurrent).toBeGreaterThanOrEqual(2);

    // 4xx refusal shows Dismiss (NO Retry); 503 shows Retry
    expect(screen.queryByRole("button", { name: /Retry bad_refusal\.pdf/i })).toBeNull();
    const dismissBtn = screen.getByRole("button", { name: /Dismiss bad_refusal\.pdf/i });
    await user.click(dismissBtn);
    await waitFor(() => {
      expect(screen.queryByText(/bad_refusal\.pdf/)).toBeNull();
    });

    // Retry 503 succeeds
    await user.click(screen.getByRole("button", { name: /Retry retry_503\.pdf/i }));
    await waitFor(() => {
      expect(screen.queryByText(/Temporary service unavailable/)).toBeNull();
    });

    // Hostile names cleaned: bidi U+202E and zero-width U+200B stripped, no DOM injection, 300-char truncated with full title
    expect(document.body.innerHTML).not.toContain("\u202E");
    expect(document.body.innerHTML).not.toContain("\u200B");
    expect(document.querySelectorAll("img").length).toBe(0);
    expect(document.querySelectorAll("script").length).toBe(0);
    expect(screen.getByText(/evilgnp\.pdf/)).toBeTruthy();
    expect(screen.getByText(/zerowidth\.pdf/)).toBeTruthy();
    const longCell = screen.getByTitle(longName);
    expect(longCell).toBeTruthy();
    expect(longCell.textContent?.length).toBeLessThan(200);

    // Remove uploaded file calls API
    await user.click(screen.getByRole("button", { name: /Remove f1\.pdf/i }));
    await waitFor(() => {
      expect(removeSpy).toHaveBeenCalledWith("batch-1", "id-f1.pdf");
    });

    // Confirm dialog with "Spending cap: none", file count, not_found count, skipped count
    await user.click(screen.getByRole("button", { name: "Start run" }));
    const dialog1 = screen.getByRole("dialog", { name: /Confirm run/i });
    expect(dialog1.textContent).toContain("Spending capNo spending limit set");
    expect(dialog1.textContent).toContain(
      "1 file will be sent outside this machine to Google (fake-model): its text and, if a check needs them, page images.",
    );
    expect(dialog1.textContent).toContain("about 5 seconds, under $0.01 (under ₹1)");
    expect(dialog1.textContent).toContain("Names not found1");
    expect(dialog1.textContent).toContain("Skipped files1");
    await user.click(dialog1.querySelector(".btn-primary") as HTMLElement);
    await waitFor(() => {
      expect(screen.getByText(/Monthly limit reached\./)).toBeTruthy();
    });
    expect(document.querySelectorAll("script").length).toBe(0);

    // Confirm with spending cap set -> navigates to /runs/run-42, sets title and focuses heading
    await user.type(screen.getByLabelText(/Spending cap/i), "15");
    await user.click(screen.getByRole("button", { name: "Start run" }));
    const dialog2 = screen.getByRole("dialog", { name: /Confirm run/i });
    expect(dialog2.textContent).toContain("Spending cap$15");
    await user.click(dialog2.querySelector(".btn-primary") as HTMLElement);
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Run progress" })).toBeTruthy();
      expect(screen.getByText(/run-42/)).toBeTruthy();
      expect(document.title).toContain("Run progress");
    });
    expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Run progress" }));
    expect(startSpy).toHaveBeenCalledTimes(2);
  });

  it("names the model and host, and needs the no-cap box ticked when there is no cap", async () => {
    const user = userEvent.setup();
    vi.spyOn(apiClient, "getSession").mockResolvedValue({ user_id: "owner" });
    vi.spyOn(apiClient, "getMeta").mockResolvedValue(MOCK_META);
    stubSpend();
    vi.spyOn(apiClient, "getBatch").mockResolvedValue({
      batch_id: "batch-1",
      created_at: "2026-12-15T00:00:00Z",
      file_count: 1,
      total_bytes: 512,
      has_list: false,
      files: [],
    } as never);
    vi.spyOn(apiClient, "precheckBatch").mockResolvedValue({
      ...MOCK_PRECHECK,
      default_budget_usd: null,
      estimate: { ...MOCK_PRECHECK.estimate, host: "models.example.test" },
    });
    const startSpy = vi.spyOn(apiClient, "startRun").mockResolvedValue({ run_id: "run-9", status: "running" });

    window.history.pushState({}, "", "/runs/new?batch=batch-1");
    render(<App />);
    const start = await screen.findByRole("button", { name: "Start run" });
    await waitFor(() => expect((start as HTMLButtonElement).disabled).toBe(false));
    await user.click(start);

    const dialog = screen.getByRole("dialog", { name: /Confirm run/i });
    expect(dialog.textContent).toContain(
      "1 file will be sent outside this machine to Google (fake-model): its text and, if a check needs them, page images.",
    );
    const confirm = dialog.querySelector(".btn-primary") as HTMLButtonElement;
    expect(confirm.disabled).toBe(true);
    await user.click(screen.getByRole("checkbox", { name: /Start without a limit/i }));
    await user.click(confirm);
    await waitFor(() =>
      expect(startSpy).toHaveBeenCalledWith("batch-1", { confirm: true, budget_usd: null, no_cap: true }),
    );
  });

  it("keeps DOM bounded for 500 files in both queue and precheck tables and handles 404 route", async () => {
    vi.spyOn(apiClient, "getSession").mockResolvedValue({ user_id: "owner" });
    vi.spyOn(apiClient, "getMeta").mockResolvedValue(MOCK_META);
    stubSpend();
    vi.spyOn(apiClient, "createBatch").mockResolvedValue({
      batch_id: "b-500",
      created_at: "2026-12-15T00:00:00Z",
      file_count: 0,
      total_bytes: 0,
      has_list: false,
    });
    vi.spyOn(apiClient, "uploadBatchFiles").mockResolvedValue({
      batch_id: "b-500",
      added: [{ file_id: "x", name: "x.pdf", size_bytes: 4 }],
    });
    const precheck500Files = Array.from({ length: 500 }, (_, i) => ({
      file_id: `pf-${i}`,
      name: `precheck_${i}.pdf`,
      size_bytes: 100,
      pages: 1,
      over_page_limit: false,
      password_protected: false,
      damaged: false,
      scan_pages: 0,
      doubtful_pages: 0,
      text_pages: 1,
      listed_twice: false,
      duplicate_name: false,
      duplicate_content: false,
      will_run: true,
      reason: null,
    }));
    vi.spyOn(apiClient, "precheckBatch").mockResolvedValue({
      ...MOCK_PRECHECK,
      batch_id: "b-500",
      file_count: 500,
      files_to_run: 500,
      files: precheck500Files,
      list_summary: null,
    });

    window.history.pushState({}, "", "/does-not-exist");
    const { unmount } = render(<App />);
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Page not found" })).toBeTruthy();
    });
    expect(document.title).toContain("Page not found");
    expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Page not found" }));
    unmount();

    window.history.pushState({}, "", "/runs/new");
    const { container } = render(<App />);
    await waitFor(() => expect(screen.getByRole("heading", { name: /New Run/i })).toBeTruthy());

    const dropZone = screen.getByLabelText(/Drop PDFs or ZIP here/i);
    const bigBatch = Array.from({ length: 500 }, (_, i) => new File(["%PDF"], `item_${i}.pdf`, { type: "application/pdf" }));
    fireEvent.drop(dropZone, { dataTransfer: { files: bigBatch } });

    await waitFor(() => {
      const tables = container.querySelectorAll("table");
      expect(tables.length).toBeGreaterThanOrEqual(1);
      for (const tbl of tables) {
        const rows = tbl.querySelectorAll("tbody tr.table-row");
        expect(rows.length).toBeLessThanOrEqual(40);
        expect(rows.length).toBeGreaterThan(0);
      }
    });
  });
});
