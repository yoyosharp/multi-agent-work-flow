import { useState } from "react";
import { boardClient } from "../api/client";
import type { PendingAreaResponse } from "../api/board-v1-client";
import {
  commandErrorText,
  newIdempotencyKey,
  useCommand,
} from "../api/command";
import { errorMessage, useApi } from "../api/useApi";
import { DbDownPanel } from "../components/DbDownBanner";
import { Modal } from "../components/Modal";
import { Pill } from "../components/Pill";
import { formatEpoch, shortId } from "../format";

type PendingAction = { kind: "promote" | "dismiss"; pendingId: number } | null;

export function PendingScreen({
  revision,
  dbDown,
}: {
  revision: number;
  dbDown: boolean;
}) {
  const pending = useApi<PendingAreaResponse>(
    () => boardClient.getPendingArea(),
    [revision],
  );
  const command = useCommand();
  const [confirm, setConfirm] = useState<PendingAction>(null);
  const [reason, setReason] = useState("");

  if (dbDown || pending.dbDown) {
    return (
      <section className="screen">
        <h1>Pending area</h1>
        <DbDownPanel message={errorMessage(pending.error) || "503 db_unavailable"} />
      </section>
    );
  }
  const items = pending.data?.items ?? [];

  const decide = async () => {
    if (!confirm) return;
    const { kind, pendingId } = confirm;
    const result = await command.run(() =>
      kind === "promote"
        ? boardClient.promotePendingItem(
            pendingId,
            {},
            { idempotencyKey: newIdempotencyKey("promote") },
          )
        : boardClient.dismissPendingItem(
            pendingId,
            { reason: reason.trim() || undefined },
            { idempotencyKey: newIdempotencyKey("dismiss") },
          ),
    );
    if (result) {
      setConfirm(null);
      setReason("");
      pending.reload();
    }
  };

  return (
    <section className="screen">
      <header className="screen-head">
        <h1>Pending area</h1>
        <span className="muted small">{items.length} items</span>
      </header>
      {command.error ? (
        <p className="banner banner-warn" role="alert">
          {commandErrorText(command.error)}
        </p>
      ) : null}
      {items.length === 0 ? (
        <p className="muted">No pending items.</p>
      ) : (
        <table className="table">
          <thead>
            <tr>
              <th>ID</th>
              <th>State</th>
              <th>Source</th>
              <th>Project</th>
              <th>Body</th>
              <th>Updated</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            {items.map((item) => {
              const open = item.state === "PENDING" || item.state === "HELD";
              return (
                <tr key={item.pending_id}>
                  <td>{item.pending_id}</td>
                  <td><Pill label={item.state} /></td>
                  <td>{item.source ?? "—"}</td>
                  <td>{item.project_id ?? "—"}</td>
                  <td>{shortId(item.body, 120)}</td>
                  <td className="cell-nowrap" title={formatEpoch(item.updated_at)}>
                    {formatEpoch(item.updated_at)}
                  </td>
                  <td>
                    <button
                      type="button"
                      className="btn btn-primary"
                      disabled={!open || command.pending}
                      onClick={() =>
                        setConfirm({ kind: "promote", pendingId: item.pending_id })
                      }
                    >
                      Promote
                    </button>{" "}
                    <button
                      type="button"
                      className="btn"
                      disabled={!open || command.pending}
                      onClick={() =>
                        setConfirm({ kind: "dismiss", pendingId: item.pending_id })
                      }
                    >
                      Dismiss
                    </button>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
      {confirm ? (
        <Modal
          title={
            confirm.kind === "promote"
              ? `Promote pending #${confirm.pendingId}`
              : `Dismiss pending #${confirm.pendingId}`
          }
          onClose={() => setConfirm(null)}
        >
          <div className="stack">
            {confirm.kind === "promote" ? (
              <p>
                Promote pending #{confirm.pendingId} into an intake task in its
                project? Explicit human action — nothing auto-promotes.
              </p>
            ) : (
              <>
                <p>
                  Dismiss pending #{confirm.pendingId}? It leaves the open pool
                  (terminal DISMISSED).
                </p>
                <label>
                  Reason (optional){" "}
                  <input
                    aria-label="Dismiss reason"
                    type="text"
                    value={reason}
                    onChange={(event) => setReason(event.target.value)}
                  />
                </label>
              </>
            )}
            <div className="cmd-row">
              <button
                type="button"
                className="btn btn-primary"
                disabled={command.pending}
                onClick={decide}
              >
                {confirm.kind === "promote" ? "Confirm promote" : "Confirm dismiss"}
              </button>
              <button
                type="button"
                className="btn"
                onClick={() => setConfirm(null)}
              >
                Cancel
              </button>
            </div>
          </div>
        </Modal>
      ) : null}
    </section>
  );
}
