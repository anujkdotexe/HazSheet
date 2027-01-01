import { createRef } from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { PageViewer, type PageViewerHandle } from "../components/PageViewer";
import { MOCK_META } from "../mocks/meta";

const drawn: number[] = [];

vi.mock("pdfjs-dist", () => ({
  GlobalWorkerOptions: { workerSrc: "" },
  RenderingCancelledException: class extends Error {},
  getDocument: vi.fn(() => ({
    promise: Promise.resolve({
      numPages: 16,
      cleanup: vi.fn().mockResolvedValue(undefined),
      getPage: vi.fn(async (pageNumber: number) => ({
        getViewport: ({ scale }: { scale: number }) => ({ width: 612 * scale, height: 792 * scale, scale }),
        render: () => {
          drawn.push(pageNumber);
          return { promise: Promise.resolve(), cancel: vi.fn() };
        },
      })),
    }),
    destroy: vi.fn().mockResolvedValue(undefined),
  })),
}));

const place = [{ value_rects: [[0.1, 0.2, 0.3, 0.24]] }];

describe("PageViewer showing one SDS of a file", () => {
  it("counts, draws and highlights only the record's pages", async () => {
    const viewerRef = createRef<PageViewerHandle>();
    const { container } = render(
      <PageViewer
        ref={viewerRef}
        pdfUrl="/f"
        downloadUrl="/f"
        firstPage={10}
        lastPage={16}
        fields={MOCK_META.fields}
        positions={[
          { field: "mock_title", page: 10, status: "found", places: place },
          { field: "mock_date", page: 15, status: "found", places: place },
          { field: "mock_supplier", page: 2, status: "found", places: place },
        ]}
      />,
    );

    await waitFor(() => expect(screen.getByText("Page 1 of 7")).toBeTruthy());
    expect(container.querySelectorAll("[data-page-number]")).toHaveLength(7);
    // The file's page 10 is shown first; a position outside the range gets no box.
    await waitFor(() => expect(drawn).toContain(10));
    expect(drawn.every((page) => page >= 10)).toBe(true);
    const boxed = () =>
      [...container.querySelectorAll("[data-page-number]")]
        .filter((stack) => stack.querySelector("rect"))
        .map((stack) => stack.getAttribute("data-page-number"));
    expect(boxed()).toEqual(["1", "6"]);

    act(() => viewerRef.current?.jumpToPage(99));
    await waitFor(() => expect(screen.getByText("Page 7 of 7")).toBeTruthy());
    await waitFor(() => expect(drawn).toContain(16));
    expect(drawn.every((page) => page >= 10 && page <= 16)).toBe(true);
  });
});
