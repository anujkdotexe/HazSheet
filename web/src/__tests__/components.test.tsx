import { useState } from "react";
import { MemoryRouter } from "react-router";
import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import {
  Button,
  Dialog,
  EmptyState,
  ErrorState,
  FormField,
  LiveRegion,
  LoadingState,
  Navigation,
  StatusBadge,
  Table,
  type TableColumn,
} from "../components";

describe("Navigation", () => {
  it("renders skip link, nav landmark, and aria-current on active route", () => {
    render(
      <MemoryRouter initialEntries={["/runs"]}>
        <Navigation
          items={[
            { to: "/", label: "Home" },
            { to: "/runs", label: "Runs" },
          ]}
          mainId="main-content"
          navLabel="Primary"
        />
        <main id="main-content">Content</main>
      </MemoryRouter>,
    );

    const skip = screen.getByRole("link", { name: "Skip to main content" });
    expect(skip.getAttribute("href")).toBe("#main-content");
    const nav = screen.getByRole("navigation", { name: "Primary" });
    expect(within(nav).getByRole("link", { name: "Runs" }).getAttribute("aria-current")).toBe("page");
    expect(within(nav).getByRole("link", { name: "Home" }).getAttribute("aria-current")).toBeNull();
  });
});

describe("Button", () => {
  it("supports variants, disabled, and busy state blocking double clicks", async () => {
    const user = userEvent.setup();
    const onClick = vi.fn();

    const { rerender } = render(
      <Button variant="primary" onClick={onClick}>
        Save
      </Button>,
    );
    const btn = screen.getByRole("button", { name: "Save" });
    await user.click(btn);
    expect(onClick).toHaveBeenCalledTimes(1);

    rerender(
      <Button variant="primary" busy onClick={onClick}>
        Saving
      </Button>,
    );
    const busyBtn = screen.getByRole("button", { name: "Saving" });
    expect(busyBtn.getAttribute("aria-busy")).toBe("true");
    await user.dblClick(busyBtn);
    expect(onClick).toHaveBeenCalledTimes(1);
  });
});

describe("StatusBadge", () => {
  it("uses meta tone regardless of list order, and renders unknown or missing tone safely", () => {
    const reordered = [
      { value: "Mock Check Needed", order: 0, tone: "review" },
      { value: "Mock Ready", order: 1, tone: "ready" },
      { value: "Mock Missing Tone", order: 2 },
    ];
    render(
      <div>
        <StatusBadge value="Mock Ready" systemStatuses={reordered} />
        <StatusBadge value="Mock Check Needed" systemStatuses={reordered} />
        <StatusBadge value="Mock Missing Tone" systemStatuses={reordered} />
        <StatusBadge value="Mystery Status" systemStatuses={reordered} />
      </div>,
    );

    const ready = screen.getByText("Mock Ready").closest(".status-pill");
    expect(ready?.className).toContain("status-pill-ready");
    expect(ready?.querySelector("svg")?.getAttribute("aria-hidden")).toBe("true");

    const review = screen.getByText("Mock Check Needed").closest(".status-pill");
    expect(review?.className).toContain("status-pill-review");

    const missingTone = screen.getByText("Mock Missing Tone").closest(".status-pill");
    expect(missingTone?.className).toContain("status-pill-unknown");

    const unknown = screen.getByText("Mystery Status").closest(".status-pill");
    expect(unknown?.className).toContain("status-pill-unknown");
    expect(unknown?.textContent).toBe("Mystery Status");
  });
});

describe("FormField", () => {
  it("links label, help, and error text via aria-describedby and announces error", () => {
    render(
      <FormField
        id="title-input"
        label="Product Title"
        value="Alpha"
        onChange={() => {}}
        helpText="Enter the product name."
        errorText="Title is required."
      />,
    );

    const input = screen.getByLabelText("Product Title");
    expect(input.getAttribute("aria-invalid")).toBe("true");
    const describedBy = input.getAttribute("aria-describedby") ?? "";
    expect(describedBy).toContain("title-input-help");
    expect(describedBy).toContain("title-input-error");
    const alert = screen.getByRole("alert");
    expect(alert.textContent).toBe("Title is required.");
  });
});

describe("Dialog", () => {
  function DialogHarness({ destructive = false }: { destructive?: boolean }) {
    const [open, setOpen] = useState(false);
    const [nestedOpen, setNestedOpen] = useState(false);
    const [confirmed, setConfirmed] = useState(false);
    return (
      <div>
        <button type="button" onClick={() => setOpen(true)}>
          Open dialog
        </button>
        {confirmed ? <span>Confirmed!</span> : null}
        <Dialog
          open={open}
          title="Confirm Action"
          variant={destructive ? "destructive" : "default"}
          confirmLabel={destructive ? "Delete forever" : "Confirm"}
          cancelLabel="Cancel"
          onConfirm={() => {
            setConfirmed(true);
            setOpen(false);
          }}
          onClose={() => setOpen(false)}
        >
          <p>Are you sure?</p>
          <button type="button" onClick={() => setNestedOpen(true)}>
            More info
          </button>
          <Dialog
            open={nestedOpen}
            title="Nested Info"
            cancelLabel="Close info"
            onClose={() => setNestedOpen(false)}
          >
            <p>Nested details</p>
          </Dialog>
        </Dialog>
      </div>
    );
  }

  it("traps focus, closes on Escape (topmost only in nested), returns focus, and never auto-focuses destructive", async () => {
    const user = userEvent.setup();
    render(<DialogHarness destructive />);

    const opener = screen.getByRole("button", { name: "Open dialog" });
    await user.click(opener);

    const dialog = screen.getByRole("dialog", { name: "Confirm Action" });
    expect(dialog.getAttribute("aria-modal")).toBe("true");

    // Destructive button must NOT be auto-focused.
    const destructiveBtn = within(dialog).getByRole("button", { name: "Delete forever" });
    expect(document.activeElement).not.toBe(destructiveBtn);

    // Open nested dialog, press Escape -> only nested dialog closes.
    await user.click(within(dialog).getByRole("button", { name: "More info" }));
    expect(screen.getByRole("dialog", { name: "Nested Info" })).toBeTruthy();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog", { name: "Nested Info" })).toBeNull();
    expect(screen.getByRole("dialog", { name: "Confirm Action" })).toBeTruthy();

    // Press Escape again -> outer dialog closes and focus returns to opener.
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog", { name: "Confirm Action" })).toBeNull();
    expect(document.activeElement).toBe(opener);

    // Re-open and explicitly click destructive confirm.
    await user.click(opener);
    await user.click(screen.getByRole("button", { name: "Delete forever" }));
    expect(screen.getByText("Confirmed!")).toBeTruthy();
  });

  it("wraps Tab and Shift+Tab inside the dialog", async () => {
    const user = userEvent.setup();
    render(<DialogHarness />);
    await user.click(screen.getByRole("button", { name: "Open dialog" }));
    const dialog = screen.getByRole("dialog", { name: "Confirm Action" });
    const buttons = within(dialog).getAllByRole("button");
    buttons[buttons.length - 1].focus();
    await user.tab();
    expect(dialog.contains(document.activeElement)).toBe(true);
    await user.tab({ shift: true });
    expect(dialog.contains(document.activeElement)).toBe(true);
  });
});

interface SampleRow {
  id: string;
  name: string;
  rank: number;
}

const SAMPLE_COLUMNS: Array<TableColumn<SampleRow>> = [
  { key: "name", header: "Name", sortable: true, sortValue: (r) => r.name, render: (r) => r.name },
  { key: "rank", header: "Rank", sortable: true, sortValue: (r) => r.rank, render: (r) => String(r.rank) },
];

describe("Table", () => {
  it("handles 1,000 and 10,000 rows with bounded DOM nodes and keyboard navigation (Arrow/Home/End/PageDown)", async () => {
    const user = userEvent.setup();
    const rows10k: SampleRow[] = Array.from({ length: 10000 }, (_, i) => ({
      id: `row-${i}`,
      name: `Product ${i}`,
      rank: 10000 - i,
    }));

    function TableHarness({ data }: { data: SampleRow[] }) {
      const [selectedKey, setSelectedKey] = useState<string | null>(null);
      return (
        <Table
          caption="Made-up records"
          columns={SAMPLE_COLUMNS}
          rows={data}
          getRowKey={(r) => r.id}
          selectedKey={selectedKey}
          onSelectRow={(r) => setSelectedKey(r.id)}
          windowSize={25}
        />
      );
    }

    const { container } = render(<TableHarness data={rows10k} />);
    const table = screen.getByRole("grid", { name: "Made-up records" });
    expect(table.getAttribute("aria-rowcount")).toBe("10001"); // header + 10,000 rows
    expect(container.querySelectorAll("tbody tr.table-row").length).toBeLessThanOrEqual(25);

    const firstRow = container.querySelector("tbody tr") as HTMLElement;
    firstRow.focus();
    await user.keyboard("{ArrowDown}");
    expect(document.activeElement?.getAttribute("data-row-key")).toBe("row-1");

    await user.keyboard("{PageDown}");
    expect(document.activeElement?.getAttribute("data-row-key")).toBe("row-26");

    await user.keyboard("{End}");
    expect(document.activeElement?.getAttribute("data-row-key")).toBe("row-9999");

    await user.keyboard("{Home}");
    expect(document.activeElement?.getAttribute("data-row-key")).toBe("row-0");

    // Select row-0, then sort by Rank -> row-0 stays selected even though order flips.
    await user.keyboard(" ");
    expect(document.activeElement?.getAttribute("aria-selected")).toBe("true");
    const rankSort = screen.getByRole("button", { name: /Rank/ });
    await user.click(rankSort);
    expect(rankSort.closest("th")?.getAttribute("aria-sort")).toBe("ascending");
    // Focus back into the grid body and press End -> row-0 (rank 10000) is now the last row and still selected.
    (container.querySelector("tbody tr") as HTMLElement).focus();
    await user.keyboard("{End}");
    const active = document.activeElement;
    expect(active?.getAttribute("data-row-key")).toBe("row-0");
    expect(active?.getAttribute("aria-selected")).toBe("true");
  });

  it("supports scroll-driven windowing across 120, 1,000, and 10,000 rows with bounded DOM", () => {
    for (const total of [120, 1000, 10000]) {
      const data: SampleRow[] = Array.from({ length: total }, (_, i) => ({
        id: `row-${i}`,
        name: `Product ${i}`,
        rank: total - i,
      }));
      const { container, unmount } = render(
        <Table
          caption={`Scroll ${total}`}
          columns={SAMPLE_COLUMNS}
          rows={data}
          getRowKey={(r) => r.id}
          windowSize={20}
          rowHeight={40}
        />,
      );
      const scroller = container.querySelector(".table-wrap") as HTMLElement;
      expect(scroller.getAttribute("tabindex")).toBe("0");
      expect(container.querySelectorAll("tbody tr.table-row").length).toBeLessThanOrEqual(20);

      // Scroll to middle and near end: rows past the first window become rendered.
      scroller.scrollTop = Math.floor(total / 2) * 40;
      fireEvent.scroll(scroller);
      expect(screen.getByText(`Product ${Math.floor(total / 2)}`)).toBeTruthy();

      scroller.scrollTop = (total - 5) * 40;
      fireEvent.scroll(scroller);
      expect(screen.getByText(`Product ${total - 1}`)).toBeTruthy();
      expect(container.querySelectorAll("tbody tr.table-row").length).toBeLessThanOrEqual(20);
      unmount();
    }
  });

  it("renders empty table and very long cell safely", () => {
    const { rerender } = render(
      <Table caption="Empty list" columns={SAMPLE_COLUMNS} rows={[]} getRowKey={(r) => r.id} emptyTitle="No rows" emptyNextStep="Upload a file." />,
    );
    expect(screen.getByText("No rows")).toBeTruthy();

    const longName = "X".repeat(2000);
    rerender(
      <Table
        caption="Long cell"
        columns={SAMPLE_COLUMNS}
        rows={[{ id: "1", name: longName, rank: 1 }]}
        getRowKey={(r) => r.id}
      />,
    );
    expect(screen.getByText(longName)).toBeTruthy();
  });
});

describe("State notices and LiveRegion", () => {
  it("escapes HTML in ErrorState and announces Loading, Empty, Error, and LiveRegion", () => {
    const { container } = render(
      <div>
        <LoadingState title="Loading data" nextStep="Please wait." />
        <EmptyState title="Nothing here" nextStep="Create a batch." />
        <ErrorState title="Request failed" message="<script>alert(1)</script>" nextStep="Try again." />
        <LiveRegion message="Saved changes." />
      </div>,
    );

    expect(container.querySelectorAll("script").length).toBe(0);
    expect(screen.getByText("<script>alert(1)</script>")).toBeTruthy();
    expect(screen.getByRole("alert").textContent).toContain("Request failed");
    expect(screen.getAllByRole("status").length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText("Saved changes.").getAttribute("aria-live")).toBe("polite");
  });
});
