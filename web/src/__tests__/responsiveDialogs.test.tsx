import fs from "node:fs";
import path from "node:path";
import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { DisplayMenu } from "../components/DisplayMenu";

describe("Responsive (800/1024), theme contrast, and dialogs", () => {
  it("theme.css avoids clipping at 800/1024 and preserves contrast inside danger-card", () => {
    const css = fs.readFileSync(path.resolve(import.meta.dirname, "../styles/theme.css"), "utf8");
    expect(css).toMatch(/\.pdf-toolbar-compact\s*\{[^}]*flex-wrap:\s*wrap/);
    expect(css).not.toMatch(/\.pdf-toolbar-compact\s*\{[^}]*overflow:\s*hidden/);
    expect(css).toMatch(/\.display-popover\s*\{[^}]*max-width:\s*calc\(100vw - 2rem\)/);
    expect(css).toMatch(/\.menu-popover\s*\{[^}]*max-width:\s*calc\(100vw - 2rem\)/);
    expect(css).toMatch(/\.history-actions\s*\{[^}]*flex-wrap:\s*nowrap/);
    expect(css).toMatch(/@media\s*\(min-width:\s*1100px\)\s*\{\s*\.history-actions\s*\{[^}]*flex-wrap:\s*nowrap/);
    expect(css).toMatch(/\.danger-card \.muted-note,\s*\.danger-card \.section-title\s*\{[^}]*color:\s*var\(--status-failed-text\)/);
    expect(css).toMatch(/\.dialog-panel\s*\{[^}]*max-height:\s*calc\(100vh - 2rem\)/);
    expect(css).toMatch(/\.dialog-panel\s*\{[^}]*overflow-y:\s*auto/);
    expect(css).toMatch(/\.table-col-product\s*\{[^}]*min-width:\s*8rem/);
    expect(css).toMatch(/\.table-col-supplier\s*\{[^}]*min-width:\s*5\.5rem/);
    expect(css).toMatch(/@media\s*\(max-width:\s*1100px\)[\s\S]*\.table-col-secondary\s*\{[^}]*display:\s*none/);
    expect(css).toMatch(/@media\s*\(max-width:\s*1100px\)[\s\S]*\.table-col-nowrap\s*\{[^}]*min-width:\s*0/);
    expect(css).toMatch(/@media\s*\(max-width:\s*800px\)[\s\S]*\.data-table th,\s*\.data-table td\s*\{[^}]*overflow-wrap:\s*break-word/);
    expect(css).not.toMatch(/@media\s*\(max-width:\s*800px\)[\s\S]*overflow-wrap:\s*anywhere/);
    expect(css).toMatch(/@media\s*\(max-width:\s*800px\)[\s\S]*\.data-table th,\s*\.data-table td\s*\{[^}]*padding:\s*0\.5rem 0\.45rem/);
    expect(css).toMatch(/@media\s*\(max-width:\s*800px\)[\s\S]*\.table-col-nowrap\s*\{[^}]*white-space:\s*normal/);
    expect(css).toMatch(/@media\s*\(max-width:\s*800px\)[\s\S]*\.history-actions\s*\{[^}]*flex-wrap:\s*wrap/);
  });

  it("DisplayMenu closes on Escape and returns focus to trigger button", () => {
    render(
      <DisplayMenu
        theme="dark"
        onChangeTheme={vi.fn()}
      />,
    );

    const trigger = screen.getByRole("button", { name: /Display/i });
    fireEvent.click(trigger);
    expect(screen.getByRole("dialog", { name: /Display settings/i })).toBeTruthy();

    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("dialog", { name: /Display settings/i })).toBeNull();
    expect(document.activeElement).toBe(trigger);
  });
});
