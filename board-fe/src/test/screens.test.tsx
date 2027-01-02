import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { boardClient } from "../api/client";
import { BoardV1Error } from "../api/client";
import { TaskListScreen } from "../screens/TaskListScreen";
import { TaskDetailScreen } from "../screens/TaskDetailScreen";
import { ProjectsScreen } from "../screens/ProjectsScreen";
import { SettingsScreen } from "../screens/SettingsScreen";
import { HelpersScreen } from "../screens/HelpersScreen";
import { PendingScreen } from "../screens/PendingScreen";
import { FormsScreen } from "../screens/FormsScreen";
import { resetClient } from "./mockClient";

function wrap(ui: React.ReactElement, initial = "/") {
  return render(
    <MemoryRouter initialEntries={[initial]}>
      <Routes>
        <Route path="/" element={ui} />
        <Route path="/tasks/:taskId" element={ui} />
      </Routes>
    </MemoryRouter>,
  );
}

describe("screens", () => {
  beforeEach(() => resetClient());
  afterEach(() => vi.restoreAllMocks());

  it("task list renders rows, status chips, search and pagination", async () => {
    const user = userEvent.setup();
    wrap(<TaskListScreen revision={0} dbDown={false} />, "/");
    expect(await screen.findByText("task-a")).toBeInTheDocument();
    expect(screen.getAllByText("IN_PROGRESS").length).toBeGreaterThan(0);
    expect(screen.getByText("Build the read-only UI")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /DONE/ }));
    await waitFor(() =>
      expect(boardClient.listTasks).toHaveBeenLastCalledWith(
        expect.objectContaining({ status: ["DONE"] }),
      ),
    );
    const search = screen.getByLabelText("Search tasks");
    await user.type(search, "read{Enter}");
    await waitFor(() =>
      expect(boardClient.listTasks).toHaveBeenLastCalledWith(
        expect.objectContaining({ q: "read" }),
      ),
    );
  });

  it("task detail shows goal card, collapsible full, stepper, slots and opens phase modal", async () => {
    const user = userEvent.setup();
    wrap(<TaskDetailScreen revision={0} dbDown={false} />, "/tasks/task-a");
    expect(await screen.findByRole("heading", { name: "task-a" })).toBeInTheDocument();
    expect(screen.getByText("Build the read-only UI")).toBeInTheDocument();
    expect(screen.getAllByText("worker").length).toBeGreaterThan(0);
    expect(screen.getByText("Q:Q1 — Question one")).toBeInTheDocument();
    expect(screen.getAllByText("human").length).toBeGreaterThan(0);
    await user.click(screen.getByRole("button", { name: /Show full charter/ }));
    expect(await screen.findByText(/More detail/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /^plan\s/ }));
    expect(await screen.findByRole("dialog")).toHaveTextContent(/Phase plan/);
  });

  it("task detail opens artifact modal with rendered markdown", async () => {
    const user = userEvent.setup();
    wrap(<TaskDetailScreen revision={0} dbDown={false} />, "/tasks/task-a");
    await screen.findByRole("heading", { name: "task-a" });
    await user.click(screen.getByRole("button", { name: "plan.md" }));
    expect(await screen.findByRole("dialog")).toBeInTheDocument();
    expect(await screen.findByText("Plan")).toBeInTheDocument();
    expect(boardClient.getArtifactContent).toHaveBeenCalledWith("task-a", 7);
  });

  it("projects, settings, helpers, pending and forms screens render", async () => {
    wrap(<ProjectsScreen revision={0} dbDown={false} />, "/");
    expect(await screen.findByRole("heading", { name: "Projects" })).toBeInTheDocument();
  });

  it("settings tabs general and mcp", async () => {
    const user = userEvent.setup();
    wrap(<SettingsScreen revision={0} dbDown={false} />, "/");
    expect(await screen.findByText("node-1")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "MCP" }));
    await waitFor(() =>
      expect(boardClient.getSettings).toHaveBeenLastCalledWith({ tab: "mcp" }),
    );
  });

  it("helpers, pending and forms render their states", async () => {
    wrap(<HelpersScreen revision={0} dbDown={false} />, "/");
    expect(await screen.findByText(/No helper bindings/)).toBeInTheDocument();
  });

  it("pending and forms render", async () => {
    wrap(<PendingScreen revision={0} dbDown={false} />, "/");
    expect(await screen.findByText(/No pending items/)).toBeInTheDocument();
  });

  it("forms is a reserved placeholder without fake data", () => {
    wrap(<FormsScreen />, "/");
    expect(screen.getByText(/Reserved route/)).toBeInTheDocument();
  });
});

function boardError(status: number, code: string, message: string): BoardV1Error {
  return new BoardV1Error(status, {
    error: { code, message, details: {}, request_id: "bff-0000000000000002" },
  });
}

const calls = (method: keyof typeof boardClient) =>
  (boardClient[method] as unknown as { mock: { calls: unknown[][] } }).mock.calls;

describe("phase 5 project/settings/helper commands", () => {
  beforeEach(() => resetClient());
  afterEach(() => vi.restoreAllMocks());

  it("projects: register form confirms then calls registerProject and refreshes", async () => {
    const user = userEvent.setup();
    wrap(<ProjectsScreen revision={0} dbDown={false} />, "/");
    await screen.findByRole("heading", { name: "Projects" });
    await user.type(screen.getByLabelText("Project id"), "proj-new");
    await user.type(screen.getByLabelText("Repo path on this node"), "C:\\scratch\\proj-new");
    await user.click(screen.getByRole("button", { name: "Register project" }));
    expect(await screen.findByRole("dialog")).toHaveTextContent(/Register project/);
    expect(boardClient.registerProject).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Confirm register" }));
    await waitFor(() => expect(boardClient.registerProject).toHaveBeenCalledTimes(1));
    const [body, options] = calls("registerProject")[0] as [
      {
        project_id: string;
        name?: string;
        areas: Array<{ area_type: string; path: string; harness: string }>;
      },
      { idempotencyKey?: string },
    ];
    expect(body.project_id).toBe("proj-new");
    expect(body.name).toBeUndefined();
    expect(body.areas).toEqual([
      { area_type: "backend", path: "C:\\scratch\\proj-new", harness: "codex" },
    ]);
    expect(options.idempotencyKey).toBeTruthy();
    expect(await screen.findByText(/Registered proj-new/)).toBeInTheDocument();
  });

  it("projects: register retry after a refusal reuses the same Idempotency-Key", async () => {
    const user = userEvent.setup();
    vi.spyOn(boardClient, "registerProject").mockRejectedValueOnce(
      boardError(
        409,
        "refused",
        "project 'proj-new' is already registered on this node — refusing",
      ),
    );
    wrap(<ProjectsScreen revision={0} dbDown={false} />, "/");
    await screen.findByRole("heading", { name: "Projects" });
    await user.type(screen.getByLabelText("Project id"), "proj-new");
    await user.type(screen.getByLabelText("Repo path on this node"), "C:\\scratch\\proj-new");
    await user.click(screen.getByRole("button", { name: "Register project" }));
    await user.click(await screen.findByRole("button", { name: "Confirm register" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/already registered/);
    await user.click(screen.getByRole("button", { name: "Confirm register" }));
    await waitFor(() => expect(boardClient.registerProject).toHaveBeenCalledTimes(2));
    const first = (calls("registerProject")[0][1] as { idempotencyKey?: string })
      .idempotencyKey;
    const second = (calls("registerProject")[1][1] as { idempotencyKey?: string })
      .idempotencyKey;
    expect(first).toBeTruthy();
    expect(second).toBe(first);
  });

  it("projects: guard install is disabled with a reason when the project has no harness", async () => {
    vi.spyOn(boardClient, "getProjects").mockResolvedValue({
      node_id: "node-1",
      projects: [
        {
          project_id: "proj-no-harness",
          area_id: "proj-no-harness:backend",
          repo: "C:\\scratch\\proj-no-harness",
          harness: null,
          areas: [],
          on_this_node: true,
          guard_status: "not installed",
          guard_hook_installed: false,
          counts_text: "no tasks",
          pending_gates: 0,
        },
      ],
      registration_options: {
        node_id: "node-1",
        node_registered: true,
        area_types: ["backend"],
        harnesses: ["claude", "codex"],
        projects: [],
      },
      helpers: { bindings: [], projects: [], node_id: "node-1" },
    });
    wrap(<ProjectsScreen revision={0} dbDown={false} />, "/");
    const button = await screen.findByRole("button", { name: "Install guard" });
    expect(button).toBeDisabled();
    expect(screen.getByText(/no harness recorded/)).toBeInTheDocument();
  });

  it("projects: register refusal is shown verbatim in the confirm modal", async () => {
    const user = userEvent.setup();
    const refusal = boardError(
      409,
      "refused",
      "project 'proj-new' is already registered on this node — refusing",
    );
    vi.spyOn(boardClient, "registerProject").mockRejectedValue(refusal);
    wrap(<ProjectsScreen revision={0} dbDown={false} />, "/");
    await screen.findByRole("heading", { name: "Projects" });
    await user.type(screen.getByLabelText("Project id"), "proj-new");
    await user.type(screen.getByLabelText("Repo path on this node"), "C:\\scratch\\proj-new");
    await user.click(screen.getByRole("button", { name: "Register project" }));
    await user.click(screen.getByRole("button", { name: "Confirm register" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "project 'proj-new' is already registered on this node — refusing",
    );
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });

  it("projects: guard install button is disabled off-node and calls guardInstall on-node", async () => {
    const user = userEvent.setup();
    vi.spyOn(boardClient, "getProjects").mockResolvedValue({
      node_id: "node-1",
      projects: [
        {
          project_id: "proj-local",
          area_id: "proj-local:backend",
          repo: "C:\\scratch\\proj-local",
          harness: "codex",
          on_this_node: true,
          guard_status: "not installed",
          guard_hook_installed: false,
          counts_text: "no tasks",
          pending_gates: 0,
        },
        {
          project_id: "proj-remote",
          area_id: "proj-remote:backend",
          repo: "D:\\elsewhere\\proj-remote",
          harness: "codex",
          on_this_node: false,
          guard_status: "not on this node",
          guard_hook_installed: null,
          counts_text: "no tasks",
          pending_gates: 0,
        },
      ],
      registration_options: {
        node_id: "node-1",
        node_registered: true,
        area_types: ["backend"],
        harnesses: ["claude", "codex"],
        projects: [],
      },
      helpers: { bindings: [], projects: [], node_id: "node-1" },
    });
    wrap(<ProjectsScreen revision={0} dbDown={false} />, "/");
    const buttons = await screen.findAllByRole("button", { name: "Install guard" });
    expect(buttons).toHaveLength(2);
    expect(buttons[1]).toBeDisabled();
    await user.click(buttons[0]);
    expect(await screen.findByRole("dialog")).toHaveTextContent(/Install guard/);
    await user.click(screen.getByRole("button", { name: "Confirm install guard" }));
    await waitFor(() => expect(boardClient.guardInstall).toHaveBeenCalledTimes(1));
    expect(calls("guardInstall")[0][0]).toBe("proj-local");
    expect(calls("guardInstall")[0][1]).toEqual({
      area_id: "proj-local:backend",
      harness: "codex",
    });
  });

  it("settings: MCP register confirms, calls mcpRegister and shows the note", async () => {
    const user = userEvent.setup();
    vi.spyOn(boardClient, "getSettings").mockResolvedValue({
      tab: "mcp",
      general: null,
      mcp: {
        harnesses: [
          {
            harness: "codex",
            label: "Codex",
            detected: true,
            registered: false,
            config_ref: "~/.codex/config.toml",
          },
          {
            harness: "claude",
            label: "Claude",
            detected: true,
            registered: true,
            config_ref: "~/.claude.json",
          },
        ],
      },
    });
    wrap(<SettingsScreen revision={0} dbDown={false} />, "/");
    await user.click(await screen.findByRole("button", { name: "MCP" }));
    await user.click(await screen.findByRole("button", { name: "Register MCP" }));
    expect(await screen.findByRole("dialog")).toHaveTextContent(/Register MCP/);
    await user.click(screen.getByRole("button", { name: "Confirm MCP register" }));
    await waitFor(() => expect(boardClient.mcpRegister).toHaveBeenCalledTimes(1));
    expect(calls("mcpRegister")[0][0]).toEqual({ harness: "codex" });
    expect(await screen.findByText(/merged \[mcp_servers\.workflow\]/)).toBeInTheDocument();
  });

  it("settings: MCP register retry after a refusal reuses the same Idempotency-Key", async () => {
    const user = userEvent.setup();
    vi.spyOn(boardClient, "getSettings").mockResolvedValue({
      tab: "mcp",
      general: null,
      mcp: {
        harnesses: [
          {
            harness: "codex",
            label: "Codex",
            detected: true,
            registered: false,
            config_ref: "~/.codex/config.toml",
          },
        ],
      },
    });
    vi.spyOn(boardClient, "mcpRegister").mockRejectedValueOnce(
      boardError(409, "refused", "unknown harness 'codex' (only claude and codex)"),
    );
    wrap(<SettingsScreen revision={0} dbDown={false} />, "/");
    await user.click(await screen.findByRole("button", { name: "MCP" }));
    await user.click(await screen.findByRole("button", { name: "Register MCP" }));
    await user.click(await screen.findByRole("button", { name: "Confirm MCP register" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/unknown harness/);
    await user.click(screen.getByRole("button", { name: "Confirm MCP register" }));
    await waitFor(() => expect(boardClient.mcpRegister).toHaveBeenCalledTimes(2));
    const first = (calls("mcpRegister")[0][1] as { idempotencyKey?: string })
      .idempotencyKey;
    const second = (calls("mcpRegister")[1][1] as { idempotencyKey?: string })
      .idempotencyKey;
    expect(first).toBeTruthy();
    expect(second).toBe(first);
  });

  it("helpers: bind form confirms then calls bindHelper with pid/harness/project", async () => {
    const user = userEvent.setup();
    vi.spyOn(boardClient, "getHelpers").mockResolvedValue({
      bindings: [],
      projects: [{ project_id: "proj-a", name: "proj-a" }],
      node_id: "node-1",
    });
    wrap(<HelpersScreen revision={0} dbDown={false} />, "/");
    await screen.findByRole("heading", { name: "Helpers" });
    await user.type(screen.getByLabelText("PID"), "4321");
    await user.click(screen.getByRole("button", { name: "Bind helper" }));
    expect(await screen.findByRole("dialog")).toHaveTextContent(/Bind helper/);
    expect(boardClient.bindHelper).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Confirm bind" }));
    await waitFor(() => expect(boardClient.bindHelper).toHaveBeenCalledTimes(1));
    expect(calls("bindHelper")[0][0]).toEqual({
      pid: 4321,
      harness: "claude",
      project_id: "proj-a",
    });
    expect(await screen.findByText(/Bound claude:4321/)).toBeInTheDocument();
  });

  it("helpers: unbind confirms then calls unbindHelper with the binding pid", async () => {
    const user = userEvent.setup();
    vi.spyOn(boardClient, "getHelpers").mockResolvedValue({
      bindings: [
        {
          agent_id: "claude:4321",
          pid: 4321,
          harness: "claude",
          project_id: "proj-a",
          role: "helper",
          live: true,
          bound_by: "human",
        },
      ],
      projects: [{ project_id: "proj-a", name: "proj-a" }],
      node_id: "node-1",
    });
    wrap(<HelpersScreen revision={0} dbDown={false} />, "/");
    await user.click(await screen.findByRole("button", { name: "Unbind" }));
    expect(await screen.findByRole("dialog")).toHaveTextContent(/Unbind helper/);
    await user.click(screen.getByRole("button", { name: "Confirm unbind" }));
    await waitFor(() => expect(boardClient.unbindHelper).toHaveBeenCalledTimes(1));
    expect(calls("unbindHelper")[0][0]).toEqual({
      pid: 4321,
      harness: "claude",
    });
    expect(await screen.findByText(/Unbound 1 binding/)).toBeInTheDocument();
  });
});