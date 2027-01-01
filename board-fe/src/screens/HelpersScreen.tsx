import { boardClient } from "../api/client";
import type { HelpersResponse } from "../api/board-v1-client";
import { errorMessage, useApi } from "../api/useApi";
import { DbDownPanel } from "../components/DbDownBanner";
import { Pill } from "../components/Pill";

export function HelpersScreen({
  revision,
  dbDown,
}: {
  revision: number;
  dbDown: boolean;
}) {
  const helpers = useApi<HelpersResponse>(
    () => boardClient.getHelpers(),
    [revision],
  );
  if (dbDown || helpers.dbDown) {
    return (
      <section className="screen">
        <h1>Helpers</h1>
        <DbDownPanel message={errorMessage(helpers.error) || "503 db_unavailable"} />
      </section>
    );
  }
  const bindings = helpers.data?.bindings ?? [];
  return (
    <section className="screen">
      <header className="screen-head">
        <h1>Helpers</h1>
        <span className="muted small">
          node {helpers.data?.node_id ?? "—"} · {bindings.length} bindings
        </span>
      </header>
      {bindings.length === 0 ? (
        <p className="muted">No helper bindings on this node.</p>
      ) : (
        <table className="table">
          <thead>
            <tr>
              <th>Agent</th>
              <th>PID</th>
              <th>Harness</th>
              <th>Project</th>
              <th>Role</th>
              <th>Health</th>
            </tr>
          </thead>
          <tbody>
            {bindings.map((binding) => (
              <tr key={`${binding.agent_id ?? binding.pid}`}>
                <td>{binding.agent_id ?? "—"}</td>
                <td>{binding.pid ?? "—"}</td>
                <td>{binding.harness ?? "—"}</td>
                <td>{binding.project_id ?? "—"}</td>
                <td>{binding.role}</td>
                <td>
                  <Pill
                    label={binding.live ? "live" : "stale"}
                    kind={binding.live ? "pill pill-ok" : "pill pill-muted"}
                  />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}