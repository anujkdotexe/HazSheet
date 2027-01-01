import { useEffect, useId, useRef, useState } from "react";
import type { ThemeName } from "../api/types";
import { Button } from "./Button";
import { Icon } from "./Icon";

export interface DisplayMenuProps {
  theme: ThemeName;
  onChangeTheme: (theme: ThemeName) => void;
}

const THEME_OPTIONS: ReadonlyArray<{ value: ThemeName; label: string }> = [
  { value: "light", label: "Light" },
  { value: "dark", label: "Dark" },
  { value: "high-contrast", label: "High contrast" },
];

export function DisplayMenu({ theme, onChangeTheme }: DisplayMenuProps) {
  const [open, setOpen] = useState(false);
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const popoverId = useId();

  useEffect(() => {
    if (!open) {
      return;
    }
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") {
        event.preventDefault();
        setOpen(false);
        triggerRef.current?.focus();
      }
    }
    function handlePointerDown(event: MouseEvent) {
      if (wrapRef.current && event.target instanceof Node && !wrapRef.current.contains(event.target)) {
        setOpen(false);
      }
    }
    document.addEventListener("keydown", handleKeyDown);
    document.addEventListener("mousedown", handlePointerDown);
    return () => {
      document.removeEventListener("keydown", handleKeyDown);
      document.removeEventListener("mousedown", handlePointerDown);
    };
  }, [open]);

  return (
    <div ref={wrapRef} className="display-menu-wrap">
      <button
        ref={triggerRef}
        type="button"
        className="btn btn-ghost"
        title="Display"
        aria-expanded={open}
        aria-controls={popoverId}
        aria-haspopup="dialog"
        onClick={() => setOpen((prev) => !prev)}
      >
        <Icon name="tune" size="sm" />
        <span className="sr-only">Display</span>
      </button>

      {open ? (
        <div id={popoverId} className="display-popover" role="dialog" aria-label="Display settings">
          <div className="display-popover-section">
            <span className="display-popover-label">Theme</span>
            <div className="control-group" role="group" aria-label="Theme">
              {THEME_OPTIONS.map((opt) => (
                <Button
                  key={opt.value}
                  type="button"
                  variant={theme === opt.value ? "primary" : "secondary"}
                  aria-pressed={theme === opt.value}
                  onClick={() => onChangeTheme(opt.value)}
                >
                  {opt.label}
                </Button>
              ))}
            </div>
          </div>
        </div>
      ) : null}
    </div>
  );
}
