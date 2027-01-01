import { createRef } from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  buildHighlightEntries,
  normalizeFractionRect,
  rectToViewportPixels,
} from "../components/pageViewerGeometry";
import { PageViewer, type PageViewerHandle } from "../components/PageViewer";
import { MOCK_META } from "../mocks/meta";

const mockRenderSpy = vi.fn();
let mockNumPages = 3;
let mockShouldFailLoad = false;
let mockShouldFailGetPage = false;
let mockPageRotation = 0;
let mockRejectOnCancel = false;

vi.mock("pdfjs-dist", () => {
  class MockRenderingCancelledException extends Error {
    constructor(message = "Rendering cancelled") {
      super(message);
      this.name = "RenderingCancelledException";
    }
  }
  return {
    GlobalWorkerOptions: { workerSrc: "" },
    RenderingCancelledException: MockRenderingCancelledException,
    getDocument: vi.fn(() => ({
      promise: mockShouldFailLoad
        ? Promise.reject(new Error("Damaged PDF"))
        : Promise.resolve({
            numPages: mockNumPages,
            cleanup: vi.fn().mockResolvedValue(undefined),
            destroy: vi.fn().mockResolvedValue(undefined),
            getPage: vi.fn(async (pageNumber: number) => {
              if (mockShouldFailGetPage) {
                throw new Error("Page load failed");
              }
              return {
                rotate: mockPageRotation,
              getViewport: ({ scale }: { scale: number }) => ({
                width: (mockPageRotation % 180 === 90 ? 792 : 612) * scale,
                height: (mockPageRotation % 180 === 90 ? 612 : 792) * scale,
                scale,
              }),
              render: () => {
                mockRenderSpy(pageNumber);
                if (mockRejectOnCancel) {
                  let rejectFn: ((reason?: unknown) => void) | null = null;
                  const promise = new Promise<void>((_resolve, reject) => {
                    rejectFn = reject;
                  });
                  return {
                    promise,
                    cancel: () => {
                      const err = new Error(`Rendering cancelled, page ${pageNumber}`);
                      err.name = "RenderingCancelledException";
                      rejectFn?.(err);
                    },
                  };
                }
                return {
                  promise: Promise.resolve(),
                  cancel: vi.fn(),
                };
              },
              };
            }),
          }),
      destroy: vi.fn().mockResolvedValue(undefined),
    })),
  };
});

describe("pageViewerGeometry", () => {
  it("normalizes edge-case rects (outside 0..1, negative, inverted, NaN) and scales with zoom and rotated viewports", () => {
    expect(normalizeFractionRect([Number.NaN, 0.1, 0.5, 0.2])).toBeNull();
    expect(normalizeFractionRect([0.5, 0.2, 0.5, 0.4])).toBeNull();
    expect(normalizeFractionRect([-0.2, 0.8, 1.3, 0.2])).toEqual([0, 0.2, 1, 0.8]);

    // Standard portrait page at 1.5x zoom (612x792 -> 918x1188)
    const px1 = rectToViewportPixels([0.1, 0.2, 0.5, 0.4], 612 * 1.5, 792 * 1.5);
    expect(px1.left).toBeCloseTo(91.8, 1);
    expect(px1.top).toBeCloseTo(237.6, 1);
    expect(px1.width).toBeCloseTo(367.2, 1);
    expect(px1.height).toBeCloseTo(237.6, 1);

    // Rotated 90deg page (backend _normalize_rect_to_display outputs display fractions; PDF.js swaps width/height)
    const pxRot = rectToViewportPixels([0.25, 0.5, 0.75, 0.75], 792 * 2, 612 * 2);
    expect(pxRot.left).toBeCloseTo(396, 1);
    expect(pxRot.top).toBeCloseTo(612, 1);
    expect(pxRot.width).toBeCloseTo(792, 1);
    expect(pxRot.height).toBeCloseTo(306, 1);
  });

  it("handles 10,000 positions, two fields on the same box, and out-of-range page numbers", () => {
    const many = Array.from({ length: 10000 }, (_, i) => ({
      field: `mock_title`,
      page: (i % 5) + 1,
      status: "found",
      places: [{ quote_rects: [[0.1, 0.1, 0.4, 0.15]], value_rects: [[0.2, 0.1, 0.4, 0.15]] }],
    }));
    many.push({
      field: "mock_supplier[0]",
      page: 2,
      status: "found",
      places: [{ quote_rects: [[0.1, 0.1, 0.4, 0.15]], value_rects: [[0.2, 0.1, 0.4, 0.15]] }],
    });
    many.push({
      field: "mock_date",
      page: 999,
      status: "not_found",
      places: [],
    });

    const result = buildHighlightEntries(many, MOCK_META.fields, {}, 5);
    expect(result.highlights.length).toBe(10001);
    expect(result.missing.length).toBe(1);
    expect(result.missing[0].page).toBeNull();
  });

  it("draws quote_rects when value_rects is empty and prefers value_rects when present", () => {
    const items = [
      {
        field: "mock_title",
        page: 1,
        status: "found",
        places: [{ quote_rects: [[0.1, 0.2, 0.5, 0.25]], value_rects: [] }],
      },
      {
        field: "mock_supplier",
        page: 1,
        status: "found",
        places: [
          {
            quote_rects: [[0.1, 0.3, 0.6, 0.35]],
            value_rects: [[0.25, 0.3, 0.6, 0.35]],
          },
        ],
      },
    ];
    const { highlights } = buildHighlightEntries(items, MOCK_META.fields, {}, 3);
    expect(highlights).toHaveLength(2);
    expect(highlights[0].rects).toEqual([[0.1, 0.2, 0.5, 0.25]]);
    expect(highlights[1].rects).toEqual([[0.25, 0.3, 0.6, 0.35]]);
  });
});

describe("PageViewer component", () => {
  afterEach(() => {
    vi.clearAllMocks();
    mockNumPages = 3;
    mockShouldFailLoad = false;
    mockPageRotation = 0;
  });

  it("steps through highlighted values across pages with wrap, announces live region, and jumps on field click", async () => {
    const onSelectField = vi.fn();
    const viewerRef = createRef<PageViewerHandle>();

    const positions = [
      {
        field: "mock_date",
        page: 3,
        status: "found",
        places: [{ quote_rects: [[0.1, 0.5, 0.4, 0.55]], value_rects: [[0.2, 0.5, 0.4, 0.55]] }],
      },
      {
        field: "mock_title",
        page: 1,
        status: "found",
        places: [{ quote_rects: [[0.1, 0.1, 0.5, 0.15]], value_rects: [[0.2, 0.1, 0.5, 0.15]] }],
      },
      {
        field: "mock_supplier",
        page: 2,
        status: "not_found",
        places: [],
      },
    ];

    render(
      <PageViewer
        ref={viewerRef}
        pdfUrl="/api/runs/r1/files/f1"
        downloadUrl="/api/runs/r1/files/f1"
        positions={positions}
        fields={MOCK_META.fields}
        fieldValues={{ mock_title: "<script>Alpha</script>", mock_date: "2026-01-15" }}
        pagesMeta={[
          { page: 1, kind: "text" },
          { page: 2, kind: "scan" },
          { page: 3, kind: "text" },
        ]}
        onSelectField={onSelectField}
      />,
    );

    await waitFor(() => {
      expect(screen.getByText(/Page 1 of 3/)).toBeTruthy();
    });

    // Highlights sorted in page order: mock_title (p1) then mock_date (p3).
    // The toolbar has page and zoom only; F3 and Shift+F3 still step through the highlights.
    const viewer = screen.getByRole("region", { name: "Document page viewer" });
    const next = () => fireEvent.keyDown(viewer, { key: "F3" });
    const previous = () => fireEvent.keyDown(viewer, { key: "F3", shiftKey: true });

    next();
    expect(screen.getByText(/1 of 2: Mock Product Name/)).toBeTruthy();

    next();
    expect(screen.getByText(/2 of 2: Mock Revision Date/)).toBeTruthy();
    expect(screen.getByText(/Page 3 of 3/)).toBeTruthy();

    // Wraps to 1 of 2 on next, and back to 2 of 2 on previous.
    next();
    expect(screen.getByText(/1 of 2: Mock Product Name/)).toBeTruthy();
    previous();
    expect(screen.getByText(/2 of 2: Mock Revision Date/)).toBeTruthy();

    // Missing position (mock_supplier on scan page 2) jumps to page 2 and shows the scanned page + Position not found notices.
    act(() => viewerRef.current?.jumpToField("mock_supplier"));
    expect(screen.getByText(/Mock Supplier: Position not found/)).toBeTruthy();
    expect(screen.getByText(/Page 2 of 3/)).toBeTruthy();
    expect(screen.getByText(/This is a scanned page/i)).toBeTruthy();

    // Escaped HTML in field value
    expect(document.querySelectorAll("script").length).toBe(0);

    // Imperative controller jumpToField
    viewerRef.current?.jumpToField("mock_title");
    await waitFor(() => {
      expect(screen.getByText(/Page 1 of 3/)).toBeTruthy();
    });
  });

  it("keeps rendered canvas count bounded on a 300-page PDF when jumping to page 200 and back", async () => {
    const user = userEvent.setup();
    mockNumPages = 300;
    const viewerRef = createRef<PageViewerHandle>();

    render(
      <PageViewer
        ref={viewerRef}
        pdfUrl="/api/runs/r1/files/big"
        downloadUrl="/api/runs/r1/files/big"
        positions={[]}
        fields={MOCK_META.fields}
      />,
    );

    await waitFor(() => {
      expect(screen.getByText(/Page 1 of 300/)).toBeTruthy();
    });
    expect(screen.getByText(/No saved quote positions/i)).toBeTruthy();

    const pageInput = screen.getByLabelText("Page number") as HTMLInputElement;
    await user.clear(pageInput);
    await user.type(pageInput, "200{Enter}");

    await waitFor(() => {
      expect(screen.getByText(/Page 200 of 300/)).toBeTruthy();
    });

    await user.clear(pageInput);
    await user.type(pageInput, "1{Enter}");

    await waitFor(() => {
      expect(screen.getByText(/Page 1 of 300/)).toBeTruthy();
    });

    // Only visible page + 1 neighbour each time: never renders 300 canvases.
    expect(mockRenderSpy.mock.calls.length).toBeLessThanOrEqual(12);
  });

  it("shows PDF cannot be shown error state with download link when PDF fails to load", async () => {
    mockShouldFailLoad = true;
    render(
      <PageViewer
        pdfUrl="/api/runs/r1/files/broken"
        downloadUrl="/api/runs/r1/files/broken"
        positions={[]}
        fields={MOCK_META.fields}
      />,
    );

    await waitFor(() => {
      expect(screen.getByRole("alert").textContent).toContain("PDF cannot be shown");
    });
    const dl = screen.getByRole("link", { name: /Download PDF/i });
    expect(dl.getAttribute("href")).toBe("/api/runs/r1/files/broken");
  });

  const onePosition = [
    { field: "mock_title", page: 1, status: "found", places: [{ value_rects: [[0.1, 0.2, 0.3, 0.24]] }] },
  ];

  async function renderViewer(positions: typeof onePosition = onePosition) {
    const view = render(
      <PageViewer pdfUrl="/f" downloadUrl="/f" positions={positions} fields={MOCK_META.fields} />,
    );
    await waitFor(() => {
      expect(view.container.querySelector("rect.highlight-rect") ?? positions.length === 0).toBeTruthy();
    });
    await waitFor(() => expect(screen.getByText(/Page 1 of/)).toBeTruthy());
    return view;
  }

  it("keeps the overlay the same shown size as the page when the pane is narrower", async () => {
    const { container } = await renderViewer();
    const stack = container.querySelector(".pdf-page-stack") as HTMLElement;
    const svg = stack.querySelector("svg") as SVGSVGElement;
    expect(stack.style.width).toBe("612px");
    expect(svg.getAttribute("width")).toBe("100%");
    expect(svg.getAttribute("height")).toBe("100%");
    expect(svg.getAttribute("viewBox")).toBe("0 0 612 792");
  });

  it("drops the highlight when the chosen field has none", async () => {
    const view = render(
      <PageViewer pdfUrl="/f" downloadUrl="/f" positions={onePosition} fields={MOCK_META.fields} selectedField="mock_title" />,
    );
    await waitFor(() => expect(view.container.querySelector(".highlight-rect-current")).toBeTruthy());
    view.rerender(
      <PageViewer pdfUrl="/f" downloadUrl="/f" positions={onePosition} fields={MOCK_META.fields} selectedField="mock_date" />,
    );
    await waitFor(() => expect(view.container.querySelector(".highlight-rect-current")).toBeNull());
  });

  it("lays out every page and follows scrolling", async () => {
    mockNumPages = 6;
    const { container } = await renderViewer();
    const stacks = Array.from(container.querySelectorAll<HTMLElement>(".pdf-page-stack"));
    expect(stacks.map((el) => el.dataset.pageNumber)).toEqual(["1", "2", "3", "4", "5", "6"]);
    const area = container.querySelector(".pdf-canvas-area") as HTMLElement;
    const rect = (top: number, height: number) => ({ top, height, bottom: top + height }) as DOMRect;
    vi.spyOn(area, "getBoundingClientRect").mockReturnValue(rect(0, 600));
    stacks.forEach((el, i) => vi.spyOn(el, "getBoundingClientRect").mockReturnValue(rect((i - 5) * 800, 792)));
    fireEvent.scroll(area);
    await waitFor(() => expect(screen.getByText("Page 6 of 6")).toBeTruthy());
    await waitFor(() => expect(mockRenderSpy).toHaveBeenCalledWith(6));
  });

  it("draws the canvas at the screen's pixel density", async () => {
    vi.stubGlobal("devicePixelRatio", 2);
    try {
      const { container } = await renderViewer();
      await waitFor(() => expect((container.querySelector("canvas") as HTMLCanvasElement).width).toBe(1224));
      expect((container.querySelector("canvas") as HTMLCanvasElement).height).toBe(1584);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("shows the pages alone under a compact toolbar", async () => {
    const { container } = render(
      <PageViewer
        pdfUrl="/api/runs/r1/files/f1"
        downloadUrl="/api/runs/r1/files/f1"
        positions={[{ field: "mock_title", page: 1, status: "found", places: [{ value_rects: [[0.1, 0.1, 0.3, 0.14]] }] }]}
        fields={MOCK_META.fields}
        fieldValues={{ mock_title: "Sample" }}
      />,
    );

    await waitFor(() => {
      expect(screen.getByText(/Page 1 of 3/)).toBeTruthy();
    });

    const toolbar = container.querySelector(".toolbar.pdf-toolbar-compact");
    expect(toolbar).toBeTruthy();

    const body = container.querySelector(".pdf-viewer-body") as HTMLElement;
    expect(body.children[0].classList.contains("pdf-canvas-area")).toBe(true);
    expect(body.children).toHaveLength(1);
    expect(screen.queryByText(/Highlighted values|Highlighting quote for/)).toBeNull();
  });

  it("ignores RenderingCancelledException quietly when render is cancelled on zoom change", async () => {
    mockRejectOnCancel = true;
    const unhandled: unknown[] = [];
    const onUnhandled = (event: PromiseRejectionEvent) => {
      unhandled.push(event.reason);
    };
    window.addEventListener("unhandledrejection", onUnhandled);
    try {
      const user = userEvent.setup();
      render(
        <PageViewer
          pdfUrl="/api/runs/r1/files/f1"
          downloadUrl="/api/runs/r1/files/f1"
          positions={[]}
          fields={MOCK_META.fields}
        />,
      );

      await waitFor(() => {
        expect(mockRenderSpy).toHaveBeenCalled();
      });

      await user.click(screen.getByRole("button", { name: /Zoom in/i }));
      await new Promise((resolve) => setTimeout(resolve, 20));
      expect(unhandled).toHaveLength(0);
    } finally {
      mockRejectOnCancel = false;
      window.removeEventListener("unhandledrejection", onUnhandled);
    }
  });

  it("catches fitWidthToContainer getPage rejection without unhandledrejection", async () => {
    mockShouldFailGetPage = true;
    const unhandled: unknown[] = [];
    const onUnhandled = (event: PromiseRejectionEvent) => {
      unhandled.push(event.reason);
    };
    const origClientWidth = Object.getOwnPropertyDescriptor(HTMLElement.prototype, "clientWidth");
    Object.defineProperty(HTMLElement.prototype, "clientWidth", { configurable: true, get: () => 800 });
    window.addEventListener("unhandledrejection", onUnhandled);
    try {
      render(
        <PageViewer
          pdfUrl="/api/runs/r1/files/f1"
          downloadUrl="/api/runs/r1/files/f1"
          positions={[]}
          fields={MOCK_META.fields}
        />,
      );

      await waitFor(() => {
        expect(screen.getByText(/The PDF file could not be opened in the viewer\./i)).toBeTruthy();
      });
      await new Promise((resolve) => setTimeout(resolve, 20));
      expect(unhandled).toHaveLength(0);
    } finally {
      mockShouldFailGetPage = false;
      window.removeEventListener("unhandledrejection", onUnhandled);
      if (origClientWidth) {
        Object.defineProperty(HTMLElement.prototype, "clientWidth", origClientWidth);
      } else {
        delete (HTMLElement.prototype as { clientWidth?: number }).clientWidth;
      }
    }
  });

  it("toolbar previous and next highlight buttons step through highlights without a list of values", async () => {
    const user = userEvent.setup();
    render(
      <PageViewer
        pdfUrl="/api/runs/r1/files/f1"
        downloadUrl="/api/runs/r1/files/f1"
        positions={[
          { field: "mock_title", page: 1, status: "found", places: [{ value_rects: [[0.1, 0.2, 0.3, 0.24]] }] },
          { field: "mock_revision_date", page: 3, status: "found", places: [{ value_rects: [[0.2, 0.3, 0.4, 0.34]] }] },
        ]}
        fields={MOCK_META.fields}
        fieldValues={{ mock_title: "Example Product", mock_revision_date: "01/15/2025" }}
      />,
    );

    await waitFor(() => {
      expect(screen.getByText(/Page 1 of 3/)).toBeTruthy();
    });

    const nextBtn = screen.getByRole("button", { name: /Next highlight/i });
    const prevBtn = screen.getByRole("button", { name: /Previous highlight/i });
    expect(screen.queryByRole("list", { name: /highlight/i })).toBeNull();

    await user.click(nextBtn);
    expect(screen.getByText(/1 of 2: Mock Product Name/)).toBeTruthy();

    await user.click(nextBtn);
    expect(screen.getByText(/2 of 2: /)).toBeTruthy();
    expect(screen.getByText(/Page 3 of 3/)).toBeTruthy();

    await user.click(prevBtn);
    expect(screen.getByText(/1 of 2: Mock Product Name/)).toBeTruthy();
    expect(screen.getByText(/Page 1 of 3/)).toBeTruthy();
  });

  it("toggles full screen view with page, zoom, and highlight controls usable, and exits on Escape", async () => {
    const user = userEvent.setup();
    const { container } = await renderViewer();
    const section = container.querySelector(".pdf-viewer") as HTMLElement;
    expect(section.className).not.toContain("pdf-viewer-fullscreen");

    const fsBtn = screen.getByRole("button", { name: "Full screen" });
    await user.click(fsBtn);
    expect(section.className).toContain("pdf-viewer-fullscreen");
    expect(screen.getByRole("button", { name: "Exit full screen" }).getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByLabelText("Page number")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Zoom in" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Next highlight" })).toBeTruthy();

    await user.keyboard("{Escape}");
    expect(section.className).not.toContain("pdf-viewer-fullscreen");
    expect(screen.getByRole("button", { name: "Full screen" })).toBeTruthy();
  });
});
