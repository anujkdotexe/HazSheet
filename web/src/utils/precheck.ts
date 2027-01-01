import type { PrecheckEstimate, PrecheckFileReport } from "../api/types";

export function hasCostEstimate(
  estimate: PrecheckEstimate | null | undefined,
): estimate is PrecheckEstimate & { cost_usd: number; cost_inr: number } {
  return (
    estimate !== null &&
    estimate !== undefined &&
    estimate.cost_status === "estimated" &&
    typeof estimate.cost_usd === "number" &&
    Number.isFinite(estimate.cost_usd) &&
    typeof estimate.cost_inr === "number" &&
    Number.isFinite(estimate.cost_inr)
  );
}

export function formatEstimateCost(estimate: PrecheckEstimate | null | undefined): string {
  if (!estimate) {
    return "price not listed";
  }
  // Dollars first: the spending cap and limits are entered in US dollars.
  if (typeof estimate.cost_usd !== "number" || !Number.isFinite(estimate.cost_usd)) {
    return "price not listed";
  }
  const usd =
    estimate.cost_usd > 0 && estimate.cost_usd < 0.01 ? "under $0.01" : `about $${estimate.cost_usd.toFixed(2)}`;
  if (!hasCostEstimate(estimate)) {
    return usd;
  }
  const rounded = Math.round(estimate.cost_inr);
  return `${usd} (${estimate.cost_inr > 0 && rounded === 0 ? "under ₹1" : `₹${rounded}`})`;
}

export function formatEstimateTime(seconds: number): string {
  const rounded = Math.max(1, Math.round(seconds));
  return `about ${rounded} ${rounded === 1 ? "second" : "seconds"}`;
}

/** The line shown for a checked file; the server reports "ok" for one with nothing wrong. */
export function precheckNotice(file: PrecheckFileReport): { tone: "rejected" | "amber" | "ready"; text: string } {
  const reason = file.reason && file.reason !== "ok" ? file.reason.replaceAll("_", " ") : "";
  if (!file.will_run) {
    return { tone: "rejected", text: reason || "Skipped" };
  }
  const notes = [
    reason,
    file.scan_pages > 0 || file.doubtful_pages > 0 ? `Scan: ${file.scan_pages} pp, doubtful: ${file.doubtful_pages} pp` : "",
    file.duplicate_name ? "Same name as another file" : "",
    file.duplicate_content ? "Same content as another file" : "",
  ].filter(Boolean);
  return notes.length > 0 ? { tone: "amber", text: notes.join("; ") } : { tone: "ready", text: "Ready" };
}
