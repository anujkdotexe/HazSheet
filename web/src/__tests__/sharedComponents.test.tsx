import fs from "node:fs";
import path from "node:path";
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { Card, FilterBar, FormActions, PageHeader } from "../components";

describe("Shared FilterBar, PageHeader, Card, and FormActions", () => {
  it("exports shared layout components that render their base classes", () => {
    render(
      <div>
        <PageHeader data-testid="hdr">Title</PageHeader>
        <FilterBar data-testid="flt">Filters</FilterBar>
        <Card data-testid="pnl">Panel</Card>
        <Card data-testid="sum" as="div" variant="summary">
          Summary
        </Card>
        <FormActions data-testid="act" as="span">
          Actions
        </FormActions>
      </div>,
    );

    expect(screen.getByTestId("hdr").className).toContain("page-header-row");
    expect(screen.getByTestId("flt").className).toContain("filter-bar");
    expect(screen.getByTestId("pnl").tagName).toBe("SECTION");
    expect(screen.getByTestId("pnl").className).toContain("panel-card");
    expect(screen.getByTestId("sum").tagName).toBe("DIV");
    expect(screen.getByTestId("sum").className).toContain("summary-card");
    expect(screen.getByTestId("act").tagName).toBe("SPAN");
    expect(screen.getByTestId("act").className).toContain("form-actions");
  });

  it("pages use shared FilterBar, PageHeader, Card, and FormActions instead of raw layout classes", () => {
    const pagesDir = path.resolve(import.meta.dirname, "../pages");
    const pageFiles = fs
      .readdirSync(pagesDir, { withFileTypes: true })
      .filter((entry) => entry.name.endsWith(".tsx"))
      .map((entry) => entry.name);
    const forbiddenClassRe = /\b(?:filter-bar|page-header-row|panel-card|summary-card|form-actions)\b/;

    const violations: string[] = [];
    for (const fileName of pageFiles) {
      const src = fs.readFileSync(path.join(pagesDir, fileName), "utf8");
      if (forbiddenClassRe.test(src)) {
        violations.push(fileName);
      }
    }
    expect(violations).toEqual([]);
  });
});
