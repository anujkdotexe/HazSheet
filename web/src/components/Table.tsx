import { useEffect, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { EmptyState } from "./StateNotice";

export interface TableColumn<T> {
  key: string;
  header: string;
  align?: "left" | "right";
  className?: string;
  sortable?: boolean;
  sortValue?: (row: T) => string | number;
  render: (row: T) => ReactNode;
}

export interface TableProps<T> {
  caption: string;
  captionHidden?: boolean;
  columns: ReadonlyArray<TableColumn<T>>;
  rows: ReadonlyArray<T>;
  getRowKey: (row: T) => string;
  getRowClassName?: (row: T) => string;
  selectedKey?: string | null;
  onSelectRow?: (row: T) => void;
  windowSize?: number;
  rowHeight?: number;
  emptyTitle?: string;
  emptyNextStep?: string;
}

type SortDir = "ascending" | "descending";

export function Table<T>({
  caption,
  captionHidden = false,
  columns,
  rows,
  getRowKey,
  getRowClassName,
  selectedKey = null,
  onSelectRow,
  windowSize = 40,
  rowHeight = 44,
  emptyTitle = "No rows to display",
  emptyNextStep = "Add items or adjust your filter.",
}: TableProps<T>) {
  const [sortCol, setSortCol] = useState<string | null>(null);
  const [sortDir, setSortDir] = useState<SortDir>("ascending");
  const [activeIndex, setActiveIndex] = useState(0);
  const [scrollTop, setScrollTop] = useState(0);
  const focusPendingRef = useRef(false);
  const scrollerRef = useRef<HTMLDivElement | null>(null);
  const rowRefs = useRef<Record<string, HTMLTableRowElement | null>>({});

  const sortedRows = useMemo(() => {
    if (!sortCol) {
      return rows;
    }
    const col = columns.find((c) => c.key === sortCol);
    if (!col || !col.sortValue) {
      return rows;
    }
    const getter = col.sortValue;
    const copy = [...rows];
    copy.sort((a, b) => {
      const va = getter(a);
      const vb = getter(b);
      let cmp: number;
      if (typeof va === "number" && typeof vb === "number") {
        cmp = va - vb;
      } else {
        cmp = String(va).localeCompare(String(vb));
      }
      return sortDir === "ascending" ? cmp : -cmp;
    });
    return copy;
  }, [rows, columns, sortCol, sortDir]);

  const effectiveWindow = Math.max(1, windowSize);
  const effectiveRowHeight = Math.max(1, rowHeight);
  const clampedIndex = sortedRows.length === 0 ? 0 : Math.min(activeIndex, sortedRows.length - 1);
  const firstVisible = Math.max(0, Math.floor(scrollTop / effectiveRowHeight));
  const overscan = Math.min(4, Math.floor(effectiveWindow / 4));
  const maxStart = Math.max(0, sortedRows.length - effectiveWindow);
  const start = Math.max(0, Math.min(maxStart, firstVisible - overscan));
  const end = Math.min(sortedRows.length, start + effectiveWindow);
  const visibleRows = sortedRows.slice(start, end);
  const topHeight = start * effectiveRowHeight;
  const bottomHeight = Math.max(0, (sortedRows.length - end) * effectiveRowHeight);

  useEffect(() => {
    if (!focusPendingRef.current || sortedRows.length === 0) {
      return;
    }
    const targetRow = sortedRows[clampedIndex];
    if (targetRow) {
      const key = getRowKey(targetRow);
      rowRefs.current[key]?.focus({ preventScroll: true });
    }
    focusPendingRef.current = false;
  }, [clampedIndex, start, end, sortedRows, getRowKey]);

  function handleSortClick(colKey: string) {
    if (sortCol === colKey) {
      setSortDir((prev) => (prev === "ascending" ? "descending" : "ascending"));
    } else {
      setSortCol(colKey);
      setSortDir("ascending");
    }
  }

  function handleScroll() {
    if (scrollerRef.current) {
      setScrollTop(scrollerRef.current.scrollTop);
    }
  }

  function moveFocusTo(nextIdx: number) {
    if (sortedRows.length === 0) {
      return;
    }
    const clamped = Math.max(0, Math.min(sortedRows.length - 1, nextIdx));
    const targetTop = Math.max(0, clamped * effectiveRowHeight - effectiveRowHeight * 2);
    if (clamped < start || clamped >= end) {
      if (scrollerRef.current) {
        scrollerRef.current.scrollTop = targetTop;
      }
      setScrollTop(targetTop);
    }
    focusPendingRef.current = true;
    setActiveIndex(clamped);
  }

  function handleRowKeyDown(event: KeyboardEvent<HTMLTableRowElement>, row: T, globalIndex: number) {
    if (event.target !== event.currentTarget) {
      return; // keys on buttons and links inside the row belong to them
    }
    if (event.key === "ArrowDown") {
      event.preventDefault();
      moveFocusTo(globalIndex + 1);
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      moveFocusTo(globalIndex - 1);
    } else if (event.key === "Home") {
      event.preventDefault();
      moveFocusTo(0);
    } else if (event.key === "End") {
      event.preventDefault();
      moveFocusTo(sortedRows.length - 1);
    } else if (event.key === "PageDown") {
      event.preventDefault();
      moveFocusTo(globalIndex + effectiveWindow);
    } else if (event.key === "PageUp") {
      event.preventDefault();
      moveFocusTo(globalIndex - effectiveWindow);
    } else if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      onSelectRow?.(row);
    }
  }

  if (sortedRows.length === 0) {
    return <EmptyState title={emptyTitle} nextStep={emptyNextStep} />;
  }

  return (
    <div
      ref={scrollerRef}
      className="table-wrap"
      tabIndex={0}
      role="region"
      aria-label={caption}
      onScroll={handleScroll}
    >
      <table
        className="data-table"
        role="grid"
        aria-rowcount={sortedRows.length + 1}
      >
        <caption className={captionHidden ? "sr-only" : undefined}>{caption}</caption>
        <thead>
          <tr>
            {columns.map((col) => {
              const ariaSort =
                col.sortable && sortCol === col.key ? sortDir : col.sortable ? "none" : undefined;
              return (
                <th
                  key={col.key}
                  scope="col"
                  className={[col.align === "right" ? "table-col-right" : "", col.className].filter(Boolean).join(" ") || undefined}
                  aria-sort={ariaSort}
                >
                  {col.sortable ? (
                    <button
                      type="button"
                      className="table-sort-btn"
                      onClick={() => handleSortClick(col.key)}
                    >
                      <span>{col.header}</span>
                      {sortCol === col.key ? (
                        <span aria-hidden="true">{sortDir === "ascending" ? "▲" : "▼"}</span>
                      ) : null}
                    </button>
                  ) : (
                    col.header
                  )}
                </th>
              );
            })}
          </tr>
        </thead>
        <tbody>
          {topHeight > 0 ? (
            <tr className="table-spacer-row" aria-hidden="true">
              <td colSpan={columns.length} height={topHeight} />
            </tr>
          ) : null}
          {visibleRows.map((row, offset) => {
            const globalIndex = start + offset;
            const rowKey = getRowKey(row);
            const isSelected = selectedKey !== null && selectedKey === rowKey;
            const isTabTarget = globalIndex === clampedIndex;
            return (
              <tr
                key={rowKey}
                ref={(el) => {
                  rowRefs.current[rowKey] = el;
                }}
                className={["table-row", getRowClassName?.(row)].filter(Boolean).join(" ")}
                data-row-key={rowKey}
                aria-rowindex={globalIndex + 2}
                aria-selected={isSelected ? "true" : "false"}
                tabIndex={isTabTarget ? 0 : -1}
                onFocus={() => setActiveIndex(globalIndex)}
                onClick={(event) => {
                  setActiveIndex(globalIndex);
                  // a link or button inside the row does its own thing only
                  if (!(event.target as Element).closest("a, button, input, select, label")) {
                    onSelectRow?.(row);
                  }
                }}
                onKeyDown={(e) => handleRowKeyDown(e, row, globalIndex)}
              >
                {columns.map((col) => (
                  <td
                    key={col.key}
                    className={[col.align === "right" ? "table-col-right" : "", col.className].filter(Boolean).join(" ") || undefined}
                  >
                    {col.render(row)}
                  </td>
                ))}
              </tr>
            );
          })}
          {bottomHeight > 0 ? (
            <tr className="table-spacer-row" aria-hidden="true">
              <td colSpan={columns.length} height={bottomHeight} />
            </tr>
          ) : null}
        </tbody>
      </table>
    </div>
  );
}
