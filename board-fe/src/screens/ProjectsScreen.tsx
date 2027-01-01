import { boardClient } from "../api/client";
import type { ProjectsResponse } from "../api/board-v1-client";
import { errorMessage, useApi } from "../api/useApi";
import { DbDownPanel } from "../components/DbDownBanner";
import { Pill } from "../components/Pill";
import { formatEpoch } from "../format";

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
  if (dbDown || projects.dbDown) {
    return (
      <section className="screen">
        <h1>Projects</h1>
        <DbDownPanel message={errorMessage(projects.error) || "503 db_unavailable"} />
      </section>
    );
  }
  const list = projects.data?.projects ?? [];
  return (
    <section className="screen">
      <header className="screen-head">
        <h1>Projects</h1>
        <span className="muted small">
          {projects.data ? `${list.length} registered` : ""}
        </span>
      </header>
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
                />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}