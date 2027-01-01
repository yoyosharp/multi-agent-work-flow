import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { boardClient } from "../api/client";
import {
  GateFormPanel,
  HeldDecisionRelease,
  SlotsPanel,
  TaskActionBar,
} from "./TaskCommands";
import type {
  Artifact,
  ArtifactContentResponse,
  Phase,
  TaskDetailResponse,
  TraceResponse,
} from "../api/board-v1-client";
import { errorMessage, useApi } from "../api/useApi";
import { DbDownPanel } from "../components/DbDownBanner";
import { MarkdownView } from "../components/MarkdownView";
import { Modal } from "../components/Modal";
import { Pill } from "../components/Pill";
import { formatEpoch, shortId } from "../format";

function goalSummary(goal: string): string {
  const line = goal
    .split(/\r?\n/)
    .map((part) => part.trim())
    .find((part) => part && !part.startsWith("#"));
  return line ? (line.length > 320 ? `${line.slice(0, 319)}…` : line) : goal.slice(0, 320);
}

export function TaskDetailScreen({
  revision,
  dbDown,
}: {
  revision: number;
  dbDown: boolean;
}) {
  const { taskId = "" } = useParams();
  const detail = useApi<TaskDetailResponse>(
    () => boardClient.getTask(taskId),
    [revision, taskId],
  );
  const [expandedGoal, setExpandedGoal] = useState(false);
  const [activePhase, setActivePhase] = useState<Phase | null>(null);
  const [artifactOpen, setArtifactOpen] = useState<Artifact | null>(null);
  const [artifactContent, setArtifactContent] =
    useState<ArtifactContentResponse | null>(null);
  const [artifactError, setArtifactError] = useState("");
  const [trace, setTrace] = useState<TraceResponse | null>(null);
  const [traceLoading, setTraceLoading] = useState(false);

  if (dbDown || detail.dbDown) {
    return (
      <section className="screen">
        <h1>Task</h1>
        <DbDownPanel message={errorMessage(detail.error) || "503 db_unavailable"} />
      </section>
    );
  }
  if (detail.loading && !detail.data) {
    return <section className="screen">Loading…</section>;
  }
  if (detail.error || !detail.data) {
    return (
      <section className="screen">
        <h1>Task</h1>
        <p className="banner banner-warn">{errorMessage(detail.error)}</p>
      </section>
    );
  }

  const data = detail.data;
  const task = data.task as Record<string, unknown>;
  const goal = String(task.goal ?? "");
  const taskStatus = String(task.status ?? "");
  const readOnly = taskStatus === "CANCEL" || taskStatus === "DELIVERED";
  const readOnlyReason =
    taskStatus === "CANCEL"
      ? "Task is CANCEL (terminal) — read-only."
      : taskStatus === "DELIVERED"
        ? "Task is DELIVERED (terminal) — read-only."
        : "";
  const phaseSequence = data.phase_sequence;
  const phases = data.phases ?? [];
  const slots = data.slots ?? [];
  const decisions = data.decisions ?? [];
  const reviews = data.reviews ?? [];

  const openArtifact = (artifact: Artifact) => {
    setArtifactOpen(artifact);
    setArtifactContent(null);
    setArtifactError("");
    boardClient
      .getArtifactContent(data.task_id, artifact.artifact_id)
      .then(setArtifactContent)
      .catch((err: unknown) => {
        setArtifactError(err instanceof Error ? err.message : String(err));
      });
  };

  const loadTrace = () => {
    setTraceLoading(true);
    boardClient
      .getTaskTrace(data.task_id, { limit: 50 })
      .then(setTrace)
      .catch(() => setTrace(null))
      .finally(() => setTraceLoading(false));
  };

  return (
    <section className="screen">
      <header className="screen-head">
        <div>
          <div className="crumb">
            <Link to="/tasks">Tasks</Link> / {shortId(data.task_id, 60)}
          </div>
          <h1>{data.task_id}</h1>
        </div>
        <div className="head-meta">
          <Pill label={String(task.status ?? "")} />
          <span className="muted small">
            {String(task.project_id ?? "")} · {String(task.phase ?? "")}
          </span>
        </div>
      </header>

      {String(task.status ?? "") === "CANCEL" ? (
        <p className="banner banner-warn" role="status">
          Task is CANCEL (terminal) — the board is read-only for this task.
        </p>
      ) : null}

      <article className="card goal-card">
        <h2>Goal</h2>
        <div className="card-body">
          <p className="goal-summary">
            {expandedGoal ? goal : goalSummary(goal)}
          </p>
          {goal.length > 320 ? (
            <button
              type="button"
              className="btn"
              onClick={() => setExpandedGoal((value) => !value)}
            >
              {expandedGoal ? "Collapse" : "Show full charter"}
            </button>
          ) : null}
        </div>
      </article>

      {phaseSequence ? (
        <article className="card">
          <h2>Phase sequence</h2>
          <div className="card-body">
            <div className="stepper">
              {(phaseSequence.entries ?? []).map((entry, index) => {
                const item = entry as Record<string, unknown>;
                const isCurrent = index === phaseSequence.current_index;
                return (
                  <div
                    key={`${String(item.phase)}-${index}`}
                    className={isCurrent ? "step step-current" : "step"}
                    title={`actor: ${String(item.actor ?? "—")}`}
                  >
                    <span className="step-name">{String(item.phase ?? "")}</span>
                    <span className="muted small">
                      {String(item.actor ?? item.actor_role ?? "—")}
                    </span>
                  </div>
                );
              })}
            </div>
          </div>
        </article>
      ) : null}

      <article className="card">
        <h2>Phases ({phases.length})</h2>
        <div className="card-body">
          <div className="phase-grid">
            {phases.map((phase) => (
              <button
                key={`${phase.phase}-${phase.index}`}
                type="button"
                className={
                  phase.index === (phaseSequence?.current_index ?? -1)
                    ? "phase-card phase-card-current"
                    : "phase-card"
                }
                onClick={() => setActivePhase(phase)}
              >
                <div className="phase-card-head">
                  <span className="phase-name">{phase.phase}</span>
                  <span className="muted small">{phase.mark}</span>
                </div>
                <div className="phase-card-body">
                  <Pill label={phase.state} />
                  <span className="muted small">
                    done {phase.done_count} · to fill {phase.to_fill}
                  </span>
                </div>
              </button>
            ))}
          </div>
        </div>
      </article>

      <TaskActionBar
        detail={data}
        readOnlyReason={readOnlyReason}
        onDone={() => detail.reload()}
      />

      <GateFormPanel
        detail={data}
        readOnly={readOnly}
        readOnlyReason={readOnlyReason}
        onDone={() => detail.reload()}
      />

      <SlotsPanel
        detail={data}
        readOnly={readOnly}
        readOnlyReason={readOnlyReason}
        onDone={() => detail.reload()}
      />

      <article className="card">
        <h2>Slots ({slots.length})</h2>
        <div className="card-body">
          {slots.length === 0 ? (
            <p className="muted">No slots.</p>
          ) : (
            <table className="table">
              <thead>
                <tr>
                  <th>Slot</th>
                  <th>Phase</th>
                  <th>Status</th>
                  <th>Author</th>
                  <th>Filled by</th>
                  <th>Attempts</th>
                </tr>
              </thead>
              <tbody>
                {slots.map((slot) => (
                  <tr key={`${slot.slot_type}-${slot.slot_ref}-${slot.slot_id}`}>
                    <td>
                      {slot.slot_type}:{slot.slot_ref} — {slot.label}
                    </td>
                    <td>{slot.phase ?? "—"}</td>
                    <td>
                      <Pill label={slot.status} />
                    </td>
                    <td>{slot.author ?? "—"}</td>
                    <td>{slot.filled_by ?? "—"}</td>
                    <td>{slot.attempts}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </article>

      <div className="grid-2">
        <article className="card">
          <h2>Artifacts ({(data.artifacts?.length ?? 0)})</h2>
          <div className="card-body">
            {(data.artifacts?.length ?? 0) === 0 ? (
              <p className="muted">No artifacts.</p>
            ) : (
              <ul className="list">
                {(data.artifacts ?? []).map((artifact) => (
                  <li key={artifact.artifact_id} className="list-row">
                    <button
                      type="button"
                      className="link-btn"
                      onClick={() => openArtifact(artifact)}
                    >
                      {artifact.name}
                    </button>{" "}
                    <span className="muted small">
                      {artifact.kind} · {artifact.phase ?? "—"} ·{" "}
                      {artifact.size_chars ?? "—"} chars
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </article>

        <article className="card">
          <h2>Decisions &amp; reviews</h2>
          <div className="card-body">
            <ul className="list">
              {decisions.map((decision) => (
                <li key={decision.decision_id} className="list-row">
                  <Pill label={decision.gate} />{" "}
                  <span className="muted small">
                    {decision.verdict ?? "—"} by {decision.decided_by ?? "—"} ·{" "}
                    {decision.status ?? "—"}
                  </span>
                  {String(decision.status ?? "") === "HELD" && !readOnly ? (
                    <>
                      {" "}
                      <HeldDecisionRelease
                        decision={decision}
                        onDone={() => detail.reload()}
                      />
                    </>
                  ) : null}
                </li>
              ))}
              {reviews.map((review) => (
                <li key={review.review_id} className="list-row">
                  <Pill label={review.verdict} />{" "}
                  <span className="muted small">
                    review {review.phase ?? "—"} by {review.reviewer ?? "—"}
                  </span>
                </li>
              ))}
              {decisions.length === 0 && reviews.length === 0 ? (
                <li className="muted">No decisions or reviews.</li>
              ) : null}
            </ul>
          </div>
        </article>
      </div>

      <article className="card">
        <h2>Trace</h2>
        <div className="card-body">
          <button type="button" className="btn" onClick={loadTrace} disabled={traceLoading}>
            {traceLoading ? "Loading trace…" : trace ? "Reload trace" : "Load trace"}
          </button>
          {trace ? (
            <table className="table">
              <thead>
                <tr>
                  <th>When</th>
                  <th>Kind</th>
                  <th>Actor</th>
                  <th>Summary</th>
                </tr>
              </thead>
              <tbody>
                {(trace.events ?? []).map((event, index) => (
                  <tr key={`${event.source_id ?? index}-${index}`}>
                    <td className="cell-nowrap" title={formatEpoch(event.timestamp)}>
                      {formatEpoch(event.timestamp)}
                    </td>
                    <td>{event.kind}</td>
                    <td>{event.actor ?? "—"}</td>
                    <td>{event.summary}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : null}
        </div>
      </article>

      {activePhase ? (
        <Modal title={`Phase ${activePhase.phase}`} onClose={() => setActivePhase(null)}>
          <div className="stack">
            <p>
              <Pill label={activePhase.state} /> · step {activePhase.step_id} ·
              gate {activePhase.gate ?? "—"}
            </p>
            <p className="muted small">
              done {activePhase.done_count} · to fill {activePhase.to_fill} ·
              required {(activePhase.required ?? []).join(", ") || "—"}
            </p>
            {(activePhase.artifact_slots?.length ?? 0) > 0 ? (
              <ul className="list">
                {(activePhase.artifact_slots ?? []).map((slot) => (
                  <li key={slot.name} className="list-row">
                    <strong>{slot.name}</strong>{" "}
                    <Pill label={slot.state} />{" "}
                    <span className="muted small">
                      {slot.artifact ? `${slot.artifact.size_chars ?? "—"} chars` : "missing"}
                    </span>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="muted">No artifact slots in this phase.</p>
            )}
            {(activePhase.slots?.length ?? 0) > 0 ? (
              <ul className="list">
                {(activePhase.slots ?? []).map((slot) => (
                  <li key={`${slot.slot_type}-${slot.slot_ref}`} className="list-row">
                    <strong>
                      {slot.slot_type}:{slot.slot_ref}
                    </strong>{" "}
                    <Pill label={slot.status} />{" "}
                    <span className="muted small">
                      author {slot.author ?? "—"} · filled_by {slot.filled_by ?? "—"}
                    </span>
                  </li>
                ))}
              </ul>
            ) : null}
          </div>
        </Modal>
      ) : null}

      {artifactOpen ? (
        <Modal title={artifactOpen.name} onClose={() => setArtifactOpen(null)}>
          {artifactError ? (
            <p className="banner banner-warn">{artifactError}</p>
          ) : artifactContent ? (
            artifactContent.markdown ? (
              <MarkdownView text={artifactContent.markdown} />
            ) : (
              <pre className="raw-pre">{JSON.stringify(artifactContent, null, 2)}</pre>
            )
          ) : (
            <p className="muted">Loading…</p>
          )}
        </Modal>
      ) : null}
    </section>
  );
}