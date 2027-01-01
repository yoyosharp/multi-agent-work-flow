import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import { BoardV1Error, boardClient } from "../api/client";
import type { TaskDetailResponse } from "../api/board-v1-client";
import { DashboardScreen } from "../screens/DashboardScreen";
import { PendingScreen } from "../screens/PendingScreen";
import { TaskDetailScreen } from "../screens/TaskDetailScreen";
import { taskDetailFixture } from "./fixtures";
import { dbDownError, resetClient } from "./mockClient";

function detailWith(local: Partial<TaskDetailResponse>): TaskDetailResponse {
  const base = JSON.parse(JSON.stringify(taskDetailFixture)) as TaskDetailResponse;
  return { ...base, ...local };
}

function boardError(
  status: number,
  code: string,
  message: string,
  details: Record<string, unknown> = {},
): BoardV1Error {
  return new BoardV1Error(status, {
    error: { code, message, details, request_id: "bff-0000000000000001" },
  });
}

function wrapDetail(initial = "/tasks/task-a") {
  return render(
    <MemoryRouter initialEntries={[initial]}>
      <Routes>
        <Route path="/tasks/:taskId" element={<TaskDetailScreen revision={0} dbDown={false} />} />
      </Routes>
    </MemoryRouter>,
  );
}

const calls = (method: keyof typeof boardClient) =>
  (boardClient[method] as unknown as { mock: { calls: unknown[][] } }).mock.calls;

class FakeEventSource {
  static instances: FakeEventSource[] = [];
  onopen: ((ev: Event) => void) | null = null;
  onerror: ((ev: Event) => void) | null = null;
  listeners: Record<string, ((ev: MessageEvent) => void)[]> = {};
  closed = false;
  url: string;
  constructor(url: string) {
    this.url = url;
    FakeEventSource.instances.push(this);
  }
  addEventListener(type: string, cb: (ev: MessageEvent) => void) {
    (this.listeners[type] ??= []).push(cb);
  }
  close() {
    this.closed = true;
  }
}

const twoSlots: TaskDetailResponse["slots"] = [
  {
    slot_type: "Q",
    slot_ref: "Q1",
    slot_id: 11,
    label: "Question one",
    phase: "plan",
    area_id: "implicit:proj",
    status: "OPEN",
    value: "",
    updated_at: 1766299000,
    author: "worker",
    filled_by: null,
    attempts: 1,
    form_field: "",
    legacy_ref: "11",
  },
  {
    slot_type: "Q",
    slot_ref: "Q2",
    slot_id: 12,
    label: "Question two",
    phase: "impl",
    area_id: "implicit:proj",
    status: "OPEN",
    value: "",
    updated_at: 1766299100,
    author: "worker",
    filled_by: null,
    attempts: 1,
    form_field: "",
    legacy_ref: "12",
  },
];

describe("command surface", () => {
  beforeEach(() => resetClient());
  afterEach(() => vi.restoreAllMocks());

  it("groups slots by area and phase and submits the whole batch in one call", async () => {
    const user = userEvent.setup();
    vi.spyOn(boardClient, "getTask").mockResolvedValue(detailWith({ slots: twoSlots }));
    wrapDetail();
    expect(await screen.findByRole("heading", { name: "Human slots (0 changed)" })).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Slots implicit:proj plan" })).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Slots implicit:proj impl" })).toBeInTheDocument();
    await user.type(screen.getByLabelText("slot Q:Q1"), "first answer");
    await user.type(screen.getByLabelText("slot Q:Q2"), "second answer");
    expect(screen.getByRole("heading", { name: "Human slots (2 changed)" })).toBeInTheDocument();
    expect(boardClient.submitSlots).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Submit slots" }));
    await waitFor(() => expect(boardClient.submitSlots).toHaveBeenCalledTimes(1));
    const [taskId, body, options] = calls("submitSlots")[0] as [
      string,
      { answers: Array<Record<string, unknown>> },
      { idempotencyKey?: string },
    ];
    expect(taskId).toBe("task-a");
    expect(body.answers).toHaveLength(2);
    expect(body.answers[0]).toMatchObject({
      slot_type: "Q",
      slot_id: 11,
      slot_ref: "Q1",
      value: "first answer",
      base_updated_at: 1766299000,
    });
    expect(body.answers[1]).toMatchObject({
      slot_type: "Q",
      slot_id: 12,
      slot_ref: "Q2",
      value: "second answer",
      base_updated_at: 1766299100,
    });
    expect(options.idempotencyKey).toBeTruthy();
    await waitFor(() => expect(calls("getTask").length).toBeGreaterThan(1));
  });

  it("reuses the same Idempotency-Key when retrying after a refusal", async () => {
    const user = userEvent.setup();
    vi.spyOn(boardClient, "getTask").mockResolvedValue(detailWith({ slots: twoSlots }));
    vi.spyOn(boardClient, "submitSlots")
      .mockRejectedValueOnce(boardError(409, "refused", "task is CANCEL — no commands"))
      .mockResolvedValueOnce({ applied: [], skipped: [], task_status: "IN_PROGRESS" });
    wrapDetail();
    await screen.findByRole("heading", { name: "Human slots (0 changed)" });
    await user.type(screen.getByLabelText("slot Q:Q1"), "first answer");
    await user.click(screen.getByRole("button", { name: "Submit slots" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("task is CANCEL — no commands");
    await user.click(screen.getByRole("button", { name: "Submit slots" }));
    await waitFor(() => expect(boardClient.submitSlots).toHaveBeenCalledTimes(2));
    const first = (calls("submitSlots")[0][2] as { idempotencyKey?: string }).idempotencyKey;
    const second = (calls("submitSlots")[1][2] as { idempotencyKey?: string }).idempotencyKey;
    expect(first).toBeTruthy();
    expect(second).toBe(first);
  });

  it("shows the stale-slot diff and reloads the fresh base on re-submit", async () => {
    const user = userEvent.setup();
    vi.spyOn(boardClient, "getTask").mockResolvedValue(detailWith({ slots: twoSlots }));
    vi.spyOn(boardClient, "submitSlots").mockRejectedValue(
      boardError(409, "stale_slot", "Q1 changed since this screen loaded", {
        slot_ref: "Q1",
        current_value: "value written elsewhere",
        updated_at: 1766299500,
      }),
    );
    wrapDetail();
    await screen.findByRole("heading", { name: "Human slots (0 changed)" });
    await user.type(screen.getByLabelText("slot Q:Q1"), "my draft");
    await user.click(screen.getByRole("button", { name: "Submit slots" }));
    const dialog = await screen.findByRole("dialog", { name: "Slot changed since this screen loaded" });
    expect(dialog).toHaveTextContent("Q1");
    expect(dialog).toHaveTextContent("value written elsewhere");
    expect(dialog).toHaveTextContent("my draft");
    const before = calls("getTask").length;
    await user.click(
      screen.getByRole("button", { name: "Reload current values (keep my draft)" }),
    );
    await waitFor(() => expect(calls("getTask").length).toBeGreaterThan(before));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.getByLabelText("slot Q:Q1")).toHaveValue("my draft");
  });

  it("keeps the draft and allows an explicit re-submit after the stale reload", async () => {
    const user = userEvent.setup();
    vi.spyOn(boardClient, "getTask").mockResolvedValue(detailWith({ slots: twoSlots }));
    vi.spyOn(boardClient, "submitSlots")
      .mockRejectedValueOnce(
        boardError(409, "stale_slot", "Q1 changed", { slot_ref: "Q1", current_value: "x", updated_at: 1 }),
      )
      .mockResolvedValueOnce({ applied: [], skipped: [], task_status: "IN_PROGRESS" });
    wrapDetail();
    await screen.findByRole("heading", { name: "Human slots (0 changed)" });
    await user.type(screen.getByLabelText("slot Q:Q1"), "my draft");
    await user.click(screen.getByRole("button", { name: "Submit slots" }));
    await screen.findByRole("dialog");
    await user.click(screen.getByRole("button", { name: "Reload current values (keep my draft)" }));
    await user.click(screen.getByRole("button", { name: "Submit slots" }));
    await waitFor(() => expect(boardClient.submitSlots).toHaveBeenCalledTimes(2));
    const keys = calls("submitSlots").map(
      (call) => (call[2] as { idempotencyKey?: string }).idempotencyKey,
    );
    expect(keys[0]).not.toBe(keys[1]);
  });

  it("submits the gate form in one fill+release call", async () => {
    const user = userEvent.setup();
    vi.spyOn(boardClient, "getTask").mockResolvedValue(
      detailWith({
        gate_form: {
          gate_name: "plan-approval",
          is_human_decision: true,
          mode: "human",
          verdicts: ["APPROVE", "REJECT"],
        },
      }),
    );
    wrapDetail();
    expect(await screen.findByRole("heading", { name: "Gate form — plan-approval" })).toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("Gate verdict"), "APPROVE");
    await user.clear(screen.getByLabelText("Decided by"));
    await user.type(screen.getByLabelText("Decided by"), "human");
    await user.click(screen.getByRole("button", { name: "Submit gate" }));
    await waitFor(() => expect(boardClient.fillReleaseGate).toHaveBeenCalledTimes(1));
    const [body, options] = calls("fillReleaseGate")[0] as [
      Record<string, unknown>,
      { idempotencyKey?: string },
    ];
    expect(body).toMatchObject({
      task_id: "task-a",
      gate: "plan-approval",
      verdict: "APPROVE",
      decided_by: "human",
    });
    expect(body.expires_at).toBeUndefined();
    expect(options.idempotencyKey).toBeTruthy();
  });

  it("hides the gate form when the gate is not a human decision", async () => {
    wrapDetail();
    await screen.findByRole("heading", { name: "Human slots (0 changed)" });
    expect(screen.queryByRole("heading", { name: /Gate form/ })).not.toBeInTheDocument();
  });

  it("releases a HELD decision", async () => {
    const user = userEvent.setup();
    vi.spyOn(boardClient, "getTask").mockResolvedValue(
      detailWith({
        decisions: [
          {
            decision_id: 88,
            gate: "plan-approval",
            verdict: "APPROVE",
            status: "HELD",
            decided_by: "human",
          },
        ],
      }),
    );
    wrapDetail();
    await screen.findByRole("heading", { name: "Human slots (0 changed)" });
    await user.click(screen.getByRole("button", { name: "Release" }));
    await waitFor(() => expect(boardClient.releaseGateDecision).toHaveBeenCalledTimes(1));
    const [decisionId, body, options] = calls("releaseGateDecision")[0] as [
      number,
      Record<string, unknown>,
      { idempotencyKey?: string },
    ];
    expect(decisionId).toBe(88);
    expect(body).toEqual({});
    expect(options.idempotencyKey).toBeTruthy();
  });

  it("confirms park, then calls parkTask with a fresh key", async () => {
    const user = userEvent.setup();
    vi.spyOn(boardClient, "getTask").mockResolvedValue(
      detailWith({ actions: { can_park: true, can_resume: false, can_cancel: true, can_spawn: true } }),
    );
    wrapDetail();
    await screen.findByRole("heading", { name: "Human slots (0 changed)" });
    await user.click(screen.getByRole("button", { name: "Park (ON_STALE)" }));
    expect(await screen.findByRole("dialog", { name: "Park task" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Confirm park" }));
    await waitFor(() => expect(boardClient.parkTask).toHaveBeenCalledTimes(1));
    expect(calls("parkTask")[0][0]).toBe("task-a");
    expect((calls("parkTask")[0][2] as { idempotencyKey?: string }).idempotencyKey).toBeTruthy();
  });

  it("resumes an ON_STALE task directly", async () => {
    const user = userEvent.setup();
    vi.spyOn(boardClient, "getTask").mockResolvedValue(
      detailWith({
        task: { ...taskDetailFixture.task, status: "ON_STALE" },
        actions: { can_park: false, can_resume: true, can_cancel: true, can_spawn: false },
      }),
    );
    wrapDetail();
    await screen.findByRole("heading", { name: "Human slots (0 changed)" });
    await user.click(screen.getByRole("button", { name: "Resume (ON_STALE → phase status)" }));
    await waitFor(() => expect(boardClient.resumeTask).toHaveBeenCalledTimes(1));
    expect(calls("resumeTask")[0][0]).toBe("task-a");
  });

  it("cancels with the human reason as evidence", async () => {
    const user = userEvent.setup();
    vi.spyOn(boardClient, "getTask").mockResolvedValue(
      detailWith({ actions: { can_park: true, can_resume: false, can_cancel: true, can_spawn: true } }),
    );
    wrapDetail();
    await screen.findByRole("heading", { name: "Human slots (0 changed)" });
    await user.click(screen.getByRole("button", { name: "Cancel task (human order)" }));
    expect(await screen.findByRole("dialog", { name: "Cancel task" })).toBeInTheDocument();
    await user.type(screen.getByLabelText("Cancel reason"), "stale duplicate");
    await user.click(screen.getByRole("button", { name: "Confirm cancel" }));
    await waitFor(() => expect(boardClient.cancelTask).toHaveBeenCalledTimes(1));
    expect(calls("cancelTask")[0][0]).toBe("task-a");
    expect(calls("cancelTask")[0][1]).toEqual({ evidence: "stale duplicate" });
  });

  it("disables spawn with the refusal reason from TaskActions", async () => {
    vi.spyOn(boardClient, "getTask").mockResolvedValue(
      detailWith({
        actions: {
          can_park: false,
          can_resume: false,
          can_cancel: true,
          can_spawn: false,
          refusals: { spawn: "node 'node-1' is paused — resume the node first" },
          spawn: { allowed: false, reason: "node 'node-1' is paused — resume the node first" },
        },
      }),
    );
    wrapDetail();
    await screen.findByRole("heading", { name: "Human slots (0 changed)" });
    expect(screen.getByRole("button", { name: "Spawn worker" })).toBeDisabled();
    expect(screen.getByTestId("spawn-reason")).toHaveTextContent(
      "node 'node-1' is paused — resume the node first",
    );
  });

  it("spawns a worker after confirm with the chosen phase", async () => {
    const user = userEvent.setup();
    vi.spyOn(boardClient, "getTask").mockResolvedValue(
      detailWith({
        actions: {
          can_park: false,
          can_resume: false,
          can_cancel: true,
          can_spawn: true,
          spawn: { allowed: true, phase: "impl", area_id: "implicit:proj", role: "worker" },
        },
      }),
    );
    wrapDetail();
    await screen.findByRole("heading", { name: "Human slots (0 changed)" });
    await user.click(screen.getByRole("button", { name: "Spawn worker" }));
    expect(await screen.findByRole("dialog", { name: "Spawn worker" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Confirm spawn" }));
    await waitFor(() => expect(boardClient.spawnTaskWorker).toHaveBeenCalledTimes(1));
    const [taskId, body, options] = calls("spawnTaskWorker")[0] as [
      string,
      Record<string, unknown>,
      { idempotencyKey?: string },
    ];
    expect(taskId).toBe("task-a");
    expect(body).toMatchObject({ phase: "impl", area_id: "implicit:proj" });
    expect(options.idempotencyKey).toBeTruthy();
  });

  it("disables spawn confirm with a visible reason when the spawn phase is empty", async () => {
    const user = userEvent.setup();
    vi.spyOn(boardClient, "getTask").mockResolvedValue(
      detailWith({
        actions: {
          can_park: false,
          can_resume: false,
          can_cancel: true,
          can_spawn: true,
          spawn: { allowed: true, phase: "impl", area_id: "implicit:proj", role: "worker" },
        },
      }),
    );
    wrapDetail();
    await screen.findByRole("heading", { name: "Human slots (0 changed)" });
    const phaseInput = screen.getByLabelText("Spawn phase");
    await user.clear(phaseInput);
    expect(phaseInput).toHaveValue("");
    expect(screen.getByRole("button", { name: "Spawn worker" })).toBeDisabled();
    expect(screen.getByTestId("spawn-phase-reason")).toHaveTextContent(
      "spawn phase is required — enter the phase to spawn",
    );
    expect(boardClient.spawnTaskWorker).not.toHaveBeenCalled();
  });
  it("makes a cancelled task read-only", async () => {
    vi.spyOn(boardClient, "getTask").mockResolvedValue(
      detailWith({
        task: { ...taskDetailFixture.task, status: "CANCEL" },
        slots: twoSlots,
        actions: { can_park: true, can_resume: false, can_cancel: true, can_spawn: true },
      }),
    );
    wrapDetail();
    await screen.findByRole("heading", { name: "Human slots (0 changed)" });
    expect(screen.getAllByText(/read-only/i).length).toBeGreaterThan(0);
    expect(screen.getByLabelText("slot Q:Q1")).toBeDisabled();
    expect(screen.getByRole("button", { name: "Submit slots" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Park (ON_STALE)" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Cancel task (human order)" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Spawn worker" })).toBeDisabled();
  });

  it("shows a refusal banner verbatim when a task action is refused", async () => {
    const user = userEvent.setup();
    vi.spyOn(boardClient, "getTask").mockResolvedValue(
      detailWith({ actions: { can_park: true, can_resume: false, can_cancel: true, can_spawn: true } }),
    );
    vi.spyOn(boardClient, "parkTask").mockRejectedValue(
      boardError(409, "refused", "task has a live claim (worker codex:1) — park refused"),
    );
    wrapDetail();
    await screen.findByRole("heading", { name: "Human slots (0 changed)" });
    await user.click(screen.getByRole("button", { name: "Park (ON_STALE)" }));
    await user.click(screen.getByRole("button", { name: "Confirm park" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "task has a live claim (worker codex:1) — park refused",
    );
    expect(calls("getTask").length).toBe(1);
  });
});

describe("pending area commands", () => {
  beforeEach(() => resetClient());
  afterEach(() => vi.restoreAllMocks());

  const pendingFixture = {
    available: true,
    items: [
      {
        pending_id: 4,
        state: "PENDING",
        source: "idea",
        project_id: "proj",
        body: "do the thing",
        updated_at: 1766299000,
      },
    ],
  };

  function wrapPending() {
    return render(
      <MemoryRouter initialEntries={["/pending"]}>
        <Routes>
          <Route path="/pending" element={<PendingScreen revision={0} dbDown={false} />} />
        </Routes>
      </MemoryRouter>,
    );
  }

  it("promotes a pending item only after explicit confirm", async () => {
    const user = userEvent.setup();
    vi.spyOn(boardClient, "getPendingArea").mockResolvedValue(pendingFixture);
    wrapPending();
    expect(await screen.findByText("do the thing")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Promote" }));
    expect(await screen.findByRole("dialog", { name: "Promote pending #4" })).toBeInTheDocument();
    expect(boardClient.promotePendingItem).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Confirm promote" }));
    await waitFor(() => expect(boardClient.promotePendingItem).toHaveBeenCalledTimes(1));
    expect(calls("promotePendingItem")[0][0]).toBe(4);
    expect(calls("promotePendingItem")[0][1]).toEqual({});
    expect((calls("promotePendingItem")[0][2] as { idempotencyKey?: string }).idempotencyKey).toBeTruthy();
    await waitFor(() => expect(calls("getPendingArea").length).toBe(2));
  });

  it("dismisses a pending item with an optional reason", async () => {
    const user = userEvent.setup();
    vi.spyOn(boardClient, "getPendingArea").mockResolvedValue(pendingFixture);
    wrapPending();
    await screen.findByText("do the thing");
    await user.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(await screen.findByRole("dialog", { name: "Dismiss pending #4" })).toBeInTheDocument();
    await user.type(screen.getByLabelText("Dismiss reason"), "duplicate of #2");
    await user.click(screen.getByRole("button", { name: "Confirm dismiss" }));
    await waitFor(() => expect(boardClient.dismissPendingItem).toHaveBeenCalledTimes(1));
    expect(calls("dismissPendingItem")[0][0]).toBe(4);
    expect(calls("dismissPendingItem")[0][1]).toEqual({ reason: "duplicate of #2" });
    await waitFor(() => expect(calls("getPendingArea").length).toBe(2));
  });
});

describe("node pause commands", () => {
  beforeEach(() => resetClient());
  afterEach(() => vi.restoreAllMocks());

  function wrapDashboard() {
    return render(
      <MemoryRouter initialEntries={["/"]}>
        <Routes>
          <Route
            path="/"
            element={<DashboardScreen bootstrap={null} revision={0} dbDown={false} />}
          />
        </Routes>
      </MemoryRouter>,
    );
  }

  it("pauses the node after confirm and refetches the dashboard", async () => {
    const user = userEvent.setup();
    wrapDashboard();
    await screen.findByRole("heading", { name: "Node pause" });
    await user.click(screen.getByRole("button", { name: "Pause node…" }));
    expect(await screen.findByRole("dialog", { name: "Pause node" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Confirm pause" }));
    await waitFor(() => expect(boardClient.pauseNode).toHaveBeenCalledTimes(1));
    expect(calls("pauseNode")[0][0]).toEqual({});
    expect((calls("pauseNode")[0][1] as { idempotencyKey?: string }).idempotencyKey).toBeTruthy();
    await waitFor(() => expect(calls("getDashboard").length).toBeGreaterThan(1));
  });

  it("resumes a paused node directly", async () => {
    const user = userEvent.setup();
    const { dashboardFixture } = await import("./fixtures");
    const paused = JSON.parse(JSON.stringify(dashboardFixture)) as typeof dashboardFixture;
    paused.node_pause.paused = true;
    paused.node_pause.mode = "paused";
    paused.node_pause.paused_by = "human";
    paused.node_pause.paused_at = 1766300000;
    vi.spyOn(boardClient, "getDashboard").mockResolvedValue(paused);
    wrapDashboard();
    await screen.findByRole("heading", { name: "Node pause" });
    await user.click(screen.getByRole("button", { name: "Resume node" }));
    await waitFor(() => expect(boardClient.resumeNode).toHaveBeenCalledTimes(1));
    expect(calls("resumeNode")[0][0]).toEqual({});
  });
});

describe("shell command wiring", () => {
  beforeEach(() => {
    resetClient();
    localStorage.clear();
    document.documentElement.removeAttribute("data-theme");
    FakeEventSource.instances = [];
    vi.stubGlobal("EventSource", FakeEventSource);
  });
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  function renderApp(initial = "/") {
    return render(
      <MemoryRouter initialEntries={[initial]}>
        <App />
      </MemoryRouter>,
    );
  }

  it("holds the CSRF token from bootstrap in the shell client", async () => {
    const spy = vi.spyOn(boardClient, "setCsrfToken");
    renderApp("/");
    await waitFor(() =>
      expect(spy).toHaveBeenCalledWith("token-abc-1234567890"),
    );
  });

  it("flips the shell to the fail-closed db-down banner when a command returns 503", async () => {
    const user = userEvent.setup();
    vi.spyOn(boardClient, "getTask").mockResolvedValue(detailWith({ slots: twoSlots }));
    vi.spyOn(boardClient, "submitSlots").mockRejectedValue(dbDownError());
    renderApp("/tasks/task-a");
    await screen.findByRole("heading", { name: "Human slots (0 changed)" });
    await user.type(screen.getByLabelText("slot Q:Q1"), "answer");
    await user.click(screen.getByRole("button", { name: "Submit slots" }));
    await waitFor(() =>
      expect(screen.getByText(/Database unreachable/)).toBeInTheDocument(),
    );
    expect(screen.getByText(/fail-closed/)).toBeInTheDocument();
  });
});