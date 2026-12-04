import { useEffect, useState } from "react";

import { ApiError } from "../api/client";

export interface LoadState<T> {
  data: T | undefined;
  error: string | null;
  loading: boolean;
}

/** Load once on mount. Remount (via `key`) to reload for a different input. */
export function useLoad<T>(load: () => Promise<T>): LoadState<T> {
  const [state, setState] = useState<{ data?: T; error?: string }>({});
  useEffect(() => {
    let active = true;
    load().then(
      (data) => active && setState({ data }),
      (err: unknown) =>
        active &&
        setState({ error: err instanceof ApiError ? err.message : "Something went wrong." }),
    );
    return () => {
      active = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- load once per mount
  }, []);
  return {
    data: state.data,
    error: state.error ?? null,
    loading: state.data === undefined && state.error === undefined,
  };
}
