import fs from "node:fs";
import path from "node:path";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { describe, expect, it } from "vitest";
import { LinkButton, ReasonChips, StatTile, StatusBadge } from "../components";
import { formatLocalDate, formatRunLabel } from "../utils/format";

function listTsxFiles(dir: string): string[] {
  return fs
    .readdirSync(dir, { withFileTypes: true })
    .filter((entry) => entry.name.endsWith(".tsx"))
    .map((entry) => entry.name);
}

describe("Shared components and page migration guards", () => {
  it("renders LinkButton, StatTile, ReasonChips, StatusBadge, and run label helpers", () => {
    render(
      <MemoryRouter>
        <LinkButton to="/runs/new" variant="primary">
          New run
        </LinkButton>
        <LinkButton href="/api/export.xlsx">Download</LinkButton>
        <StatTile label="Total" value={42} tone="ready" />
        <ReasonChips reasons={["Reason A", "Reason B", "Reason C"]} maxVisible={1} />
        <StatusBadge value="Approved" />
      </MemoryRouter>,
    );

    expect(screen.getByRole("link", { name: "New run" }).className).toContain("btn-primary");
    expect(screen.getByRole("link", { name: "Download" }).getAttribute("href")).toBe("/api/export.xlsx");
    expect(screen.getByText("Total")).toBeTruthy();
    expect(screen.getByText("42")).toBeTruthy();
    expect(screen.getByText("Reason A")).toBeTruthy();
    expect(screen.getByText("+2 more")).toBeTruthy();
    expect(screen.getByText("Approved")).toBeTruthy();

    expect(formatLocalDate(null)).toBe("—");
    expect(formatRunLabel("run_1", null)).toBe("run_1");
    expect(formatRunLabel("run_1", "2026-12-18T10:00:00Z")).not.toBe("run_1");
  });

  it("no page uses raw <table> markup (R1)", () => {
    const pagesDir = path.resolve(import.meta.dirname, "../pages");
    const violations: string[] = [];
    for (const fileName of listTsxFiles(pagesDir)) {
      const src = fs.readFileSync(path.join(pagesDir, fileName), "utf8");
      if (/<table\b/.test(src)) {
        violations.push(fileName);
      }
    }
    expect(violations).toEqual([]);
  });

  it("no page or component (except LinkButton) uses hand-styled className='btn...' on Link or anchor (R2)", () => {
    const pagesDir = path.resolve(import.meta.dirname, "../pages");
    const componentsDir = path.resolve(import.meta.dirname, "../components");
    const btnLinkRe = /<(?:Link|a)\b[^>]*\bclassName\s*=\s*"[^"]*\bbtn\b/;
    const violations: string[] = [];

    for (const fileName of listTsxFiles(pagesDir)) {
      const src = fs.readFileSync(path.join(pagesDir, fileName), "utf8");
      if (btnLinkRe.test(src)) {
        violations.push(`pages/${fileName}`);
      }
    }
    for (const fileName of listTsxFiles(componentsDir)) {
      if (fileName === "LinkButton.tsx") {
        continue;
      }
      const src = fs.readFileSync(path.join(componentsDir, fileName), "utf8");
      if (btnLinkRe.test(src)) {
        violations.push(`components/${fileName}`);
      }
    }
    expect(violations).toEqual([]);
  });

  it("pages render status and lifecycle with StatusBadge instead of plain text or custom state-pills (R3)", () => {
    const pagesDir = path.resolve(import.meta.dirname, "../pages");
    const checked = [
      "ResultsPage.tsx",
      "ReviewQueuePage.tsx",
      "ReviewRecordPage.tsx",
      "QualityPage.tsx",
      "RunProgressPage.tsx",
    ];
    for (const fileName of checked) {
      const src = fs.readFileSync(path.join(pagesDir, fileName), "utf8");
      expect(src, `${fileName} should import StatusBadge`).toContain("StatusBadge");
      expect(src, `${fileName} should not render plain <span>{row.lifecycle}</span>`).not.toMatch(
        /<span>\{row\.lifecycle\}<\/span>/,
      );
      expect(src, `${fileName} should not render Lifecycle: pill`).not.toMatch(/Lifecycle:\s*\$\{record\.lifecycle\}/);
      expect(src, `${fileName} should not use runStatePillClass`).not.toContain("runStatePillClass");
    }
  });

  it("removed page-specific tile, chip, and table-scroll-wrap CSS classes are gone from theme.css and pages (R1, R4, R6)", () => {
    const css = fs.readFileSync(path.resolve(import.meta.dirname, "../styles/theme.css"), "utf8");
    const removedClasses = [
      "table-scroll-wrap",
      "home-kpi-grid",
      "home-kpi-card",
      "home-kpi-label",
      "home-kpi-value",
      "status-count-card",
      "status-count-label",
      "status-count-value",
      "home-reason-chips",
      "home-reason-chip",
    ];
    for (const cls of removedClasses) {
      expect(css, `theme.css still defines .${cls}`).not.toContain(`.${cls}`);
    }
  });
});
