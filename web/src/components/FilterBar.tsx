import type { ComponentPropsWithRef } from "react";

export type FilterBarProps = ComponentPropsWithRef<"div">;

export function FilterBar({ className = "", children, ...rest }: FilterBarProps) {
  const classes = ["filter-bar", className].filter(Boolean).join(" ");
  return (
    <div {...rest} className={classes}>
      {children}
    </div>
  );
}
