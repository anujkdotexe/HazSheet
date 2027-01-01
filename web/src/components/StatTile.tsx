import type { ReactNode } from "react";
import { Card } from "./Card";

export type StatTileTone = "default" | "ready" | "warning" | "danger";

export interface StatTileProps {
  label: string;
  value: ReactNode;
  tone?: StatTileTone;
  className?: string;
}

function valueToneClass(tone: StatTileTone): string {
  switch (tone) {
    case "ready":
      return "notice-ready";
    case "warning":
      return "notice-amber";
    case "danger":
      return "notice-rejected";
    default:
      return "";
  }
}

export function StatTile({ label, value, tone = "default", className = "" }: StatTileProps) {
  const tileClasses = ["stat-tile", className].filter(Boolean).join(" ");
  const valClasses = ["stat-tile-value", valueToneClass(tone)].filter(Boolean).join(" ");

  return (
    <Card as="div" className={tileClasses}>
      <span className="stat-tile-label">{label}</span>
      <span className={valClasses}>{value}</span>
    </Card>
  );
}
