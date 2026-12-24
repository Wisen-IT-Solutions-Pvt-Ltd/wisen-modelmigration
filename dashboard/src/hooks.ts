import { useCallback, useEffect, useRef, useState } from "react";

/** Load data for the current inputs; re-runs when `deps` change. Ignores stale responses. */
export function useLoad<T>(load: () => Promise<T>, deps: unknown[]) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(true);
  const seq = useRef(0);
  const run = useCallback(() => {
    const id = ++seq.current;
    setLoading(true);
    setError(null);
    load().then(
      (value) => { if (id === seq.current) { setData(value); setLoading(false); } },
      (err: unknown) => { if (id === seq.current) { setError(err); setLoading(false); } },
    );
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  useEffect(run, [run]);
  return { data, error, loading, reload: run };
}

/** Cursor pagination: keeps a stack of previous cursors so "Previous" works with keyset pages. */
export function useCursor(resetKey: string) {
  const [stack, setStack] = useState<(string | null)[]>([null]);
  useEffect(() => setStack([null]), [resetKey]);
  const cursor = stack[stack.length - 1] ?? null;
  return {
    cursor,
    hasPrev: stack.length > 1,
    next: (c: string | null) => { if (c) setStack((s) => [...s, c]); },
    prev: () => setStack((s) => (s.length > 1 ? s.slice(0, -1) : s)),
  };
}
