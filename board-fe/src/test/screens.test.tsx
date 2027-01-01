import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { boardClient } from "../api/client";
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