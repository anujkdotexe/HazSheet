import { useEffect, useState, type FormEvent, type RefObject } from "react";
import { ApiClientError, apiClient } from "../api/client";
import type { SettingsResponse, ThemeName } from "../api/types";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { Dialog } from "../components/Dialog";
import { FilterBar } from "../components/FilterBar";
import { FormActions } from "../components/FormActions";
import { FormField } from "../components/FormField";
import { PageHeader } from "../components/PageHeader";
import { ErrorState, LoadingState } from "../components/StateNotice";
import { useAppSession } from "../state/useAppSession";

const THEME_OPTIONS: ReadonlyArray<{ value: ThemeName; label: string }> = [
  { value: "light", label: "Light" },
  { value: "dark", label: "Dark" },
  { value: "high-contrast", label: "High contrast" },
];

function parseOptionalUsd(raw: string, label: string): { value: number | null; clear: boolean; error: string | null } {
  const trimmed = raw.trim();
  if (!trimmed) {
    return { value: null, clear: true, error: null };
  }
  const num = Number(trimmed);
  if (!Number.isFinite(num) || num <= 0) {
    return { value: null, clear: false, error: `${label} must be a positive number.` };
  }
  return { value: num, clear: false, error: null };
}

export function SettingsPage({ headingRef }: { headingRef?: RefObject<HTMLHeadingElement | null> }) {
  const { publicSite } = useAppSession();
  const visitor = publicSite?.public === true;
  const { session, theme, setTheme, refreshMeta } = useAppSession();
  const sharedReadOnly = session?.role === "user"; // the server refuses the change as well
  const [settings, setSettings] = useState<SettingsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);

  const [selectedProfile, setSelectedProfile] = useState("");
  const [defaultBudgetInput, setDefaultBudgetInput] = useState("");
  const [monthlyLimitInput, setMonthlyLimitInput] = useState("");
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [saveSuccess, setSaveSuccess] = useState<string | null>(null);

  const [deleteOpen, setDeleteOpen] = useState(false);
  const [deleteConfirmText, setDeleteConfirmText] = useState("");
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [deleteSuccess, setDeleteSuccess] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    apiClient
      .getSettings()
      .then((data) => {
        if (!active) {
          return;
        }
        setSettings(data);
        setSelectedProfile(data.model_profile ?? "");
        setDefaultBudgetInput(data.default_run_budget_usd !== null ? String(data.default_run_budget_usd) : "");
        setMonthlyLimitInput(data.stored_monthly_limit_usd !== null ? String(data.stored_monthly_limit_usd) : "");
        setLoadError(null);
      })
      .catch((err: unknown) => {
        if (!active) {
          return;
        }
        setLoadError(err instanceof ApiClientError ? err.message : "Could not load settings.");
      })
      .finally(() => {
        if (active) {
          setLoading(false);
        }
      });
    return () => {
      active = false;
    };
  }, []);

  if (loading && !settings) {
    return <LoadingState title="Loading settings..." nextStep="Fetching display, model, and spending preferences." />;
  }

  if (loadError && !settings) {
    return (
      <ErrorState
        title="Could not load settings"
        message={loadError}
        nextStep="Check that the server is running and refresh this page."
      />
    );
  }

  // With no profile chosen, a run takes the server's default, not the first configured one.
  const runProfile = selectedProfile || settings?.default_profile;
  const activePricingWarning =
    settings?.available_profiles.find((p) => p.profile === runProfile)?.pricing_warning ?? null;

  async function handleSave(event: FormEvent) {
    event.preventDefault();
    setSaveError(null);
    setSaveSuccess(null);

    const defaultParsed = parseOptionalUsd(defaultBudgetInput, "Default run limit");
    if (defaultParsed.error) {
      setSaveError(defaultParsed.error);
      return;
    }
    const monthlyParsed = parseOptionalUsd(monthlyLimitInput, "Monthly spending limit");
    if (monthlyParsed.error) {
      setSaveError(monthlyParsed.error);
      return;
    }

    setSaving(true);
    try {
      const updated = await apiClient.updateSettings({
        model_profile: selectedProfile || null,
        clear_model_profile: !selectedProfile,
        default_run_budget_usd: defaultParsed.value,
        clear_default_run_budget: defaultParsed.clear,
        monthly_limit_usd: monthlyParsed.value,
        clear_monthly_limit: monthlyParsed.clear,
      });
      setSettings(updated);
      setSelectedProfile(updated.model_profile ?? "");
      setDefaultBudgetInput(updated.default_run_budget_usd !== null ? String(updated.default_run_budget_usd) : "");
      setMonthlyLimitInput(updated.stored_monthly_limit_usd !== null ? String(updated.stored_monthly_limit_usd) : "");
      setSaveSuccess("Settings saved.");
      await refreshMeta();
    } catch (err: unknown) {
      setSaveError(err instanceof ApiClientError ? err.message : "Could not save settings.");
    } finally {
      setSaving(false);
    }
  }

  async function handleDeleteData() {
    if (deleteConfirmText.trim().toUpperCase() !== "DELETE") {
      return;
    }
    setDeleting(true);
    setDeleteError(null);
    setDeleteSuccess(null);
    try {
      const res = await apiClient.deleteAllData(true);
      setDeleteOpen(false);
      setDeleteConfirmText("");
      setDeleteSuccess(
        `Deleted ${res.deleted_runs} ${res.deleted_runs === 1 ? "run" : "runs"}.${
          res.monthly_ledger_preserved && !visitor ? " The monthly spend record was kept." : ""
        }`,
      );
    } catch (err: unknown) {
      setDeleteError(err instanceof ApiClientError ? err.message : "Could not delete stored data.");
    } finally {
      setDeleting(false);
    }
  }

  return (
    <div className="upload-stack page-narrow">
      <PageHeader>
        <div>
          <h1 ref={headingRef} tabIndex={-1} className="page-title">
            Settings
          </h1>
        </div>
      </PageHeader>

      <Card aria-labelledby="settings-display-heading">
        <h2 id="settings-display-heading" className="section-title">
          Display
        </h2>
        <p className="muted-note">Saved to your user account and applied immediately across every screen.</p>
        <div className="settings-display-grid">
          <div className="filter-field">
            <span className="display-popover-label">Theme</span>
            <div className="control-group" role="group" aria-label="Theme">
              {THEME_OPTIONS.map((opt) => (
                <Button
                  key={opt.value}
                  type="button"
                  variant={theme === opt.value ? "primary" : "secondary"}
                  aria-pressed={theme === opt.value}
                  onClick={() => setTheme(opt.value)}
                >
                  {opt.label}
                </Button>
              ))}
            </div>
          </div>
        </div>
      </Card>

      <form className="upload-stack" onSubmit={(e) => void handleSave(e)}>
        {sharedReadOnly && !visitor ? (
          <p className="muted-note">The model and spending limits are shared. Only an Admin can change them.</p>
        ) : null}
        <Card aria-labelledby="settings-model-heading">
          <h2 id="settings-model-heading" className="section-title">
            Model
          </h2>
          <FormField
            id="settings-model-profile"
            label="Model profile"
            as="select"
            value={selectedProfile}
            onChange={setSelectedProfile}
            disabled={sharedReadOnly}
            fieldClassName="filter-field"
            inputClassName="form-input"
            options={[
              { value: "", label: "Default configured profile" },
              ...(settings?.available_profiles ?? []).map((p) => ({
                value: p.profile,
                label: p.configured
                  ? `${p.profile} (${p.model_name ?? "configured"})`
                  : `${p.profile} (not configured)`,
                disabled: !p.configured,
              })),
            ]}
          />
          {activePricingWarning ? (
            <div className="state-notice state-notice-warning state-notice-compact" role="status">
              <span>{`Pricing notice: ${activePricingWarning}`}</span>
            </div>
          ) : null}
        </Card>

        {visitor ? null : (
          <Card aria-labelledby="settings-budget-heading">
            <h2 id="settings-budget-heading" className="section-title">
              Spending limits
            </h2>
            <FilterBar>
              <div className="filter-field">
                <label htmlFor="settings-default-budget">Default run limit (USD)</label>
                <input
                  id="settings-default-budget"
                  type="number"
                  step="0.01"
                  min="0.01"
                  placeholder="No default cap"
                  value={defaultBudgetInput}
                  disabled={sharedReadOnly}
                  onChange={(e) => setDefaultBudgetInput(e.target.value)}
                />
              </div>

              <div className="filter-field">
                <label htmlFor="settings-monthly-limit">Monthly spending limit (USD)</label>
                <input
                  id="settings-monthly-limit"
                  type="number"
                  step="0.01"
                  min="0.01"
                  placeholder="No monthly cap"
                  value={monthlyLimitInput}
                  disabled={sharedReadOnly}
                  onChange={(e) => setMonthlyLimitInput(e.target.value)}
                />
              </div>
            </FilterBar>

            {settings?.monthly_limit_note ? (
              <div className="state-notice state-notice-info">
                <p>{settings.monthly_limit_note}</p>
              </div>
            ) : null}

            {saveError ? (
              <div className="state-notice state-notice-error" role="alert">
                <p>{saveError}</p>
              </div>
            ) : null}
            {saveSuccess ? (
              <div className="state-notice state-notice-info" role="status">
                <p>{saveSuccess}</p>
              </div>
            ) : null}

            {sharedReadOnly ? null : (
              <FormActions>
                <Button type="submit" variant="primary" disabled={saving}>
                  {saving ? "Saving..." : "Save settings"}
                </Button>
              </FormActions>
            )}
          </Card>
        )}
      </form>


      <Card className="danger-card" aria-labelledby="settings-retention-heading">
        <h2 id="settings-retention-heading" className="section-title">
          Stored data
        </h2>
        <p className="muted-note">
          Permanently remove your runs, uploaded batches, and review history from this workspace. {visitor ? null : "Monthly spend totals remain recorded."}
        </p>

        {deleteError ? (
          <div className="state-notice state-notice-error" role="alert">
            <p>{deleteError}</p>
          </div>
        ) : null}
        {deleteSuccess ? (
          <div className="state-notice state-notice-info" role="status">
            <p>{deleteSuccess}</p>
          </div>
        ) : null}

        <FormActions>
          <Button
            type="button"
            variant="destructive"
            onClick={() => {
              setDeleteError(null);
              setDeleteConfirmText("");
              setDeleteOpen(true);
            }}
          >
            Delete data
          </Button>
        </FormActions>
      </Card>

      <Dialog
        open={deleteOpen}
        title="Delete all stored data?"
        confirmLabel="Yes, delete all data"
        cancelLabel="Cancel"
        variant="destructive"
        busy={deleting}
        confirmDisabled={deleteConfirmText.trim().toUpperCase() !== "DELETE"}
        onClose={() => {
          setDeleteOpen(false);
          setDeleteConfirmText("");
        }}
        onConfirm={() => void handleDeleteData()}
      >
        <p>This permanently removes all your runs, uploaded PDFs, and review decisions. Active runs block deletion.</p>
        <div className="filter-field">
          <label htmlFor="delete-data-confirm-input">Type DELETE to confirm</label>
          <input
            id="delete-data-confirm-input"
            type="text"
            value={deleteConfirmText}
            onChange={(e) => setDeleteConfirmText(e.target.value)}
            autoComplete="off"
          />
        </div>
      </Dialog>
    </div>
  );
}
