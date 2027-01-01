import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState, type RefObject } from "react";
import { useLocation, useNavigate, useParams } from "react-router";
import { ApiClientError, apiClient, notifyUnauthorized } from "../api/client";
import type { MetaField, ReviewRecord } from "../api/types";
import { Button } from "../components/Button";
import { RerunNotice } from "../components/RerunNotice";
import { Dialog } from "../components/Dialog";
import { FormField } from "../components/FormField";
import { Icon } from "../components/Icon";
import { LinkButton } from "../components/LinkButton";
import { PageHeader } from "../components/PageHeader";
import type { PageKindInfo, PageViewerHandle } from "../components/PageViewer";
import type { RawPositionItem } from "../components/pageViewerGeometry";
import { ReviewDecisionToolbar } from "../components/ReviewDecisionToolbar";
import { ReviewFieldCard } from "../components/ReviewFieldCard";
import { ErrorState, LoadingState } from "../components/StateNotice";
import { StatusBadge } from "../components/StatusBadge";
import { useAppSession } from "../state/useAppSession";
import { pendingDraftsStore } from "../utils/pendingDrafts";
import { formatFieldEntry, parseListDraft, plainReason, rawFieldEditString, restorePayload } from "../utils/fieldEntry";
import { cleanDisplayName, truncateDisplayName } from "../utils/filename";

const LazyPageViewer = lazy(() =>
  import("../components/PageViewer").then((mod) => ({ default: mod.PageViewer })),
);

interface ReviewRecordPageProps {
  headingRef: RefObject<HTMLHeadingElement | null>;
}

interface ReviewLocationState {
  queueIds?: string[];
}

/** The fields a reviewer checks first, always listed, in this order. */
const PRIMARY_KEYS = ["title", "numbers", "manufacturers", "suppliers", "revision_date", "version_number", "jurisdiction"];
const PRIMARY_BY_RESULTS_KEY: Record<string, string> = {
  title: "title",
  manufacturer: "manufacturers",
  supplier: "suppliers",
  revision_date: "revision_date",
};
/** Shown in the header or internal; a flag on one of these is listed with the record's own checks. */
const HIDDEN_KEYS = new Set([
  "file_name",
  "page_from",
  "page_to",
  "status",
  "review_reasons",
  "review_origins",
  "doubt_origins",
  "conversion_events",
]);
const LABELS: Record<string, string> = {
  title: "Product name",
  revision_date: "Revision date",
  version_number: "Version", doubts: "Model notes" };

function primaryRank(field: MetaField): number {
  const byKey = PRIMARY_KEYS.indexOf(field.key);
  if (byKey >= 0) {
    return byKey;
  }
  return PRIMARY_KEYS.indexOf(PRIMARY_BY_RESULTS_KEY[field.results_key ?? ""] ?? "");
}

/** Names the checks use for a row that its key and label do not give. */
const CHECK_FIELD_ALIASES: Record<string, string> = { number: "numbers", mfr_alias: "numbers" };

const baseKey = (field: string): string => field.replace(/[[.].*$/, "");

function buildEditPayload(field: MetaField, draft: string): unknown {
  if (field.kind === "object_list" || field.kind === "number_list") {
    const entries = parseListDraft(draft)
      .map((item) => item.trim())
      .filter(Boolean);
    if (field.kind === "object_list") {
      return entries;
    }
    return entries.map((entry) => {
      const colonIdx = entry.indexOf(":");
      if (colonIdx > 0) {
        return {
          type: entry.slice(0, colonIdx).trim(),
          value: entry.slice(colonIdx + 1).trim() || null,
        };
      }
      return { type: "number", value: entry };
    });
  }
  if (field.key === "starting_page") {
    const trimmed = draft.trim();
    return trimmed === "" ? null : Number(trimmed);
  }
  if (field.kind === "boolean") {
    return draft === "true";
  }
  return draft;
}

/** A stored value as shown to the reviewer; list entries are split by ";" because names hold commas. */
function entryText(raw: unknown, fieldKey: string): string {
  return formatFieldEntry(raw, fieldKey)
    .items.map((item) => item.text)
    .join("; ");
}

function normalizeToken(text: string): string {
  return text.trim().toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "");
}

function resolveMetaFieldKey(rawField: string | undefined, fields: ReadonlyArray<MetaField>): string | null {
  if (!rawField) {
    return null;
  }
  const token = normalizeToken(rawField);
  const needle = CHECK_FIELD_ALIASES[token] ?? token;
  if (!needle) {
    return null;
  }
  for (const field of fields) {
    if (normalizeToken(field.key) === needle) {
      return field.key;
    }
    if (field.results_key && normalizeToken(field.results_key) === needle) {
      return field.key;
    }
    if (normalizeToken(field.label).replace(/^has_/, "") === needle) {
      return field.key;
    }
    const labelBase = field.label.split("(")[0] ?? field.label;
    if (normalizeToken(labelBase) === needle) {
      return field.key;
    }
  }
  return null;
}

export function ReviewRecordPage({ headingRef }: ReviewRecordPageProps) {
  const { runId = "", recordId = "" } = useParams();
  const location = useLocation();
  const navigate = useNavigate();
  const { meta } = useAppSession();
  const locationState = (location.state as ReviewLocationState | null) ?? null;
  const viewerRef = useRef<PageViewerHandle | null>(null);
  const fetchedQueueRef = useRef(false);
  const initialQueueLenRef = useRef((locationState?.queueIds ?? []).length);
  const busyRef = useRef(false);
  const dialogNoteRef = useRef<HTMLTextAreaElement | null>(null);

  const [heldRecord, setRecord] = useState<ReviewRecord | null>(null);
  // The last record stays held while the next one loads; nothing may show it or act on it then.
  const record = heldRecord?.record_id === recordId ? heldRecord : null;
  const [positions, setPositions] = useState<RawPositionItem[]>([]);
  const [positionsFailed, setPositionsFailed] = useState(false);
  const [pagesMeta, setPagesMeta] = useState<PageKindInfo[]>([]);
  const [rawQueueRecords, setRawQueueRecords] = useState<ReviewRecord[] | null>(null);
  const [stateQueueIds, setStateQueueIds] = useState<string[]>(locationState?.queueIds ?? []);
  const [selectedField, setSelectedField] = useState<string | null>(null);
  const [loadedId, setLoadedId] = useState("");
  const [error, setError] = useState<string | null>(null);

  const initialDraft = recordId ? pendingDraftsStore.get(recordId) : undefined;
  const [editingField, setEditingField] = useState<string | null>(initialDraft?.fieldKey ?? null);
  const [draftValue, setDraftValue] = useState<string>(initialDraft?.draftValue ?? "");
  const [fieldError, setFieldError] = useState<{ fieldKey: string; message: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [conflictMessage, setConflictMessage] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [savedNote, setSavedNote] = useState<string | null>(null);
  const [lifecycleDialog, setLifecycleDialog] = useState<{
    target: string;
    title: string;
    confirmLabel: string;
    variant: "default" | "destructive";
    description: string;
    edits?: string[];
  } | null>(null);
  const [dialogNote, setDialogNote] = useState("");
  const [approved, setApproved] = useState<{ recordId: string; version: number; back: string; name: string } | null>(null);
  const [dialogError, setDialogError] = useState<string | null>(null);
  const [detailsOpen, setDetailsOpen] = useState(false);
  const [editsToConfirm, setEditsToConfirm] = useState<string[] | null>(null);
  const [askUnsaved, setAskUnsaved] = useState(false);

  const loading = Boolean(recordId) && loadedId !== recordId;

  useEffect(() => {
    let active = true;
    if (!recordId || !runId) {
      return;
    }

    const shouldFetchQueue = !fetchedQueueRef.current && initialQueueLenRef.current === 0;
    if (shouldFetchQueue) {
      fetchedQueueRef.current = true;
    }

    Promise.all([
      apiClient.getReviewRecord(recordId, { open: true }),
      apiClient.getRecordPositions(recordId).catch(() => null),
      shouldFetchQueue ? apiClient.getReviewRecords(runId).catch(() => ({ records: [] })) : Promise.resolve(null),
    ])
      .then(([rec, posData, queueData]) => {
        if (!active) {
          return;
        }
        setRecord(rec);
        setPagesMeta([]);
        setSelectedField(null);
        setEditsToConfirm(null);
        setAskUnsaved(false);
        setPositionsFailed(posData === null);
        setPositions(Array.isArray(posData?.positions) ? (posData.positions as RawPositionItem[]) : []);
        if (queueData && Array.isArray(queueData.records)) {
          setRawQueueRecords(queueData.records as ReviewRecord[]);
        }
        const savedDraft = pendingDraftsStore.get(recordId);
        setEditingField(savedDraft?.fieldKey ?? null);
        setDraftValue(savedDraft?.draftValue ?? "");
        setFieldError(null);
        setConflictMessage(null);
        setActionError(null);
        setSavedNote(null);
        setLifecycleDialog(null);
        setDialogNote("");
        setDialogError(null);
        setError(null);
        if (rec.file_id) {
          apiClient
            .getFilePages(runId, rec.file_id)
            .then((pg) => {
              if (active && Array.isArray(pg.pages)) {
                setPagesMeta(pg.pages as PageKindInfo[]);
              }
            })
            .catch(() => undefined);
        }
      })
      .catch((err: unknown) => {
        if (err instanceof ApiClientError && err.status === 401) {
          notifyUnauthorized();
        }
        if (active) {
          setError(err instanceof ApiClientError ? err.message : "Could not load review record.");
        }
      })
      .finally(() => {
        if (active) {
          setLoadedId(recordId);
        }
      });

    return () => {
      active = false;
    };
  }, [recordId, runId]);

  const fieldsList = useMemo<ReadonlyArray<MetaField>>(
    () => (meta?.fields ?? []).map((f) => (LABELS[f.key] ? { ...f, label: LABELS[f.key] } : f)),
    [meta?.fields],
  );
  const mandatoryChecks = useMemo(
    () => new Set((meta?.reasons ?? []).filter((r) => r.mandatory).map((r) => r.check)),
    [meta?.reasons],
  );

  const activeChecks = useMemo(
    () => (record?.flagged_checks ?? []).filter((ch) => !ch.cleared),
    [record?.flagged_checks],
  );

  const { checksByFieldKey, unmatchedChecks } = useMemo(() => {
    const byKey = new Map<string, typeof activeChecks>();
    const unmatched: typeof activeChecks = [];
    for (const ch of activeChecks) {
      const resolvedKey = resolveMetaFieldKey(ch.field, fieldsList);
      if (resolvedKey && !HIDDEN_KEYS.has(resolvedKey)) {
        const list = byKey.get(resolvedKey) ?? [];
        list.push(ch);
        byKey.set(resolvedKey, list);
      } else {
        unmatched.push(ch);
      }
    }
    return { checksByFieldKey: byKey, unmatchedChecks: unmatched };
  }, [activeChecks, fieldsList]);

  const flaggedFields = useMemo(
    () => fieldsList.filter((f) => checksByFieldKey.has(f.key)),
    [checksByFieldKey, fieldsList],
  );
  // One fixed order: the primary fields, then any other flagged field so it shows without opening anything.
  const mainFields = useMemo(() => {
    const primary = fieldsList.filter((f) => primaryRank(f) >= 0).sort((a, b) => primaryRank(a) - primaryRank(b));
    return [...primary, ...flaggedFields.filter((f) => primaryRank(f) < 0)];
  }, [fieldsList, flaggedFields]);
  const otherFields = useMemo(
    () =>
      fieldsList.filter((f) => {
        if (primaryRank(f) >= 0 || checksByFieldKey.has(f.key) || HIDDEN_KEYS.has(f.key)) {
          return false;
        }
        return f.editable !== false || Boolean(formatFieldEntry(record?.current_record?.[f.key], f.key).value);
      }),
    [checksByFieldKey, fieldsList, record?.current_record],
  );

  const fieldValuesMap = useMemo(() => {
    const map: Record<string, string> = {};
    if (!record) {
      return map;
    }
    for (const f of fieldsList) {
      const parsed = formatFieldEntry(record.current_record?.[f.key], f.key);
      if (parsed.value) {
        map[f.key] = parsed.value;
      }
    }
    return map;
  }, [fieldsList, record]);

  const posByField = useMemo(() => {
    const map = new Map<string, RawPositionItem>();
    for (const p of positions) {
      for (const key of [p.field, baseKey(p.field)]) {
        if (!map.has(key)) {
          map.set(key, p);
        }
      }
    }
    return map;
  }, [positions]);

  const finishedSet = useMemo(() => new Set(meta?.finished_lifecycles ?? []), [meta?.finished_lifecycles]);
  const queueIds = useMemo(() => {
    if (rawQueueRecords) {
      return rawQueueRecords
        .filter((r) => !(r.is_finished === true || finishedSet.has(r.lifecycle)))
        .map((r) => r.record_id);
    }
    return stateQueueIds;
  }, [finishedSet, rawQueueRecords, stateQueueIds]);

  const currentIdx = queueIds.indexOf(recordId);
  const prevRecordId = currentIdx > 0 ? queueIds[currentIdx - 1] : null;
  const nextRecordId = currentIdx >= 0 && currentIdx + 1 < queueIds.length ? queueIds[currentIdx + 1] : null;
  const isReadOnly = record?.is_read_only === true;
  const otherOpen = detailsOpen || otherFields.some((f) => f.key === editingField);
  // J and K walk the rows that are on screen.
  const orderedFields = useMemo(
    () => (otherOpen ? [...mainFields, ...otherFields] : mainFields),
    [mainFields, otherFields, otherOpen],
  );
  const allowedTransitions = useMemo(() => new Set(record?.allowed_transitions ?? []), [record?.allowed_transitions]);
  const approveLifecycle = meta?.lifecycle_roles?.approve ?? "";
  const sentBackLifecycle = meta?.lifecycle_roles?.send_back ?? "";
  const nonSdsLifecycle = meta?.lifecycle_roles?.non_sds ?? "";
  const unresolvedLifecycle = meta?.lifecycle_roles?.unresolved ?? "";
  const canApprove = Boolean(!isReadOnly && approveLifecycle && allowedTransitions.has(approveLifecycle));
  const canSendBack = Boolean(!isReadOnly && sentBackLifecycle && allowedTransitions.has(sentBackLifecycle));
  const canMarkNonSds = Boolean(!isReadOnly && nonSdsLifecycle && allowedTransitions.has(nonSdsLifecycle));
  const canLeaveUnresolved = Boolean(!isReadOnly && unresolvedLifecycle && allowedTransitions.has(unresolvedLifecycle));

  const handleSelectField = useCallback((fieldKey: string) => {
    setSelectedField(fieldKey);
    viewerRef.current?.jumpToField(fieldKey);
    const page = formatFieldEntry(record?.current_record?.[fieldKey], fieldKey).items.find((i) => i.page !== null)?.page;
    if (!posByField.has(fieldKey) && typeof page === "number") {
      // no highlight for this value: still show its page (the viewer counts pages within this SDS)
      viewerRef.current?.jumpToPage(page);
    }
  }, [posByField, record]);

  const startEditing = useCallback(
    (fieldKey: string) => {
      if (!record || isReadOnly || busyRef.current) {
        return;
      }
      const existingDraft = pendingDraftsStore.get(record.record_id);
      const initialVal =
        existingDraft && existingDraft.fieldKey === fieldKey
          ? existingDraft.draftValue
          : rawFieldEditString(record.current_record?.[fieldKey]);
      setEditingField(fieldKey);
      setDraftValue(initialVal);
      setFieldError(null);
    },
    [isReadOnly, record],
  );

  function cancelEditing() {
    if (record) {
      pendingDraftsStore.delete(record.record_id);
    }
    setEditingField(null);
    setDraftValue("");
    setFieldError(null);
  }

  async function handleReloadRecord() {
    if (!recordId || busyRef.current) {
      return;
    }
    busyRef.current = true;
    setBusy(true);
    try {
      const fresh = await apiClient.getReviewRecord(recordId, { open: false });
      setRecord(fresh);
      setFieldError(null);
      setConflictMessage(null);
      setActionError(null);
    } catch (err: unknown) {
      if (err instanceof ApiClientError && err.status === 401) {
        notifyUnauthorized();
        return;
      }
      setActionError(err instanceof ApiClientError ? err.message : "Could not reload record.");
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  }

  async function saveField(field: MetaField, value: unknown) {
    if (!record || isReadOnly || busyRef.current) {
      return;
    }
    if (field.key === "starting_page" && Number.isNaN(value)) {
      setFieldError({ fieldKey: field.key, message: "Enter a page number." });
      return;
    }
    busyRef.current = true;
    setBusy(true);
    setFieldError(null);
    setActionError(null);
    setConflictMessage(null);
    try {
      const updated = await apiClient.editRecord(record.record_id, {
        field: field.key,
        value,
        version: record.version,
      });
      pendingDraftsStore.delete(record.record_id);
      setRecord(updated);
      setEditingField(null);
      setDraftValue("");
      setSavedNote("Saved");
    } catch (err: unknown) {
      if (err instanceof ApiClientError && err.status === 401) {
        pendingDraftsStore.set(record.record_id, { fieldKey: field.key, draftValue });
        notifyUnauthorized();
        return;
      }
      if (err instanceof ApiClientError && err.status === 409) {
        setConflictMessage(err.message || "Record was modified by another request.");
        return;
      }
      setFieldError({
        fieldKey: field.key,
        message: err instanceof ApiClientError ? err.message : "Could not save field edit.",
      });
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  }

  const isEdited = useCallback(
    (field: MetaField) => {
      const original = record?.original_record;
      if (field.editable === false || !original || !(field.key in original)) {
        return false;
      }
      return entryText(record.current_record?.[field.key], field.key) !== entryText(original[field.key], field.key);
    },
    [record],
  );

  const editingMeta = fieldsList.find((f) => f.key === editingField);
  const isDirty = useMemo(() => {
    if (!record || record.record_id !== recordId || !editingMeta) {
      return false;
    }
    const stored = rawFieldEditString(record.current_record?.[editingMeta.key]);
    if (editingMeta.kind === "object_list" || editingMeta.kind === "number_list") {
      return JSON.stringify(buildEditPayload(editingMeta, draftValue)) !== JSON.stringify(buildEditPayload(editingMeta, stored));
    }
    return draftValue !== stored;
  }, [draftValue, editingMeta, record, recordId]);

  // Typed text is kept while the page is away (browser back, sign-in again) and comes back with the record.
  useEffect(() => {
    if (!record || record.record_id !== recordId) {
      return;
    }
    if (isDirty && editingField) {
      pendingDraftsStore.set(recordId, { fieldKey: editingField, draftValue });
    } else {
      pendingDraftsStore.delete(recordId);
    }
  }, [draftValue, editingField, isDirty, record, recordId]);

  // Closing or reloading the tab, and following a link, would lose the text: stop both.
  useEffect(() => {
    if (!isDirty) {
      return;
    }
    function onBeforeUnload(event: BeforeUnloadEvent) {
      event.preventDefault();
    }
    function onLinkClick(event: MouseEvent) {
      const link = (event.target as Element | null)?.closest("a[href]");
      if (!link || link.getAttribute("href")?.startsWith("#") || link.hasAttribute("download")) {
        return;
      }
      if (link.getAttribute("target") === "_blank" || event.ctrlKey || event.metaKey || event.shiftKey) {
        return;
      }
      event.preventDefault();
      event.stopPropagation();
      setAskUnsaved(true);
    }
    window.addEventListener("beforeunload", onBeforeUnload);
    document.addEventListener("click", onLinkClick, true);
    return () => {
      window.removeEventListener("beforeunload", onBeforeUnload);
      document.removeEventListener("click", onLinkClick, true);
    };
  }, [isDirty]);

  /** Run an action that would drop the editor, unless it holds unsaved text: then ask first. */
  function unlessUnsaved(action: () => void) {
    if (isDirty) {
      setAskUnsaved(true);
      return;
    }
    if (editingField) {
      cancelEditing();
    }
    action();
  }

  const handleUndo = useCallback(async () => {
    if (!record || isReadOnly || busyRef.current) {
      return;
    }
    busyRef.current = true;
    setBusy(true);
    setActionError(null);
    setConflictMessage(null);
    try {
      const updated = await apiClient.undoRecord(record.record_id, { version: record.version });
      pendingDraftsStore.delete(record.record_id);
      setRecord(updated);
      setEditingField(null);
      setDraftValue("");
      setFieldError(null);
      setSavedNote("Undone");
    } catch (err: unknown) {
      if (err instanceof ApiClientError && err.status === 401) {
        notifyUnauthorized();
        return;
      }
      if (err instanceof ApiClientError && err.status === 409) {
        setConflictMessage(err.message || "Record was modified by another request.");
        return;
      }
      setActionError(err instanceof ApiClientError ? err.message : "Could not undo edit.");
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  }, [isReadOnly, record]);

  const executeLifecycle = useCallback(
    async (
      target: string,
      note?: string,
      fromDialog = false,
    ) => {
      if (!record || isReadOnly || busyRef.current) {
        return;
      }
      if (!target) {
        setActionError("Target lifecycle value is not configured in metadata.");
        return;
      }
      busyRef.current = true;
      setBusy(true);
      setActionError(null);
      setConflictMessage(null);
      try {
        const cleanedNote = note?.trim();
        const updated = await apiClient.transitionLifecycle(record.record_id, {
          lifecycle: target,
          ...(cleanedNote ? { note: cleanedNote } : {}),
          version: record.version,
        });
        pendingDraftsStore.delete(record.record_id);
        setLifecycleDialog(null);
        setDialogNote("");
        setDialogError(null);
        setRecord(updated);
        setSavedNote(`Updated: ${updated.lifecycle}`);
        const remainingQueue = queueIds.filter((id) => id !== record.record_id);
        setStateQueueIds(remainingQueue);
        setRawQueueRecords((prev) =>
          prev ? prev.map((r) => (r.record_id === record.record_id ? updated : r)) : prev,
        );
        if (target === approveLifecycle) {
          setApproved({ recordId: record.record_id, version: updated.version, back: updated.allowed_transitions?.includes(record.lifecycle) ? record.lifecycle : (updated.allowed_transitions?.[0] ?? record.lifecycle), name: record.file_name });
        }
        const targetNext =
          nextRecordId && nextRecordId !== record.record_id
            ? nextRecordId
            : remainingQueue[0] ?? null;
        if (targetNext) {
          navigate(`/runs/${encodeURIComponent(runId)}/records/${encodeURIComponent(targetNext)}`, {
            state: { queueIds: remainingQueue },
          });
        } else if (target !== approveLifecycle) {
          // after the last approval stay here, so it can still be undone
          navigate(`/runs/${encodeURIComponent(runId)}/review`);
        }
      } catch (err: unknown) {
        if (err instanceof ApiClientError && err.status === 401) {
          notifyUnauthorized();
          return;
        }
        if (fromDialog) {
          const msg = err instanceof ApiClientError ? err.message : "Could not update lifecycle.";
          setDialogError(msg);
          setTimeout(() => {
            dialogNoteRef.current?.focus();
          }, 0);
          return;
        }
        if (err instanceof ApiClientError && err.status === 409) {
          setLifecycleDialog(null);
          setConflictMessage(err.message || "Record was modified by another request.");
          return;
        }
        if (
          err instanceof ApiClientError &&
          err.status === 400 &&
          target === approveLifecycle &&
          !fromDialog &&
          err.code === "note_required"
        ) {
          setDialogNote("");
          setDialogError(null);
          setLifecycleDialog({
            target: approveLifecycle,
            title: "Approve with note",
            confirmLabel: "Approve",
            variant: "default",
            description: err.message,
          });
          setTimeout(() => {
            dialogNoteRef.current?.focus();
          }, 0);
          return;
        }
        setLifecycleDialog(null);
        setActionError(err instanceof ApiClientError ? err.message : "Could not update lifecycle.");
      } finally {
        busyRef.current = false;
        setBusy(false);
      }
    },
    [approveLifecycle, isReadOnly, navigate, nextRecordId, queueIds, record, runId],
  );

  /** Approve at once, or first show the reviewer what they changed. */
  const requestApprove = useCallback(() => {
    const edits = fieldsList.filter(isEdited).map((field) => {
      const before = entryText(record?.original_record?.[field.key], field.key) || "Not found";
      const after = entryText(record?.current_record?.[field.key], field.key) || "Not found";
      return `${field.label}: ${before} -> ${after}`;
    });
    if (edits.length > 0) {
      const needsNote = (record?.flagged_checks ?? []).some(
        (ch) => !ch.cleared && Boolean(ch.check && mandatoryChecks.has(ch.check)),
      );
      if (needsNote) {
        setDialogNote("");
        setDialogError(null);
        setLifecycleDialog({
          target: approveLifecycle,
          title: "Approve with your edits?",
          confirmLabel: "Approve",
          variant: "default",
          description: "Approving a record with a mandatory review reason requires a note.",
          edits,
        });
        setTimeout(() => {
          dialogNoteRef.current?.focus();
        }, 0);
        return;
      }
      setEditsToConfirm(edits);
      return;
    }
    void executeLifecycle(approveLifecycle);
  }, [approveLifecycle, executeLifecycle, fieldsList, isEdited, mandatoryChecks, record]);

  async function settleRerun(choice: "keep" | "take_new") {
    if (!record || busyRef.current) {
      return;
    }
    busyRef.current = true;
    setBusy(true);
    setActionError(null);
    setConflictMessage(null);
    try {
      const updated = await apiClient.resolveRerun(record.record_id, { choice, version: record.version });
      pendingDraftsStore.delete(record.record_id);
      setRecord(updated);
      setSavedNote(choice === "keep" ? "Kept your version" : "Re-run decision saved");
    } catch (err: unknown) {
      if (err instanceof ApiClientError && err.status === 409) {
        setConflictMessage(err.message || "Record was modified by another request.");
      } else {
        setActionError(err instanceof ApiClientError ? err.message : "Could not save the decision.");
      }
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  }

  async function reopenExported() {
    const target = record?.allowed_transitions?.[0];
    if (!record || !target || busyRef.current) {
      return;
    }
    busyRef.current = true;
    setBusy(true);
    try {
      setRecord(await apiClient.transitionLifecycle(record.record_id, { lifecycle: target, version: record.version }));
    } catch (err: unknown) {
      setActionError(err instanceof ApiClientError ? err.message : "Could not move the record back.");
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  }

  async function undoApproval() {
    if (!approved || busyRef.current) {
      return;
    }
    busyRef.current = true;
    setBusy(true);
    try {
      const restored = await apiClient.transitionLifecycle(approved.recordId, {
        lifecycle: approved.back,
        version: approved.version,
      });
      setApproved(null);
      setRecord(restored);
      navigate(`/runs/${encodeURIComponent(runId)}/records/${encodeURIComponent(restored.record_id)}`);
    } catch (err: unknown) {
      setActionError(err instanceof ApiClientError ? err.message : "Could not undo the approval.");
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  }

  useEffect(() => {
    function isEditableElement(el: Element | null): boolean {
      if (!el || !(el instanceof HTMLElement)) {
        return false;
      }
      return (
        el.tagName === "INPUT" ||
        el.tagName === "TEXTAREA" ||
        el.tagName === "SELECT" ||
        el.isContentEditable
      );
    }

    function handleKeyDown(event: KeyboardEvent) {
      if (event.repeat || busyRef.current || !record || loading || error || lifecycleDialog || editingField !== null) {
        return;
      }
      if (event.ctrlKey || event.metaKey || event.altKey) {
        return;
      }
      if (document.querySelector('[role="dialog"], [role="menu"]')) {
        return;
      }
      if (isEditableElement(event.target as Element | null) || isEditableElement(document.activeElement)) {
        return;
      }
      const key = event.key.toLowerCase();
      if (key === "j" && !event.shiftKey) {
        event.preventDefault();
        if (orderedFields.length === 0) {
          return;
        }
        const idx = selectedField ? orderedFields.findIndex((f) => f.key === selectedField) : -1;
        const nextField = orderedFields[(idx + 1) % orderedFields.length];
        handleSelectField(nextField.key);
      } else if (key === "k" && !event.shiftKey) {
        event.preventDefault();
        if (orderedFields.length === 0) {
          return;
        }
        const idx = selectedField ? orderedFields.findIndex((f) => f.key === selectedField) : 0;
        const prevIdx = (idx - 1 + orderedFields.length) % orderedFields.length;
        handleSelectField(orderedFields[prevIdx].key);
      } else if (key === "e" && !event.shiftKey) {
        event.preventDefault();
        const targetField = selectedField ?? (flaggedFields[0] ?? orderedFields[0])?.key;
        if (targetField) {
          startEditing(targetField);
        }
      } else if (key === "a" && event.shiftKey) {
        if (canApprove) {
          event.preventDefault();
          requestApprove();
        }
      } else if (key === "u" && !event.shiftKey) {
        if (!isReadOnly) {
          event.preventDefault();
          void handleUndo();
        }
      }
    }

    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [canApprove, editingField, error, flaggedFields, handleSelectField, handleUndo, isReadOnly, lifecycleDialog, loading, orderedFields, record, requestApprove, selectedField, startEditing]);

  function isPositionMissing(pos: RawPositionItem): boolean {
    const extra = pos as { found?: boolean; value_rects?: unknown[]; quote_rects?: unknown[] };
    if (pos.status === "not_found" || extra.found === false) {
      return true;
    }
    const hasPlaces = (pos.places?.length ?? 0) > 0;
    const hasFlatRects = (extra.value_rects?.length ?? 0) > 0 || (extra.quote_rects?.length ?? 0) > 0;
    return !hasPlaces && !hasFlatRects;
  }

  const recordTitle = record
    ? formatFieldEntry(record.current_record?.title ?? record.current_record?.mock_title).value ||
      cleanDisplayName(record.file_name) ||
      "Untitled record"
    : "Review";

  const pdfUrl = record?.file_id
    ? `/api/runs/${encodeURIComponent(runId)}/files/${encodeURIComponent(record.file_id)}`
    : "";

  const headerFacts = record
    ? [
        formatFieldEntry(record.current_record?.doc_type, "doc_type").value,
        formatFieldEntry(record.current_record?.languages, "languages").value,
        typeof record.page_from === "number" && typeof record.page_to === "number"
          ? `${record.page_from > 1 ? "file " : ""}pp. ${record.page_from}-${record.page_to}`
          : "",
      ]
        .filter(Boolean)
        .join(" · ")
    : "";

  /** True when a quote of this field was looked for in the PDF and not located. */
  const quoteNotLocated = (fieldKey: string): boolean =>
    positions.some((p) => baseKey(p.field) === fieldKey && isPositionMissing(p));

  // A clicked or walked-to row is brought into view inside its pane.
  useEffect(() => {
    if (selectedField) {
      document.querySelector(`[data-field="${selectedField}"]`)?.scrollIntoView?.({ block: "nearest" });
    }
  }, [selectedField]);

  /** Open what an item of the warning line is about: its row, or the page a check without a field names. */
  function openCheck(field: string | null, page: number | null) {
    if (field) {
      handleSelectField(field);
    } else if (page !== null) {
      viewerRef.current?.jumpToPage(page); // the viewer counts pages within this SDS
    }
  }

  const toCheck = [
    ...mainFields.filter((f) => checksByFieldKey.has(f.key)).map((f) => ({
      key: f.key,
      text: f.label.replace(/\s*\(.*\)$/, "").toLowerCase(),
      reason: (checksByFieldKey.get(f.key) ?? []).map((ch) => plainReason(cleanDisplayName(ch.reason || ch.check || ""))).join("; "),
      needsNote: (checksByFieldKey.get(f.key) ?? []).some((ch) => ch.check && mandatoryChecks.has(ch.check)),
      field: f.key,
      page: null,
    })),
    // After the rows' own checks, the others by page then wording, so the line never reshuffles.
    ...[...unmatchedChecks].sort((a, b) => (Number(a.page) || 0) - (Number(b.page) || 0) || String(a.reason).localeCompare(String(b.reason))).map((ch, idx) => {
      const reason = plainReason(cleanDisplayName(ch.reason || ch.check || "Check flagged"));
      const boundary = /boundaries are unclear \(check (pp?)\. (\d+)([^)]*)\)/i.exec(reason);
      // A boundary reason names a page of the file; every other page is counted within this SDS.
      const page = boundary ? Number(boundary[2]) - ((record?.page_from ?? 1) - 1) : typeof ch.page === "number" ? ch.page : null;
      const shortByCheck: Record<string, string> = {
        boundary_several_check: "multiple SDS",
        boundary_excluded_pages_check: "excluded pages",
        kit_record_check: "kit summary",
        kit_component_check: "kit component",
        kit_possible_check: "possible kit",
        kit_revision_date_check: "kit revision date",
        kit_title_check: "kit title",
        near_duplicate_check: "near duplicate",
        possible_repeat_check: "possible repeat",
        repeat_file_check: "repeat file",
        repeat_in_file_check: "repeated pages",
      };
      const cleanedField = ch.field && ch.field !== "Document" ? ` (${cleanDisplayName(ch.field)})` : "";
      const strippedReason = reason.replace(/;\s*requires review$/i, "").trim();
      const shortText = boundary
        ? `${boundary[1] === "p" ? "page" : "pages"} ${boundary[2]}${boundary[3]} boundary`
        : (ch.check && shortByCheck[ch.check]) || `${strippedReason}${cleanedField}`;
      return {
        key: ch.doubt_id ?? `check-${idx}`,
        text: shortText,
        reason,
        needsNote: Boolean(ch.check && mandatoryChecks.has(ch.check)),
        field: null,
        page,
      };
    }),
  ];

  function renderFieldCard(field: MetaField, isFlagged: boolean) {
    if (!record) {
      return null;
    }
    const cur = formatFieldEntry(record.current_record?.[field.key], field.key);
    const orig = formatFieldEntry(record.original_record?.[field.key], field.key);
    const checks = checksByFieldKey.get(field.key) ?? [];
    const hasMand = checks.some((ch) => (ch.check ? mandatoryChecks.has(ch.check) : false));
    const isSelected = selectedField === field.key;
    const isEditing = editingField === field.key;
    const missingPos = isSelected && quoteNotLocated(field.key);
    const thisFieldError = fieldError?.fieldKey === field.key ? fieldError.message : null;

    return (
      <ReviewFieldCard
        key={field.key}
        field={field}
        isFlagged={isFlagged}
        isSelected={isSelected}
        isEditing={isEditing}
        isReadOnly={isReadOnly}
        busy={busy}
        cur={cur}
        orig={orig}
        checks={checks}
        hasMand={hasMand}
        missingPos={missingPos}
        isEdited={isEdited(field)}
        onRestore={(f) => unlessUnsaved(() => void saveField(f, restorePayload(f.kind, record.original_record?.[f.key])))}
        draftValue={draftValue}
        fieldError={thisFieldError}
        onSelectField={handleSelectField}
        onStartEditing={(key) => (key === editingField ? startEditing(key) : unlessUnsaved(() => startEditing(key)))}
        onDraftChange={setDraftValue}
        onSaveField={(f) => void saveField(f, buildEditPayload(f, draftValue))}
        onCancelEditing={cancelEditing}
      />
    );
  }

  // Shown in the fields pane, also while the next record is still on its way.
  const approvedNotice = approved ? (
    <div className="state-notice state-notice-info" role="status">
      {`Approved ${approved.name}. `}
      <Button type="button" variant="link" disabled={busy} onClick={() => unlessUnsaved(() => void undoApproval())}>
        Undo approval
      </Button>
    </div>
  ) : null;
  const panesShown = !loading && !error && record !== null;

  return (
    <section className="upload-stack review-page" aria-labelledby="review-record-heading">
      <PageHeader className="review-title-row sub-bar">
        <div className="review-head">
          <LinkButton to={`/runs/${encodeURIComponent(runId)}/review`} inline>
            <Icon name="arrow_back" size="sm" />
            <span>Queue</span>
          </LinkButton>
          <h1 id="review-record-heading" ref={headingRef} tabIndex={-1} className="page-title" title={recordTitle}>
            {truncateDisplayName(recordTitle, 70)}
          </h1>
          {record ? (
            <>
              <StatusBadge value={record.system_status} systemStatuses={meta?.system_statuses} />
              <StatusBadge value={record.lifecycle} />
              <span className="muted-text review-facts">{headerFacts}</span>
              {record.repeat_decision === "repeat" ? (
                <span className="state-pill state-pill-done">Marked repeat</span>
              ) : record.repeat_decision === "different" ? (
                <span className="state-pill state-pill-warning">Marked different</span>
              ) : null}
              {savedNote ? <span className="review-saved-text">{savedNote}</span> : null}
            </>
          ) : null}
        </div>
        <ReviewDecisionToolbar
          runId={runId}
          record={record}
          isReadOnly={isReadOnly}
          busy={busy}
          canSendBack={canSendBack}
          canMarkNonSds={canMarkNonSds}
          canLeaveUnresolved={canLeaveUnresolved}
          canApprove={canApprove}
          prevRecordId={prevRecordId}
          nextRecordId={nextRecordId}
          onSendBack={() => unlessUnsaved(() => {
            setDialogNote("");
            setDialogError(null);
            setLifecycleDialog({
              target: sentBackLifecycle,
              title: "Send back record",
              confirmLabel: "Send back",
              variant: "default",
              description: "Add a note if needed.",
            });
          })}
          onMarkNonSds={() => unlessUnsaved(() => {
            setDialogNote("");
            setDialogError(null);
            setLifecycleDialog({
              target: nonSdsLifecycle,
              title: "Mark as non SDS",
              confirmLabel: "Mark non SDS",
              variant: "destructive",
              description: "Confirm marking this record as non SDS.",
            });
          })}
          onLeaveUnresolved={() => unlessUnsaved(() => {
            setDialogNote("");
            setDialogError(null);
            setLifecycleDialog({
              target: unresolvedLifecycle,
              title: "Leave record unresolved",
              confirmLabel: "Leave unresolved",
              variant: "default",
              description: "Confirm leaving this record unresolved.",
            });
          })}
          onApprove={() => unlessUnsaved(requestApprove)}
          onUndo={() => unlessUnsaved(() => void handleUndo())}
          onNavigateRecord={(targetId) =>
            unlessUnsaved(() =>
              navigate(`/runs/${encodeURIComponent(runId)}/records/${encodeURIComponent(targetId)}`, {
                state: { queueIds },
              }),
            )
          }
        />
      </PageHeader>

      {isReadOnly ? (
        <div className="notice-amber" role="status">
          Exported records are read-only.
        </div>
      ) : null}

      {record && (record.rerun_conflict || record.rerun_removed) ? (
        <RerunNotice
          record={record}
          busy={busy}
          onSettle={(choice) => void settleRerun(choice)}
          onReopen={() => void reopenExported()}
        />
      ) : null}

      {conflictMessage ? (
        <PageHeader className="notice-rejected" role="alert">
          <span>{conflictMessage}</span>
          <Button type="button" variant="secondary" disabled={busy} onClick={() => void handleReloadRecord()}>
            Reload
          </Button>
        </PageHeader>
      ) : null}

      {positionsFailed ? (
        <div className="notice-amber" role="status">
          Highlights could not be loaded. Check the values against the pages.
        </div>
      ) : null}

      {actionError ? (
        <div className="notice-rejected" role="alert">
          {actionError}
        </div>
      ) : null}

      {loading && !approved ? <LoadingState title="Loading record..." nextStep="Fetching record fields and PDF positions." /> : null}
      {error && !loading ? (
        <ErrorState
          title="Could not load review record"
          message={error}
          nextStep="Return to the review queue or results table."
        />
      ) : null}

      {/* One tree for "loading the next record" and "record shown", so Undo approval is never re-created under a click. */}
      {approved || panesShown ? (
        <>
          <div className="review-warning" role={panesShown ? "group" : undefined} aria-label={panesShown ? "Things to check" : undefined}>
            {panesShown ? (
              <>
                {toCheck.length > 0 ? (
                  <>
                    <strong>{`${toCheck.length} to check:`}</strong>
                    {toCheck.map((item) => {
                      const tone = item.needsNote ? "notice-rejected" : "notice-amber";
                      return item.field || item.page !== null ? (
                        <Button key={item.key} type="button" variant="link" className={tone} title={item.reason} onClick={() => openCheck(item.field, item.page)}>
                          {item.text}
                        </Button>
                      ) : (
                        <span key={item.key} className={tone}>
                          {item.text}
                        </span>
                      );
                    })}
                  </>
                ) : (
                  <span className="muted-text">Nothing flagged</span>
                )}
              </>
            ) : null}
          </div>
          <div className="review-split-grid review-panes">
            <section className="review-pdf-pane" aria-label="PDF source document">
              {loading && approved ? <LoadingState title="Loading record..." nextStep="Fetching record fields and PDF positions." /> : null}
              {panesShown ? (
                pdfUrl ? (
                  <Suspense fallback={<LoadingState title="Loading PDF viewer..." nextStep="Preparing page view." />}>
                    <LazyPageViewer
                      key={record?.record_id}
                      ref={viewerRef}
                      firstPage={record?.page_from ?? 1}
                      lastPage={record?.page_to ?? undefined}
                      pdfUrl={pdfUrl}
                      downloadUrl={pdfUrl}
                      positions={positions}
                      fields={fieldsList}
                      fieldValues={fieldValuesMap}
                      pagesMeta={pagesMeta}
                      selectedField={selectedField}
                      onSelectField={(key) => {
                        const fieldKey = baseKey(key); // a highlight names one value of a list, such as numbers[1]
                        setSelectedField(fieldKey);
                        if (otherFields.some((f) => f.key === fieldKey)) {
                          setDetailsOpen(true);
                        }
                      }}
                    />
                  </Suspense>
                ) : (
                  <ErrorState
                    title="PDF file unavailable"
                    message="No source PDF file is linked to this record."
                    nextStep="Return to the review queue or results table."
                  />
                )
              ) : null}
            </section>

            <section className="review-fields-pane" aria-label="Extracted fields">
              {panesShown ? <h2 className="sr-only">Fields</h2> : null}
              {approvedNotice}
              {panesShown ? (
                <div className="field-table">
                  {mainFields.map((f) => renderFieldCard(f, checksByFieldKey.has(f.key)))}
                  <details
                    className="field-others"
                    open={otherOpen}
                    onToggle={(event) => setDetailsOpen((event.currentTarget as HTMLDetailsElement).open)}
                  >
                    <summary>{`Other details (${otherFields.length})`}</summary>
                    {otherFields.map((f) => renderFieldCard(f, false))}
                  </details>
                </div>
              ) : null}
            </section>
          </div>
        </>
      ) : null}

      <Dialog
        open={askUnsaved && editingMeta !== undefined}
        title={`Unsaved text in ${editingMeta?.label ?? ""}`}
        confirmLabel="Save"
        cancelLabel="Keep editing"
        busy={busy}
        onClose={() => setAskUnsaved(false)}
        onConfirm={() => {
          setAskUnsaved(false);
          if (editingMeta) {
            void saveField(editingMeta, buildEditPayload(editingMeta, draftValue));
          }
        }}
      >
        <p>Save or discard what you typed, then choose your action again.</p>
        <Button
          type="button"
          variant="secondary"
          onClick={() => {
            setAskUnsaved(false);
            cancelEditing();
          }}
        >
          Discard
        </Button>
      </Dialog>

      <Dialog
        open={editsToConfirm !== null}
        title="Approve with your edits?"
        confirmLabel="Approve"
        cancelLabel="Go back"
        busy={busy}
        onClose={() => setEditsToConfirm(null)}
        onConfirm={() => {
          setEditsToConfirm(null);
          void executeLifecycle(approveLifecycle);
        }}
      >
        <ul className="problem-list">
          {(editsToConfirm ?? []).map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
      </Dialog>

      <Dialog
        open={Boolean(lifecycleDialog)}
        title={lifecycleDialog?.title ?? ""}
        variant={lifecycleDialog?.variant ?? "default"}
        confirmLabel={lifecycleDialog?.confirmLabel ?? "Confirm"}
        busy={busy}
        onClose={() => {
          setLifecycleDialog(null);
          setDialogNote("");
          setDialogError(null);
        }}
        onConfirm={() => {
          if (lifecycleDialog) {
            void executeLifecycle(lifecycleDialog.target, dialogNote, true);
          }
        }}
      >
        <p>{lifecycleDialog?.description ?? ""}</p>
        {lifecycleDialog?.edits?.length ? (
          <ul className="problem-list">
            {lifecycleDialog.edits.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
        ) : null}
        <FormField
          id="review-lifecycle-note"
          label="Note"
          as="textarea"
          textareaRef={dialogNoteRef}
          inputClassName="field-inline-input"
          fieldClassName="upload-stack"
          rows={3}
          value={dialogNote}
          onChange={setDialogNote}
        />
        {dialogError ? (
          <div role="alert" className="notice-rejected">
            {dialogError}
          </div>
        ) : null}
      </Dialog>
    </section>
  );
}
