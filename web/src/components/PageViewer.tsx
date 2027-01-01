import {
  forwardRef,
  useCallback,
  useEffect,
  useImperativeHandle,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
} from "react";
import { GlobalWorkerOptions, RenderingCancelledException, getDocument, type PDFDocumentProxy } from "pdfjs-dist";
import pdfWorkerUrl from "pdfjs-dist/build/pdf.worker.min.mjs?url";
import type { MetaField } from "../api/types";
import { Button } from "./Button";
import { Icon } from "./Icon";
import { LiveRegion } from "./LiveRegion";
import { ErrorState, LoadingState } from "./StateNotice";
import {
  baseFieldKey,
  buildHighlightEntries,
  rectToViewportPixels,
  type HighlightEntry,
  type RawPositionItem,
} from "./pageViewerGeometry";

GlobalWorkerOptions.workerSrc = pdfWorkerUrl;

export interface PageKindInfo {
  page: number;
  kind: string;
}

export interface PageViewerProps {
  pdfUrl: string;
  downloadUrl: string;
  positions: ReadonlyArray<RawPositionItem>;
  fields: ReadonlyArray<MetaField>;
  fieldValues?: Record<string, string>;
  pagesMeta?: ReadonlyArray<PageKindInfo>;
  /** The file pages to show, for one SDS of several. Positions and page kinds still name file pages. */
  firstPage?: number;
  lastPage?: number;
  selectedField?: string | null;
  onSelectField?: (field: string) => void;
}

export interface PageViewerHandle {
  jumpToField: (field: string) => void;
  jumpToPage: (page: number) => void;
}

/** A page's size at 100% zoom. */
interface PageRenderDims {
  width: number;
  height: number;
}

const MIN_ZOOM = 0.5;
const DEFAULT_PAGE: PageRenderDims = { width: 612, height: 792 };
/** Space between a highlight's outline and its text, so the outline never covers the words. */
const HIGHLIGHT_PAD = 2;
/** Canvases are drawn for this many pages on each side of the current one. */
const RENDER_NEIGHBOURS = 2;

/** The zoom at which a page fits the pane without being shrunk afterwards. */
function fitZoomFor(area: HTMLElement, pageWidth: number): number {
  const style = window.getComputedStyle(area);
  const padding = (parseFloat(style.paddingLeft) || 0) + (parseFloat(style.paddingRight) || 0);
  const available = Math.max(240, area.clientWidth - padding - 2);
  return Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, Math.floor((available / pageWidth) * 100) / 100));
}

function isIgnoredViewerError(err: unknown): boolean {
  if (err instanceof RenderingCancelledException) {
    return true;
  }
  if (err instanceof Error) {
    if (err.name === "RenderingCancelledException" || err.name === "AbortException") {
      return true;
    }
    const msg = err.message.toLowerCase();
    if (msg.includes("destroyed") || msg.includes("cancelled")) {
      return true;
    }
  }
  return false;
}
const MAX_ZOOM = 3.0;
const ZOOM_STEP = 0.25;

export const PageViewer = forwardRef<PageViewerHandle, PageViewerProps>(function PageViewer(
  {
    pdfUrl,
    downloadUrl,
    positions = [],
    fields,
    fieldValues = {},
    pagesMeta = [],
    firstPage = 1,
    lastPage,
    selectedField = null,
    onSelectField,
  },
  ref,
) {
  const [pdfDoc, setPdfDoc] = useState<PDFDocumentProxy | null>(null);
  const [filePages, setFilePages] = useState(0);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [currentPage, setCurrentPage] = useState(1);
  const [pageInput, setPageInput] = useState("1");
  const [isFullscreen, setIsFullscreen] = useState(false);

  useEffect(() => {
    if (!isFullscreen) {
      return;
    }
    const onEscape = (event: globalThis.KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        setIsFullscreen(false);
      }
    };
    window.addEventListener("keydown", onEscape);
    return () => window.removeEventListener("keydown", onEscape);
  }, [isFullscreen]);
  const [zoom, setZoom] = useState(1.0);
  const [activeHighlightIdx, setActiveHighlightIdx] = useState<number>(-1);
  const [announcement, setAnnouncement] = useState("");
  const [pageDims, setPageDims] = useState<Record<number, PageRenderDims>>({});

  // Where the pane should be scrolled to; the tick asks for the scroll to be done again.
  const scrollTargetRef = useRef<{ page: number; y: number | null }>({ page: 1, y: null });
  const scrolledToRef = useRef<number | null>(null);
  const [scrollTick, setScrollTick] = useState(0);
  const viewportContainerRef = useRef<HTMLDivElement | null>(null);
  const canvasRefs = useRef<Record<number, HTMLCanvasElement | null>>({});
  const userZoomedRef = useRef(false);
  const activeDocRef = useRef<PDFDocumentProxy | null>(null);

  // Everything on screen counts from the first shown page; only reading the file adds the offset back.
  const offset = firstPage >= 1 && (filePages <= 0 || firstPage <= filePages) ? firstPage - 1 : 0;
  const numPages = Math.max(0, Math.min(filePages, lastPage ?? filePages) - offset);

  const fitWidthToContainer = useCallback(
    (doc: PDFDocumentProxy, isCancelled?: () => boolean) => {
      const area = viewportContainerRef.current;
      if (!area || area.clientWidth <= 0) {
        return;
      }
      void doc
        .getPage(Math.min(firstPage, doc.numPages))
        .then((shownFirst) => {
          if (isCancelled?.() || activeDocRef.current !== doc) {
            return;
          }
          const baseVp = shownFirst.getViewport({ scale: 1.0 });
          if (baseVp.width <= 0) {
            return;
          }
          setZoom(fitZoomFor(area, baseVp.width));
        })
        .catch((err: unknown) => {
          if (isCancelled?.() || activeDocRef.current !== doc || isIgnoredViewerError(err)) {
            return;
          }
          setLoadError("The PDF file could not be opened in the viewer.");
          setLoading(false);
        });
    },
    [firstPage],
  );

  useEffect(() => {
    let cancelled = false;
    userZoomedRef.current = false;
    activeDocRef.current = null;
    setLoading(true);
    setLoadError(null);
    setPdfDoc(null);
    setFilePages(0);
    setPageDims({});
    scrollTargetRef.current = { page: 1, y: null };

    const loadingTask = getDocument({ url: pdfUrl, withCredentials: true });
    loadingTask.promise
      .then((doc) => {
        if (cancelled) {
          void doc.cleanup().catch(() => undefined);
          return;
        }
        activeDocRef.current = doc;
        setPdfDoc(doc);
        setFilePages(doc.numPages);
        setCurrentPage(1);
        setPageInput("1");
        setLoading(false);
        fitWidthToContainer(doc, () => cancelled);
      })
      .catch(() => {
        if (!cancelled) {
          setLoadError("The PDF file could not be opened in the viewer.");
          setLoading(false);
        }
      });

    return () => {
      cancelled = true;
      activeDocRef.current = null;
      void loadingTask.destroy().catch(() => undefined);
    };
  }, [fitWidthToContainer, pdfUrl]);

  useEffect(() => {
    if (!pdfDoc || userZoomedRef.current) {
      return;
    }
    const el = viewportContainerRef.current;
    if (!el) {
      return;
    }
    let cancelled = false;
    const raf = window.requestAnimationFrame(() => {
      if (!cancelled && !userZoomedRef.current) {
        fitWidthToContainer(pdfDoc, () => cancelled);
      }
    });
    if (typeof ResizeObserver === "undefined") {
      return () => {
        cancelled = true;
        window.cancelAnimationFrame(raf);
      };
    }
    const observer = new ResizeObserver(() => {
      if (!cancelled && !userZoomedRef.current) {
        fitWidthToContainer(pdfDoc, () => cancelled);
      }
    });
    observer.observe(el);
    return () => {
      cancelled = true;
      window.cancelAnimationFrame(raf);
      observer.disconnect();
    };
  }, [fitWidthToContainer, pdfDoc]);

  useEffect(() => {
    return () => {
      if (pdfDoc) {
        void pdfDoc.cleanup().catch(() => undefined);
      }
    };
  }, [pdfDoc]);

  const safePositions = useMemo(() => (Array.isArray(positions) ? positions : []), [positions]);
  const safePagesMeta = Array.isArray(pagesMeta) ? pagesMeta : [];
  const { highlights, missing } = useMemo(
    () =>
      buildHighlightEntries(
        safePositions.map((item) => ({ ...item, page: item.page - offset })),
        fields,
        fieldValues,
        numPages,
      ),
    [safePositions, fields, fieldValues, numPages, offset],
  );

  const highlightsByPage = useMemo(() => {
    const map = new Map<number, Array<{ entry: HighlightEntry; index: number }>>();
    highlights.forEach((entry, index) => {
      const list = map.get(entry.page);
      if (list) {
        list.push({ entry, index });
      } else {
        map.set(entry.page, [{ entry, index }]);
      }
    });
    return map;
  }, [highlights]);

  const pageNumbers = useMemo(() => Array.from({ length: numPages }, (_, i) => i + 1), [numPages]);
  const renderedPageNumbers = useMemo(
    () => pageNumbers.filter((p) => Math.abs(p - currentPage) <= RENDER_NEIGHBOURS),
    [pageNumbers, currentPage],
  );

  // Every page has its place in the pane; only those near the current one are drawn.
  useEffect(() => {
    if (!pdfDoc || renderedPageNumbers.length === 0) {
      return;
    }
    let cancelled = false;
    const activeTasks: Array<{ cancel?: () => void }> = [];
    const density = window.devicePixelRatio || 1;
    const renderKey = `${zoom}|${density}`;
    const fail = (err: unknown) => {
      if (cancelled || activeDocRef.current !== pdfDoc || isIgnoredViewerError(err)) {
        return;
      }
      setLoadError("The PDF file could not be opened in the viewer.");
      setLoading(false);
    };

    for (const pageNo of renderedPageNumbers) {
      void pdfDoc
        .getPage(pageNo + offset)
        .then((page) => {
          if (cancelled) {
            return;
          }
          const base = page.getViewport({ scale: 1 });
          setPageDims((prev) => {
            const cur = prev[pageNo];
            if (cur && cur.width === base.width && cur.height === base.height) {
              return prev;
            }
            return { ...prev, [pageNo]: { width: base.width, height: base.height } };
          });

          const canvas = canvasRefs.current[pageNo];
          if (!canvas || canvas.dataset.renderKey === renderKey) {
            return;
          }
          const viewport = page.getViewport({ scale: zoom });
          canvas.width = Math.max(1, Math.floor(viewport.width * density));
          canvas.height = Math.max(1, Math.floor(viewport.height * density));
          delete canvas.dataset.renderKey;
          const task = page.render({
            canvas,
            canvasContext: canvas.getContext("2d") ?? undefined,
            viewport,
            transform: density === 1 ? undefined : [density, 0, 0, density, 0, 0],
          } as Parameters<typeof page.render>[0]);
          activeTasks.push(task);
          task.promise?.then(() => {
            canvas.dataset.renderKey = renderKey;
          }, fail);
        })
        .catch(fail);
    }

    return () => {
      cancelled = true;
      for (const task of activeTasks) {
        task.cancel?.();
      }
    };
  }, [pdfDoc, renderedPageNumbers, zoom, offset]);

  const goToPage = useCallback(
    (page: number, y: number | null = null) => {
      if (numPages <= 0) {
        return;
      }
      const clamped = Math.max(1, Math.min(numPages, Math.round(page)));
      scrollTargetRef.current = { page: clamped, y };
      setScrollTick((tick) => tick + 1);
      setCurrentPage(clamped);
      setPageInput(String(clamped));
    },
    [numPages],
  );

  useLayoutEffect(() => {
    const area = viewportContainerRef.current;
    const { page, y } = scrollTargetRef.current;
    const stack = area?.querySelector<HTMLElement>(`[data-page-number="${page}"]`);
    if (!area || !stack) {
      return;
    }
    const pageRect = stack.getBoundingClientRect();
    const offset = y === null ? -8 : y * pageRect.height - area.clientHeight / 3;
    const before = area.scrollTop;
    area.scrollTop = Math.max(0, before + pageRect.top - area.getBoundingClientRect().top + offset);
    scrolledToRef.current = area.scrollTop === before ? null : area.scrollTop;
  }, [scrollTick, zoom, pdfDoc]);

  function handleScroll() {
    const area = viewportContainerRef.current;
    if (!area) {
      return;
    }
    // Ignore the event our own scrolling raised.
    if (scrolledToRef.current !== null && Math.abs(area.scrollTop - scrolledToRef.current) < 2) {
      scrolledToRef.current = null;
      return;
    }
    const areaRect = area.getBoundingClientRect();
    const probe = areaRect.top + areaRect.height / 3;
    let page = 1;
    area.querySelectorAll<HTMLElement>("[data-page-number]").forEach((stack) => {
      if (stack.getBoundingClientRect().top <= probe) {
        page = Number(stack.dataset.pageNumber);
      }
    });
    if (area.scrollHeight > area.clientHeight && area.scrollTop + area.clientHeight >= area.scrollHeight - 2) {
      page = numPages;
    }
    scrollTargetRef.current = { page, y: null };
    setCurrentPage(page);
    setPageInput(String(page));
  }

  const selectHighlightAt = useCallback(
    (index: number) => {
      if (highlights.length === 0) {
        return;
      }
      const wrapped = ((index % highlights.length) + highlights.length) % highlights.length;
      const item = highlights[wrapped];
      setActiveHighlightIdx(wrapped);
      goToPage(item.page, item.rects[0]?.[1] ?? null);
      setAnnouncement(`${wrapped + 1} of ${highlights.length}: ${item.label}`);
      onSelectField?.(item.field);
    },
    [highlights, goToPage, onSelectField],
  );

  const jumpToField = useCallback(
    (field: string) => {
      const targetBase = baseFieldKey(field);
      const foundIdx = highlights.findIndex(
        (h) => h.field === field || h.baseKey === targetBase,
      );
      if (foundIdx !== -1) {
        selectHighlightAt(foundIdx);
        return;
      }
      setActiveHighlightIdx(-1);
      const miss = missing.find((m) => m.field === field || m.baseKey === targetBase);
      if (miss) {
        if (miss.page !== null) {
          goToPage(miss.page);
        }
        const msg = `${miss.label}: Position not found.`;
        setAnnouncement(msg);
      }
    },
    [highlights, missing, selectHighlightAt, goToPage],
  );

  useImperativeHandle(
    ref,
    () => ({
      jumpToField,
      jumpToPage: goToPage,
    }),
    [jumpToField, goToPage],
  );

  const jumpRef = useRef(jumpToField);
  const activeKeyRef = useRef<string | null>(null);
  useEffect(() => {
    jumpRef.current = jumpToField;
    activeKeyRef.current = highlights[activeHighlightIdx]?.baseKey ?? null;
  }, [jumpToField, highlights, activeHighlightIdx]);

  // Follow a new selection (or positions arriving), not every re-render: that would undo the user's scrolling.
  useEffect(() => {
    if (selectedField && activeKeyRef.current !== baseFieldKey(selectedField)) {
      jumpRef.current(selectedField);
    }
  }, [selectedField, highlights.length, missing.length]);

  async function handleFitWidth() {
    if (!pdfDoc || !viewportContainerRef.current) {
      setZoom(1.0);
      return;
    }
    try {
      const page = await pdfDoc.getPage(currentPage + offset);
      if (activeDocRef.current !== pdfDoc) {
        return;
      }
      const baseVp = page.getViewport({ scale: 1.0 });
      setZoom(fitZoomFor(viewportContainerRef.current, baseVp.width));
    } catch (err: unknown) {
      if (activeDocRef.current !== pdfDoc || isIgnoredViewerError(err)) {
        return;
      }
      setLoadError("The PDF file could not be opened in the viewer.");
      setLoading(false);
    }
  }

  function handleKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key === "+" || event.key === "=") {
      event.preventDefault();
      setZoom((z) => Math.min(MAX_ZOOM, Number((z + ZOOM_STEP).toFixed(2))));
    } else if (event.key === "-") {
      event.preventDefault();
      setZoom((z) => Math.max(MIN_ZOOM, Number((z - ZOOM_STEP).toFixed(2))));
    } else if ((event.altKey && event.key === "ArrowDown") || (event.key === "F3" && !event.shiftKey)) {
      event.preventDefault();
      selectHighlightAt(activeHighlightIdx + 1);
    } else if ((event.altKey && event.key === "ArrowUp") || (event.key === "F3" && event.shiftKey)) {
      event.preventDefault();
      selectHighlightAt(activeHighlightIdx <= 0 ? highlights.length - 1 : activeHighlightIdx - 1);
    }
  }

  const currentKind = safePagesMeta.find((p) => p.page === currentPage + offset)?.kind ?? "text";

  if (loading) {
    return <LoadingState title="Loading PDF" nextStep="Preparing pages for viewing." />;
  }

  if (loadError || !pdfDoc) {
    return (
      <div>
        <ErrorState
          title="PDF cannot be shown"
          message={loadError ?? "The PDF file could not be loaded."}
          nextStep="Use the download link below to open the file on your device."
        />
        <p>
          <a href={downloadUrl} download>
            Download PDF
          </a>
        </p>
      </div>
    );
  }

  return (
    <section
      className={isFullscreen ? "pdf-viewer pdf-viewer-fullscreen" : "pdf-viewer"}
      aria-label="Document page viewer"
      onKeyDown={handleKeyDown}
    >
      <div className="toolbar pdf-toolbar-compact" role="toolbar" aria-label="PDF viewer controls">
        <Button
          aria-label="Previous page"
          title="Previous page"
          onClick={() => goToPage(currentPage - 1)}
          disabled={currentPage <= 1}
        >
          <Icon name="chevron_left" size="sm" />
        </Button>
        <form
          className="pdf-page-form"
          onSubmit={(e) => {
            e.preventDefault();
            const parsed = Number.parseInt(pageInput, 10);
            if (!Number.isNaN(parsed)) {
              goToPage(parsed);
            }
          }}
        >
          <label className="sr-only" htmlFor="pdf-page-number">
            Page number
          </label>
          <input
            id="pdf-page-number"
            aria-label="Page number"
            className="form-input pdf-page-input"
            type="number"
            min={1}
            max={numPages}
            value={pageInput}
            onChange={(e) => setPageInput(e.target.value)}
          />
          <span className="muted-text pdf-page-count">{`Page ${currentPage} of ${numPages}`}</span>
        </form>
        <Button
          aria-label="Next page"
          title="Next page"
          onClick={() => goToPage(currentPage + 1)}
          disabled={currentPage >= numPages}
        >
          <Icon name="chevron_right" size="sm" />
        </Button>

        <Button
          aria-label="Zoom out"
          title="Zoom out"
          onClick={() => {
            userZoomedRef.current = true;
            setZoom((z) => Math.max(MIN_ZOOM, Number((z - ZOOM_STEP).toFixed(2))));
          }}
        >
          <Icon name="zoom_out" size="sm" />
        </Button>
        <span className="mono-text pdf-zoom-label">{Math.round(zoom * 100)}%</span>
        <Button
          aria-label="Zoom in"
          title="Zoom in"
          onClick={() => {
            userZoomedRef.current = true;
            setZoom((z) => Math.min(MAX_ZOOM, Number((z + ZOOM_STEP).toFixed(2))));
          }}
        >
          <Icon name="zoom_in" size="sm" />
        </Button>
        <Button
          aria-label="Fit width"
          title="Fit width"
          onClick={() => {
            userZoomedRef.current = false;
            void handleFitWidth();
          }}
        >
          <Icon name="fit_screen" size="sm" />
        </Button>

        <Button
          aria-label="Previous highlight"
          title="Previous highlight"
          disabled={highlights.length === 0}
          onClick={() => {
            selectHighlightAt(activeHighlightIdx <= 0 ? highlights.length - 1 : activeHighlightIdx - 1);
          }}
        >
          <Icon name="arrow_upward" size="sm" />
        </Button>
        <Button
          aria-label="Next highlight"
          title="Next highlight"
          disabled={highlights.length === 0}
          onClick={() => {
            selectHighlightAt(activeHighlightIdx + 1);
          }}
        >
          <Icon name="arrow_downward" size="sm" />
        </Button>
        <Button
          aria-label={isFullscreen ? "Exit full screen" : "Full screen"}
          title={isFullscreen ? "Exit full screen" : "Full screen"}
          aria-pressed={isFullscreen}
          onClick={() => {
            setIsFullscreen((prev) => !prev);
          }}
        >
          <Icon name={isFullscreen ? "close_fullscreen" : "open_in_full"} size="sm" />
        </Button>

      </div>

      {currentKind === "scan" || currentKind === "doubtful" ? (
        <div className="state-notice" role="status">
          This is a scanned page, so values are not highlighted on it.
        </div>
      ) : null}

      {safePositions.length === 0 ? (
        <p className="muted-note">No saved quote positions.</p>
      ) : null}

      <div className="pdf-viewer-body">
        <div ref={viewportContainerRef} className="pdf-canvas-area" onScroll={handleScroll}>
          {pageNumbers.map((pageNo) => {
            const base = pageDims[pageNo] ?? pageDims[1] ?? DEFAULT_PAGE;
            const dims = { width: base.width * zoom, height: base.height * zoom };
            const pageHighlights = highlightsByPage.get(pageNo) ?? [];
            return (
              <div
                key={pageNo}
                className="pdf-page-stack"
                data-page-number={pageNo}
                style={{ width: `${dims.width}px`, aspectRatio: `${dims.width} / ${dims.height}` }}
              >
                {Math.abs(pageNo - currentPage) <= RENDER_NEIGHBOURS ? (
                  <canvas
                    ref={(el) => {
                      canvasRefs.current[pageNo] = el;
                    }}
                  />
                ) : null}
                <svg
                  className="pdf-overlay-svg"
                  viewBox={`0 0 ${dims.width} ${dims.height}`}
                  width="100%"
                  height="100%"
                  preserveAspectRatio="none"
                  aria-label={`Highlights on page ${pageNo}`}
                >
                  {pageHighlights.map(({ entry, index }) => {
                    const isCurrent = index === activeHighlightIdx;
                    return entry.rects.map((rect, rectIdx) => {
                      const px = rectToViewportPixels(rect, dims.width, dims.height);
                      return (
                        <rect
                          key={`${entry.id}-${rectIdx}`}
                          x={px.left - HIGHLIGHT_PAD}
                          y={px.top - HIGHLIGHT_PAD}
                          width={px.width + 2 * HIGHLIGHT_PAD}
                          height={px.height + 2 * HIGHLIGHT_PAD}
                          className={isCurrent ? "highlight-rect highlight-rect-current" : "highlight-rect"}
                          role="button"
                          tabIndex={0}
                          aria-label={entry.accessibleName}
                          onClick={() => selectHighlightAt(index)}
                          onKeyDown={(e) => {
                            if (e.key === "Enter" || e.key === " ") {
                              e.preventDefault();
                              selectHighlightAt(index);
                            }
                          }}
                        />
                      );
                    });
                  })}
                </svg>
              </div>
            );
          })}
        </div>

      </div>

      <LiveRegion message={announcement} />
    </section>
  );
});
