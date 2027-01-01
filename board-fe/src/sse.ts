import { useEffect, useRef, useState } from "react";
import { boardV1EventsUrl } from "./api/client";

export interface InvalidateEvent {
  scopes: string[];
  reason: string;
  at: number;
}

export type SseStatus = "connected" | "reconnecting" | "disabled";

export interface SseState {
  status: SseStatus;
  lastEvent: InvalidateEvent | null;
  /** Mỗi lần event khớp scope, số này tăng để screen refetch. */
  revision: number;
}

export function scopeMatches(scopes: string[], scope: string): boolean {
  return scopes.some(
    (item) => item === scope || item.startsWith(`${scope}:`),
  );
}

/**
 * Kết nối SSE cùng origin; khi rớt -> "reconnecting" + polling 15 s.
 * Trả revision tăng mỗi khi event board.invalidate khớp scope truyền vào.
 */
export function useSse(
  enabled: boolean,
  scopes: string[],
  poll?: () => void | Promise<void>,
  pollSeconds = 15,
): SseState {
  const [status, setStatus] = useState<SseStatus>(
    enabled ? "reconnecting" : "disabled",
  );
  const [lastEvent, setLastEvent] = useState<InvalidateEvent | null>(null);
  const [revision, setRevision] = useState(0);
  const scopesRef = useRef(scopes);
  scopesRef.current = scopes;
  const pollRef = useRef(poll);
  pollRef.current = poll;

  useEffect(() => {
    if (!enabled || typeof EventSource === "undefined") {
      setStatus(enabled ? "reconnecting" : "disabled");
      return;
    }
    let source: EventSource | null = null;
    let timer: ReturnType<typeof setInterval> | null = null;
    let closed = false;

    const startPolling = () => {
      if (timer !== null) return;
      timer = setInterval(() => {
        setRevision((value) => value + 1);
        void pollRef.current?.();
      }, pollSeconds * 1000);
    };
    const stopPolling = () => {
      if (timer === null) return;
      clearInterval(timer);
      timer = null;
    };

    const open = () => {
      if (closed) return;
      source = new EventSource(boardV1EventsUrl());
      source.onopen = () => {
        stopPolling();
        setStatus("connected");
      };
      source.addEventListener("board.invalidate", (event) => {
        try {
          const payload = JSON.parse(
            (event as MessageEvent).data,
          ) as InvalidateEvent;
          setLastEvent(payload);
          if (
            payload.scopes.some((scope) =>
              scopesRef.current.some((wanted) =>
                scopeMatches([scope], wanted),
              ),
            )
          ) {
            setRevision((value) => value + 1);
          }
        } catch {
          /* ignore malformed event */
        }
      });
      source.onerror = () => {
        setStatus("reconnecting");
        startPolling();
        source?.close();
        source = null;
        if (!closed) {
          setTimeout(open, 5000);
        }
      };
    };
    open();

    return () => {
      closed = true;
      stopPolling();
      source?.close();
    };
  }, [enabled, pollSeconds]);

  return { status, lastEvent, revision };
}

