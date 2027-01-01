import { useCallback, useEffect, useMemo, useState } from "react";
import { NavLink, Route, Routes, useLocation } from "react-router-dom";
import { BoardV1Error, boardClient } from "./api/client";
import { BootstrapResponse } from "./api/board-v1-client";
import { DbDownBanner } from "./components/DbDownBanner";
import { applyTheme, readTheme, storeTheme, Theme } from "./theme";
import { useSse } from "./sse";
import { DashboardScreen } from "./screens/DashboardScreen";
import { TaskListScreen } from "./screens/TaskListScreen";
import { TaskDetailScreen } from "./screens/TaskDetailScreen";
import { ProjectsScreen } from "./screens/ProjectsScreen";
import { SettingsScreen } from "./screens/SettingsScreen";
import { HelpersScreen } from "./screens/HelpersScreen";
import { PendingScreen } from "./screens/PendingScreen";
import { FormsScreen } from "./screens/FormsScreen";

const NAV = [
  { to: "/", label: "Dashboard", end: true },
  { to: "/tasks", label: "Tasks" },
  { to: "/projects", label: "Projects" },
  { to: "/settings", label: "Settings" },
  { to: "/helpers", label: "Helpers" },
  { to: "/pending", label: "Pending" },
  { to: "/forms", label: "Forms" },
];

export default function App() {
  const [theme, setTheme] = useState<Theme>(() => readTheme());
  const [bootstrap, setBootstrap] = useState<BootstrapResponse | null>(null);
  const [dbDown, setDbDown] = useState(false);
  const [bootstrapError, setBootstrapError] = useState<string>("");
  const location = useLocation();
  const taskMatch = /^\/tasks\/([^/]+)\/?$/.exec(location.pathname);
  const activeTaskId = taskMatch ? decodeURIComponent(taskMatch[1]) : null;

  useEffect(() => {
    applyTheme(theme);
  }, [theme]);

  const loadBootstrap = useCallback(() => {
    boardClient
      .bootstrap()
      .then((value) => {
        setBootstrap(value);
        boardClient.setCsrfToken(value.csrf_token ?? null);
        setDbDown(false);
        setBootstrapError("");
      })
      .catch((err: unknown) => {
        if (err instanceof BoardV1Error && err.status === 503) {
          setDbDown(true);
          setBootstrapError(err.body?.error?.message ?? err.message);
        } else if (err instanceof BoardV1Error) {
          setBootstrapError(err.body?.error?.message ?? err.message);
        } else {
          setBootstrapError(err instanceof Error ? err.message : String(err));
        }
      });
  }, []);

  useEffect(() => {
    loadBootstrap();
  }, [loadBootstrap]);

  // A command hitting 503 (db_unavailable) flips the shell into the
  // fail-closed banner state instead of letting a stale screen sit there.
  useEffect(() => {
    const onDbDown = () => {
      setDbDown(true);
      setBootstrapError("503 db_unavailable");
    };
    window.addEventListener("board:db-down", onDbDown);
    return () => window.removeEventListener("board:db-down", onDbDown);
  }, []);

  const toggleTheme = () => {
    setTheme((current) => {
      const next: Theme = current === "dark" ? "light" : "dark";
      storeTheme(next);
      applyTheme(next);
      return next;
    });
  };

  // SSE bật khi bootstrap báo hỗ trợ; nếu bootstrap lỗi (không phải 503) thì
  // vẫn bật để rơi về polling 15 s thay vì đứng im ở trạng thái disabled.
  const sseEnabled = !dbDown && (bootstrap?.capabilities?.sse === true || bootstrapError !== "");
  const scopes = useMemo(() => {
    const base = [
      "dashboard",
      "tasks",
      "gates",
      "summary",
      "status",
      "projects",
      "settings",
      "helpers",
      "pending",
      "ledger",
    ];
    return activeTaskId ? [...base, "task:" + activeTaskId] : base;
  }, [activeTaskId]);
  const sse = useSse(sseEnabled, scopes);
  const revision = sse.revision;

  const connectionLabel = useMemo(() => {
    if (dbDown) return "db down";
    if (sse.status === "connected") return "live";
    if (sse.status === "reconnecting") return "reconnecting";
    return "polling";
  }, [dbDown, sse.status]);

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="brand">
          <span className="brand-mark">▦</span>
          <span>Board</span>
          <span className="muted small">human board</span>
        </div>
        <nav className="nav">
          {NAV.map((item) => (
            <NavLink
              key={item.to}
              to={item.to}
              end={item.end}
              className={({ isActive }) =>
                isActive ? "nav-link nav-link-active" : "nav-link"
              }
            >
              {item.label}
            </NavLink>
          ))}
        </nav>
        <div className="sidebar-foot">
          <button
            type="button"
            className="btn"
            onClick={toggleTheme}
            aria-label="Toggle theme"
          >
            {theme === "dark" ? "☾ Dark" : "☀ Light"}
          </button>
          <span className={`conn conn-${connectionLabel.replace(" ", "-")}`}>
            {connectionLabel}
          </span>
        </div>
      </aside>
      <div className="main">
        {dbDown ? <DbDownBanner onRetry={loadBootstrap} /> : null}
        {bootstrapError && !dbDown ? (
          <div className="banner banner-warn" role="status">
            {bootstrapError}
          </div>
        ) : null}
        <main className="content">
          <Routes>
            <Route
              path="/"
              element={
                <DashboardScreen
                  bootstrap={bootstrap}
                  revision={revision}
                  dbDown={dbDown}
                />
              }
            />
            <Route
              path="/tasks"
              element={<TaskListScreen revision={revision} dbDown={dbDown} />}
            />
            <Route
              path="/tasks/:taskId"
              element={
                <TaskDetailScreen revision={revision} dbDown={dbDown} />
              }
            />
            <Route
              path="/projects"
              element={<ProjectsScreen revision={revision} dbDown={dbDown} />}
            />
            <Route
              path="/settings"
              element={<SettingsScreen revision={revision} dbDown={dbDown} />}
            />
            <Route
              path="/helpers"
              element={<HelpersScreen revision={revision} dbDown={dbDown} />}
            />
            <Route
              path="/pending"
              element={<PendingScreen revision={revision} dbDown={dbDown} />}
            />
            <Route path="/forms" element={<FormsScreen />} />
          </Routes>
        </main>
      </div>
    </div>
  );
}

