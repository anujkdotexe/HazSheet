import { adminApi } from "../../api/client";
import { StatTile } from "../../components/StatTile";
import { formatMoney } from "../../utils/format";
import { AdminHeader, type AdminPageProps } from "./AdminHeader";
import { LoadGate } from "./LoadGate";
import { useLoad } from "./useLoad";

export function AdminOverviewPage({ headingRef }: AdminPageProps) {
  const { data, error } = useLoad("overview", adminApi.getOverview);
  const spend = data?.monthly_spend;
  const limit = typeof spend?.limit_usd === "number" ? formatMoney(spend.limit_usd, "$") : "No limit set";

  return (
    <div className="upload-stack">
      <AdminHeader headingRef={headingRef} title="Admin overview" />
      {!data ? (
        <LoadGate error={error} />
      ) : (
        <>
          <section className="stat-tile-grid stat-tile-grid-lg" aria-label="Totals for all users">
            <StatTile label="Files processed" value={data.files_processed} />
            <StatTile
              label="Records Ready"
              value={data.ready_share === null ? "No records" : `${Math.round(data.ready_share * 100)}%`}
            />
            <StatTile label="Records waiting for review" value={data.records_waiting} />
            <StatTile label="Spend this month" value={spend?.error ? "unknown" : formatMoney(spend?.spend_usd, "$")} />
            <StatTile label="Monthly limit" value={limit} />
          </section>
          <p className="muted-note">
            {spend?.error ? spend.error : "Spend is this tool's own estimate. Your provider's bill is the reference."}
          </p>
        </>
      )}
    </div>
  );
}
