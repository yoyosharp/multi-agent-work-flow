import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import { BoardV1Error, boardClient } from "../api/client";
import { dbDownError, resetClient } from "./mockClient";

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
  emit(type: string, data: unknown) {
    for (const cb of this.listeners[type] ?? []) {
      cb({ data: JSON.stringify(data) } as MessageEvent);
    }
  }
}

function renderApp(initial = "/") {
  return render(
    <MemoryRouter initialEntries={[initial]}>
      <App />
    </MemoryRouter>,
  );
}

describe("shell", () => {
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

  it("renders the sidebar navigation and dashboard KPIs", async () => {
    renderApp("/");
    expect(await screen.findByRole("heading", { name: "Dashboard" })).toBeInTheDocument();
    for (const label of ["Dashboard", "Tasks", "Projects", "Settings", "Helpers", "Pending", "Forms"]) {
      expect(screen.getAllByText(label).length).toBeGreaterThan(0);
    }
    expect(await screen.findByText("Total tasks")).toBeInTheDocument();
    expect(await screen.findByText("Pending gates", { selector: ".kpi-label" })).toBeInTheDocument();
  });

  it("toggles theme dark/light and persists to localStorage", async () => {
    const user = userEvent.setup();
    renderApp("/");
    const toggle = await screen.findByRole("button", { name: "Toggle theme" });
    expect(document.documentElement.getAttribute("data-theme")).toBe("light");
    await user.click(toggle);
    await waitFor(() =>
      expect(document.documentElement.getAttribute("data-theme")).toBe("dark"),
    );
    expect(localStorage.getItem("board.theme")).toBe("dark");
    await user.click(toggle);
    await waitFor(() =>
      expect(document.documentElement.getAttribute("data-theme")).toBe("light"),
    );
    expect(localStorage.getItem("board.theme")).toBe("light");
  });

  it("shows the DB-down fail-closed banner on 503 bootstrap", async () => {
    vi.spyOn(boardClient, "bootstrap").mockRejectedValue(dbDownError());
    vi.spyOn(boardClient, "getDashboard").mockRejectedValue(dbDownError());
    vi.spyOn(boardClient, "getSummary").mockRejectedValue(dbDownError());
    vi.spyOn(boardClient, "getStatus").mockRejectedValue(dbDownError());
    renderApp("/");
    expect(await screen.findByRole("alert")).toHaveTextContent(/Database unreachable/);
    expect(await screen.findByText(/fail-closed/)).toBeInTheDocument();
  });

  it("opens EventSource on the same-origin events URL and refetches on invalidate", async () => {
    renderApp("/");
    await screen.findByRole("heading", { name: "Dashboard" });
    await waitFor(() => expect(FakeEventSource.instances.length).toBeGreaterThan(0));
    const source = FakeEventSource.instances[0];
    expect(source.url).toBe("/api/board/v1/events");
    const calls = () => (boardClient.getDashboard as unknown as { mock: { calls: unknown[] } }).mock.calls.length;
    const before = calls();
    act(() => {
      source.onopen?.(new Event("open"));
      source.emit("board.invalidate", {
        scopes: ["dashboard"],
        reason: "db_poll",
        at: 1766300000,
      });
    });
    await waitFor(() => expect(calls()).toBeGreaterThan(before));
  });

  it("subscribes to the open task scope and refetches on artifacts-only invalidate", async () => {
    renderApp("/tasks/task-a");
    expect(await screen.findByRole("heading", { name: "task-a" })).toBeInTheDocument();
    await waitFor(() => expect(FakeEventSource.instances.length).toBeGreaterThan(0));
    const source = FakeEventSource.instances[0];
    const calls = () => (boardClient.getTask as unknown as { mock: { calls: unknown[] } }).mock.calls.length;
    const before = calls();
    act(() => {
      source.emit("board.invalidate", {
        scopes: ["task:task-a"],
        reason: "db_poll",
        at: 1766300000,
      });
    });
    await waitFor(() => expect(calls()).toBeGreaterThan(before));
  });

  it("ignores invalidate events for another task scope", async () => {
    renderApp("/tasks/task-a");
    expect(await screen.findByRole("heading", { name: "task-a" })).toBeInTheDocument();
    await waitFor(() => expect(FakeEventSource.instances.length).toBeGreaterThan(0));
    const source = FakeEventSource.instances[0];
    const calls = () => (boardClient.getTask as unknown as { mock: { calls: unknown[] } }).mock.calls.length;
    const before = calls();
    act(() => {
      source.emit("board.invalidate", {
        scopes: ["task:task-other"],
        reason: "db_poll",
        at: 1766300000,
      });
    });
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 60));
    });
    expect(calls()).toBe(before);
  });

  it("keeps the SSE/polling fallback enabled when bootstrap fails non-503", async () => {
    vi.spyOn(boardClient, "bootstrap").mockRejectedValue(
      new BoardV1Error(500, {
        error: {
          code: "internal_error",
          message: "bootstrap exploded",
          details: {},
          request_id: "bff-0000000000000001",
        },
      }),
    );
    renderApp("/");
    await waitFor(() => expect(FakeEventSource.instances.length).toBeGreaterThan(0));
    expect(await screen.findByRole("status")).toHaveTextContent("bootstrap exploded");
  });

  it("shows reconnecting and polls on SSE error", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      renderApp("/");
      await screen.findByRole("heading", { name: "Dashboard" });
      await waitFor(() => expect(FakeEventSource.instances.length).toBeGreaterThan(0));
      const source = FakeEventSource.instances[0];
      act(() => {
        source.onerror?.(new Event("error"));
      });
      expect(await screen.findByText("reconnecting")).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });
});