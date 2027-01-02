import { useCallback, useEffect, useRef, useState } from "react";
import { BoardV1Error, boardClient } from "../api/client";

let sequence = 0;

/** One Idempotency-Key per Submit intent; reuse it on retry. */
export function newIdempotencyKey(prefix = "intent"): string {
  sequence += 1;
  const random =
    typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
      ? crypto.randomUUID()
      : `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
  return `${prefix}-${sequence}-${random}`;
}

export interface IntentKey {
  /** Key cho một ý định xác nhận: sinh ở lần gửi đầu, tái dùng khi thử lại. */
  current: (prefix: string) => string;
  /** Xoá key khi ý định xong (thành công) hoặc khi đóng hộp thoại. */
  clear: () => void;
}

/**
 * Một Idempotency-Key cho mỗi lần xác nhận: sinh khi mở hộp thoại xác nhận
 * và giữ nguyên khi người dùng thử lại sau lỗi; xoá khi thành công / đóng.
 */
export function useIdempotencyKey(): IntentKey {
  const ref = useRef<string | null>(null);
  const current = useCallback((prefix: string) => {
    if (ref.current === null) {
      ref.current = newIdempotencyKey(prefix);
    }
    return ref.current;
  }, []);
  const clear = useCallback(() => {
    ref.current = null;
  }, []);
  return { current, clear };
}

export interface CommandOutcome<T> {
  value: T | null;
  error: BoardV1Error | null;
}

export interface CommandState {
  pending: boolean;
  error: BoardV1Error | null;
  /** Run a command; resolves to its result, or null when it failed. */
  run: <T>(action: () => Promise<T>) => Promise<T | null>;
  /** Like run, but also returns the failure so callers can branch on it
   *  without reading stale React state from the same render closure. */
  runResult: <T>(action: () => Promise<T>) => Promise<CommandOutcome<T>>;
  clearError: () => void;
}

/**
 * Shared state for one command surface (slots, gates, task actions...).
 * Tracks pending state + the last BoardV1Error so callers can show a
 * banner or a stale-slot diff without each button reinventing it.
 */
export function useCommand(): CommandState {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<BoardV1Error | null>(null);

  useEffect(() => {
    // A 503 from a command is a DB-down signal: let the shell banner react.
    if (error && error.status === 503) {
      window.dispatchEvent(new CustomEvent("board:db-down", { detail: error }));
    }
  }, [error]);

  const runResult = useCallback(
    async <T,>(action: () => Promise<T>): Promise<CommandOutcome<T>> => {
      setPending(true);
      setError(null);
      try {
        return { value: await action(), error: null };
      } catch (err: unknown) {
        const failure =
          err instanceof BoardV1Error
            ? err
            : new BoardV1Error(0, {
                error: {
                  code: "network_error",
                  message: err instanceof Error ? err.message : String(err),
                  details: {},
                  request_id: "",
                },
              });
        setError(failure);
        return { value: null, error: failure };
      } finally {
        setPending(false);
      }
    },
    [],
  );

  const run = useCallback(
    async <T,>(action: () => Promise<T>): Promise<T | null> => {
      const outcome = await runResult(action);
      return outcome.value;
    },
    [runResult],
  );

  const clearError = useCallback(() => setError(null), []);

  return { pending, error, run, runResult, clearError };
}

export function commandErrorText(error: BoardV1Error | null): string {
  if (!error) return "";
  return error.body?.error?.message ?? error.message;
}

export function errorCode(error: BoardV1Error | null): string {
  return error?.body?.error?.code ?? "";
}

/** The stale-slot diff details the BFF sends on 409 stale_slot. */
export interface StaleSlotDetail {
  slot_ref?: string;
  current_value?: string;
  updated_at?: number;
}

export function staleDetail(error: BoardV1Error | null): StaleSlotDetail | null {
  if (!error || error.status !== 409) return null;
  if (errorCode(error) !== "stale_slot") return null;
  return (error.body?.error?.details ?? {}) as StaleSlotDetail;
}

export function commandClient() {
  return boardClient;
}
