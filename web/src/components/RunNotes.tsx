import { useEffect, useState } from "react";
import { apiClient } from "../api/client";
import type { RunProgressResponse } from "../api/types";

/** Says when a run is a sample replay, and when its result came from the same file cache. */
export function RunNotes({ runId }: { runId: string }) {
  const [run, setRun] = useState<RunProgressResponse | null>(null);

  useEffect(() => {
    let active = true;
    let timer: number | undefined;
    async function read() {
      try {
        const next = await apiClient.getRun(runId);
        if (!active) {
          return;
        }
        setRun(next);
        if (next.status === "running") {
          timer = window.setTimeout(() => void read(), 2000);
        }
      } catch {
        // The page itself reports a run it cannot read.
      }
    }
    void read();
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [runId]);

  const sample = run?.model_name === "sample-replay";
  if (!sample && !run?.from_cache) {
    return null;
  }
  return (
    <div className="state-notice state-notice-info" role="status">
      {sample ? <span>Sample run: a recording with made-up data, not a live reading. </span> : null}
      {run?.from_cache ? <span>You ran this file before, so the result came from the cache.</span> : null}
    </div>
  );
}
