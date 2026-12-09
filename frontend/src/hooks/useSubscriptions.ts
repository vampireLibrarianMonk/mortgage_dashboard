import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, listSubscriptions, subscriptionSummary } from "../api";
import type { SubSummary, Subscription } from "../types";

/** Turn any thrown value into a message that is safe and useful to show. */
export function describeError(e: unknown): string {
  if (e instanceof ApiError) {
    if (e.status === 0) return "Could not reach the server. Nothing was saved.";
    if (e.status === 409) {
      return `${e.detail || "This record changed elsewhere."} Reload and retry.`;
    }
    if (e.status === 503) return "Subscription storage is unavailable. Nothing was saved.";
    if (e.status === 403) return "The server rejected the request origin. Nothing was saved.";
    return e.detail || `Request failed (${e.status}). Nothing was saved.`;
  }
  return e instanceof Error ? e.message : "Unexpected error.";
}

export interface UseSubscriptions {
  subs: Subscription[];
  summary: SubSummary | null;
  loading: boolean;
  /** Error from the last load or mutation; null when the last action succeeded. */
  error: string | null;
  /** Success message for the last mutation; never set when it failed. */
  notice: string | null;
  reload: () => Promise<void>;
  /** Run a mutation. Resolves true only if it succeeded; failures set `error` and leave `notice` empty. */
  mutate: <T>(action: () => Promise<T>, successMessage: string) => Promise<boolean>;
  setError: (message: string | null) => void;
  /** Bumps after each successful mutation so detail panels can refetch. */
  revision: number;
}

export function useSubscriptions(): UseSubscriptions {
  const [subs, setSubs] = useState<Subscription[]>([]);
  const [summary, setSummary] = useState<SubSummary | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [revision, setRevision] = useState(0);
  const seq = useRef(0);

  const load = useCallback(async (): Promise<string | null> => {
    const mine = ++seq.current;
    try {
      const [list, sum] = await Promise.all([listSubscriptions(), subscriptionSummary()]);
      if (mine !== seq.current) return null;
      setSubs(list);
      setSummary(sum);
      return null;
    } catch (e) {
      return mine === seq.current ? describeError(e) : null;
    }
  }, []);

  const reload = useCallback(async () => {
    setLoading(true);
    setNotice(null);
    const err = await load();
    setError(err);
    setLoading(false);
  }, [load]);

  // Initial load. Kept separate from `load` so no state is set synchronously in the effect body.
  useEffect(() => {
    let live = true;
    Promise.all([listSubscriptions(), subscriptionSummary()])
      .then(([list, sum]) => {
        if (!live) return;
        setSubs(list);
        setSummary(sum);
        setError(null);
        setLoading(false);
      })
      .catch((e) => {
        if (!live) return;
        setError(describeError(e));
        setLoading(false);
      });
    return () => {
      live = false;
    };
  }, []);

  const mutate = useCallback(
    async <T,>(action: () => Promise<T>, successMessage: string): Promise<boolean> => {
      setNotice(null);
      setError(null);
      try {
        await action();
      } catch (e) {
        setError(describeError(e));
        return false;
      }
      const err = await load();
      setRevision((r) => r + 1);
      if (err) {
        setError(`Saved, but the list could not be refreshed: ${err}`);
      } else {
        setNotice(successMessage);
      }
      return true;
    },
    [load],
  );

  return { subs, summary, loading, error, notice, reload, mutate, setError, revision };
}
