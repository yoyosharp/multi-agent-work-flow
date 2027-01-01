import { boardClient } from "../api/client";
import type { PendingAreaResponse } from "../api/board-v1-client";
import { errorMessage, useApi } from "../api/useApi";
import { DbDownPanel } from "../components/DbDownBanner";
import { Pill } from "../components/Pill";
import { formatEpoch, shortId } from "../format";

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
  if (dbDown || pending.dbDown) {
    return (
      <section className="screen">
        <h1>Pending area</h1>
        <DbDownPanel message={errorMessage(pending.error) || "503 db_unavailable"} />
      </section>
    );
  }
  const items = pending.data?.items ?? [];
  return (
    <section className="screen">
      <header className="screen-head">
        <h1>Pending area</h1>
        <span className="muted small">{items.length} items</span>
      </header>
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
            </tr>
          </thead>
          <tbody>
            {items.map((item) => (
              <tr key={item.pending_id}>
                <td>{item.pending_id}</td>
                <td><Pill label={item.state} /></td>
                <td>{item.source ?? "—"}</td>
                <td>{item.project_id ?? "—"}</td>
                <td>{shortId(item.body, 120)}</td>
                <td className="cell-nowrap" title={formatEpoch(item.updated_at)}>
                  {formatEpoch(item.updated_at)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}