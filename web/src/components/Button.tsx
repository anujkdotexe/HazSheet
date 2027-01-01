import type { ComponentPropsWithRef, MouseEvent } from "react";

export type ButtonVariant = "primary" | "secondary" | "destructive" | "ghost" | "link" | "link-danger";

export interface ButtonProps extends ComponentPropsWithRef<"button"> {
  variant?: ButtonVariant;
  busy?: boolean;
  active?: boolean;
}

export function Button({
  variant = "secondary",
  busy = false,
  active = false,
  disabled = false,
  className = "",
  type = "button",
  onClick,
  children,
  ...rest
}: ButtonProps) {
  const variantClass =
    variant === "primary"
      ? "btn-primary"
      : variant === "destructive"
        ? "btn-destructive"
        : variant === "ghost"
          ? "btn-ghost"
          : variant === "link"
            ? "btn-link"
            : variant === "link-danger"
              ? "btn-link btn-link-danger"
              : "";
  const activeClass = active ? "btn-active" : "";
  const classes = ["btn", variantClass, activeClass, className].filter(Boolean).join(" ");

  function handleClick(event: MouseEvent<HTMLButtonElement>) {
    if (busy || disabled) {
      event.preventDefault();
      return;
    }
    onClick?.(event);
  }

  return (
    <button
      {...rest}
      type={type}
      className={classes}
      disabled={disabled}
      aria-busy={busy ? "true" : undefined}
      onClick={handleClick}
    >
      {children}
    </button>
  );
}
