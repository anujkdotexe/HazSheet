import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useLocation, useNavigate } from "react-router";
import { ApiClientError, apiClient, setUnauthorizedHandler } from "../api/client";
import type { MetaResponse, PublicSite, SessionInfo, SettingsDisplay, TextSizeScale, ThemeName } from "../api/types";
import { AppSessionContext, type AppSessionContextValue, type DraftRunState } from "./useAppSession";

const INITIAL_DRAFT: DraftRunState = {
  batchId: null,
  budgetInput: "",
};

function displayToUiTheme(display: SettingsDisplay): ThemeName {
  if (display.high_contrast) {
    return "high-contrast";
  }
  return display.theme === "dark" ? "dark" : "light";
}

function uiThemeToDisplay(theme: ThemeName): { theme: "light" | "dark"; high_contrast: boolean } {
  if (theme === "high-contrast") {
    return { theme: "light", high_contrast: true };
  }
  return { theme, high_contrast: false };
}

function displayToUiTextSize(): TextSizeScale {
  return "100";
}

export function AppSessionProvider({ children }: { children: ReactNode }) {
  const navigate = useNavigate();
  const location = useLocation();
  const [session, setSession] = useState<SessionInfo | null>(null);
  const [sessionLoading, setSessionLoading] = useState(true);
  const [sessionNotice, setSessionNotice] = useState<string | null>(null);
  const [meta, setMeta] = useState<MetaResponse | null>(null);
  const [metaError, setMetaError] = useState<string | null>(null);
  const [theme, setThemeState] = useState<ThemeName>("light");
  const [textSize, setTextSizeState] = useState<TextSizeScale>("100");
  const [draftRun, setDraftRunState] = useState<DraftRunState>(INITIAL_DRAFT);
  const [publicSite, setPublicSite] = useState<PublicSite | null>(null);
  const returnToRef = useRef<string | null>(null);
  const locationRef = useRef(location);
  const navigateRef = useRef(navigate);

  useEffect(() => {
    locationRef.current = location;
  }, [location]);

  useEffect(() => {
    navigateRef.current = navigate;
  }, [navigate]);

  useEffect(() => {
    document.documentElement.setAttribute("data-theme", theme);
  }, [theme]);

  const refreshMeta = useCallback(async () => {
    try {
      const data = await apiClient.getMeta();
      setMeta(data);
      setMetaError(null);
    } catch (err: unknown) {
      if (err instanceof ApiClientError) {
        setMetaError(err.message);
      } else {
        setMetaError("Could not load application metadata.");
      }
    }
  }, []);

  useEffect(() => {
    let active = true;

    setUnauthorizedHandler(() => {
      if (!active) {
        return;
      }
      const currentPath = `${locationRef.current.pathname}${locationRef.current.search}`;
      if (locationRef.current.pathname !== "/signin") {
        returnToRef.current = currentPath;
      }
      setSession(null);
      setSessionNotice("Your session expired. Sign in again to continue.");
      navigateRef.current("/signin", { replace: true });
    });

    apiClient
      .getSession()
      .catch(() => null)
      .then(async (sessionData) => {
        if (!active) {
          return;
        }
        setSession(sessionData);
        const site = await Promise.resolve()
          .then(() => apiClient.getPublicSite())
          .catch(() => null);
        if (active) {
          setPublicSite(site);
        }
        if (sessionData) {
          try {
            const metaData = await apiClient.getMeta();
            if (active) {
              setMeta(metaData);
              setMetaError(null);
            }
          } catch (err: unknown) {
            if (active) {
              setMetaError(err instanceof ApiClientError ? err.message : "Could not load application metadata.");
            }
          }
          try {
            const settingsData = await apiClient.getSettings();
            if (active) {
              setThemeState(displayToUiTheme(settingsData.display));
              setTextSizeState(displayToUiTextSize());
            }
          } catch {
            // Keep default local display choices when settings are unavailable.
          }
        }
        if (active) {
          setSessionLoading(false);
        }
      });

    return () => {
      active = false;
      setUnauthorizedHandler(null);
    };
  }, []);

  const setTheme = useCallback(
    (nextTheme: ThemeName) => {
      setThemeState(nextTheme);
      if (session) {
        void apiClient
          .updateSettings(uiThemeToDisplay(nextTheme))
          .catch(() => setSessionNotice("Theme changed here, but it could not be saved."));
      }
    },
    [session],
  );

  const setTextSize = useCallback(() => {
    setTextSizeState("100");
  }, []);

  const setDraftRun = useCallback((updater: (prev: DraftRunState) => DraftRunState) => {
    setDraftRunState((prev) => updater(prev));
  }, []);

  const clearDraftRun = useCallback(() => {
    setDraftRunState(INITIAL_DRAFT);
  }, []);

  const signIn = useCallback(
    async (password: string, userName?: string) => {
      const info = userName ? await apiClient.signIn(password, userName) : await apiClient.signIn(password);
      setSession(info);
      setSessionNotice(null);
      await refreshMeta();
      try {
        const settingsData = await apiClient.getSettings();
        setThemeState(displayToUiTheme(settingsData.display));
        setTextSizeState(displayToUiTextSize());
      } catch {
        // Keep current local display choices if settings fetch fails.
      }
      const target = returnToRef.current || "/";
      returnToRef.current = null;
      navigate(target, { replace: true });
    },
    [navigate, refreshMeta],
  );

  const startVisit = useCallback(async () => {
    const info = await apiClient.startVisit();
    setSession(info);
    setSessionNotice(null);
    setDraftRunState(INITIAL_DRAFT);
    await refreshMeta();
    navigate("/runs/new");
  }, [navigate, refreshMeta]);

  const signOut = useCallback(async () => {
    try {
      await apiClient.signOut();
    } catch {
      // Clear client session state even if server session already expired.
    }
    returnToRef.current = null;
    setSession(null);
    setSessionNotice(null);
    setDraftRunState(INITIAL_DRAFT);
    navigate("/signin", { replace: true });
  }, [navigate]);

  const value = useMemo<AppSessionContextValue>(
    () => ({
      session,
      sessionLoading,
      sessionNotice,
      meta,
      metaError,
      theme,
      textSize,
      draftRun,
      setTheme,
      setTextSize,
      setDraftRun,
      clearDraftRun,
      signIn,
      signOut,
      publicSite,
      startVisit,
      refreshMeta,
    }),
    [
      session,
      sessionLoading,
      sessionNotice,
      meta,
      metaError,
      theme,
      textSize,
      draftRun,
      setDraftRun,
      clearDraftRun,
      setTheme,
      setTextSize,
      signIn,
      signOut,
      publicSite,
      startVisit,
      refreshMeta,
    ],
  );

  return <AppSessionContext.Provider value={value}>{children}</AppSessionContext.Provider>;
}
