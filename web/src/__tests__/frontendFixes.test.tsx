import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { apiClient } from "../api/client";
import { Dialog } from "../components/Dialog";
import { LinkButton } from "../components/LinkButton";
import { Table } from "../components/Table";

describe("front-end fixes", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("leaves Enter and Space on a button inside a row to the button", () => {
    const onSelectRow = vi.fn();
    render(
      <Table
        caption="Made-up rows"
        columns={[{ key: "a", header: "A", render: () => <button type="button">Inner</button> }]}
        rows={[{ id: "1" }]}
        getRowKey={(row) => row.id}
        onSelectRow={onSelectRow}
      />,
    );
    const inner = screen.getByRole("button", { name: "Inner" });
    expect(fireEvent.keyDown(inner, { key: "Enter" })).toBe(true);
    expect(fireEvent.keyDown(inner, { key: " " })).toBe(true);
    expect(onSelectRow).not.toHaveBeenCalled();
    fireEvent.keyDown(inner.closest("tr") as HTMLElement, { key: "Enter" });
    expect(onSelectRow).toHaveBeenCalledTimes(1);
  });

  it("does not close a busy dialog on Escape and keeps focus inside when the focused button is disabled", () => {
    const onClose = vi.fn();
    const view = (busy: boolean) => (
      <Dialog open title="Made up" confirmLabel="Go" busy={busy} onConfirm={() => undefined} onClose={onClose}>
        <p>Body</p>
      </Dialog>
    );
    const { rerender } = render(view(true));
    fireEvent.keyDown(document.body, { key: "Escape" });
    expect(onClose).not.toHaveBeenCalled();
    (document.activeElement as HTMLElement).blur();
    fireEvent.keyDown(document.body, { key: "Tab" });
    expect(screen.getByRole("dialog").contains(document.activeElement)).toBe(true);
    rerender(view(false));
    fireEvent.keyDown(document.body, { key: "Escape" });
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("gives a link without a target no href", () => {
    render(<LinkButton href="">Nowhere</LinkButton>);
    expect(screen.getByText("Nowhere").getAttribute("href")).toBeNull();
  });

  it("returns the server's file name and export warnings with the file", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response("bytes", {
        headers: { "Content-Disposition": 'attachment; filename="made_up.xlsx"', "X-Export-Warnings": "1 row skipped" },
      }),
    );
    const file = await apiClient.exportRun("r1", { mode: "ready_only", format: "xlsx" });
    expect([file.filename, file.warnings]).toEqual(["made_up.xlsx", "1 row skipped"]);
  });
});
