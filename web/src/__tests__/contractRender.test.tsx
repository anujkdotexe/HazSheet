import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { CONTRACT_KEYS } from "../api/contractKeys";

import batchesCreateFixture from "./fixtures/contract/batches_create.json";
import compareRecordFixture from "./fixtures/contract/compare_record.json";
import exportsListFixture from "./fixtures/contract/exports_list.json";
import filePagesFixture from "./fixtures/contract/file_pages.json";
import homeFixture from "./fixtures/contract/home.json";
import metaFixture from "./fixtures/contract/meta.json";
import monthlySpendFixture from "./fixtures/contract/monthly_spend.json";
import precheckEstimatedFixture from "./fixtures/contract/precheck_estimated.json";
import precheckUnknownFixture from "./fixtures/contract/precheck_unknown.json";
import qualityFixture from "./fixtures/contract/quality.json";
import recordPositionsFixture from "./fixtures/contract/record_positions.json";
import reviewRecordApprovedFixture from "./fixtures/contract/review_record_approved.json";
import reviewRecordExportedFixture from "./fixtures/contract/review_record_exported.json";
import reviewRecordNeedsReviewFixture from "./fixtures/contract/review_record_needs_review.json";
import reviewRecordReadyFixture from "./fixtures/contract/review_record_ready.json";
import reviewRecordsListFixture from "./fixtures/contract/review_records_list.json";
import runProgressBackupKeyFixture from "./fixtures/contract/run_progress_backup_key.json";
import runProgressFailedFixture from "./fixtures/contract/run_progress_failed.json";
import runProgressFinishedFixture from "./fixtures/contract/run_progress_finished.json";
import runProgressStoppedFixture from "./fixtures/contract/run_progress_stopped.json";
import runResultsBackupKeyFixture from "./fixtures/contract/run_results_backup_key.json";
import runResultsReadyFixture from "./fixtures/contract/run_results_ready.json";
import runsListFixture from "./fixtures/contract/runs_list.json";
import searchFixture from "./fixtures/contract/search.json";
import sessionMeFixture from "./fixtures/contract/session_me.json";
import settingsDeleteDataFixture from "./fixtures/contract/settings_delete_data.json";
import settingsGetFixture from "./fixtures/contract/settings_get.json";
import settingsUpdateFixture from "./fixtures/contract/settings_update.json";

vi.mock("../components/PageViewer", () => ({
  PageViewer: () => <div data-testid="mock-page-viewer">Mock PageViewer</div>,
}));

function assertMatchesKeyMap(
  fixtureName: string,
  payload: Record<string, unknown>,
  keyMap: Record<string, boolean>,
): void {
  const actualKeys = new Set(Object.keys(payload));
  const allowedKeys = new Set(Object.keys(keyMap));
  for (const k of actualKeys) {
    expect(allowedKeys.has(k), `${fixtureName}: unexpected backend key "${k}"`).toBe(true);
  }
  for (const [k, required] of Object.entries(keyMap)) {
    if (required) {
      expect(actualKeys.has(k), `${fixtureName}: missing required TS key "${k}"`).toBe(true);
    }
  }
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function installFixtureFetch(overrides: Record<string, unknown> = {}): void {
  const routes: Record<string, unknown> = {
    "/api/session": sessionMeFixture,
    "/api/meta": metaFixture,
    "/api/settings": settingsGetFixture,
    "/api/runs": runsListFixture,
    "/api/spend/month": monthlySpendFixture,
    "/api/home": homeFixture,
    "/api/exports": exportsListFixture,
    "/api/quality": qualityFixture,
    "/api/search": searchFixture,
    "/api/batches/batch_contract_1": batchesCreateFixture,
    "/api/batches/batch_contract_1/precheck": precheckEstimatedFixture,
    "/api/runs/run_contract_1": runProgressFinishedFixture,
    "/api/runs/run_contract_1/results": runResultsReadyFixture,
    "/api/runs/run_contract_1/review-records": reviewRecordsListFixture,
    "/api/runs/run_contract_1/files/file_contract_1/pages": filePagesFixture,
    "/api/records/rec_contract_1": reviewRecordReadyFixture,
    "/api/records/rec_contract_1/open": reviewRecordReadyFixture,
    "/api/records/rec_contract_2": reviewRecordNeedsReviewFixture,
    "/api/records/rec_contract_2/open": reviewRecordNeedsReviewFixture,
    "/api/records/rec_contract_3": { ...reviewRecordExportedFixture, record_id: "rec_contract_3" },
    "/api/records/rec_contract_3/open": { ...reviewRecordExportedFixture, record_id: "rec_contract_3" },
    "/api/records/rec_contract_1/positions": recordPositionsFixture,
    "/api/records/rec_contract_2/positions": recordPositionsFixture,
    "/api/records/rec_contract_3/positions": recordPositionsFixture,
    "/api/records/rec_contract_3/compare": compareRecordFixture,
    ...overrides,
  };

  vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const raw = typeof input === "string" ? input : input instanceof Request ? input.url : String(input);
    const url = new URL(raw, "http://127.0.0.1");
    const path = url.pathname;
    if (path in routes) {
      const entry = routes[path];
      if (entry instanceof Response) {
        return entry.clone();
      }
      return jsonResponse(entry);
    }
    return jsonResponse({ detail: `Unhandled mock route: ${path}` }, 404);
  });
}

describe("API contract key parity and screen render sweep", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    window.history.pushState({}, "", "/");
  });

  it("matches every backend contract fixture against TypeScript CONTRACT_KEYS", () => {
    assertMatchesKeyMap("session_me", sessionMeFixture, CONTRACT_KEYS.SessionInfo);
    assertMatchesKeyMap("meta", metaFixture, CONTRACT_KEYS.MetaResponse);
    assertMatchesKeyMap("precheck_estimated", precheckEstimatedFixture, CONTRACT_KEYS.PrecheckResponse);
    assertMatchesKeyMap("precheck_estimated.estimate", precheckEstimatedFixture.estimate, CONTRACT_KEYS.PrecheckEstimate);
    assertMatchesKeyMap("precheck_unknown", precheckUnknownFixture, CONTRACT_KEYS.PrecheckResponse);
    assertMatchesKeyMap("precheck_unknown.estimate", precheckUnknownFixture.estimate, CONTRACT_KEYS.PrecheckEstimate);
    assertMatchesKeyMap("run_progress_finished", runProgressFinishedFixture, CONTRACT_KEYS.RunProgressResponse);
    assertMatchesKeyMap("run_progress_backup_key", runProgressBackupKeyFixture, CONTRACT_KEYS.RunProgressResponse);
    assertMatchesKeyMap("run_progress_stopped", runProgressStoppedFixture, CONTRACT_KEYS.RunProgressResponse);
    assertMatchesKeyMap("run_progress_failed", runProgressFailedFixture, CONTRACT_KEYS.RunProgressResponse);
    assertMatchesKeyMap("run_results_ready", runResultsReadyFixture, CONTRACT_KEYS.RunResultsResponse);
    assertMatchesKeyMap("run_results_backup_key", runResultsBackupKeyFixture, CONTRACT_KEYS.RunResultsResponse);
    assertMatchesKeyMap("review_record_ready", reviewRecordReadyFixture, CONTRACT_KEYS.ReviewRecord);
    assertMatchesKeyMap("review_record_needs_review", reviewRecordNeedsReviewFixture, CONTRACT_KEYS.ReviewRecord);
    assertMatchesKeyMap("review_record_approved", reviewRecordApprovedFixture, CONTRACT_KEYS.ReviewRecord);
    assertMatchesKeyMap("review_record_exported", reviewRecordExportedFixture, CONTRACT_KEYS.ReviewRecord);
    assertMatchesKeyMap("compare_record", compareRecordFixture, CONTRACT_KEYS.CompareRecordsResponse);
    assertMatchesKeyMap("home", homeFixture, CONTRACT_KEYS.HomeResponse);
    assertMatchesKeyMap("search", searchFixture, CONTRACT_KEYS.SearchResponse);
    assertMatchesKeyMap("monthly_spend", monthlySpendFixture, CONTRACT_KEYS.MonthlySpendResponse);
    assertMatchesKeyMap("exports_list.exports[0]", exportsListFixture.exports[0], CONTRACT_KEYS.SavedExportItem);
    assertMatchesKeyMap("quality", qualityFixture, CONTRACT_KEYS.QualityResponse);
    assertMatchesKeyMap("settings_get", settingsGetFixture, CONTRACT_KEYS.SettingsResponse);
    assertMatchesKeyMap("settings_update", settingsUpdateFixture, CONTRACT_KEYS.SettingsResponse);
    assertMatchesKeyMap("settings_delete_data", settingsDeleteDataFixture, CONTRACT_KEYS.DeleteDataResponse);
  });

  const screenCases: Array<{ label: string; route: string; waitForText: RegExp; overrides?: Record<string, unknown> }> = [
    {
      label: "SignInPage",
      route: "/signin",
      waitForText: /Sign in/i,
      overrides: { "/api/session": jsonResponse({ detail: "Not signed in" }, 401) },
    },
    { label: "HomePage", route: "/", waitForText: /Home|Overview/i },
    { label: "NewRunPage (estimated)", route: "/runs/new?batch=batch_contract_1", waitForText: /Est\. cost/i },
    {
      label: "NewRunPage (unknown)",
      route: "/runs/new?batch=batch_contract_1",
      waitForText: /price not listed/i,
      overrides: { "/api/batches/batch_contract_1/precheck": precheckUnknownFixture },
    },
    { label: "RunProgressPage (finished)", route: "/runs/run_contract_1", waitForText: /Run progress/i },
    {
      label: "RunProgressPage (backup_key)",
      route: "/runs/run_contract_1",
      waitForText: /Backup key used after 2 calls: TPD/,
      overrides: { "/api/runs/run_contract_1": runProgressBackupKeyFixture },
    },
    {
      label: "RunProgressPage (stopped)",
      route: "/runs/run_contract_1",
      waitForText: /Stopped/i,
      overrides: { "/api/runs/run_contract_1": runProgressStoppedFixture },
    },
    {
      label: "RunProgressPage (failed)",
      route: "/runs/run_contract_1",
      waitForText: /Failed/i,
      overrides: { "/api/runs/run_contract_1": runProgressFailedFixture },
    },
    { label: "ResultsPage (ready)", route: "/runs/run_contract_1/results", waitForText: /Results/i },
    {
      label: "ResultsPage (backup_key)",
      route: "/runs/run_contract_1/results",
      waitForText: /Backup key used after 2 calls: TPD/,
      overrides: { "/api/runs/run_contract_1/results": runResultsBackupKeyFixture },
    },
    { label: "ReviewQueuePage", route: "/runs/run_contract_1/review", waitForText: /Review queue|alpha\.pdf/i },
    { label: "ReviewRecordPage (ready)", route: "/runs/run_contract_1/records/rec_contract_1", waitForText: /to check:|Nothing flagged/ },
    { label: "ReviewRecordPage (needs_review)", route: "/runs/run_contract_1/records/rec_contract_2", waitForText: /to check:|Nothing flagged/ },
    { label: "ReviewRecordPage (exported)", route: "/runs/run_contract_1/records/rec_contract_3", waitForText: /Exported records are read-only/i },
    { label: "CompareRepeatPage", route: "/runs/run_contract_1/records/rec_contract_3/compare", waitForText: /Compare/i },
    { label: "RecordDetailPage", route: "/runs/run_contract_1/records/rec_contract_1/detail", waitForText: /alpha\.pdf/i },
    { label: "SearchRecordsPage", route: "/records", waitForText: /Sort by/i },
    { label: "RunHistoryPage", route: "/runs", waitForText: /Run history/i },
    { label: "DownloadsPage", route: "/downloads", waitForText: /Ready, not yet approved/i },
    { label: "QualityPage", route: "/quality", waitForText: /Period/i },
    { label: "SettingsPage", route: "/settings", waitForText: /Saved to your user account/i },
    { label: "HelpPage", route: "/help", waitForText: /Getting started/i },
    { label: "NotFoundPage", route: "/nonexistent-route", waitForText: /not found/i },
  ];

  it("renders every screen from contract fixtures without undefined, NaN, or [object Object]", async () => {
    for (const sc of screenCases) {
      installFixtureFetch(sc.overrides);
      window.history.pushState({}, "", sc.route);
      const { unmount } = render(<App />);
      await waitFor(
        () => {
          expect(screen.getAllByText(sc.waitForText).length, `${sc.label} did not render expected text`).toBeGreaterThan(0);
        },
        { timeout: 5000 },
      );
      const text = document.body.textContent ?? "";
      expect(text, `${sc.label} rendered "undefined"`).not.toContain("undefined");
      expect(text, `${sc.label} rendered "NaN"`).not.toContain("NaN");
      expect(text, `${sc.label} rendered "[object Object]"`).not.toContain("[object Object]");
      unmount();
      vi.restoreAllMocks();
    }
  }, 30000);
});
