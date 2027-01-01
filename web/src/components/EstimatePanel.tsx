import type { ReactNode } from "react";
import type { MonthlySpendResponse, PrecheckResponse } from "../api/types";
import { formatEstimateCost, formatEstimateTime } from "../utils/precheck";

export interface EstimatePanelProps {
  precheck: PrecheckResponse | null;
  totalPrecheckPages: number;
  budgetInput: string;
  onBudgetInputChange: (value: string) => void;
  monthlySpend: MonthlySpendResponse | null;
  formatMoney: (amount: string | number | null | undefined, currency: string) => string;
  /** The start button, under the figures. */
  action?: ReactNode;
  /** Set on the public demo, where the server fixes the cap. */
  fixedCap?: boolean;
}

export function EstimatePanel({
  precheck,
  totalPrecheckPages,
  budgetInput,
  onBudgetInputChange,
  monthlySpend,
  formatMoney,
  action,
  fixedCap = false,
}: EstimatePanelProps) {
  return (
    <article className="estimate-card" aria-labelledby="estimate-card-heading">
      <header className="estimate-card-header">
        <h2 id="estimate-card-heading">Estimate</h2>
        {precheck && !precheck.sample_run ? <span className="mono-text">{precheck.estimate.model}</span> : null}
      </header>

      {precheck ? (
        <dl className="estimate-dl">
          <div>
            <dt>Ready to run</dt>
            <dd>{`${precheck.files_to_run} ${precheck.files_to_run === 1 ? "file" : "files"}`}</dd>
          </div>
          <div>
            <dt>Total pages</dt>
            <dd>{`${totalPrecheckPages} ${totalPrecheckPages === 1 ? "page" : "pages"}`}</dd>
          </div>
          {fixedCap ? null : (
            <div>
              <dt>Est. cost</dt>
              <dd>{formatEstimateCost(precheck.estimate)}</dd>
            </div>
          )}
          <div>
            <dt>Est. time</dt>
            <dd>
              {precheck.sample_run ? "a few seconds" : formatEstimateTime(precheck.estimate.estimated_seconds)}
            </dd>
          </div>
          {fixedCap ? null : (
            <div>
              <dt>
                <label htmlFor="run-budget">Spending cap (USD)</label>
              </dt>
              <dd>
                <input
                  id="run-budget"
                  className="estimate-cap-input"
                  type="number"
                  placeholder={typeof precheck?.default_budget_usd === "number" ? `Default ${precheck.default_budget_usd}` : "None"}
                  value={budgetInput}
                  onChange={(e) => onBudgetInputChange(e.target.value)}
                />
              </dd>
            </div>
          )}
        </dl>
      ) : (
        <div className="upload-stack">
          <p className="muted-note">
            {fixedCap ? "Upload a PDF" : "Upload PDFs or a ZIP archive"} to calculate pages, time, and cost.
          </p>
          {fixedCap ? null : (
            <div className="filter-field">
              <label htmlFor="run-budget">Spending cap (USD)</label>
              <input
                id="run-budget"
                className="estimate-cap-input"
                type="number"
                placeholder="None"
                value={budgetInput}
                onChange={(e) => onBudgetInputChange(e.target.value)}
              />
            </div>
          )}
        </div>
      )}

      <div className="estimate-card-footer">
        <span className="muted-text">
          {precheck?.sample_run
            ? "Sample run: a recording with made-up data, not a live reading."
            : precheck
              ? precheck.estimate.note
              : "Estimate updates after precheck."}
        </span>
        {monthlySpend ? (
          <span className="mono-text">
            {`Month: ${formatMoney(monthlySpend.spend_usd, "$")}${
              monthlySpend.limit_usd !== null ? ` / $${monthlySpend.limit_usd}` : ""
            }${
              monthlySpend.unknown_cost_call_count
                ? ` (plus ${monthlySpend.unknown_cost_call_count} calls of unknown cost)`
                : ""
            }`}
          </span>
        ) : null}
      </div>
      {action}
    </article>
  );
}
