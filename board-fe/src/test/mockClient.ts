import { vi } from "vitest";
import { BoardV1Error, boardClient } from "../api/client";
import {
  bootstrapFixture,
  dashboardFixture,
  taskDetailFixture,
  taskListFixture,
} from "./fixtures";

export function resetClient() {
  vi.restoreAllMocks();
  vi.spyOn(boardClient, "bootstrap").mockResolvedValue(bootstrapFixture);
  vi.spyOn(boardClient, "getDashboard").mockResolvedValue(dashboardFixture);
  vi.spyOn(boardClient, "listTasks").mockResolvedValue(taskListFixture);
  vi.spyOn(boardClient, "getTask").mockResolvedValue(taskDetailFixture);
  vi.spyOn(boardClient, "getPendingGates").mockResolvedValue({ gates: [] });
  vi.spyOn(boardClient, "getSummary").mockResolvedValue({
    by_status: { IN_PROGRESS: 1 },
    total: 1,
    delivered: 0,
    delivered_pct: 0,
    on_stale: 0,
    gates: 1,
    gate_oldest_age_days: null,
    workers: 1,
    fresh_today: 0,
    token_days: [],
    trend: [],
    projects: [],
  });
  vi.spyOn(boardClient, "getLedger").mockResolvedValue({
    rows: [],
    counts: { adopted: 0, escalated: 0, overridden: 0 },
    available: true,
  });
  vi.spyOn(boardClient, "getControlSummary").mockResolvedValue({
    entries: [],
    available: true,
  });
  vi.spyOn(boardClient, "getStatus").mockResolvedValue({
    db_reachable: true,
    versions: { app: "7.0.6", db: "7.0.6", mismatch: false },
    node: { node_id: "node-1", registered: true, paused: false },
    paused_nodes: [],
    queue: {
      pending_notices: 0,
      held_decisions: 0,
      held_inbox: 0,
      spawn_alerts: [],
    },
    by_status: [],
    agents_by_role: [],
  });
  vi.spyOn(boardClient, "getProjects").mockResolvedValue({
    node_id: "node-1",
    projects: [],
    registration_options: {
      node_id: "node-1",
      node_registered: true,
      area_types: ["backend"],
      harnesses: ["codex"],
      projects: [],
    },
    helpers: { bindings: [], projects: [], node_id: "node-1" },
  });
  vi.spyOn(boardClient, "getSettings").mockResolvedValue({
    tab: "general",
    general: {
      node_id: "node-1",
      node_version: "7.0.6",
      db_version: "7.0.6",
      node_recorded_version: "7.0.6",
      harness: "codex",
      board_host: "127.0.0.1",
      board_port: 8791,
      run_dir: "run",
      banner_kind: "ok_match",
      db_target: "***@localhost:5432/workflow",
    },
    mcp: { harnesses: [] },
  });
  vi.spyOn(boardClient, "getHelpers").mockResolvedValue({
    bindings: [],
    projects: [],
    node_id: "node-1",
  });
  vi.spyOn(boardClient, "getPendingArea").mockResolvedValue({
    items: [],
    available: true,
  });
  vi.spyOn(boardClient, "getArtifactContent").mockResolvedValue({
    artifact_id: 7,
    name: "plan.md",
    kind: "document",
    markdown: "# Plan\n\nHello",
    mode: "markdown",
    items: [],
    inline_length: 20,
  });
  // Phase 4 command surface mocks (11 POST endpoints).
  vi.spyOn(boardClient, "setCsrfToken").mockImplementation(() => undefined);
  vi.spyOn(boardClient, "submitSlots").mockResolvedValue({
    applied: [],
    skipped: [],
    task_status: "IN_PROGRESS",
  });
  vi.spyOn(boardClient, "fillReleaseGate").mockResolvedValue({
    decision_id: 1,
    status: "RELEASED",
    task_id: "task-a",
    gate: "plan-approval",
    verdict: "APPROVE",
    decided_by: "human",
    expires_at: null,
  });
  vi.spyOn(boardClient, "releaseGateDecision").mockResolvedValue({
    decision_id: 1,
    status: "RELEASED",
    task_id: "task-a",
  });
  vi.spyOn(boardClient, "parkTask").mockResolvedValue({
    task_id: "task-a",
    status: "ON_STALE",
    previous_status: "IN_PROGRESS",
  });
  vi.spyOn(boardClient, "resumeTask").mockResolvedValue({
    task_id: "task-a",
    status: "IN_PROGRESS",
    previous_status: "ON_STALE",
  });
  vi.spyOn(boardClient, "cancelTask").mockResolvedValue({
    task_id: "task-a",
    status: "CANCEL",
    previous_status: "IN_PROGRESS",
  });
  vi.spyOn(boardClient, "spawnTaskWorker").mockResolvedValue({
    task_id: "task-a",
    area_id: null,
    phase: "impl",
    notice_id: 5,
    spawned: true,
    role: "worker",
    form_id: null,
    form_version: null,
    review_id: null,
    warning: null,
  });
  vi.spyOn(boardClient, "promotePendingItem").mockResolvedValue({
    pending_id: 1,
    state: "PROMOTED",
    status: "PROMOTED",
    task_id: "task-new",
    pending: null,
    task: null,
  });
  vi.spyOn(boardClient, "dismissPendingItem").mockResolvedValue({
    pending_id: 1,
    state: "DISMISSED",
    status: "DISMISSED",
    task_id: null,
    pending: null,
    task: null,
  });
  vi.spyOn(boardClient, "pauseNode").mockResolvedValue({
    node_id: "node-1",
    paused: true,
    paused_at: 1766300000,
    paused_by: "human",
    counts: { working: 0, held: 0, stale: 0 },
    clean: true,
    agents: [],
  });
  vi.spyOn(boardClient, "resumeNode").mockResolvedValue({
    node_id: "node-1",
    paused: false,
    paused_at: null,
    paused_by: null,
    counts: { working: 0, held: 0, stale: 0 },
    clean: true,
    agents: [],
  });
  vi.spyOn(boardClient, "getTaskTrace").mockResolvedValue({
    task_id: "task-a",
    events: [],
    has_more: false,
  });
  // Phase 5 project/settings/helper commands (5 POST endpoints).
  vi.spyOn(boardClient, "registerProject").mockResolvedValue({
    project_id: "proj-new",
    areas: [
      {
        area_id: "proj-new:backend",
        area_type: "backend",
        project_id: "proj-new",
        name: "proj-new",
        repo: "C:\\scratch\\proj-new",
        harness: "codex",
        on_this_node: true,
        guard_hook_installed: true,
        guard_status: "installed",
        location_text: "C:\\scratch\\proj-new",
      },
    ],
  });
  vi.spyOn(boardClient, "guardInstall").mockResolvedValue({
    installed: [".codex/hooks/domain-guard.ps1"],
  });
  vi.spyOn(boardClient, "mcpRegister").mockResolvedValue({
    harness: "codex",
    note: "merged [mcp_servers.workflow] into ~/.codex/config.toml",
  });
  vi.spyOn(boardClient, "bindHelper").mockResolvedValue({
    agent_id: "claude:4321",
    pid: 4321,
    project_id: "proj-a",
  });
  vi.spyOn(boardClient, "unbindHelper").mockResolvedValue({ unbound: 1 });
}

export function dbDownError(): BoardV1Error {
  return new BoardV1Error(503, {
    error: {
      code: "db_unavailable",
      message: "central database is unreachable",
      details: {},
      request_id: "bff-0000000000000000",
    },
  });
}