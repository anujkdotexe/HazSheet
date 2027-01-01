import { useCallback, useEffect, useRef, useState } from "react";
import { ApiClientError } from "../../api/client";

/** Load once per key; `reload` loads again. Data from an earlier key is never shown. */
export function useLoad<T>(key: string, load: () => Promise<T>) {
  const [state, setState] = useState<{ key: string; data: T | null; error: string | null }>({
    key,
    data: null,
    error: null,
  });
  const [tick, setTick] = useState(0);

  // `load` is rebuilt on every render; the key says when it means something new.
  const loadRef = useRef(load);
  useEffect(() => {
    loadRef.current = load;
  });

  useEffect(() => {
    let active = true;
    loadRef
      .current()
      .then((data) => {
        if (active) setState({ key, data, error: null });
      })
      .catch((err: unknown) => {
        const error = err instanceof ApiClientError ? err.message : "Could not load this page.";
        if (active) setState({ key, data: null, error });
      });
    return () => {
      active = false;
    };
  }, [key, tick]);

  const reload = useCallback(() => setTick((n) => n + 1), []);
  const current = state.key === key;
  return { data: current ? state.data : null, error: current ? state.error : null, reload };
}
