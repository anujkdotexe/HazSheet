import { APP_CONFIG } from "../config";
import type {
  ActivityEntry,
  ActivityQuery,
  AdminOverview,
  Lesson,
  AdminRecordDetail,
  AdminRunDetail,
  AdminRunSummary,
  AdminUser,
  ApiError,
  BatchSummary,
  DeleteDataResponse,
  ExportRequestPayload,
  HealthResponse,
  HomeResponse,
  MetaResponse,
  MonthlySpendResponse,
  CompareRecordsResponse,
  PrecheckResponse,
  QualityResponse,
  ReasonGroup,
  ReviewRecord,
  RunProgressResponse,
  RunResultsQuery,
  RunResultsResponse,
  RunStartPayload,
  SavedExportItem,
  SearchResponse,
  PublicSite,
  SessionInfo,
  SettingsResponse,
  UpdateSettingsPayload,
  UserRole,
} from "./types";
import type { ArchiveOverview, Filing, FilingChoices, MatchingView, PreparedFiling } from "./matchingTypes";

export class ApiClientError extends Error implements ApiError {
  readonly status: number;
  readonly message: string;
  readonly code?: string;

  constructor(status: number, message: string, code?: string) {
    super(message);
    this.name = "ApiClientError";
    this.status = status;
    this.message = message;
    this.code = code;
  }
}

type UnauthorizedHandler = () => void;
let unauthorizedHandler: UnauthorizedHandler | null = null;

/** Register the single app-wide handler invoked whenever any API request returns 401. */
export function setUnauthorizedHandler(handler: UnauthorizedHandler | null): void {
  unauthorizedHandler = handler;
}

/** Invoke the registered 401 handler if one is active. */
export function notifyUnauthorized(): void {
  unauthorizedHandler?.();
}

async function extractErrorInfo(response: Response): Promise<{ message: string; code?: string }> {
  const fallback = response.statusText || `Request failed (${response.status})`;
  try {
    const contentType = response.headers.get("content-type") ?? "";
    if (contentType.includes("application/json")) {
      const body = (await response.json()) as { detail?: unknown; message?: unknown; code?: unknown };
      const code = typeof body.code === "string" && body.code.trim() ? body.code : undefined;
      if (typeof body.detail === "string" && body.detail.trim()) {
        return { message: body.detail, code };
      }
      if (typeof body.message === "string" && body.message.trim()) {
        return { message: body.message, code };
      }
      return { message: fallback, code };
    }
    const text = await response.text();
    if (text.trim()) {
      return { message: text.trim().slice(0, 300) };
    }
  } catch {
    return { message: fallback };
  }
  return { message: fallback };
}

interface RequestOptions {
  skipUnauthorized?: boolean;
}

async function requestRaw(path: string, init: RequestInit = {}, options: RequestOptions = {}): Promise<Response> {
  const url = `${APP_CONFIG.apiBaseUrl}${path}`;
  const headers = new Headers(init.headers);
  if (init.body !== undefined && !(init.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  let response: Response;
  try {
    response = await fetch(url, {
      ...init,
      headers,
      credentials: "include",
    });
  } catch (err) {
    const msg = err instanceof Error && err.message ? err.message : "Network error";
    throw new ApiClientError(0, msg);
  }

  if (response.status === 401 && !options.skipUnauthorized) {
    unauthorizedHandler?.();
  }

  if (!response.ok) {
    const info = await extractErrorInfo(response);
    throw new ApiClientError(response.status, info.message, info.code);
  }

  return response;
}

async function requestJson<T>(path: string, init: RequestInit = {}, options: RequestOptions = {}): Promise<T> {
  const response = await requestRaw(path, init, options);
  return (await response.json()) as T;
}

export interface FileDownload {
  blob: Blob;
  filename: string | null;
  warnings: string | null;
}

async function requestFile(path: string, init: RequestInit = {}): Promise<FileDownload> {
  const response = await requestRaw(path, init);
  const disposition = response.headers.get("Content-Disposition") ?? "";
  return {
    blob: await response.blob(),
    filename: /filename="([^"/\\]+)"/.exec(disposition)?.[1] ?? null,
    warnings: response.headers.get("X-Export-Warnings"),
  };
}

const matchingPath = (recordId: string) => `/api/records/${encodeURIComponent(recordId)}/matching`;

export const matchingApi = {
  getArchive: () => requestJson<ArchiveOverview>("/api/archive"),
  getMatching: (recordId: string) => requestJson<MatchingView>(matchingPath(recordId)),
  compare: (recordId: string) =>
    requestJson<MatchingView>(`${matchingPath(recordId)}/compare`, { method: "POST", body: JSON.stringify({}) }),
  prepare: (recordId: string, choices: FilingChoices) =>
    requestJson<PreparedFiling>(`${matchingPath(recordId)}/prepare`, {
      method: "POST",
      body: JSON.stringify(choices),
    }),
  create: (recordId: string, choices: FilingChoices, token: string) =>
    requestJson<Filing>(`${matchingPath(recordId)}/create`, {
      method: "POST",
      body: JSON.stringify({ ...choices, token }),
    }),
};

export const apiClient = {
  getHealth: () => requestJson<HealthResponse>("/api/health"),
  getSession: () => requestJson<SessionInfo>("/api/session", {}, { skipUnauthorized: true }),
  signIn: (password: string, userId?: string) =>
    requestJson<SessionInfo>(
      "/api/session",
      {
        method: "POST",
        body: JSON.stringify(userId ? { password, user_id: userId } : { password }),
      },
      { skipUnauthorized: true },
    ),
  signOut: () => requestJson<{ signed_out: boolean }>("/api/session", { method: "DELETE" }),
  getMeta: () => requestJson<MetaResponse>("/api/meta"),
  createBatch: () => requestJson<BatchSummary>("/api/batches", { method: "POST" }),
  getBatch: (batchId: string) => requestJson<Record<string, unknown>>(`/api/batches/${encodeURIComponent(batchId)}`),
  deleteBatch: (batchId: string) =>
    requestJson<{ deleted: boolean }>(`/api/batches/${encodeURIComponent(batchId)}`, { method: "DELETE" }),
  uploadBatchFiles: (batchId: string, files: File[], signal?: AbortSignal) => {
    const form = new FormData();
    for (const file of files) {
      form.append("files", file);
    }
    return requestJson<{ batch_id: string; added: Array<{ file_id: string; name: string; size_bytes: number; sha256?: string }> }>(
      `/api/batches/${encodeURIComponent(batchId)}/files`,
      {
        method: "POST",
        body: form,
        signal,
      },
    );
  },
  removeBatchFile: (batchId: string, fileId: string) =>
    requestJson<{ deleted?: boolean; file_id?: string }>(
      `/api/batches/${encodeURIComponent(batchId)}/files/${encodeURIComponent(fileId)}`,
      { method: "DELETE" },
    ),
  uploadBatchList: (batchId: string, file: File, signal?: AbortSignal) => {
    const form = new FormData();
    form.append("file", file);
    return requestJson<{ batch_id: string; list_file: { name: string }; listed_count: number }>(
      `/api/batches/${encodeURIComponent(batchId)}/list`,
      {
        method: "POST",
        body: form,
        signal,
      },
    );
  },
  removeBatchList: (batchId: string) =>
    requestJson<{ deleted: boolean }>(`/api/batches/${encodeURIComponent(batchId)}/list`, {
      method: "DELETE",
    }),
  uploadBatchZip: (batchId: string, file: File, signal?: AbortSignal) => {
    const form = new FormData();
    form.append("file", file);
    return requestJson<{
      batch_id: string;
      added: Array<{ file_id: string; name: string; size_bytes: number; sha256: string }>;
      skipped: Array<{ name: string; reason: string }>;
    }>(`/api/batches/${encodeURIComponent(batchId)}/zip`, {
      method: "POST",
      body: form,
      signal,
    });
  },
  precheckBatch: (batchId: string) =>
    requestJson<PrecheckResponse>(`/api/batches/${encodeURIComponent(batchId)}/precheck`),
  getPublicSite: () => requestJson<PublicSite>("/api/public", {}, { skipUnauthorized: true }),
  startVisit: () => requestJson<SessionInfo>("/api/session/visitor", { method: "POST" }, { skipUnauthorized: true }),
  startRun: (batchId: string, payload: RunStartPayload, ownKey?: string) =>
    requestJson<{ run_id: string; status: string; needs_drive?: boolean }>(`/api/batches/${encodeURIComponent(batchId)}/run`, {
      method: "POST",
      body: JSON.stringify(payload),
      // The visitor's own key goes with this one request and is kept nowhere else.
      ...(ownKey ? { headers: { "X-Gemini-Key": ownKey } } : {}),
    }),

  /** Serverless hosting: the run is done inside this request, which stays open until it ends. */
  driveRun: (runId: string, ownKey?: string) =>
    requestJson<{ run_id: string; status: string }>(`/api/runs/${encodeURIComponent(runId)}/drive`, {
      method: "POST",
      ...(ownKey ? { headers: { "X-Gemini-Key": ownKey } } : {}),
    }),

  listRuns: (params?: { status?: string; limit?: number; offset?: number }) => {
    const qs = new URLSearchParams();
    if (params?.status) qs.set("status", params.status);
    if (params?.limit !== undefined) qs.set("limit", String(params.limit));
    if (params?.offset !== undefined) qs.set("offset", String(params.offset));
    const qstr = qs.toString();
    return requestJson<{ runs: HomeResponse["recent_runs"] }>(`/api/runs${qstr ? `?${qstr}` : ""}`);
  },
  getRun: (runId: string) => requestJson<RunProgressResponse>(`/api/runs/${encodeURIComponent(runId)}`),
  getRunResults: (runId: string, query: RunResultsQuery = {}) => {
    const params = new URLSearchParams();
    if (query.status) params.set("status", query.status);
    if (query.lifecycle) params.set("lifecycle", query.lifecycle);
    if (query.reason) params.set("reason", query.reason);
    if (query.case_type) params.set("case_type", query.case_type);
    if (query.search) params.set("search", query.search);
    if (query.sort) params.set("sort", query.sort);
    if (query.order) params.set("order", query.order);
    if (query.group_by) params.set("group_by", query.group_by);
    if (query.limit !== undefined) params.set("limit", String(query.limit));
    if (query.offset !== undefined) params.set("offset", String(query.offset));
    const qs = params.toString();
    return requestJson<RunResultsResponse>(
      `/api/runs/${encodeURIComponent(runId)}/results${qs ? `?${qs}` : ""}`,
    );
  },
  stopRun: (runId: string) =>
    requestJson<{ status: string }>(`/api/runs/${encodeURIComponent(runId)}/stop`, { method: "POST" }),
  resumeRun: (runId: string, payload: RunStartPayload) =>
    requestJson<{ run_id: string; status: string }>(`/api/runs/${encodeURIComponent(runId)}/resume`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  retryFailedRun: (runId: string, payload: RunStartPayload) =>
    requestJson<{ run_id: string; status: string }>(`/api/runs/${encodeURIComponent(runId)}/retry-failed`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  getRunRecords: (runId: string) =>
    requestJson<{ records: Array<Record<string, unknown>> }>(`/api/runs/${encodeURIComponent(runId)}/records`),
  getMonthlySpend: () => requestJson<MonthlySpendResponse>("/api/spend/month"),

  getReviewRecords: (runId: string, opts?: { group_by?: "reason" }) =>
    requestJson<{ records: ReviewRecord[]; groups?: ReasonGroup<ReviewRecord>[] }>(
      `/api/runs/${encodeURIComponent(runId)}/review-records${opts?.group_by ? `?group_by=${encodeURIComponent(opts.group_by)}` : ""}`,
    ),
  getReviewRecord: (recordId: string, opts?: { open?: boolean }) =>
    requestJson<ReviewRecord>(
      `/api/records/${encodeURIComponent(recordId)}${opts?.open ? "/open" : ""}`,
      opts?.open ? { method: "POST" } : undefined,
    ),
  editRecord: (recordId: string, payload: { field: string; value: unknown; version: number }) =>
    requestJson<ReviewRecord>(`/api/records/${encodeURIComponent(recordId)}/edit`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  undoRecord: (recordId: string, payload: { version: number; event_type?: "repeat_decision" }) =>
    requestJson<ReviewRecord>(`/api/records/${encodeURIComponent(recordId)}/undo`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  resolveRerun: (recordId: string, payload: { choice: "keep" | "take_new"; version: number }) =>
    requestJson<ReviewRecord>(`/api/records/${encodeURIComponent(recordId)}/rerun`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  transitionLifecycle: (
    recordId: string,
    payload: { lifecycle: string; note?: string; version: number },
  ) =>
    requestJson<ReviewRecord>(`/api/records/${encodeURIComponent(recordId)}/lifecycle`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  getFilePages: (runId: string, fileId: string) =>
    requestJson<Record<string, unknown>>(
      `/api/runs/${encodeURIComponent(runId)}/files/${encodeURIComponent(fileId)}/pages`,
    ),
  getRecordPositions: (recordId: string) =>
    requestJson<Record<string, unknown>>(`/api/records/${encodeURIComponent(recordId)}/positions`),
  getCompareRecord: (recordId: string) =>
    requestJson<CompareRecordsResponse>(`/api/records/${encodeURIComponent(recordId)}/compare`),
  setRepeatDecision: (
    recordId: string,
    payload: { decision: "repeat" | "different"; version: number },
  ) =>
    requestJson<ReviewRecord>(`/api/records/${encodeURIComponent(recordId)}/repeat-decision`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  getHome: () => requestJson<HomeResponse>("/api/home"),
  searchRecords: (params: {
    q?: string;
    status?: string;
    lifecycle?: string;
    run_id?: string;
    sort?: string;
    order?: string;
    limit?: number;
    offset?: number;
  }) => {
    const qs = new URLSearchParams();
    if (params.q) qs.set("q", params.q);
    if (params.status) qs.set("status", params.status);
    if (params.lifecycle) qs.set("lifecycle", params.lifecycle);
    if (params.run_id) qs.set("run_id", params.run_id);
    if (params.sort) qs.set("sort", params.sort);
    if (params.order) qs.set("order", params.order);
    if (params.limit !== undefined) qs.set("limit", String(params.limit));
    if (params.offset !== undefined) qs.set("offset", String(params.offset));
    const qstr = qs.toString();
    return requestJson<SearchResponse>(`/api/search${qstr ? `?${qstr}` : ""}`);
  },
  deleteRun: (runId: string, confirm: boolean) =>
    requestJson<{ run_id: string; deleted: boolean }>(`/api/runs/${encodeURIComponent(runId)}`, {
      method: "DELETE",
      body: JSON.stringify({ confirm }),
    }),
  rerunFile: (
    runId: string,
    fileId: string,
    payload: { confirm: boolean; replace_edits: boolean; budget_usd?: number | null; no_cap?: boolean },
  ) =>
    requestJson<{ run_id: string; file_id: string; status: string }>(
      `/api/runs/${encodeURIComponent(runId)}/files/${encodeURIComponent(fileId)}/rerun`,
      { method: "POST", body: JSON.stringify(payload) },
    ),
  listExports: (runId?: string) =>
    requestJson<{ exports: SavedExportItem[] }>(
      `/api/exports${runId ? `?run_id=${encodeURIComponent(runId)}` : ""}`,
    ),
  getQuality: (period: string) =>
    requestJson<QualityResponse>(`/api/quality?period=${encodeURIComponent(period)}`),
  exportRun: (runId: string, payload: ExportRequestPayload) =>
    requestFile(`/api/runs/${encodeURIComponent(runId)}/export`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  getSettings: () => requestJson<SettingsResponse>("/api/settings"),
  updateSettings: (payload: UpdateSettingsPayload) =>
    requestJson<SettingsResponse>("/api/settings", {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  deleteAllData: (confirm: boolean) =>
    requestJson<DeleteDataResponse>("/api/settings/delete-data", {
      method: "POST",
      body: JSON.stringify({ confirm }),
    }),
} as const;

const adminUserPath = (userId: string) => `/api/admin/users/${encodeURIComponent(userId)}`;

/** Admin only. The server answers "Not found" to anyone else. */
export const adminApi = {
  listLessons: () => requestJson<{ lessons: Lesson[] }>("/api/admin/lessons"),
  approveLesson: (lessonId: string, version: number) =>
    requestJson<Lesson>(`/api/admin/lessons/${encodeURIComponent(lessonId)}/approve`, {
      method: "POST",
      body: JSON.stringify({ version }),
    }),
  disableLesson: (lessonId: string) =>
    requestJson<{ versions: Lesson[] }>(`/api/admin/lessons/${encodeURIComponent(lessonId)}/disable`, {
      method: "POST",
    }),
  getOverview: () => requestJson<AdminOverview>("/api/admin/overview"),
  listUsers: () => requestJson<{ users: AdminUser[] }>("/api/admin/users"),
  addUser: (payload: { user_id: string; password: string; role: UserRole }) =>
    requestJson<{ user_id: string }>("/api/admin/users", { method: "POST", body: JSON.stringify(payload) }),
  setActive: (userId: string, active: boolean) =>
    requestJson<{ user_id: string }>(`${adminUserPath(userId)}/status`, {
      method: "POST",
      body: JSON.stringify({ active }),
    }),
  setRole: (userId: string, role: UserRole) =>
    requestJson<{ user_id: string }>(`${adminUserPath(userId)}/role`, {
      method: "POST",
      body: JSON.stringify({ role }),
    }),
  resetPassword: (userId: string, password: string) =>
    requestJson<{ user_id: string }>(`${adminUserPath(userId)}/password`, {
      method: "POST",
      body: JSON.stringify({ password }),
    }),
  getActivity: (query: ActivityQuery) => {
    const params = new URLSearchParams();
    for (const [key, value] of Object.entries(query)) {
      if (value !== undefined && value !== "") params.set(key, String(value));
    }
    return requestJson<{ entries: ActivityEntry[]; total: number }>(`/api/admin/activity?${params.toString()}`);
  },
  listUserRuns: (userId: string) => requestJson<{ runs: AdminRunSummary[] }>(`${adminUserPath(userId)}/runs`),
  getUserRun: (userId: string, runId: string) =>
    requestJson<AdminRunDetail>(`${adminUserPath(userId)}/runs/${encodeURIComponent(runId)}`),
  getUserRecord: (userId: string, recordId: string) =>
    requestJson<AdminRecordDetail>(`${adminUserPath(userId)}/records/${encodeURIComponent(recordId)}`),
  userFileUrl: (userId: string, runId: string, fileId: string) =>
    `${APP_CONFIG.apiBaseUrl}${adminUserPath(userId)}/runs/${encodeURIComponent(runId)}/files/${encodeURIComponent(fileId)}`,
} as const;
