import { useCallback, useEffect, useRef, useState } from "react";
import { BoardV1Error, boardClient } from "./client";

export interface ApiState<T> {
  data: T | null;
  error: BoardV1Error | null;
  loading: boolean;
  dbDown: boolean;
  reload: () => void;
}

export function isDbDown(error: BoardV1Error | null): boolean {
  return error !== null && error.status === 503;
}

export function useApi<T>(
  loader: () => Promise<T>,
  deps: unknown[],
): ApiState<T> {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<BoardV1Error | null>(null);
  const [loading, setLoading] = useState(true);
  const [tick, setTick] = useState(0);
  const alive = useRef(true);
  const loaderRef = useRef(loader);
  loaderRef.current = loader;

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    loaderRef
      .current()
      .then((value) => {
        if (cancelled) return;
        setData(value);
        setError(null);
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        if (err instanceof BoardV1Error) {
          setError(err);
        } else {
          setError(
            new BoardV1Error(0, {
              error: {
                code: "network_error",
                message: err instanceof Error ? err.message : String(err),
                details: {},
                request_id: "",
              },
            }),
          );
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, tick]);

  const reload = useCallback(() => setTick((value) => value + 1), []);
  return { data, error, loading, dbDown: isDbDown(error), reload };
}

export function errorMessage(error: BoardV1Error | null): string {
  if (!error) return "";
  return error.body?.error?.message ?? error.message;
}

export function apiClient() {
  return boardClient;
}
