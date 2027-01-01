import { ErrorState, LoadingState } from "../../components/StateNotice";

/** What to show while a page has no data yet. */
export function LoadGate({ error }: { error: string | null }) {
  if (error) {
    return <ErrorState title="Could not load this page" message={error} nextStep="Reload the page to try again." />;
  }
  return <LoadingState title="Loading..." nextStep="Wait a moment." />;
}
