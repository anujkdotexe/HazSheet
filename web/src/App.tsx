import { useEffect, useRef, useState, type ReactNode } from "react";
import { BrowserRouter, Link, Navigate, Route, Routes, useLocation, useMatch } from "react-router";
import { apiClient } from "./api/client";
import { Button } from "./components/Button";
import { DisplayMenu } from "./components/DisplayMenu";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { Icon } from "./components/Icon";
import { Navigation } from "./components/Navigation";
import { SiteFooter } from "./components/SiteFooter";
import { SpendPill } from "./components/SpendPill";
import { LoadingState } from "./components/StateNotice";
import { AdminRoutes } from "./pages/admin/AdminRoutes";
import { ArchivePage } from "./pages/matching/ArchivePage";
import { FilingPage } from "./pages/matching/FilingPage";
import { CompareRepeatPage } from "./pages/CompareRepeatPage";
import { DownloadsPage } from "./pages/DownloadsPage";
import { HelpPage } from "./pages/HelpPage";
import { HomePage } from "./pages/HomePage";
import { LandingPage } from "./pages/LandingPage";
import { LegalPage, LEGAL_PAGES, type LegalKind } from "./pages/LegalPage";
import { NewRunPage } from "./pages/NewRunPage";
import { NotFoundPage } from "./pages/NotFoundPage";
import { QualityPage } from "./pages/QualityPage";
import { RecordDetailPage } from "./pages/RecordDetailPage";
import { ResultsPage } from "./pages/ResultsPage";
import { ReviewQueuePage } from "./pages/ReviewQueuePage";
import { ReviewRecordPage } from "./pages/ReviewRecordPage";
import { RunHistoryPage } from "./pages/RunHistoryPage";
import { RunProgressPage } from "./pages/RunProgressPage";
import { SearchRecordsPage } from "./pages/SearchRecordsPage";
import { SettingsPage } from "./pages/SettingsPage";
import { SignInPage } from "./pages/SignInPage";
import { AppSessionProvider } from "./state/AppSessionContext";
import { useAppSession } from "./state/useAppSession";


function RequireAuth({ children }: { children: ReactNode }) {
  const { session, sessionLoading } = useAppSession();
  if (sessionLoading) {
    return <LoadingState title="Checking session..." nextStep="Wait a moment while your session is verified." />;
  }
  if (!session) {
    return <Navigate to="/signin" replace />;
  }
  return <>{children}</>;
}

export function AppFrame() {
  const location = useLocation();
  const runMatch = useMatch("/runs/:runId");
  const resultsMatch = useMatch("/runs/:runId/results");
  const queueMatch = useMatch("/runs/:runId/review");
  const reviewMatch = useMatch("/runs/:runId/records/:recordId");
  const { session, sessionLoading, meta, metaError, theme, setTheme, signOut, publicSite } =
    useAppSession();
  const isPublic = publicSite?.public === true;
  const headingRef = useRef<HTMLHeadingElement | null>(null);
  const activeRunIdsRef = useRef<Set<string>>(new Set());
  const announcedRunIdsRef = useRef<Set<string>>(new Set());
  const [finishedRunNotice, setFinishedRunNotice] = useState<{ runId: string; statusLabel: string } | null>(null);

  useEffect(() => {
    if (!session) {
      activeRunIdsRef.current.clear();
      announcedRunIdsRef.current.clear();
      return;
    }
    let active = true;

    async function pollActiveRuns() {
      try {
        const res = await apiClient.listRuns({ limit: 15 });
        if (!active) {
          return;
        }
        const nextActive = new Set<string>();
        for (const run of res.runs) {
          if (run.status === "running") {
            nextActive.add(run.run_id);
          } else if (activeRunIdsRef.current.has(run.run_id) && !announcedRunIdsRef.current.has(run.run_id)) {
            announcedRunIdsRef.current.add(run.run_id);
            const label =
              meta?.run_statuses?.find((s) => s.value === run.status)?.label ?? run.status_label ?? run.status;
            setFinishedRunNotice({ runId: run.run_id, statusLabel: label });
          }
        }
        activeRunIdsRef.current = nextActive;
      } catch {
        // Ignore transient polling errors for background run-finished notices.
      }
    }

    void pollActiveRuns();
    const timer = window.setInterval(() => {
      void pollActiveRuns();
    }, 5000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [meta?.run_statuses, session]);

  useEffect(() => {
    let pageTitle = "Page not found";
    const legal = LEGAL_PAGES[location.pathname.slice(1) as LegalKind];
    if (legal) {
      pageTitle = legal.title;
    } else if (location.pathname === "/about") {
      pageTitle = "About";
    } else if (location.pathname === "/signin") {
      pageTitle = "Sign in";
    } else if (location.pathname === "/") {
      pageTitle = publicSite?.public && !session ? "Safety data sheet reader" : "Home";
    } else if (location.pathname === "/archive") {
      pageTitle = "Archive";
    } else if (location.pathname.startsWith("/archive/")) {
      pageTitle = "Compare and file";
    } else if (location.pathname === "/records") {
      pageTitle = "Search records";
    } else if (location.pathname === "/runs") {
      pageTitle = "Run history";
    } else if (location.pathname === "/downloads") {
      pageTitle = "Downloads";
    } else if (location.pathname === "/quality") {
      pageTitle = "Quality";
    } else if (location.pathname === "/settings") {
      pageTitle = "Settings";
    } else if (location.pathname.startsWith("/admin")) {
      pageTitle = "Admin";
    } else if (location.pathname === "/help") {
      pageTitle = "Help";
    } else if (location.pathname === "/runs/new") {
      pageTitle = "New run";
    } else if (location.pathname.endsWith("/compare")) {
      pageTitle = "Compare repeat";
    } else if (location.pathname.endsWith("/detail")) {
      pageTitle = "Record detail";
    } else if (reviewMatch) {
      pageTitle = "Review";
    } else if (queueMatch) {
      pageTitle = "Review queue";
    } else if (resultsMatch) {
      pageTitle = "Results";
    } else if (runMatch) {
      pageTitle = "Run progress";
    }
    document.title = `${pageTitle} - HazSheet`;
  }, [location.pathname, runMatch, resultsMatch, queueMatch, reviewMatch, publicSite, session]);

  useEffect(() => {
    headingRef.current?.focus();
  }, [location.pathname]);

  const showTopBar = Boolean(session) && location.pathname !== "/signin";

  return (
    <div className="app-frame">
      {showTopBar ? (
        <header className="topbar">
          <a className="skip-link" href="#main-content">
            Skip to main content
          </a>
          <div className="topbar-inner">
            <div className="topbar-left">
              <Link to="/" className="brand-link">
                <span className="brand-mark">
                  <Icon name="science" size="sm" />
                </span>
                <span className="brand-title">HazSheet</span>
              </Link>
              <Navigation
                items={[
                  { to: "/", label: "Home" },
                  { to: "/runs/new", label: "New run" },
                  { to: "/records", label: "Records" },
                  ...(isPublic ? [] : [{ to: "/archive", label: "Archive" }]),
                  { to: "/runs", label: "History" },
                  { to: "/downloads", label: "Downloads" },
                  ...(isPublic ? [] : [{ to: "/quality", label: "Quality" }]),
                  ...(session?.role === "admin" ? [{ to: "/admin", label: "Admin" }] : []),
                ]}
                navLabel="Primary navigation"
                showSkipLink={false}
              />
            </div>
            <div className="topbar-right topbar-tools">
              {isPublic ? null : <SpendPill pathname={location.pathname} />}
              {[
                { to: "/settings", label: "Settings", icon: "settings" as const },
                { to: "/help", label: "Help", icon: "help" as const },
              ].map((item) => (
                <Link
                  key={item.to}
                  to={item.to}
                  className="icon-link"
                  aria-current={location.pathname === item.to ? "page" : undefined}
                  aria-label={item.label}
                  title={item.label}
                >
                  <Icon name={item.icon} />
                </Link>
              ))}
              <DisplayMenu
                theme={theme}
                onChangeTheme={setTheme}
              />
              {session ? (
                <>
                  <span className="topbar-user">{isPublic ? "Visitor" : session.user_id}</span>
                  <Button
                    type="button"
                    variant="link"
                    onClick={() => {
                      setFinishedRunNotice(null);
                      void signOut();
                    }}
                  >
                    {isPublic ? "End visit" : "Sign out"}
                  </Button>
                </>
              ) : null}
            </div>
          </div>
        </header>
      ) : null}

      {metaError && showTopBar ? (
        <div className="state-notice state-notice-error" role="alert">
          {metaError}
        </div>
      ) : null}

      {finishedRunNotice && showTopBar ? (
        <div className="state-notice state-notice-info run-finished-notice" role="status" aria-live="polite">
          <span>
            {`Run ${finishedRunNotice.runId} ${finishedRunNotice.statusLabel.toLowerCase()}. `}
            <Link to={`/runs/${finishedRunNotice.runId}/results`}>Open results</Link>
          </span>
          <Button type="button" variant="link" onClick={() => setFinishedRunNotice(null)}>
            Dismiss
          </Button>
        </div>
      ) : null}

      <main
        id="main-content"
        className={location.pathname === "/signin" ? "signin-main" : "app-main"}
        tabIndex={-1}
      >
        <ErrorBoundary resetKey={`${location.pathname}${location.search}`}>
          <Routes>
          <Route
            path="/"
            element={
              sessionLoading ? (
                <LoadingState title="Checking session..." nextStep="Wait a moment while your session is verified." />
              ) : session ? (
                <HomePage headingRef={headingRef} />
              ) : isPublic ? (
                <LandingPage headingRef={headingRef} />
              ) : (
                <Navigate to="/signin" replace />
              )
            }
          />
          <Route
            path="/signin"
            element={session || isPublic ? <Navigate to="/" replace /> : <SignInPage headingRef={headingRef} />}
          />
          <Route path="/about" element={<LandingPage headingRef={headingRef} />} />
          {(["privacy", "terms", "licence"] as const).map((kind) => (
            <Route key={kind} path={`/${kind}`} element={<LegalPage kind={kind} headingRef={headingRef} />} />
          ))}
          <Route
            path="/records"
            element={
              <RequireAuth>
                <SearchRecordsPage headingRef={headingRef} />
              </RequireAuth>
            }
          />
          <Route
            path="/archive"
            element={
              <RequireAuth>
                {publicSite?.public ? (
                  <NotFoundPage headingRef={headingRef} />
                ) : (
                  <ArchivePage headingRef={headingRef} />
                )}
              </RequireAuth>
            }
          />
          <Route
            path="/archive/records/:recordId"
            element={
              <RequireAuth>
                <FilingPage headingRef={headingRef} />
              </RequireAuth>
            }
          />
          <Route
            path="/runs"
            element={
              <RequireAuth>
                <RunHistoryPage headingRef={headingRef} />
              </RequireAuth>
            }
          />
          <Route
            path="/downloads"
            element={
              <RequireAuth>
                <DownloadsPage headingRef={headingRef} />
              </RequireAuth>
            }
          />
          <Route
            path="/quality"
            element={
              <RequireAuth>
                {publicSite?.public ? (
                  <NotFoundPage headingRef={headingRef} />
                ) : (
                  <QualityPage headingRef={headingRef} />
                )}
              </RequireAuth>
            }
          />
          <Route
            path="/settings"
            element={
              <RequireAuth>
                <SettingsPage headingRef={headingRef} />
              </RequireAuth>
            }
          />
          <Route
            path="/help"
            element={
              <RequireAuth>
                <HelpPage headingRef={headingRef} />
              </RequireAuth>
            }
          />
          <Route
            path="/runs/new"
            element={
              <RequireAuth>
                <NewRunPage headingRef={headingRef} />
              </RequireAuth>
            }
          />
          <Route
            path="/runs/:runId"
            element={
              <RequireAuth>
                <RunProgressPage headingRef={headingRef} />
              </RequireAuth>
            }
          />
          <Route
            path="/runs/:runId/results"
            element={
              <RequireAuth>
                <ResultsPage headingRef={headingRef} />
              </RequireAuth>
            }
          />
          <Route
            path="/runs/:runId/review"
            element={
              <RequireAuth>
                <ReviewQueuePage headingRef={headingRef} />
              </RequireAuth>
            }
          />
          <Route
            path="/runs/:runId/records/:recordId/detail"
            element={
              <RequireAuth>
                <RecordDetailPage headingRef={headingRef} />
              </RequireAuth>
            }
          />
          <Route
            path="/runs/:runId/records/:recordId/compare"
            element={
              <RequireAuth>
                <CompareRepeatPage headingRef={headingRef} />
              </RequireAuth>
            }
          />
          <Route
            path="/runs/:runId/records/:recordId"
            element={
              <RequireAuth>
                <ReviewRecordPage headingRef={headingRef} />
              </RequireAuth>
            }
          />
          <Route
            path="/admin/*"
            element={
              <RequireAuth>
                <AdminRoutes headingRef={headingRef} />
              </RequireAuth>
            }
          />
          <Route path="*" element={<NotFoundPage headingRef={headingRef} />} />
        </Routes>
        </ErrorBoundary>
        {showTopBar && isPublic && !["/", "/about", "/privacy", "/terms", "/licence"].includes(location.pathname) ? (
          <SiteFooter />
        ) : null}
      </main>
    </div>
  );
}

export function App() {
  return (
    <BrowserRouter>
      <AppSessionProvider>
        <AppFrame />
      </AppSessionProvider>
    </BrowserRouter>
  );
}

export default App;
