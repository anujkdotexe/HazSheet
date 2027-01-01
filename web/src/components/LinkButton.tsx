import type { AnchorHTMLAttributes, ReactNode } from "react";
import { Link, type LinkProps, type To } from "react-router";
import type { ButtonVariant } from "./Button";

export interface LinkButtonProps extends Omit<AnchorHTMLAttributes<HTMLAnchorElement>, "href"> {
  to?: To;
  href?: string;
  state?: LinkProps["state"];
  replace?: boolean;
  variant?: ButtonVariant;
  inline?: boolean;
  children?: ReactNode;
}

function variantClassName(variant: ButtonVariant): string {
  switch (variant) {
    case "primary":
      return "btn-primary";
    case "destructive":
      return "btn-destructive";
    case "ghost":
      return "btn-ghost";
    case "link":
      return "btn-link";
    case "link-danger":
      return "btn-link btn-link-danger";
    default:
      return "";
  }
}

export function LinkButton({
  to,
  href,
  state,
  replace,
  variant = "secondary",
  inline = false,
  className = "",
  children,
  ...rest
}: LinkButtonProps) {
  const classes = ["btn", variantClassName(variant), inline ? "btn-link-inline" : "", className]
    .filter(Boolean)
    .join(" ");

  if (to !== undefined) {
    return (
      <Link {...rest} to={to} state={state} replace={replace} className={classes}>
        {children}
      </Link>
    );
  }

  return (
    <a {...rest} href={href || undefined} className={classes}>
      {children}
    </a>
  );
}
