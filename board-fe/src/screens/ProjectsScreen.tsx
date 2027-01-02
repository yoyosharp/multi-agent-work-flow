import { FormEvent, useState } from "react";
import { boardClient } from "../api/client";
import type { Project, ProjectsResponse } from "../api/board-v1-client";
import {
  commandErrorText,
  useCommand,
  useIdempotencyKey,
} from "../api/command";
import { errorMessage, useApi } from "../api/useApi";
import { DbDownPanel } from "../components/DbDownBanner";
import { Modal } from "../components/Modal";
import { Pill } from "../components/Pill";
import { formatEpoch } from "../format";

interface RegisterDraft {
  project_id: string;
  name: string;
  path: string;
  harness: string;
}

const EMPTY_DRAFT: RegisterDraft = {
  project_id: "",
  name: "",
  path: "",
  harness: "",
};

export function ProjectsScreen({
  revision,
  dbDown,
}: {
  revision: number;
  dbDown: boolean;
}) {
  const projects = useApi<ProjectsResponse>(
    () => boardClient.getProjects(),
    [revision],
  );
  const registerCommand = useCommand();
  const guardCommand = useCommand();
  const registerKey = useIdempotencyKey();
  const guardKey = useIdempotencyKey();
  const [draft, setDraft] = useState<RegisterDraft>(EMPTY_DRAFT);
  const [registerOpen, setRegisterOpen] = useState(false);
  const [guardTarget, setGuardTarget] = useState<Project | null>(null);
  const [notice, setNotice] = useState("");

  if (dbDown || projects.dbDown) {
    return (
      <section className="screen">
        <h1>Projects</h1>
        <DbDownPanel message={errorMessage(projects.error) || "503 db_unavailable"} />
      </section>
    );
  }
  const list = projects.data?.projects ?? [];
  const options = projects.data?.registration_options;
  const harnesses = options?.harnesses ?? ["claude", "codex"];
  const nodeRegistered = options?.node_registered !== false;
  const harness = draft.harness || harnesses[0] || "codex";
  const canRegister =
    nodeRegistered &&
    draft.project_id.trim() !== "" &&
    draft.path.trim() !== "";

  const onSubmit = (event: FormEvent) => {
    event.preventDefault();
    if (!canRegister) return;
    registerCommand.clearError();
    setRegisterOpen(true);
  };

  const confirmRegister = async () => {
    const projectId = draft.project_id.trim();
    const outcome = await registerCommand.runResult(() =>
      boardClient.registerProject(
        {
          project_id: projectId,
          name: draft.name.trim() || undefined,
          areas: [
            {
              area_type: "backend",
              path: draft.path.trim(),
              harness,
            },
          ],
        },
        { idempotencyKey: registerKey.current("project-register") },
      ),
    );
    if (outcome.value) {
      registerKey.clear();
      setRegisterOpen(false);
      setDraft(EMPTY_DRAFT);
      setNotice(`Registered ${outcome.value.project_id} on this node`);
      projects.reload();
    }
  };

  const guardHarness = (project: Project) =>
    (project.harness || project.areas?.[0]?.harness || "").trim();

  const confirmGuard = async () => {
    if (!guardTarget) return;
    const target = guardTarget;
    const harnessForGuard = guardHarness(target);
    if (!harnessForGuard) return;
    const outcome = await guardCommand.runResult(() =>
      boardClient.guardInstall(
        target.project_id,
        {
          area_id: target.area_id || `${target.project_id}:backend`,
          harness: harnessForGuard,
        },
        { idempotencyKey: guardKey.current("guard-install") },
      ),
    );
    if (outcome.value) {
      guardKey.clear();
      const count = outcome.value.installed?.length ?? 0;
      setNotice(`Guard installed for ${target.project_id} (${count} entries)`);
      setGuardTarget(null);
      projects.reload();
    }
  };

  return (
    <section className="screen">
      <header className="screen-head">
        <h1>Projects</h1>
        <span className="muted small">
          {projects.data ? `${list.length} registered` : ""}
        </span>
      </header>
      {notice ? (
        <p className="banner" role="status">
          {notice}
        </p>
      ) : null}
      <details className="card" open>
        <summary>Register a project on this node</summary>
        <form className="stack" onSubmit={onSubmit}>
          <div className="cmd-row">
            <label>
              Project id{" "}
              <input
                aria-label="Project id"
                type="text"
                value={draft.project_id}
                onChange={(event) =>
                  setDraft({ ...draft, project_id: event.target.value })
                }
              />
            </label>
            <label>
              Name (optional){" "}
              <input
                aria-label="Name (optional)"
                type="text"
                value={draft.name}
                onChange={(event) =>
                  setDraft({ ...draft, name: event.target.value })
                }
              />
            </label>
            <label>
              Repo path on this node{" "}
              <input
                aria-label="Repo path on this node"
                type="text"
                value={draft.path}
                onChange={(event) =>
                  setDraft({ ...draft, path: event.target.value })
                }
              />
            </label>
            <label>
              Harness{" "}
              <select
                aria-label="Harness"
                value={harness}
                onChange={(event) =>
                  setDraft({ ...draft, harness: event.target.value })
                }
              >
                {harnesses.map((item) => (
                  <option key={item} value={item}>
                    {item}
                  </option>
                ))}
              </select>
            </label>
            <button
              type="submit"
              className="btn btn-primary"
              disabled={!canRegister || registerCommand.pending}
            >
              Register project
            </button>
          </div>
          {!nodeRegistered ? (
            <p className="muted small" role="note">
              This node is not registered in the DB — run `workflow-app install`
              first.
            </p>
          ) : null}
        </form>
      </details>
      <table className="table">
        <thead>
          <tr>
            <th>Project</th>
            <th>Repo</th>
            <th>Harness</th>
            <th>Tasks</th>
            <th>Pending gates</th>
            <th>Last activity</th>
            <th>Guard</th>
          </tr>
        </thead>
        <tbody>
          {list.map((project) => (
            <tr key={project.project_id}>
              <td>
                <strong>{project.project_id}</strong>
                {project.name && project.name !== project.project_id ? (
                  <div className="muted small">{project.name}</div>
                ) : null}
              </td>
              <td className="cell-nowrap">{project.repo ?? "—"}</td>
              <td className="cell-nowrap">{project.harness ?? "—"}</td>
              <td className="cell-nowrap">{project.counts_text}</td>
              <td className="cell-nowrap">{project.pending_gates}</td>
              <td className="cell-nowrap" title={formatEpoch(project.last_activity)}>
                {formatEpoch(project.last_activity)}
              </td>
              <td className="cell-nowrap">
                <Pill
                  label={project.guard_status}
                  kind={project.guard_hook_installed ? "pill pill-ok" : "pill pill-muted"}
                />{" "}
                <button
                  type="button"
                  className="btn"
                  disabled={
                    !project.on_this_node ||
                    !guardHarness(project) ||
                    guardCommand.pending
                  }
                  title={
                    !project.on_this_node
                      ? "Not on this node — no repo on this machine"
                      : !guardHarness(project)
                        ? "No harness recorded for this project — cannot choose guard hooks"
                        : "Install guard hooks for this project on this node"
                  }
                  onClick={() => {
                    guardCommand.clearError();
                    setGuardTarget(project);
                  }}
                >
                  Install guard
                </button>
                {!project.on_this_node ? (
                  <span className="muted small"> not on this node</span>
                ) : !guardHarness(project) ? (
                  <span className="muted small"> no harness recorded</span>
                ) : null}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {registerOpen ? (
        <Modal
          title="Register project"
          onClose={() => {
            registerKey.clear();
            setRegisterOpen(false);
          }}
        >
          <div className="stack">
            <p>
              Register <strong>{draft.project_id.trim()}</strong> on this node
              with repo <code>{draft.path.trim()}</code> ({harness})? This
              writes the project row, this node's location, and serves the
              static resources into the repo.
            </p>
            {registerCommand.error ? (
              <p className="banner banner-warn" role="alert">
                {commandErrorText(registerCommand.error)}
              </p>
            ) : null}
            <div className="cmd-row">
              <button
                type="button"
                className="btn btn-primary"
                disabled={registerCommand.pending}
                onClick={confirmRegister}
              >
                Confirm register
              </button>
              <button
                type="button"
                className="btn"
                onClick={() => {
                  registerKey.clear();
                  setRegisterOpen(false);
                }}
              >
                Cancel
              </button>
            </div>
          </div>
        </Modal>
      ) : null}
      {guardTarget ? (
        <Modal
          title="Install guard"
          onClose={() => {
            guardKey.clear();
            setGuardTarget(null);
          }}
        >
          <div className="stack">
            <p>
              Install guard hooks for <strong>{guardTarget.project_id}</strong>{" "}
              in <code>{guardTarget.repo ?? guardTarget.location_text}</code>?
              Project-scoped only — global harness config is never touched.
            </p>
            {guardCommand.error ? (
              <p className="banner banner-warn" role="alert">
                {commandErrorText(guardCommand.error)}
              </p>
            ) : null}
            <div className="cmd-row">
              <button
                type="button"
                className="btn btn-primary"
                disabled={guardCommand.pending}
                onClick={confirmGuard}
              >
                Confirm install guard
              </button>
              <button
                type="button"
                className="btn"
                onClick={() => {
                  guardKey.clear();
                  setGuardTarget(null);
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
