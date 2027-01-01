import { useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { boardClient } from "../api/client";
import type { TaskListResponse } from "../api/board-v1-client";
import { errorMessage, useApi } from "../api/useApi";
import { DbDownPanel } from "../components/DbDownBanner";
import { Pill } from "../components/Pill";
import { formatRelative, shortId } from "../format";

const STATUSES = [
  "PLANNED",
  "IN_PROGRESS",
  "WAITING_FOR_REVIEW",
  "IN_REVIEW",
  "ON_STALE",
  "DONE",
  "DELIVERED",
  "CANCEL",
];

export function TaskListScreen({
  revision,
  dbDown,
}: {
  revision: number;
  dbDown: boolean;
}) {
  const [params, setParams] = useSearchParams();
  const [search, setSearch] = useState(params.get("q") ?? "");
  const page = Number(params.get("page") ?? "1") || 1;
  const perPage = Number(params.get("per_page") ?? "25") || 25;
  const statuses = params.getAll("status");
  const formId = params.get("form_id") ?? "";
  const projectId = params.get("project_id") ?? "";
  const areaType = params.get("area_type") ?? "";

  useEffect(() => {
    setSearch(params.get("q") ?? "");
  }, [params]);

  const result = useApi<TaskListResponse>(
    () =>
      boardClient.listTasks({
        page,
        per_page: perPage,
        status: statuses.length ? statuses : undefined,
        form_id: formId || undefined,
        project_id: projectId || undefined,
        area_type: areaType || undefined,
        q: search.trim() || undefined,
      }),
    [revision, page, perPage, statuses.join(","), formId, projectId, areaType, search],
  );

  const update = (mutate: (next: URLSearchParams) => void) => {
    const next = new URLSearchParams(params);
    mutate(next);
    setParams(next, { replace: true });
  };

  const toggleStatus = (status: string) => {
    update((next) => {
      const current = next.getAll("status");
      next.delete("status");
      const nextStatuses = current.includes(status)
        ? current.filter((item) => item !== status)
        : [...current, status];
      for (const item of nextStatuses) next.append("status", item);
      next.set("page", "1");
    });
  };

  const facets = result.data?.facets;
  const counts = result.data?.counts ?? {};
  const totalPages = useMemo(
    () => Math.max(1, Math.ceil((result.data?.total ?? 0) / perPage)),
    [result.data?.total, perPage],
  );

  if (dbDown || result.dbDown) {
    return (
      <section className="screen">
        <h1>Tasks</h1>
        <DbDownPanel message={errorMessage(result.error) || "503 db_unavailable"} />
      </section>
    );
  }

  return (
    <section className="screen">
      <header className="screen-head">
        <h1>Tasks</h1>
        <span className="muted small">
          {result.data ? `${result.data.total} total` : ""}
        </span>
      </header>

      <div className="filter-bar">
        <div className="chips">
          {STATUSES.map((status) => (
            <button
              key={status}
              type="button"
              className={statuses.includes(status) ? "chip chip-active" : "chip"}
              onClick={() => toggleStatus(status)}
            >
              {status} {counts[status] !== undefined ? `(${counts[status]})` : ""}
            </button>
          ))}
        </div>
        <div className="filter-row">
          <input
            type="search"
            placeholder="Search goal / task id…"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter") {
                update((next) => {
                  next.set("q", search);
                  next.set("page", "1");
                });
              }
            }}
            aria-label="Search tasks"
          />
          <select
            aria-label="Project filter"
            value={projectId}
            onChange={(event) =>
              update((next) => {
                next.set("project_id", event.target.value);
                next.set("page", "1");
              })
            }
          >
            <option value="">All projects</option>
            {(facets?.projects ?? []).map((item) => (
              <option key={item} value={item}>
                {item}
              </option>
            ))}
          </select>
          <select
            aria-label="Form filter"
            value={formId}
            onChange={(event) =>
              update((next) => {
                next.set("form_id", event.target.value);
                next.set("page", "1");
              })
            }
          >
            <option value="">All forms</option>
            {(facets?.forms ?? []).map((item) => (
              <option key={item} value={item}>
                {item}
              </option>
            ))}
          </select>
          <select
            aria-label="Area type filter"
            value={areaType}
            onChange={(event) =>
              update((next) => {
                next.set("area_type", event.target.value);
                next.set("page", "1");
              })
            }
          >
            <option value="">All areas</option>
            {(facets?.area_types ?? []).map((item) => (
              <option key={item} value={item}>
                {item}
              </option>
            ))}
          </select>
          <select
            aria-label="Per page"
            value={perPage}
            onChange={(event) =>
              update((next) => {
                next.set("per_page", event.target.value);
                next.set("page", "1");
              })
            }
          >
            <option value="25">25 / page</option>
            <option value="100">100 / page</option>
          </select>
        </div>
      </div>

      <table className="table table-tasks">
        <thead>
          <tr>
            <th>Task</th>
            <th>Status</th>
            <th>Phase</th>
            <th>Project</th>
            <th>Form</th>
            <th>Gates</th>
            <th>Updated</th>
          </tr>
        </thead>
        <tbody>
          {(result.data?.items ?? []).map((item) => (
            <tr key={item.task_id}>
              <td className="cell-clip">
                <Link to={`/tasks/${encodeURIComponent(item.task_id)}`}>
                  {item.task_id}
                </Link>
                <div className="muted small cell-goal">{item.goal}</div>
              </td>
              <td>
                <Pill label={item.status} />
              </td>
              <td className="cell-nowrap">{item.phase}</td>
              <td className="cell-nowrap">{item.project_id}</td>
              <td className="cell-nowrap">
                {item.form_id}
                {item.form_version ? ` v${item.form_version}` : ""}
              </td>
              <td className="cell-nowrap">{item.pending_gates}</td>
              <td className="cell-nowrap" title={String(item.updated_at ?? "")}>
                {formatRelative(item.updated_at)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {result.data && (result.data.items?.length ?? 0) === 0 ? (
        <p className="muted">No tasks match the filters.</p>
      ) : null}

      <div className="pager">
        <button
          type="button"
          className="btn"
          disabled={page <= 1}
          onClick={() =>
            update((next) => next.set("page", String(Math.max(1, page - 1))))
          }
        >
          Prev
        </button>
        <span className="muted small">
          page {page} / {totalPages}
        </span>
        <button
          type="button"
          className="btn"
          disabled={page >= totalPages}
          onClick={() =>
            update((next) => next.set("page", String(page + 1)))
          }
        >
          Next
        </button>
      </div>
    </section>
  );
}