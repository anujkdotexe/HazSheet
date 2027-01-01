import type { ComponentPropsWithRef } from "react";

export type PageHeaderProps = ComponentPropsWithRef<"div">;

export function PageHeader({ className = "", children, ...rest }: PageHeaderProps) {
  const classes = ["page-header-row", className].filter(Boolean).join(" ");
  return (
    <div {...rest} className={classes}>
      {children}
    </div>
  );
}
