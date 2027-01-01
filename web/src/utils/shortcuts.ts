export interface AppShortcut {
  key: string;
  scope: string;
  action: string;
}

/** Shared keyboard shortcut table matching real handlers across review, compare, and detail views. */
export const APP_SHORTCUTS: ReadonlyArray<AppShortcut> = [
  { key: "J", scope: "Review record", action: "Select next field" },
  { key: "K", scope: "Review record", action: "Select previous field" },
  { key: "E", scope: "Review record", action: "Edit selected field" },
  { key: "Shift+A", scope: "Review record", action: "Approve record" },
  { key: "U", scope: "Review record", action: "Undo last change" },
  { key: "F3 or Alt+Down", scope: "Review record (document)", action: "Show the next highlighted value" },
  { key: "Shift+F3 or Alt+Up", scope: "Review record (document)", action: "Show the previous highlighted value" },
  { key: "Escape", scope: "Review record (editing)", action: "Cancel field edit" },
  { key: "R", scope: "Compare repeat", action: "Mark as Repeat" },
  { key: "D", scope: "Compare repeat", action: "Mark as Different" },
  { key: "U", scope: "Compare repeat", action: "Undo last comparison decision" },
  { key: "R", scope: "Record detail (finished)", action: "Re-open record for review" },
];
