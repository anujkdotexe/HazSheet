import { useEffect, useState } from "react";
import { apiClient } from "../api/client";
import type { MonthlySpendResponse } from "../api/types";
import { formatUsd } from "../utils/format";

/** This month's spend against its limit, in the top bar. Read again when the page changes. */
export function SpendPill({ pathname }: { pathname: string }) {
  const [spend, setSpend] = useState<MonthlySpendResponse | null>(null);

  useEffect(() => {
    let active = true;
    apiClient
      .getMonthlySpend()
      .then((res) => {
        if (active) {
          setSpend(res);
        }
      })
      .catch((err: unknown) => {
        // The pages that need the figure report their own errors; the pill just goes away.
        console.warn("Monthly spend could not be read", err);
        if (active) {
          setSpend(null);
        }
      });
    return () => {
      active = false;
    };
  }, [pathname]);

  const spent = spend?.spend_usd;
  if (typeof spent !== "number" || !Number.isFinite(spent)) {
    return null;
  }
  const limit = spend?.limit_usd;
  return (
    <span className="spend-pill">
      <span className="spend-pill-label">Monthly spend</span>
      <span className="mono-text">
        {typeof limit === "number" ? `${formatUsd(spent)} / ${formatUsd(limit)}` : formatUsd(spent)}
      </span>
    </span>
  );
}
