export interface PendingDraft {
  fieldKey: string;
  draftValue: string;
}

/** Typed but unsaved field edits by record, held while the record page is away. */
export const pendingDraftsStore = new Map<string, PendingDraft>();
