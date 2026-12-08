import { useCallback, useEffect, useState } from "react";

import { ApiError, isAbortError } from "../api/client";

export interface LoadState<T> {
  data: T | undefined;
  error: string | null;
  loading: boolean;
  /** Run the load again (e.g. from a Retry button). */
  reload: () => void;
}

/**
 * Load on mount; the request is aborted on unmount. Remount (via `key`) to reload for a
 * different input, or call `reload()` to retry the same one.
 */
export function useLoad<T>(load: (signal: AbortSignal) => Promise<T>): LoadState<T> {
  const [state, setState] = useState<{ data?: T; error?: string }>({});
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    load(controller.signal).then(
      (data) => !controller.signal.aborted && setState({ data }),
      (err: unknown) => {
        if (controller.signal.aborted || isAbortError(err)) return;
        setState({ error: err instanceof ApiError ? err.message : "Something went wrong." });
      },
    );
    return () => controller.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- load once per mount / retry
  }, [attempt]);
  const reload = useCallback(() => {
    setState({});
    setAttempt((n) => n + 1);
  }, []);
  return {
    data: state.data,
    error: state.error ?? null,
    loading: state.data === undefined && state.error === undefined,
    reload,
  };
}
