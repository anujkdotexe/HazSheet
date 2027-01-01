import { createContext, useContext } from "react";
import type { MetaResponse, PublicSite, SessionInfo, TextSizeScale, ThemeName } from "../api/types";

export interface DraftRunState {
  batchId: string | null;
  budgetInput: string;
}

export interface AppSessionContextValue {
  session: SessionInfo | null;
  sessionLoading: boolean;
  sessionNotice: string | null;
  meta: MetaResponse | null;
  metaError: string | null;
  theme: ThemeName;
  textSize: TextSizeScale;
  draftRun: DraftRunState;
  setTheme: (theme: ThemeName) => void;
  setTextSize: () => void;
  setDraftRun: (updater: (prev: DraftRunState) => DraftRunState) => void;
  clearDraftRun: () => void;
  signIn: (password: string, userName?: string) => Promise<void>;
  signOut: () => Promise<void>;
  refreshMeta: () => Promise<void>;
  /** Null until the server has said whether this is the public site. */
  publicSite: PublicSite | null;
  startVisit: () => Promise<void>;
}

export const AppSessionContext = createContext<AppSessionContextValue | null>(null);

export function useAppSession(): AppSessionContextValue {
  const ctx = useContext(AppSessionContext);
  if (!ctx) {
    throw new Error("useAppSession must be used inside AppSessionProvider");
  }
  return ctx;
}
