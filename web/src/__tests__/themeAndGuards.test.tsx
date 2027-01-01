import fs from "node:fs";
import path from "node:path";
import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiClientError, apiClient } from "../api/client";
import { MOCK_META } from "../mocks/meta";
import { HomePage } from "../pages/HomePage";
import { ResultsPage } from "../pages/ResultsPage";
import { AppSessionContext, type AppSessionContextValue } from "../state/useAppSession";

function buildSessionContext(): AppSessionContextValue {
  return {
    session: { user_id: "alice" },
    sessionLoading: false,
    sessionNotice: null,
    publicSite: null,
    startVisit: async () => {},
    meta: MOCK_META,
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

/**
 * Extract top-level CSS selectors outside @media / @font-face / pseudo-theme blocks.
 * Media query overrides and [data-theme]/[data-text-size] overrides are excluded.
 */
function extractBaseSelectors(css: string): string[] {
  const withoutComments = css.replace(/\/\*[\s\S]*?\*\//g, "");
  const selectors: string[] = [];
  let depth = 0;
  let inAtRule = false;
  let headerStart = 0;

  for (let i = 0; i < withoutComments.length; i++) {
    const ch = withoutComments[i];
    if (ch === "{") {
      if (depth === 0) {
        const header = withoutComments.slice(headerStart, i).trim();
        if (header.startsWith("@")) {
          inAtRule = true;
        } else {
          inAtRule = false;
          for (const part of header.split(",")) {
            const sel = part.trim().replace(/\s+/g, " ");
            if (
              sel &&
              !sel.startsWith(":root") &&
              !sel.includes("[data-theme=") &&
              !sel.includes("[data-text-size=")
            ) {
              selectors.push(sel);
            }
          }
        }
      }
      depth += 1;
    } else if (ch === "}") {
      depth = Math.max(0, depth - 1);
      if (depth === 0) {
        inAtRule = false;
        headerStart = i + 1;
      }
    } else if (depth === 0 && ch === ";" && !inAtRule) {
      headerStart = i + 1;
    }
  }
  return selectors;
}

describe("Theme, reusable components, and UI guards", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("theme.css defines every var(--...) token it references and has no duplicate base selectors", () => {
    const cssPath = path.resolve(import.meta.dirname, "../styles/theme.css");
    const css = fs.readFileSync(cssPath, "utf8");

    const defined = new Set<string>();
    const defRe = /(--[a-z0-9-]+)\s*:/gi;
    let m: RegExpExecArray | null;
    while ((m = defRe.exec(css)) !== null) {
      defined.add(m[1]);
    }

    const used = new Set<string>();
    const useRe = /var\(\s*(--[a-z0-9-]+)\s*(?:,|\))/gi;
    while ((m = useRe.exec(css)) !== null) {
      used.add(m[1]);
    }

    const missing = [...used].filter((token) => !defined.has(token)).sort();
    expect(missing).toEqual([]);

    const selectors = extractBaseSelectors(css);
    const counts = new Map<string, number>();
    for (const sel of selectors) {
      counts.set(sel, (counts.get(sel) ?? 0) + 1);
    }
    const duplicates = [...counts.entries()].filter(([, n]) => n > 1).map(([sel]) => sel);
    expect(duplicates).toEqual([]);
  });

  it("theme.css sets inherited font on form controls and matches .topbar-user size to .nav-link", () => {
    const css = fs.readFileSync(path.resolve(import.meta.dirname, "../styles/theme.css"), "utf8");
    expect(css).toMatch(/\.filter-field input,\s*\.filter-field select\s*\{[^}]*font:\s*inherit/);
    expect(css).toMatch(/\.form-input\s*\{[^}]*font:\s*inherit/);
    expect(css).toMatch(/\.topbar-user\s*\{[^}]*font-size:\s*var\(--text-body-md\)/);
  });

  it("pages use shared Button and FormField/Select/Textarea components instead of raw button/select/textarea markup", () => {
    const pagesDir = path.resolve(import.meta.dirname, "../pages");
    const checkedPages = [
      "DownloadsPage.tsx",
      "QualityPage.tsx",
      "ResultsPage.tsx",
      "ReviewQueuePage.tsx",
      "ReviewRecordPage.tsx",
      "RunHistoryPage.tsx",
      "SearchRecordsPage.tsx",
      "SettingsPage.tsx",
    ];
    for (const fileName of checkedPages) {
      const src = fs.readFileSync(path.join(pagesDir, fileName), "utf8");
      expect(src, `${fileName} should not use raw <button`).not.toMatch(/<button\b/);
      expect(src, `${fileName} should not use raw <select`).not.toMatch(/<select\b/);
      expect(src, `${fileName} should not use raw <textarea`).not.toMatch(/<textarea\b/);
    }
  });

  it("HomePage empty state renders New run link only once", async () => {
    vi.spyOn(apiClient, "getHome").mockResolvedValue({
      waiting_for_review_count: 0,
      waiting_records: [],
      failed_files_count: 0,
      failed_files: [],
      running_runs: [],
      recent_runs: [],
      monthly_spend: { month: "2026-06", spend_usd: 0, spend_inr: 0, limit_usd: null, limit_inr: null },
    });

    render(
      <MemoryRouter initialEntries={["/"]}>
        <AppSessionContext.Provider value={buildSessionContext()}>
          <HomePage headingRef={{ current: null }} />
        </AppSessionContext.Provider>
      </MemoryRouter>,
    );

    const newRunLinks = await screen.findAllByRole("link", { name: "New run" });
    expect(newRunLinks.length).toBe(1);
  });

  it("ResultsPage hides export buttons when a run is deleted/unknown (404)", async () => {
    vi.spyOn(apiClient, "getRunResults").mockRejectedValue(new ApiClientError(404, "Run not found"));

    render(
      <MemoryRouter initialEntries={["/runs/deleted_run/results"]}>
        <AppSessionContext.Provider value={buildSessionContext()}>
          <Routes>
            <Route path="/runs/:runId/results" element={<ResultsPage headingRef={{ current: null }} />} />
          </Routes>
        </AppSessionContext.Provider>
      </MemoryRouter>,
    );

    expect(await screen.findByText(/may have been deleted/i)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Ready only/i })).toBeNull();
    expect(screen.queryByRole("button", { name: /Everything with status/i })).toBeNull();
    expect(screen.queryByRole("link", { name: /Open review queue/i })).toBeNull();
  });

  it("theme.css uses only token font-sizes outside :root, sets h1/h2/h3 sizes, keeps 12px minimum, and uses one --control-height token", () => {
    const cssPath = path.resolve(import.meta.dirname, "../styles/theme.css");
    const css = fs.readFileSync(cssPath, "utf8");

    // 1. Every font-size outside :root/:root[data-text-size=...] must be var(--...)
    const withoutRoot = css.replace(/:root(?:\[data-text-size="[^"]+"\])?\s*\{[^}]*\}/g, "");
    const fontDecls = [...withoutRoot.matchAll(/font-size\s*:\s*([^;]+);/gi)].map((m) => m[1].trim());
    const nonTokenSizes = fontDecls.filter((val) => !/^var\(--[a-z0-9-]+\)$/i.test(val));
    expect(nonTokenSizes).toEqual([]);

    // 2. Base h1, h2, h3 rules exist with var(--text-...)
    expect(css).toMatch(/(?:^|\n)h1\s*\{[^}]*font-size:\s*var\(--text-/);
    expect(css).toMatch(/(?:^|\n)h2\s*\{[^}]*font-size:\s*var\(--text-/);
    expect(css).toMatch(/(?:^|\n)h3\s*\{[^}]*font-size:\s*var\(--text-/);

    // 3. Smallest text token in :root is >= 0.75rem (12px)
    const rootBlock = css.match(/:root\s*\{([^}]*)\}/)?.[1] ?? "";
    for (const m of rootBlock.matchAll(/--text-[a-z0-9-]+\s*:\s*([0-9.]+)rem/gi)) {
      expect(Number(m[1])).toBeGreaterThanOrEqual(0.75);
    }

    // 4. Single --control-height token used across buttons, inputs, selects, and cap input
    expect(rootBlock).toMatch(/--control-height\s*:\s*[0-9.]+(?:rem|px)/);
    expect(css).toMatch(/\.btn\s*\{[^}]*min-height:\s*var\(--control-height\)/);
    expect(css).toMatch(/\.form-input\s*\{[^}]*min-height:\s*var\(--control-height\)/);
    expect(css).toMatch(/\.filter-field input,\s*\.filter-field select\s*\{[^}]*min-height:\s*var\(--control-height\)/);
    expect(css).toMatch(/\.estimate-cap-input\s*\{[^}]*min-height:\s*var\(--control-height\)/);
  });
});
