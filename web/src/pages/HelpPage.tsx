import { useMemo, useState, type RefObject } from "react";
import { Link } from "react-router";
import { Card } from "../components/Card";
import { FilterBar } from "../components/FilterBar";
import { FormActions } from "../components/FormActions";
import { FormField } from "../components/FormField";
import { LinkButton } from "../components/LinkButton";
import { PageHeader } from "../components/PageHeader";
import { StatusBadge } from "../components/StatusBadge";
import { Table } from "../components/Table";
import { useAppSession } from "../state/useAppSession";
import { ADMIN_VIEW_NOTICE } from "../utils/notices";
import { APP_SHORTCUTS } from "../utils/shortcuts";

export function HelpPage({ headingRef }: { headingRef?: RefObject<HTMLHeadingElement | null> }) {
  const { meta, publicSite } = useAppSession();
  const visitor = publicSite?.public === true;
  const [reasonQuery, setReasonQuery] = useState("");
  const { mandatoryReasons, advisoryReasons } = useMemo(() => {
    const q = reasonQuery.trim().toLowerCase();
    const list = (meta?.reasons ?? []).filter((r) => !q || r.label.toLowerCase().includes(q));
    return {
      mandatoryReasons: list.filter((r) => r.mandatory),
      advisoryReasons: list.filter((r) => !r.mandatory),
    };
  }, [meta?.reasons, reasonQuery]);

  return (
    <div className="upload-stack page-medium">
      <PageHeader>
        <div>
          <h1 ref={headingRef} tabIndex={-1} className="page-title">
            Help
          </h1>
        </div>
        <FormActions>
          <LinkButton to="/runs/new" variant="primary">
            New run
          </LinkButton>
          <LinkButton to="/">Home</LinkButton>
        </FormActions>
      </PageHeader>

      {visitor ? (
        <>
          <Card aria-labelledby="help-privacy-heading">
            <h2 id="help-privacy-heading" className="section-title">
              Who can see your files
            </h2>
            <p>
              Other visitors cannot open your files. They are deleted after about an hour. Pages of your own uploads
              are sent to Google Gemini. See <Link to="/privacy">privacy</Link>.
            </p>
          </Card>
          <Card aria-labelledby="help-first-use-heading">
            <h2 id="help-first-use-heading" className="section-title">
              Getting started
            </h2>
            <ol className="help-guide-list">
              <li>
                <strong>Add a file:</strong> Open <Link to="/runs/new">New run</Link> and pick a sample, or add one
                PDF of your own.
              </li>
              <li>
                <strong>Watch progress:</strong> The run page shows the steps. You can stop a run there.
              </li>
              <li>
                <strong>Review:</strong> Open a record to check each value against the highlighted page, edit it, then
                approve it or send it back.
              </li>
              <li>
                <strong>Export:</strong> Open <Link to="/downloads">Downloads</Link> to get the records as Excel or
                ZIP.
              </li>
            </ol>
          </Card>
        </>
      ) : (
        <>
          <Card aria-labelledby="help-privacy-heading">
            <h2 id="help-privacy-heading" className="section-title">
              Who can see your files
            </h2>
            <p>{ADMIN_VIEW_NOTICE}</p>
            <p>Other users cannot open your files.</p>
          </Card>

          <Card aria-labelledby="help-first-use-heading">
            <h2 id="help-first-use-heading" className="section-title">
              Getting started
            </h2>
            <ol className="help-guide-list">
              <li>
                <strong>Stage and check files:</strong> Open <Link to="/runs/new">New run</Link>, add PDFs, a ZIP
                archive, or an Excel file list, and review any flagged page limits, scans, or duplicates before starting.
              </li>
              <li>
                <strong>Monitor progress:</strong> Watch live file counts and spend against your run limit. Runs stop if a
                spending limit is reached, and you can stop or retry failed files from the run page.
              </li>
              <li>
                <strong>Review flagged records:</strong> Open any record needing checks to verify extracted fields against
                the highlighted PDF page, edit values, approve or send back, or compare repeats.
              </li>
              <li>
                <strong>Export results:</strong> Open <Link to="/downloads">Downloads</Link> to export Ready only (records a
                person approved), Ready, not yet approved (records marked Ready by the system that nobody has approved), or
                Everything with status, in Excel or ZIP format.
              </li>
            </ol>
          </Card>
        </>
      )}

      <div className="home-two-col">
        <Card aria-labelledby="help-statuses-heading">
          <h2 id="help-statuses-heading" className="section-title">
            Statuses
          </h2>
          <ul className="help-status-list">
            {(meta?.system_statuses ?? []).map((st) => (
              <li key={st.value} className="help-status-item">
                <StatusBadge value={st.value} systemStatuses={meta?.system_statuses} />
              </li>
            ))}
          </ul>
        </Card>

        <Card aria-labelledby="help-lifecycle-heading">
          <h2 id="help-lifecycle-heading" className="section-title">
            Lifecycle
          </h2>
          <ul className="help-status-list">
            {(meta?.lifecycle_values ?? []).map((lc) => (
              <li key={lc} className="help-status-item">
                <StatusBadge value={lc} />
              </li>
            ))}
          </ul>
        </Card>
      </div>

      <Card aria-labelledby="help-reasons-heading">
        <PageHeader>
          <h2 id="help-reasons-heading" className="section-title">
            Review reasons
          </h2>
          <FilterBar>
            <FormField
              id="help-reason-search"
              label="Search reasons"
              type="text"
              value={reasonQuery}
              onChange={setReasonQuery}
              placeholder="Filter reasons..."
              fieldClassName="filter-field"
              inputClassName="form-input"
            />
          </FilterBar>
        </PageHeader>
        {mandatoryReasons.length === 0 && advisoryReasons.length === 0 ? (
          <p className="muted-note">No matching review reasons.</p>
        ) : (
          <>
            <details open>
              <summary>{`Approval needs a note (${mandatoryReasons.length})`}</summary>
              {mandatoryReasons.length > 0 ? (
                <Table
                  caption="Reasons where approval needs a note"
                  captionHidden
                  columns={[{ key: "label", header: "Reason", render: (reason) => reason.label }]}
                  rows={mandatoryReasons}
                  getRowKey={(reason) => reason.check}
                />
              ) : (
                <p className="muted-note">No reasons needing a note match.</p>
              )}
            </details>
            <details>
              <summary>{`Check this (${advisoryReasons.length})`}</summary>
              {advisoryReasons.length > 0 ? (
                <Table
                  caption="Reasons to check"
                  captionHidden
                  columns={[{ key: "label", header: "Reason", render: (reason) => reason.label }]}
                  rows={advisoryReasons}
                  getRowKey={(reason) => reason.check}
                />
              ) : (
                <p className="muted-note">No other reasons match.</p>
              )}
            </details>
          </>
        )}
      </Card>

      <Card aria-labelledby="help-shortcuts-heading">
        <h2 id="help-shortcuts-heading" className="section-title">
          Keyboard shortcuts
        </h2>
        <Table
          caption="Keyboard shortcuts"
          captionHidden
          columns={[
            {
              key: "key",
              header: "Key",
              render: (sc) => <kbd className="shortcut-kbd">{sc.key}</kbd>,
            },
            { key: "scope", header: "Screen", render: (sc) => sc.scope },
            { key: "action", header: "Action", render: (sc) => sc.action },
          ]}
          rows={APP_SHORTCUTS}
          getRowKey={(sc) => `${sc.scope}-${sc.key}`}
        />
      </Card>
    </div>
  );
}
