import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ChangeEvent,
  type DragEvent,
  type RefObject,
} from "react";
import { useNavigate, useSearchParams } from "react-router";
import { ApiClientError, apiClient, notifyUnauthorized } from "../api/client";
import { formatBytes, formatMoney } from "../utils/format";
import type { MonthlySpendResponse, PrecheckFileReport, PrecheckResponse } from "../api/types";
import { NoCapCheckbox } from "../components/NoCapCheckbox";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { Dialog } from "../components/Dialog";
import { EstimatePanel } from "../components/EstimatePanel";
import { FormActions } from "../components/FormActions";
import { Icon } from "../components/Icon";
import { LiveRegion } from "../components/LiveRegion";
import { PageHeader } from "../components/PageHeader";
import { ErrorState, LoadingState } from "../components/StateNotice";
import { Table, type TableColumn } from "../components/Table";
import { SamplePicker } from "../components/SamplePicker";
import { UploadDropZone } from "../components/UploadDropZone";
import { useAppSession } from "../state/useAppSession";
import { formatEstimateCost, formatEstimateTime, precheckNotice } from "../utils/precheck";
import { planFolder, readDroppedEntries, type PickedFile } from "../utils/folder";
import { cleanDisplayName, truncateDisplayName } from "../utils/filename";

interface NewRunPageProps {
  headingRef: RefObject<HTMLHeadingElement | null>;
}

type UploadKind = "pdf" | "zip" | "list";
type QueueStatus = "queued" | "uploading" | "uploaded" | "failed" | "cancelled" | "rejected";

interface QueueItem {
  id: string;
  file: File;
  name: string;
  sizeBytes: number;
  kind: UploadKind;
  status: QueueStatus;
  retryable?: boolean;
  error?: string;
  serverFileId?: string;
  folderPath?: string;
}

interface MergedFileRow {
  rowKey: string;
  name: string;
  sizeBytes: number;
  pages: number | null;
  folder?: string;
  queueItem?: QueueItem;
  precheckItem?: PrecheckFileReport;
}

const MAX_CONCURRENT_UPLOADS = 3;
const INLINE_SKIP_LIMIT = 10;

function parentFolder(path: string | undefined): string | undefined {
  return path?.includes("/") ? path.slice(0, path.lastIndexOf("/")) : undefined;
}

function matchesExtensions(file: File, extensions: ReadonlyArray<string>): boolean {
  const lower = file.name.toLowerCase();
  return extensions.some((ext) => lower.endsWith(ext.toLowerCase()));
}

const DRAFT_BATCH_STORAGE_KEY = "sds_draft_batch_id";

function readStoredDraftBatchId(): string | null {
  try {
    const val = window.sessionStorage.getItem(DRAFT_BATCH_STORAGE_KEY);
    return val && val.trim() ? val.trim() : null;
  } catch {
    return null;
  }
}

function writeStoredDraftBatchId(batchId: string | null): void {
  try {
    if (batchId) {
      window.sessionStorage.setItem(DRAFT_BATCH_STORAGE_KEY, batchId);
    } else {
      window.sessionStorage.removeItem(DRAFT_BATCH_STORAGE_KEY);
    }
  } catch {
    // Ignore storage errors in restricted environments.
  }
}

export function NewRunPage({ headingRef }: NewRunPageProps) {
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const { meta, draftRun, setDraftRun, clearDraftRun, publicSite } = useAppSession();
  const isPublic = publicSite?.public === true;
  const pdfExtensions = useMemo(() => meta?.uploads?.pdf_extensions ?? [".pdf"], [meta?.uploads?.pdf_extensions]);
  const zipExtensions = useMemo(() => meta?.uploads?.zip_extensions ?? [".zip"], [meta?.uploads?.zip_extensions]);
  const listExtensions = useMemo(() => meta?.uploads?.list_extensions ?? [".xlsx"], [meta?.uploads?.list_extensions]);

  const [queue, setQueue] = useState<QueueItem[]>([]);
  const [precheck, setPrecheck] = useState<PrecheckResponse | null>(null);
  const [monthlySpend, setMonthlySpend] = useState<MonthlySpendResponse | null>(null);
  const [precheckLoading, setPrecheckLoading] = useState(false);
  const [zipSkips, setZipSkips] = useState<string[]>([]);
  const [notAdded, setNotAdded] = useState<string[]>([]);
  const [folderSkips, setFolderSkips] = useState<string[]>([]);
  const [readingFolder, setReadingFolder] = useState(false);
  const folderSeqRef = useRef(0);
  const folderFileIdsRef = useRef<Set<string>>(new Set());
  const precheckSeqRef = useRef(0);
  const [pageError, setPageError] = useState<string | null>(null);
  const [liveMessage, setLiveMessage] = useState("");
  const [dragActive, setDragActive] = useState(false);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [startingRun, setStartingRun] = useState(false);
  const [keptSelection, setKeptSelection] = useState(false);

  const pdfInputRef = useRef<HTMLInputElement | null>(null);
  const folderInputRef = useRef<HTMLInputElement | null>(null);
  const zipInputRef = useRef<HTMLInputElement | null>(null);
  const listInputRef = useRef<HTMLInputElement | null>(null);
  const controllersRef = useRef<Map<string, AbortController>>(new Map());
  const inFlightRef = useRef<Set<string>>(new Set());
  const queueRef = useRef<QueueItem[]>(queue);
  const batchPromiseRef = useRef<Promise<string> | null>(null);
  const [noCapChecked, setNoCapChecked] = useState(false);
  const [ownKey, setOwnKey] = useState("");
  const batchIdRef = useRef<string | null>(draftRun.batchId);
  const dismissedBatchIdRef = useRef<string | null>(null);
  const goneBatchIdRef = useRef<string | null>(null); // the server said it was started or no longer exists
  const nextIdRef = useRef(1);
  const wasPendingRef = useRef(false);

  useEffect(() => {
    queueRef.current = queue;
  }, [queue]);

  useEffect(() => {
    batchIdRef.current = draftRun.batchId;
    if (draftRun.batchId) {
      writeStoredDraftBatchId(draftRun.batchId);
    }
  }, [draftRun.batchId]);

  const refreshPrecheck = useCallback(async (targetBatchId: string) => {
    setPrecheckLoading(true);
    const seq = ++precheckSeqRef.current;
    try {
      const data = await apiClient.precheckBatch(targetBatchId);
      if (seq !== precheckSeqRef.current) {
        return; // a newer check is on its way, or this selection was dropped
      }
      setPrecheck(data);
      // An uploaded ZIP or list has no row of its own in the check: its files are listed instead
      setQueue((prev) => prev.filter((entry) => entry.kind === "pdf" || entry.status !== "uploaded"));
      setPageError(null);
    } catch (err: unknown) {
      if (err instanceof ApiClientError) {
        setPageError(err.message);
      } else {
        setPageError("Could not check files.");
      }
    } finally {
      if (seq === precheckSeqRef.current) {
        setPrecheckLoading(false);
      }
    }
  }, []);

  const urlBatchId = searchParams.get("batch");

  useEffect(() => {
    let active = true;
    apiClient
      .getMonthlySpend()
      .then((data) => {
        if (active) {
          setMonthlySpend(data);
        }
      })
      .catch(() => {
        // Non-fatal if spend endpoint fails temporarily.
      });

    // A batch that was started, removed or thrown away is never picked up again, wherever it is still written
    const usable = (id: string | null) => (id && id !== dismissedBatchIdRef.current ? id : null);
    const effectiveBatchId =
      usable(draftRun.batchId) ?? usable(urlBatchId?.trim() || null) ?? usable(readStoredDraftBatchId());
    if (!draftRun.batchId && effectiveBatchId) {
      setDraftRun((prev) => ({ ...prev, batchId: effectiveBatchId }));
    }

    if (effectiveBatchId) {
      const existingId = effectiveBatchId;
      apiClient
        .getBatch(existingId)
        .then(async (batch) => {
          if (!active) {
            return;
          }
          if (batch.started === true) {
            // Only the current request dismisses: it is the one that also clears the draft
            dismissedBatchIdRef.current = existingId;
            goneBatchIdRef.current = existingId;
            batchIdRef.current = null;
            writeStoredDraftBatchId(null);
            clearDraftRun();
            setQueue([]);
            setPrecheck(null);
            setKeptSelection(false);
            if (searchParams.has("batch")) {
              const next = new URLSearchParams(searchParams);
              next.delete("batch");
              setSearchParams(next, { replace: true });
            }
            return;
          }
          const rawFiles = Array.isArray(batch.files) ? (batch.files as Array<Record<string, unknown>>) : [];
          const hasSavedContent = rawFiles.length > 0 || Boolean(batch.list_file);
          if (hasSavedContent && queueRef.current.length === 0) {
            setKeptSelection(true);
          }
          const precheckData = await apiClient.precheckBatch(existingId);
          if (active) {
            setPrecheck(precheckData);
          }
        })
        .catch((err: unknown) => {
          if (!active) {
            return;
          }
          if (err instanceof ApiClientError && err.status === 404) {
            dismissedBatchIdRef.current = existingId;
            goneBatchIdRef.current = existingId;
            batchIdRef.current = null;
            writeStoredDraftBatchId(null);
            clearDraftRun();
            setKeptSelection(false);
            if (searchParams.has("batch")) {
              const next = new URLSearchParams(searchParams);
              next.delete("batch");
              setSearchParams(next, { replace: true });
            }
            return;
          }
          if (err instanceof ApiClientError && err.status !== 401) {
            setPageError(err.message);
          }
        });
    }

    return () => {
      active = false;
    };
  }, [draftRun.batchId, urlBatchId, setDraftRun, clearDraftRun, searchParams, setSearchParams]);

  useEffect(() => {
    const currentUrlBatch = searchParams.get("batch");
    const next = new URLSearchParams(searchParams);
    if (draftRun.batchId && draftRun.batchId !== goneBatchIdRef.current) {
      if (currentUrlBatch === draftRun.batchId) {
        return;
      }
      next.set("batch", draftRun.batchId);
    } else if (currentUrlBatch && currentUrlBatch === goneBatchIdRef.current) {
      next.delete("batch"); // written here after the server's answer had already cleared the draft
    } else {
      return;
    }
    setSearchParams(next, { replace: true });
  }, [draftRun.batchId, searchParams, setSearchParams]);

  const ensureBatchId = useCallback(async (): Promise<string> => {
    if (batchIdRef.current) {
      return batchIdRef.current;
    }
    if (!batchPromiseRef.current) {
      batchPromiseRef.current = apiClient
        .createBatch()
        .then((batch) => {
          batchIdRef.current = batch.batch_id;
          setDraftRun((prev) => ({ ...prev, batchId: batch.batch_id }));
          return batch.batch_id;
        })
        .finally(() => {
          batchPromiseRef.current = null;
        });
    }
    return batchPromiseRef.current;
  }, [setDraftRun]);

  const pumpQueue = useCallback(() => {
    const queued = queueRef.current.filter((item) => item.status === "queued");
    for (const item of queued) {
      if (inFlightRef.current.size >= MAX_CONCURRENT_UPLOADS) {
        break;
      }
      if (inFlightRef.current.has(item.id)) {
        continue;
      }
      inFlightRef.current.add(item.id);
      const controller = new AbortController();
      controllersRef.current.set(item.id, controller);

      setQueue((prev) => prev.map((entry) => (entry.id === item.id ? { ...entry, status: "uploading", error: undefined } : entry)));

      ensureBatchId()
        .then(async (batchId) => {
          if (item.kind === "pdf") {
            const res = await apiClient.uploadBatchFiles(batchId, [item.file], controller.signal);
            const firstId = res.added?.[0]?.file_id;
            // The server keeps one copy of a file with the same name and content
            if (item.folderPath && firstId && folderFileIdsRef.current.has(firstId)) {
              setFolderSkips((prev) => [...prev, `${item.folderPath} (same name and content as another file)`]);
              setQueue((prev) => prev.filter((entry) => entry.id !== item.id));
              return batchId;
            }
            if (item.folderPath && firstId) {
              folderFileIdsRef.current.add(firstId);
            }
            setQueue((prev) =>
              prev.map((entry) =>
                entry.id === item.id ? { ...entry, status: "uploaded", serverFileId: firstId } : entry,
              ),
            );
          } else if (item.kind === "zip") {
            const res = await apiClient.uploadBatchZip(batchId, item.file, controller.signal);
            setZipSkips((prev) => [...prev, ...(res.skipped ?? []).map((s) => `${item.name}: ${s.name} (${s.reason.replaceAll("_", " ")})`)]);
            setQueue((prev) => prev.map((entry) => (entry.id === item.id ? { ...entry, status: "uploaded" } : entry)));
          } else {
            await apiClient.uploadBatchList(batchId, item.file, controller.signal);
            setQueue((prev) => prev.map((entry) => (entry.id === item.id ? { ...entry, status: "uploaded" } : entry)));
          }
          setLiveMessage(`Uploaded ${item.name}`);
          return batchId;
        })
        .then(() => {
          inFlightRef.current.delete(item.id);
          controllersRef.current.delete(item.id);
        })
        .catch((err: unknown) => {
          inFlightRef.current.delete(item.id);
          controllersRef.current.delete(item.id);
          if (err instanceof ApiClientError && err.status === 401) {
            notifyUnauthorized();
          }
          const aborted = err instanceof DOMException && err.name === "AbortError";
          const isRetryable =
            aborted || !(err instanceof ApiClientError) || err.status === 0 || err.status === 429 || err.status >= 500;
          const message =
            aborted
              ? "Upload cancelled"
              : err instanceof ApiClientError
                ? err.message
                : "Upload failed";
          setQueue((prev) =>
            prev.map((entry) =>
              entry.id === item.id
                ? { ...entry, status: aborted ? "cancelled" : "failed", retryable: isRetryable, error: message }
                : entry,
            ),
          );
        });
    }
  }, [ensureBatchId]);

  useEffect(() => {
    if (queue.some((item) => item.status === "queued")) {
      pumpQueue();
    }
  }, [queue, pumpQueue]);

  useEffect(() => {
    const isPending = queue.some((item) => item.status === "queued" || item.status === "uploading");
    if (isPending) {
      wasPendingRef.current = true;
      return;
    }
    if (wasPendingRef.current) {
      wasPendingRef.current = false;
      if (batchIdRef.current && queue.some((item) => item.status === "uploaded")) {
        void refreshPrecheck(batchIdRef.current);
      }
    }
  }, [queue, refreshPrecheck]);

  const enqueueFiles = useCallback(
    (files: File[], kind: UploadKind, folderPaths?: ReadonlyMap<File, string>) => {
      if (files.length === 0) {
        return;
      }
      setPageError(null);
      const limits = meta?.limits;
      const existingCount =
        (precheck?.file_count ?? 0) +
        queueRef.current.filter((entry) => entry.kind === "pdf" && (entry.status === "queued" || entry.status === "uploading")).length;

      let acceptedCount = 0;
      const nextItems: QueueItem[] = files.map((file) => {
        const id = `upload-${nextIdRef.current++}`;
        let rejectedReason: string | undefined;

        if (limits) {
          if (kind === "pdf") {
            if (existingCount + acceptedCount >= limits.max_files_per_batch) {
              rejectedReason = limits.max_files_per_batch === 1
                ? "One file at a time."
                : `Batch limit is ${limits.max_files_per_batch} files.`;
            } else if (matchesExtensions(file, pdfExtensions) && file.size > limits.max_file_bytes) {
              rejectedReason = `File exceeds maximum size of ${formatBytes(limits.max_file_bytes)}.`;
            }
          } else if (kind === "zip" && matchesExtensions(file, zipExtensions) && file.size > limits.max_zip_file_bytes) {
            rejectedReason = `ZIP exceeds maximum size of ${formatBytes(limits.max_zip_file_bytes)}.`;
          } else if (kind === "list" && matchesExtensions(file, listExtensions) && file.size > limits.max_list_file_bytes) {
            rejectedReason = `List exceeds maximum size of ${formatBytes(limits.max_list_file_bytes)}.`;
          }
        }

        if (!rejectedReason && kind === "pdf") {
          acceptedCount += 1;
        }

        return {
          id,
          file,
          name: cleanDisplayName(file.name),
          sizeBytes: file.size,
          kind,
          status: rejectedReason ? "rejected" : "queued",
          retryable: false,
          error: rejectedReason,
          folderPath: folderPaths?.get(file),
        };
      });

      setQueue((prev) => [...prev, ...nextItems]);
      setLiveMessage(`Queued ${nextItems.length} ${nextItems.length === 1 ? "file" : "files"}.`);
    },
    [listExtensions, meta?.limits, pdfExtensions, precheck?.file_count, zipExtensions],
  );

  function handlePdfInputChange(event: ChangeEvent<HTMLInputElement>) {
    const selected = Array.from(event.target.files ?? []);
    enqueueFiles(selected, "pdf");
    event.target.value = "";
  }

  function handleZipInputChange(event: ChangeEvent<HTMLInputElement>) {
    const selected = Array.from(event.target.files ?? []);
    if (selected[0]) {
      enqueueFiles([selected[0]], "zip");
    }
    event.target.value = "";
  }

  function handleListInputChange(event: ChangeEvent<HTMLInputElement>) {
    const selected = Array.from(event.target.files ?? []);
    if (selected[0]) {
      enqueueFiles([selected[0]], "list");
    }
    event.target.value = "";
  }

  function addFolder(picked: PickedFile[], unreadable: string[] = []) {
    // Loose ZIPs dropped next to a folder are still added as usual
    const looseZip = picked.find((item) => !item.path.includes("/") && matchesExtensions(item.file, zipExtensions));
    const limits = meta?.limits;
    const checked = precheck?.files ?? [];
    const checkedIds = new Set(checked.map((item) => item.file_id));
    const waiting = queueRef.current.filter(
      (entry) =>
        entry.kind === "pdf" &&
        (entry.status === "queued" || entry.status === "uploading" || entry.status === "uploaded") &&
        !checkedIds.has(entry.serverFileId ?? ""),
    );
    const usedBytes = [...checked.map((item) => item.size_bytes), ...waiting.map((item) => item.sizeBytes)];
    const plan = planFolder(
      picked.filter((item) => item !== looseZip),
      {
        pdfExtensions,
        listExtensions,
        zipExtensions,
        filesLeft: limits ? limits.max_files_per_batch - checked.length - waiting.length : undefined,
        bytesLeft: limits ? limits.max_batch_bytes - usedBytes.reduce((sum, size) => sum + size, 0) : undefined,
        maxFiles: limits?.max_files_per_batch,
        maxFileBytes: limits?.max_file_bytes,
        maxRunBytes: limits?.max_batch_bytes,
      },
    );
    const paths = new Map(plan.pdfs.map((item) => [item.file, item.path]));
    enqueueFiles(plan.pdfs.map((item) => item.file), "pdf", paths);
    if (plan.list) {
      enqueueFiles([plan.list.file], "list");
    }
    if (looseZip) {
      enqueueFiles([looseZip.file], "zip");
    }
    setFolderSkips((prev) => [...prev, ...plan.skipped, ...unreadable]);
    const added = plan.pdfs.length + (plan.list ? 1 : 0) + (looseZip ? 1 : 0);
    setLiveMessage(`Queued ${added} ${added === 1 ? "file" : "files"} from the folder.`);
  }

  async function addDroppedFolder(roots: FileSystemEntry[]) {
    const seq = folderSeqRef.current;
    setReadingFolder(true);
    const { picked, unreadable } = await readDroppedEntries(roots);
    if (seq !== folderSeqRef.current) {
      return; // Start fresh was chosen while the folder was being read
    }
    setReadingFolder(false);
    addFolder(picked, unreadable);
  }

  function handleFolderInputChange(event: ChangeEvent<HTMLInputElement>) {
    const selected = Array.from(event.target.files ?? []);
    if (selected.length > 0) {
      addFolder(selected.map((file) => ({ file, path: file.webkitRelativePath || file.name })));
    }
    event.target.value = "";
  }

  function handleDrop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setDragActive(false);
    // Entries must be taken now: the drop data is gone once this handler returns
    const entries = Array.from(event.dataTransfer.items ?? [])
      .map((item) => item.webkitGetAsEntry?.())
      .filter((entry): entry is FileSystemEntry => Boolean(entry));
    if (entries.some((entry) => entry.isDirectory)) {
      void addDroppedFolder(entries);
      return;
    }
    const dropped = Array.from(event.dataTransfer.files ?? []);
    const zips = dropped.filter((f) => matchesExtensions(f, zipExtensions));
    const lists = dropped.filter((f) => matchesExtensions(f, listExtensions));
    const others = dropped.filter((f) => !matchesExtensions(f, zipExtensions) && !matchesExtensions(f, listExtensions));
    if (others.length > 0) {
      enqueueFiles(others, "pdf");
    }
    if (zips[0]) {
      enqueueFiles([zips[0]], "zip");
    }
    if (lists[0]) {
      enqueueFiles([lists[0]], "list");
    }
    setNotAdded([
      ...zips.slice(1).map((f) => `${f.name} (only one ZIP is added at a time)`),
      ...lists.slice(1).map((f) => `${f.name} (only one Excel list is used)`),
    ]);
  }

  function handleCancelUpload(id: string) {
    const controller = controllersRef.current.get(id);
    if (controller) {
      controller.abort();
    } else {
      setQueue((prev) =>
        prev.map((entry) =>
          entry.id === id ? { ...entry, status: "cancelled", error: "Upload cancelled" } : entry,
        ),
      );
    }
  }

  function handleRetryUpload(id: string) {
    setQueue((prev) =>
      prev.map((entry) => (entry.id === id ? { ...entry, status: "queued", error: undefined } : entry)),
    );
  }

  const handleRemoveServerFile = useCallback(
    async (fileId: string) => {
      if (!batchIdRef.current) {
        return;
      }
      try {
        await apiClient.removeBatchFile(batchIdRef.current, fileId);
        setQueue((prev) => prev.filter((entry) => entry.serverFileId !== fileId));
        await refreshPrecheck(batchIdRef.current);
      } catch (err: unknown) {
        setPageError(err instanceof ApiClientError ? err.message : "Could not remove file.");
      }
    },
    [refreshPrecheck],
  );

  async function handleRemoveList() {
    if (!batchIdRef.current) {
      return;
    }
    try {
      await apiClient.removeBatchList(batchIdRef.current);
      await refreshPrecheck(batchIdRef.current);
    } catch (err: unknown) {
      setPageError(err instanceof ApiClientError ? err.message : "Could not remove list.");
    }
  }

  const defaultBudget = precheck?.default_budget_usd;
  const needsNoCap = !draftRun.budgetInput.trim() && defaultBudget === null;
  const capText = isPublic && ownKey.trim()
    ? "None: billed to your own key"
    : draftRun.budgetInput.trim()
    ? `$${draftRun.budgetInput.trim()}`
    : typeof defaultBudget === "number"
      ? `$${defaultBudget} (${isPublic ? "demo limit" : "saved default"})`
      : "No spending limit set";

  async function handleConfirmStartRun() {
    if (!batchIdRef.current) {
      return;
    }
    setStartingRun(true);
    setPageError(null);
    const trimmedBudget = draftRun.budgetInput.trim();
    const parsedBudget = trimmedBudget === "" ? null : Number(trimmedBudget);
    if (trimmedBudget !== "" && (!Number.isFinite(parsedBudget) || (parsedBudget ?? 0) <= 0)) {
      setPageError("Budget must be a positive number.");
      setConfirmOpen(false);
      setStartingRun(false);
      return;
    }

    try {
      const payload = { confirm: true, budget_usd: parsedBudget, ...(needsNoCap ? { no_cap: true } : {}) };
      const key = isPublic ? ownKey.trim() : "";
      const result = key
        ? await apiClient.startRun(batchIdRef.current, payload, key)
        : await apiClient.startRun(batchIdRef.current, payload);
      if (result.needs_drive) {
        // not awaited: the progress page polls while this request does the work
        void apiClient.driveRun(result.run_id, key || undefined).catch(() => undefined);
      }
      setConfirmOpen(false);
      dismissedBatchIdRef.current = batchIdRef.current;
      batchIdRef.current = null;
      writeStoredDraftBatchId(null);
      setKeptSelection(false);
      clearDraftRun();
      navigate(`/runs/${encodeURIComponent(result.run_id)}`, {
        state: { status: result.status },
      });
    } catch (err: unknown) {
      setConfirmOpen(false);
      if (err instanceof ApiClientError) {
        setPageError(err.message);
      } else {
        setPageError("Could not start run.");
      }
    } finally {
      setStartingRun(false);
    }
  }

  const activeCount = queue.filter((item) => item.status === "queued" || item.status === "uploading").length;

  const mergedRows = useMemo<MergedFileRow[]>(() => {
    const rows: MergedFileRow[] = [];
    const seenServerIds = new Set<string>();
    const pathById = new Map(queue.map((q) => [q.serverFileId, q.folderPath]));

    for (const pf of precheck?.files ?? []) {
      seenServerIds.add(pf.file_id);
      rows.push({
        rowKey: `pf-${pf.file_id}`,
        name: cleanDisplayName(pf.name),
        sizeBytes: pf.size_bytes,
        pages: pf.pages,
        folder: parentFolder(pathById.get(pf.file_id)),
        precheckItem: pf,
      });
    }

    for (const q of queue) {
      if (q.serverFileId && seenServerIds.has(q.serverFileId)) {
        continue;
      }
      rows.push({
        rowKey: q.id,
        name: q.name,
        sizeBytes: q.sizeBytes,
        pages: null,
        folder: parentFolder(q.folderPath),
        queueItem: q,
      });
    }

    // The folder is only named where two files share a name
    const nameCounts = new Map<string, number>();
    for (const row of rows) {
      nameCounts.set(row.name.toLowerCase(), (nameCounts.get(row.name.toLowerCase()) ?? 0) + 1);
    }
    return rows.map((row) => (nameCounts.get(row.name.toLowerCase())! > 1 ? row : { ...row, folder: undefined }));
  }, [precheck?.files, queue]);

  const mergedColumns = useMemo<ReadonlyArray<TableColumn<MergedFileRow>>>(
    () => [
      {
        key: "name",
        header: "File Name",
        sortable: true,
        sortValue: (row) => row.name,
        render: (row) => (
          <>
            <span className="mono-text" title={row.name}>
              {truncateDisplayName(row.name)}
            </span>
            {row.folder ? <span className="muted-text">{` in ${cleanDisplayName(row.folder)}`}</span> : null}
          </>
        ),
      },
      {
        key: "pages_size",
        header: "Pages / Size",
        sortable: true,
        sortValue: (row) => row.pages ?? row.sizeBytes,
        render: (row) => (
          <span className="mono-text">
            {row.pages !== null ? `${row.pages} pp · ${formatBytes(row.sizeBytes)}` : formatBytes(row.sizeBytes)}
          </span>
        ),
      },
      {
        key: "status",
        header: "Notices",
        render: (row) => {
          const q = row.queueItem;
          const pf = row.precheckItem;
          if (q) {
            if (q.status === "queued" || q.status === "uploading") {
              return (
                <div className="progress-summary">
                  <span>{q.status === "uploading" ? "Uploading..." : "Queued"}</span>
                  <progress
                    className="themed-progress"
                    max={100}
                    value={q.status === "uploading" ? 55 : 10}
                    aria-label={`Upload progress for ${row.name}`}
                  />
                </div>
              );
            }
            if (q.status === "failed" || q.status === "rejected" || q.status === "cancelled") {
              return <span className="notice-rejected">{q.error ?? q.status}</span>;
            }
            return <span className="notice-ready">Uploaded, waiting for check</span>;
          }
          if (pf) {
            const notice = precheckNotice(pf);
            return <span className={`notice-${notice.tone}`}>{notice.text}</span>;
          }
          return <span>—</span>;
        },
      },
      ...(isPublic
        ? []
        : [
            {
              key: "est_cost",
              header: "Est. Cost",
              render: (row: MergedFileRow) => (
                <span className="mono-text">
                  {row.precheckItem?.will_run ? "Included" : "—"}
                </span>
              ),
            },
          ]),
      {
        key: "actions",
        header: "Action",
        align: "right",
        render: (row) => {
          const q = row.queueItem;
          const pf = row.precheckItem;
          const label = row.folder ? `${row.name} in ${row.folder}` : row.name;
          return (
            <FormActions as="span">
              {q && (q.status === "queued" || q.status === "uploading") ? (
                <Button
                  type="button"
                  variant="link"
                  aria-label={`Cancel ${label}`}
                  onClick={() => handleCancelUpload(q.id)}
                >
                  Cancel
                </Button>
              ) : null}
              {q && ((q.status === "failed" && q.retryable) || q.status === "cancelled") ? (
                <Button
                  type="button"
                  variant="link"
                  aria-label={`Retry ${label}`}
                  onClick={() => handleRetryUpload(q.id)}
                >
                  Retry
                </Button>
              ) : null}
              {q && (q.status === "rejected" || (q.status === "failed" && !q.retryable)) ? (
                <Button
                  type="button"
                  variant="link-danger"
                  aria-label={`Dismiss ${label}`}
                  onClick={() => setQueue((prev) => prev.filter((entry) => entry.id !== q.id))}
                >
                  Dismiss
                </Button>
              ) : null}
              {q && q.status === "uploaded" && q.serverFileId ? (
                <Button
                  type="button"
                  variant="link-danger"
                  aria-label={`Remove ${label}`}
                  onClick={() => void handleRemoveServerFile(q.serverFileId!)}
                >
                  Remove
                </Button>
              ) : null}
              {pf ? (
                <Button
                  type="button"
                  variant="link-danger"
                  aria-label={`Remove ${label}`}
                  onClick={() => void handleRemoveServerFile(pf.file_id)}
                >
                  Remove
                </Button>
              ) : null}
            </FormActions>
          );
        },
      },
    ],
    [handleRemoveServerFile, isPublic],
  );

  const totalPrecheckPages = useMemo(
    () => (precheck ? precheck.files.reduce((sum, item) => sum + (item.pages ?? 0), 0) : 0),
    [precheck],
  );

  async function handleStartFresh() {
    const existingId = batchIdRef.current ?? readStoredDraftBatchId();
    if (existingId) {
      dismissedBatchIdRef.current = existingId;
    }
    batchIdRef.current = null;
    writeStoredDraftBatchId(null);
    clearDraftRun();
    for (const controller of controllersRef.current.values()) {
      controller.abort();
    }
    precheckSeqRef.current += 1; // drop a check of the old selection
    setQueue([]);
    setPrecheck(null);
    setZipSkips([]);
    setNotAdded([]);
    setFolderSkips([]);
    setReadingFolder(false);
    folderSeqRef.current += 1;
    folderFileIdsRef.current.clear();
    setKeptSelection(false);
    setPageError(null);
    if (searchParams.has("batch")) {
      const next = new URLSearchParams(searchParams);
      next.delete("batch");
      setSearchParams(next, { replace: true });
    }
    if (existingId) {
      await apiClient.deleteBatch(existingId).catch(() => undefined);
    }
  }

  return (
    <div className="upload-stack">
      <PageHeader>
        <div>
          <h1 ref={headingRef} tabIndex={-1} className="page-title">
            New run
          </h1>
        </div>
        <FormActions>
          <input
            ref={pdfInputRef}
            className="file-input-hidden"
            type="file"
            multiple
            accept={pdfExtensions.join(",")}
            aria-hidden="true"
            tabIndex={-1}
            onChange={handlePdfInputChange}
          />
          <input
            ref={folderInputRef}
            className="file-input-hidden"
            type="file"
            multiple
            {...{ webkitdirectory: "" }}
            data-testid="folder-input"
            aria-hidden="true"
            tabIndex={-1}
            onChange={handleFolderInputChange}
          />
          <Button type="button" variant="secondary" onClick={() => pdfInputRef.current?.click()}>
            Add files
          </Button>

          <input
            ref={zipInputRef}
            className="file-input-hidden"
            type="file"
            accept={zipExtensions.join(",")}
            aria-hidden="true"
            tabIndex={-1}
            onChange={handleZipInputChange}
          />
          <input
            ref={listInputRef}
            className="file-input-hidden"
            type="file"
            accept={listExtensions.join(",")}
            aria-hidden="true"
            tabIndex={-1}
            onChange={handleListInputChange}
          />
        </FormActions>
      </PageHeader>
      <LiveRegion message={liveMessage} />

      {pageError ? (
        <ErrorState
          title="Action could not be completed"
          message={pageError}
          nextStep="Review the message above and try again."
        />
      ) : null}

      {keptSelection ? (
        <div className="state-notice state-notice-info" role="status">
          <span>Your unfinished selection was kept. </span>
          <Button type="button" variant="secondary" onClick={() => void handleStartFresh()}>
            Start fresh
          </Button>
        </div>
      ) : null}

      <div className="new-run-grid">
        <div className="new-run-main">
          {isPublic ? (
            <p className="muted-note">Files you upload are deleted after about an hour, with their results.</p>
          ) : null}
          {isPublic && publicSite?.samples?.length ? (
            <SamplePicker samples={publicSite.samples} onPick={(file) => enqueueFiles([file], "pdf")} />
          ) : null}
          <UploadDropZone
            dragActive={dragActive}
            hasListSummary={Boolean(precheck?.list_summary)}
            onDragActiveChange={setDragActive}
            onDrop={handleDrop}
            onBrowseFiles={() => pdfInputRef.current?.click()}
            onChooseFolder={() => folderInputRef.current?.click()}
            onChooseZip={() => zipInputRef.current?.click()}
            onChooseList={() => listInputRef.current?.click()}
            onRemoveList={() => void handleRemoveList()}
            singlePdfOnly={isPublic}
          />

          {isPublic ? (
            <div className="filter-field">
              <label htmlFor="own-key">Your own Gemini API key (optional)</label>
              <input
                id="own-key"
                type="password"
                autoComplete="off"
                spellCheck={false}
                value={ownKey}
                onChange={(event) => setOwnKey(event.target.value)}
              />
              <p className="muted-note">
                Used for your run only and not saved. Without it the run uses one of today&apos;s free runs.
              </p>
            </div>
          ) : null}

          {readingFolder ? <LoadingState title="Reading folder..." nextStep="Looking for PDFs in it and its subfolders." /> : null}

          {precheckLoading ? (
            <LoadingState title="Checking files..." nextStep="Reading files and estimating cost." />
          ) : null}

          {zipSkips.length > 0 ? (
            <div className="state-notice state-notice-info" role="status">
              {`Skipped in ZIP (${zipSkips.length}): ${zipSkips.join("; ")}`}
            </div>
          ) : null}

          {notAdded.length > 0 ? (
            <div className="state-notice state-notice-info" role="status">
              {`Not added: ${cleanDisplayName(notAdded.join("; "))}`}
            </div>
          ) : null}

          {folderSkips.length > INLINE_SKIP_LIMIT ? (
            <details className="state-notice state-notice-info">
              <summary>{`Skipped in folder (${folderSkips.length})`}</summary>
              <ul className="problem-list">
                {folderSkips.map((line, index) => (
                  <li key={index}>{cleanDisplayName(line)}</li>
                ))}
              </ul>
            </details>
          ) : folderSkips.length > 0 ? (
            <div className="state-notice state-notice-info" role="status">
              {`Skipped in folder (${folderSkips.length}): ${cleanDisplayName(folderSkips.join("; "))}`}
            </div>
          ) : null}

          <section className="upload-stack" aria-labelledby="precheck-list-heading">
            <PageHeader>
              <h2 id="precheck-list-heading">{`File list (${mergedRows.length})`}</h2>
              <span className="muted-text">
                {mergedRows.length > 0
                  ? "Rejected files are skipped automatically unless removed"
                  : isPublic ? "Add a PDF above" : "Add PDFs, a ZIP archive, or an Excel file list above"}
              </span>
            </PageHeader>

              {precheck?.list_summary ? (
                <Card as="div" variant="summary">
                  <h3>{`Excel list: ${precheck.list_summary.list_file_name} (${precheck.list_summary.listed_count} listed)`}</h3>
                  {precheck.list_summary.not_found.length > 0 ? (
                    <div>
                      <p>{`Not found (${precheck.list_summary.not_found.length}):`}</p>
                      <ul className="problem-list">
                        {precheck.list_summary.not_found.map((name) => (
                          <li key={name}>{name}</li>
                        ))}
                      </ul>
                    </div>
                  ) : null}
                  {precheck.list_summary.multiple_matches.length > 0 ? (
                    <div>
                      <p>{`Multiple matches (${precheck.list_summary.multiple_matches.length}):`}</p>
                      <ul className="problem-list">
                        {precheck.list_summary.multiple_matches.map((item) => (
                          <li key={item.name}>{`${item.name} (${item.match_count} matches)`}</li>
                        ))}
                      </ul>
                    </div>
                  ) : null}
                  {precheck.list_summary.skipped_files.length > 0 ? (
                    <div>
                      <p>{`Skipped files (${precheck.list_summary.skipped_files.length}):`}</p>
                      <ul className="problem-list">
                        {precheck.list_summary.skipped_files.map((name) => (
                          <li key={name}>{name}</li>
                        ))}
                      </ul>
                    </div>
                  ) : null}
                </Card>
              ) : null}

              <Table
                caption="File list"
                captionHidden
                columns={mergedColumns}
                rows={mergedRows}
                getRowKey={(row) => row.rowKey}
                getRowClassName={(row) => {
                  const q = row.queueItem;
                  const pf = row.precheckItem;
                  if (
                    (q && (q.status === "failed" || q.status === "rejected")) ||
                    (pf && !pf.will_run)
                  ) {
                    return "table-row-rejected";
                  }
                  return "";
                }}
                emptyTitle="No files staged"
                emptyNextStep={isPublic ? "Drop a PDF above." : "Drop PDFs or a ZIP archive above."}
              />
            </section>
        </div>

        <EstimatePanel
          precheck={precheck}
          totalPrecheckPages={totalPrecheckPages}
          budgetInput={draftRun.budgetInput}
          onBudgetInputChange={(value) => setDraftRun((prev) => ({ ...prev, budgetInput: value }))}
          monthlySpend={monthlySpend}
          fixedCap={isPublic}
          formatMoney={formatMoney}
          action={
            <Button
              type="button"
              variant="primary"
              className="estimate-action"
              disabled={!precheck || precheckLoading || readingFolder || activeCount > 0 || precheck.files_to_run === 0 || startingRun}
              onClick={() => {
                setNoCapChecked(false);
                setConfirmOpen(true);
              }}
            >
              <Icon name="play_arrow" size="sm" />
              <span>Start run</span>
            </Button>
          }
        />
      </div>

      <Dialog
        open={confirmOpen}
        title="Confirm run"
        confirmLabel="Confirm and start"
        busy={startingRun}
        onConfirm={() => void handleConfirmStartRun()}
        onClose={() => setConfirmOpen(false)}
        confirmDisabled={needsNoCap && !noCapChecked}
      >
        <p>
          {(() => {
            if (precheck?.sample_run) {
              return "Sample run: nothing is sent to a model. The screen replays a recorded reading of this made-up file.";
            }
            const count = precheck?.files_to_run ?? 0;
            const filePhrase = `${count} ${count === 1 ? "file" : "files"}`;
            const poss = count === 1 ? "its" : "their";
            const est = precheck?.estimate;
            if (est?.is_local) {
              const modelPart = est.model ? ` (${est.model})` : "";
              return `${filePhrase} will stay on this machine${modelPart}: ${poss} text and any page images.`;
            }
            const recipient =
              est?.provider && est?.model
                ? `${est.provider} (${est.model})`
                : est?.provider || est?.model || "the configured model";
            return `${filePhrase} will be sent outside this machine to ${recipient}: ${poss} text and, if a check needs them, page images.`;
          })()}
        </p>
        <dl className="confirm-summary-list">
          {precheck?.sample_run || isPublic ? null : (
            <>
              <dt>Spending cap</dt>
              <dd>{capText}</dd>
            </>
          )}
          {(precheck?.list_summary?.not_found.length ?? 0) > 0 ? (
            <>
              <dt>Names not found</dt>
              <dd>{precheck?.list_summary?.not_found.length ?? 0}</dd>
            </>
          ) : null}
          {(precheck?.list_summary?.skipped_files.length ?? 0) > 0 ? (
            <>
              <dt>Skipped files</dt>
              <dd>{precheck?.list_summary?.skipped_files.length ?? 0}</dd>
            </>
          ) : null}
          {precheck && !precheck.sample_run ? (
            <>
              <dt>Estimate</dt>
              <dd>{isPublic
                ? formatEstimateTime(precheck.estimate.estimated_seconds)
                : `${formatEstimateTime(precheck.estimate.estimated_seconds)}, ${formatEstimateCost(precheck.estimate)}`}</dd>
            </>
          ) : null}
        </dl>
        {needsNoCap ? <NoCapCheckbox checked={noCapChecked} onChange={setNoCapChecked} /> : null}
      </Dialog>
    </div>
  );
}
