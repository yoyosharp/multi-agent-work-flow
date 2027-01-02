import { FormEvent, useState } from "react";
import { boardClient } from "../api/client";
import type { HelperBinding, HelpersResponse } from "../api/board-v1-client";
import {
  commandErrorText,
  useCommand,
  useIdempotencyKey,
} from "../api/command";
import { errorMessage, useApi } from "../api/useApi";
import { DbDownPanel } from "../components/DbDownBanner";
import { Modal } from "../components/Modal";
import { Pill } from "../components/Pill";

const HARNESSES = ["claude", "codex"];

interface BindDraft {
  pid: string;
  harness: string;
  project_id: string;
}

const EMPTY_DRAFT: BindDraft = { pid: "", harness: "claude", project_id: "" };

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
  const bindCommand = useCommand();
  const unbindCommand = useCommand();
  const bindKey = useIdempotencyKey();
  const unbindKey = useIdempotencyKey();
  const [draft, setDraft] = useState<BindDraft>(EMPTY_DRAFT);
  const [bindOpen, setBindOpen] = useState(false);
  const [unbindTarget, setUnbindTarget] = useState<HelperBinding | null>(null);
  const [notice, setNotice] = useState("");

  if (dbDown || helpers.dbDown) {
    return (
      <section className="screen">
        <h1>Helpers</h1>
        <DbDownPanel message={errorMessage(helpers.error) || "503 db_unavailable"} />
      </section>
    );
  }
  const bindings = helpers.data?.bindings ?? [];
  const projects = (helpers.data?.projects ?? []).map((item) => ({
    project_id: String(item.project_id ?? ""),
    name: typeof item.name === "string" ? item.name : null,
  }));
  const projectId = draft.project_id || projects[0]?.project_id || "";
  const pidNumber = Number(draft.pid);
  const canBind =
    Number.isInteger(pidNumber) &&
    pidNumber > 0 &&
    projectId !== "" &&
    HARNESSES.includes(draft.harness);

  const onSubmit = (event: FormEvent) => {
    event.preventDefault();
    if (!canBind) return;
    bindCommand.clearError();
    setBindOpen(true);
  };

  const confirmBind = async () => {
    const outcome = await bindCommand.runResult(() =>
      boardClient.bindHelper(
        {
          pid: pidNumber,
          harness: draft.harness,
          project_id: projectId,
        },
        { idempotencyKey: bindKey.current("helper-bind") },
      ),
    );
    if (outcome.value) {
      bindKey.clear();
      setBindOpen(false);
      setDraft({ ...EMPTY_DRAFT, harness: draft.harness });
      setNotice(
        `Bound ${outcome.value.agent_id ?? ""} (pid ${outcome.value.pid ?? pidNumber}) to ${outcome.value.project_id ?? projectId}`,
      );
      helpers.reload();
    }
  };

  const confirmUnbind = async () => {
    if (!unbindTarget) return;
    const target = unbindTarget;
    const outcome = await unbindCommand.runResult(() =>
      boardClient.unbindHelper(
        {
          pid: Number(target.pid ?? 0),
          harness: target.harness ?? undefined,
        },
        { idempotencyKey: unbindKey.current("helper-unbind") },
      ),
    );
    if (outcome.value) {
      unbindKey.clear();
      setNotice(
        `Unbound ${outcome.value.unbound ?? 0} binding(s) for pid ${target.pid ?? 0}`,
      );
      setUnbindTarget(null);
      helpers.reload();
    }
  };

  return (
    <section className="screen">
      <header className="screen-head">
        <h1>Helpers</h1>
        <span className="muted small">
          node {helpers.data?.node_id ?? "—"} · {bindings.length} bindings
        </span>
      </header>
      {notice ? (
        <p className="banner" role="status">
          {notice}
        </p>
      ) : null}
      <details className="card" open>
        <summary>Bind a helper session</summary>
        <form className="stack" onSubmit={onSubmit}>
          <div className="cmd-row">
            <label>
              PID{" "}
              <input
                aria-label="PID"
                type="text"
                inputMode="numeric"
                value={draft.pid}
                onChange={(event) =>
                  setDraft({ ...draft, pid: event.target.value })
                }
              />
            </label>
            <label>
              Harness{" "}
              <select
                aria-label="Harness"
                value={draft.harness}
                onChange={(event) =>
                  setDraft({ ...draft, harness: event.target.value })
                }
              >
                {HARNESSES.map((item) => (
                  <option key={item} value={item}>
                    {item}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Project{" "}
              <select
                aria-label="Project"
                value={projectId}
                onChange={(event) =>
                  setDraft({ ...draft, project_id: event.target.value })
                }
              >
                {projects.map((project) => (
                  <option key={project.project_id} value={project.project_id}>
                    {project.project_id}
                  </option>
                ))}
              </select>
            </label>
            <button
              type="submit"
              className="btn btn-primary"
              disabled={!canBind || bindCommand.pending}
            >
              Bind helper
            </button>
          </div>
          {projects.length === 0 ? (
            <p className="muted small" role="note">
              No projects registered yet — register a project first.
            </p>
          ) : null}
        </form>
      </details>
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
              <th>Action</th>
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
                <td>
                  <button
                    type="button"
                    className="btn"
                    disabled={unbindCommand.pending}
                    onClick={() => {
                      unbindCommand.clearError();
                      setUnbindTarget(binding);
                    }}
                  >
                    Unbind
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {bindOpen ? (
        <Modal
          title="Bind helper"
          onClose={() => {
            bindKey.clear();
            setBindOpen(false);
          }}
        >
          <div className="stack">
            <p>
              Bind pid <strong>{pidNumber}</strong> ({draft.harness}) as a
              helper for project <strong>{projectId}</strong>? Human-only: the
              pid must be a live agent CLI process (checked at bind time).
            </p>
            {bindCommand.error ? (
              <p className="banner banner-warn" role="alert">
                {commandErrorText(bindCommand.error)}
              </p>
            ) : null}
            <div className="cmd-row">
              <button
                type="button"
                className="btn btn-primary"
                disabled={bindCommand.pending}
                onClick={confirmBind}
              >
                Confirm bind
              </button>
              <button
                type="button"
                className="btn"
                onClick={() => {
                  bindKey.clear();
                  setBindOpen(false);
                }}
              >
                Cancel
              </button>
            </div>
          </div>
        </Modal>
      ) : null}
      {unbindTarget ? (
        <Modal
          title="Unbind helper"
          onClose={() => {
            unbindKey.clear();
            setUnbindTarget(null);
          }}
        >
          <div className="stack">
            <p>
              Unbind helper{" "}
              <strong>{unbindTarget.agent_id ?? unbindTarget.pid}</strong>? The
              session falls back to the plane default.
            </p>
            {unbindCommand.error ? (
              <p className="banner banner-warn" role="alert">
                {commandErrorText(unbindCommand.error)}
              </p>
            ) : null}
            <div className="cmd-row">
              <button
                type="button"
                className="btn btn-primary"
                disabled={unbindCommand.pending}
                onClick={confirmUnbind}
              >
                Confirm unbind
              </button>
              <button
                type="button"
                className="btn"
                onClick={() => {
                  unbindKey.clear();
                  setUnbindTarget(null);
                }}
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
