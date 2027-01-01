import type { ComponentPropsWithRef, HTMLAttributes, ReactNode } from "react";

export type CardVariant = "panel" | "summary";

export interface CardProps extends HTMLAttributes<HTMLElement> {
  as?: "section" | "div" | "article" | "details";
  variant?: CardVariant;
  open?: boolean;
  children?: ReactNode;
}

export function Card({
  as = "section",
  variant = "panel",
  className = "",
  children,
  ...rest
}: CardProps) {
  const baseClass = variant === "summary" ? "summary-card" : "panel-card";
  const classes = [baseClass, className].filter(Boolean).join(" ");
  if (as === "div") {
    return (
      <div {...(rest as ComponentPropsWithRef<"div">)} className={classes}>
        {children}
      </div>
    );
  }
  if (as === "article") {
    return (
      <article {...(rest as ComponentPropsWithRef<"article">)} className={classes}>
        {children}
      </article>
    );
  }
  if (as === "details") {
    return (
      <details {...(rest as ComponentPropsWithRef<"details">)} className={classes}>
        {children}
      </details>
    );
  }
  return (
    <section {...(rest as ComponentPropsWithRef<"section">)} className={classes}>
      {children}
    </section>
  );
}
