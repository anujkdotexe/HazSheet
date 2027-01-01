import type { ComponentPropsWithRef, HTMLAttributes, ReactNode } from "react";

export interface FormActionsProps extends HTMLAttributes<HTMLElement> {
  as?: "div" | "span";
  children?: ReactNode;
}

export function FormActions({ as = "div", className = "", children, ...rest }: FormActionsProps) {
  const classes = ["form-actions", className].filter(Boolean).join(" ");
  if (as === "span") {
    return (
      <span {...(rest as ComponentPropsWithRef<"span">)} className={classes}>
        {children}
      </span>
    );
  }
  return (
    <div {...(rest as ComponentPropsWithRef<"div">)} className={classes}>
      {children}
    </div>
  );
}
