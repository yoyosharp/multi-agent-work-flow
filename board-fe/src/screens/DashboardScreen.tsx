import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { boardClient } from "../api/client";
import {
  commandErrorText,
  newIdempotencyKey,
  useCommand,
} from "../api/command";
import type {
  BootstrapResponse,
  ControlSummaryResponse,
  DashboardResponse,
  GatesResponse,
  LedgerResponse,
  StatusResponse,
  SummaryResponse,
} from "../api/board-v1-client";
import { useApi, errorMessage } from "../api/useApi";
import { DbDownPanel } from "../components/DbDownBanner";
import { CountPill, Pill } from "../components/Pill";
import { formatEpoch, formatRelative, shortId } from "../format";

function asNumber(value: unknown): number {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : 0;
}

function formatCount(value: unknown): string {
  const n = asNumber(value);
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}k`;
  return String(n);
}

function formatDay(epoch: unknown): string {
  const n = asNumber(epoch);
  if (!n) return "—";
  return new Date(n * 1000).toISOString().slice(0, 10);
}

function formatTokens(row: Record<string, unknown>): string {
  const fresh = asNumber(row.fresh);
  const cacheRead = asNumber(row.cache_read);
  const cacheCreate = asNumber(row.cache_creation);
  const output = asNumber(row.output_tokens);
  return `fresh ${formatCount(fresh)} · cache-read ${formatCount(cacheRead)} · cache-create ${formatCount(cacheCreate)} · output ${formatCount(output)}`;
}

export function DashboardScreen({
  bootstrap,
  revision,
  dbDown,
}: {
  bootstrap: BootstrapResponse | null;
  revision: number;
  dbDown: boolean;
}) {
  const dashboard = useApi<DashboardResponse>(
    () => boardClient.getDashboard(),
    [revision],
  );
  const summary = useApi<SummaryResponse>(
    () => boardClient.getSummary(),
    [revision],
  );
  const gates = useApi<GatesResponse>(
    () => boardClient.getPendingGates(),
    [revision],
  );
  const ledger = useApi<LedgerResponse>(
    () => boardClient.getLedger({ limit: 20 }),
    [revision],
  );
  const control = useApi<ControlSummaryResponse>(
    () => boardClient.getControlSummary(),
    [revision],
  );
  const status = useApi<StatusResponse>(
    () => boardClient.getStatus(),
    [revision],
  );
  const [now, setNow] = useState(() => Math.floor(Date.now() / 1000));
  useEffect(() => {
    const timer = setInterval(() => setNow(Math.floor(Date.now() / 1000)), 5000);
    return () => clearInterval(timer);
  }, []);
  const nodeCommand = useCommand();
  const [confirmPause, setConfirmPause] = useState(false);

  const toggleNodePause = async (paused: boolean) => {
    const result = await nodeCommand.run(() =>
      paused
        ? boardClient.pauseNode({}, { idempotencyKey: newIdempotencyKey("node-pause") })
        : boardClient.resumeNode({}, { idempotencyKey: newIdempotencyKey("node-resume") }),
    );
    if (result) {
      setConfirmPause(false);
      dashboard.reload();
    }
  };

  const down = dbDown || dashboard.dbDown || summary.dbDown || status.dbDown;
  if (down) {
    return (
      <section className="screen">
        <h1>Dashboard</h1>
        <DbDownPanel
          message={
            errorMessage(dashboard.error) ||
            errorMessage(summary.error) ||
            errorMessage(status.error) ||
            "503 db_unavailable"
          }
        />
      </section>
    );
  }

  const strip = dashboard.data?.strip;
  const pause = dashboard.data?.node_pause;
  const sum = summary.data;
  const gateList = gates.data?.gates ?? [];
  const statusData = status.data;

  return (
    <section className="screen">
      <header className="screen-head">
        <h1>Dashboard</h1>
        {bootstrap ? (
          <span className="muted small">
            node {shortId(bootstrap.node.node_id ?? "—", 18)} · v
            {bootstrap.versions.app}
            {bootstrap.versions.mismatch ? " (db mismatch)" : ""}
          </span>
        ) : null}
      </header>

      <div className="kpi-strip">
        <div className="kpi">
          <span className="kpi-label">Total tasks</span>
          <span className="kpi-value">{sum?.total ?? "—"}</span>
        </div>
        <div className="kpi">
          <span className="kpi-label">Delivered</span>
          <span className="kpi-value">
            {sum ? `${sum.delivered} (${sum.delivered_pct}%)` : "—"}
          </span>
        </div>
        <div className="kpi">
          <span className="kpi-label">Pending gates</span>
          <span className="kpi-value">{strip?.pending_gates ?? "—"}</span>
        </div>
        <div className="kpi">
          <span className="kpi-label">Needs review</span>
          <span className="kpi-value">{strip?.needs_review ?? "—"}</span>
        </div>
        <div className="kpi">
          <span className="kpi-label">Living workers</span>
          <span className="kpi-value">{strip?.living_workers ?? "—"}</span>
        </div>
        <div className="kpi">
          <span className="kpi-label">On stale</span>
          <span className="kpi-value">{sum?.on_stale ?? "—"}</span>
        </div>
      </div>

      <div className="grid-2">
        <article className="card">
          <h2>Node pause</h2>
          {pause ? (
            <div className="card-body">
              <p>
                <Pill
                  label={pause.paused ? "PAUSED" : "READY"}
                  kind={pause.paused ? "pill pill-warn" : "pill pill-ok"}
                />{" "}
                <span className="muted">{pause.mode}</span>
              </p>
              {pause.unavailable_reason ? (
                <p className="muted">{pause.unavailable_reason}</p>
              ) : null}
              <p className="muted small">
                working {(pause.counts?.working ?? 0)} · held {(pause.counts?.held ?? 0)} ·
                stale {(pause.counts?.stale ?? 0)}
              </p>
              {pause.paused_at ? (
                <p className="muted small">
                  paused {formatEpoch(pause.paused_at)} by{" "}
                  {pause.paused_by ?? "—"}
                </p>
              ) : null}
              <div className="cmd-row">
                {pause.paused ? (
                  <button
                    type="button"
                    className="btn btn-primary"
                    disabled={nodeCommand.pending}
                    onClick={() => toggleNodePause(false)}
                  >
                    {nodeCommand.pending ? "Resuming…" : "Resume node"}
                  </button>
                ) : (
                  <button
                    type="button"
                    className="btn"
                    disabled={nodeCommand.pending}
                    onClick={() => setConfirmPause(true)}
                  >
                    Pause node…
                  </button>
                )}
              </div>
              {nodeCommand.error ? (
                <p className="banner banner-warn" role="alert">
                  {commandErrorText(nodeCommand.error)}
                </p>
              ) : null}
              {confirmPause ? (
                <div className="dialog" role="dialog" aria-modal="true" aria-label="Pause node">
                  <p>
                    Pause this node? New work stops on this node; human board
                    actions stay allowed. Held agents keep their state until
                    resume.
                  </p>
                  <div className="cmd-row">
                    <button
                      type="button"
                      className="btn btn-primary"
                      disabled={nodeCommand.pending}
                      onClick={() => toggleNodePause(true)}
                    >
                      Confirm pause
                    </button>
                    <button
                      type="button"
                      className="btn"
                      onClick={() => setConfirmPause(false)}
                    >
                      Cancel
                    </button>
                  </div>
                </div>
              ) : null}
            </div>
          ) : (
            <p className="muted">—</p>
          )}
        </article>

        <article className="card">
          <h2>Pending gates</h2>
          <div className="card-body">
            {gateList.length === 0 ? (
              <p className="muted">No pending gates.</p>
            ) : (
              <ul className="list">
                {gateList.slice(0, 8).map((gate) => (
                  <li key={gate.decision_id} className="list-row">
                    <Link to={`/tasks/${encodeURIComponent(gate.task_id)}`}>
                      {shortId(gate.task_id, 40)}
                    </Link>{" "}
                    <Pill label={gate.gate} />{" "}
                    <span className="muted small">
                      {gate.verdict ?? "—"} · {gate.decided_by ?? "—"}
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </article>
      </div>

      <div className="grid-2">
        <article className="card">
          <h2>Summary by status</h2>
          <div className="card-body">
            {sum ? (
              <div className="pill-row">
                {Object.entries(sum.by_status ?? {}).map(([key, value]) => (
                  <CountPill key={key} label={key} count={value} />
                ))}
              </div>
            ) : (
              <p className="muted">—</p>
            )}
          </div>
        </article>

        <article className="card">
          <h2>Status</h2>
          <div className="card-body">
            {statusData ? (
              <div className="stack">
                <p>
                  db reachable:{" "}
                  <Pill
                    label={statusData.db_reachable ? "yes" : "no"}
                    kind={statusData.db_reachable ? "pill pill-ok" : "pill pill-warn"}
                  />{" "}
                  · app {statusData.versions.app} · db{" "}
                  {statusData.versions.db ?? "—"}
                </p>
                <p className="muted small">
                  pending notices {(statusData.queue?.pending_notices ?? 0)} · held
                  decisions {(statusData.queue?.held_decisions ?? 0)} · held inbox{" "}
                  {(statusData.queue?.held_inbox ?? 0)}
                </p>
                {(statusData.paused_nodes?.length ?? 0) > 0 ? (
                  <p className="muted small">
                    paused nodes:{" "}
                    {(statusData.paused_nodes ?? []).map((node) => node.node_id)
                      .join(", ")}
                  </p>
                ) : null}
              </div>
            ) : (
              <p className="muted">—</p>
            )}
          </div>
        </article>
      </div>

      <div className="grid-2">
        <article className="card">
          <h2>Ledger</h2>
          <div className="card-body">
            {ledger.data ? (
              (ledger.data.rows?.length ?? 0) === 0 ? (
                <p className="muted">No ledger rows.</p>
              ) : (
                <table className="table">
                  <thead>
                    <tr>
                      <th>Task</th>
                      <th>Slot</th>
                      <th>Resolution</th>
                      <th>By</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(ledger.data.rows ?? []).slice(0, 10).map((row) => (
                      <tr key={row.resolution_id ?? Math.random()}>
                        <td>{shortId(row.task_id, 30)}</td>
                        <td>
                          {row.slot_type}:{row.slot_ref}
                        </td>
                        <td>{shortId(row.resolution ?? "—", 48)}</td>
                        <td>{row.resolved_by ?? "—"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )
            ) : (
              <p className="muted">—</p>
            )}
          </div>
        </article>

        <article className="card">
          <h2>Control summary</h2>
          <div className="card-body">
            {control.data ? (
              (control.data.entries?.length ?? 0) === 0 ? (
                <p className="muted">No control entries.</p>
              ) : (
                <ul className="list">
                  {(control.data.entries ?? []).slice(0, 8).map((entry) => (
                    <li key={entry.task_id} className="list-row">
                      <Link to={`/tasks/${encodeURIComponent(entry.task_id)}`}>
                        {shortId(entry.task_id, 40)}
                      </Link>{" "}
                      <Pill label={entry.status} />{" "}
                      <span className="muted small">
                        {entry.next_action || entry.acceptance_outcome || "—"}
                      </span>
                    </li>
                  ))}
                </ul>
              )
            ) : (
              <p className="muted">—</p>
            )}
          </div>
        </article>
      </div>

      <article className="card">
        <h2>Project health</h2>
        <div className="card-body">
          {(sum?.projects?.length ?? 0) === 0 ? (
            <p className="muted">No projects.</p>
          ) : (
            <table className="table">
              <thead>
                <tr>
                  <th>Project</th>
                  <th>Total</th>
                  <th>Delivered</th>
                  <th>Stale</th>
                  <th>Gates</th>
                  <th>Progress</th>
                </tr>
              </thead>
              <tbody>
                {(sum?.projects ?? []).map((row) => {
                  const projectId = String(row.project_id ?? "—");
                  const total = asNumber(row.total);
                  const delivered = asNumber(row.delivered);
                  const pct = total > 0 ? Math.round((delivered / total) * 100) : 0;
                  return (
                    <tr key={projectId}>
                      <td>
                        <Link to={`/tasks?project_id=${encodeURIComponent(projectId)}`}>
                          {projectId}
                        </Link>
                      </td>
                      <td>{total}</td>
                      <td>{delivered}</td>
                      <td>{asNumber(row.stale)}</td>
                      <td>{asNumber(row.gates)}</td>
                      <td>
                        <span className="progress" aria-label={`${projectId} progress ${pct}%`}>
                          <span className="progress-bar" style={{ width: `${pct}%` }} />
                        </span>{" "}
                        <span className="muted small">
                          {pct}% ({delivered}/{total})
                        </span>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </div>
      </article>

      <div className="grid-2">
        <article className="card">
          <h2>Weekly trend</h2>
          <div className="card-body">
            {(sum?.trend?.length ?? 0) === 0 ? (
              <p className="muted">No trend data.</p>
            ) : (
              <table className="table">
                <thead>
                  <tr>
                    <th>Week of</th>
                    <th>Created</th>
                    <th>Delivered</th>
                  </tr>
                </thead>
                <tbody>
                  {(sum?.trend ?? []).slice(-8).map((row) => (
                    <tr key={String(row.week_start)}>
                      <td className="cell-nowrap">{formatDay(row.week_start)}</td>
                      <td>{asNumber(row.created)}</td>
                      <td>{asNumber(row.delivered)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </article>

        <article className="card">
          <h2>Token usage</h2>
          <div className="card-body">
            {(sum?.token_days?.length ?? 0) === 0 ? (
              <p className="muted">No token usage recorded.</p>
            ) : (
              <table className="table">
                <thead>
                  <tr>
                    <th>Day</th>
                    <th>Calls</th>
                    <th>Tokens</th>
                  </tr>
                </thead>
                <tbody>
                  {(sum?.token_days ?? []).slice(-8).map((row) => (
                    <tr key={String(row.day_epoch)}>
                      <td className="cell-nowrap">{formatDay(row.day_epoch)}</td>
                      <td>{asNumber(row.calls)}</td>
                      <td className="small">{formatTokens(row)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </article>
      </div>

      <div className="grid-2">
        <article className="card">
          <h2>Agents by role</h2>
          <div className="card-body">
            {(statusData?.agents_by_role?.length ?? 0) === 0 ? (
              <p className="muted">No agents.</p>
            ) : (
              <div className="pill-row">
                {(statusData?.agents_by_role ?? []).map((row) => (
                  <CountPill
                    key={String(row.role)}
                    label={String(row.role ?? "—")}
                    count={asNumber(row.n)}
                  />
                ))}
              </div>
            )}
          </div>
        </article>

        <article className="card">
          <h2>Tasks by status</h2>
          <div className="card-body">
            {(statusData?.by_status?.length ?? 0) === 0 ? (
              <p className="muted">No tasks.</p>
            ) : (
              <div className="pill-row">
                {(statusData?.by_status ?? []).map((row) => (
                  <CountPill
                    key={String(row.status)}
                    label={String(row.status ?? "—")}
                    count={asNumber(row.n)}
                  />
                ))}
              </div>
            )}
          </div>
        </article>
      </div>

      <article className="card">
        <h2>Living workers</h2>
        <div className="card-body">
          {(dashboard.data?.living_workers ?? []).length === 0 ? (
            <p className="muted">No living workers.</p>
          ) : (
            <table className="table">
              <thead>
                <tr>
                  <th>Agent</th>
                  <th>Task</th>
                  <th>Role</th>
                  <th>Last heartbeat</th>
                </tr>
              </thead>
              <tbody>
                {(dashboard.data?.living_workers ?? []).map((worker) => (
                  <tr key={worker.agent_id}>
                    <td>{shortId(worker.agent_id, 26)}</td>
                    <td>{shortId(worker.task_id, 40)}</td>
                    <td>{worker.role}</td>
                    <td title={formatEpoch(worker.last_heartbeat)}>
                      {formatRelative(worker.last_heartbeat, now)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </article>
    </section>
  );
}
