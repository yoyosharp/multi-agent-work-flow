import { useState } from "react";
import { boardClient } from "../api/client";
import type { McpHarness, SettingsResponse } from "../api/board-v1-client";
import {
  commandErrorText,
  useCommand,
  useIdempotencyKey,
} from "../api/command";
import { errorMessage, useApi } from "../api/useApi";
import { DbDownPanel } from "../components/DbDownBanner";
import { Modal } from "../components/Modal";
import { Pill } from "../components/Pill";

export function SettingsScreen({
  revision,
  dbDown,
}: {
  revision: number;
  dbDown: boolean;
}) {
  const [tab, setTab] = useState<"general" | "mcp">("general");
  const settings = useApi<SettingsResponse>(
    () => boardClient.getSettings({ tab }),
    [revision, tab],
  );
  const mcpCommand = useCommand();
  const mcpKey = useIdempotencyKey();
  const [mcpTarget, setMcpTarget] = useState<McpHarness | null>(null);
  const [mcpNote, setMcpNote] = useState("");

  if (dbDown || settings.dbDown) {
    return (
      <section className="screen">
        <h1>Settings</h1>
        <DbDownPanel message={errorMessage(settings.error) || "503 db_unavailable"} />
      </section>
    );
  }
  const general = settings.data?.general;
  const mcp = settings.data?.mcp;

  const confirmMcp = async () => {
    if (!mcpTarget) return;
    const target = mcpTarget;
    const outcome = await mcpCommand.runResult(() =>
      boardClient.mcpRegister(
        { harness: target.harness },
        { idempotencyKey: mcpKey.current("mcp-register") },
      ),
    );
    if (outcome.value) {
      mcpKey.clear();
      setMcpNote(outcome.value.note ?? "");
      setMcpTarget(null);
      settings.reload();
    }
  };

  return (
    <section className="screen">
      <header className="screen-head">
        <h1>Settings</h1>
        <div className="tabs">
          <button
            type="button"
            className={tab === "general" ? "chip chip-active" : "chip"}
            onClick={() => setTab("general")}
          >
            General
          </button>
          <button
            type="button"
            className={tab === "mcp" ? "chip chip-active" : "chip"}
            onClick={() => setTab("mcp")}
          >
            MCP
          </button>
        </div>
      </header>
      {tab === "general" && general ? (
        <table className="table">
          <tbody>
            <tr><th>Node id</th><td>{general.node_id ?? "—"}</td></tr>
            <tr><th>Node version</th><td>{general.node_version}</td></tr>
            <tr><th>DB version</th><td>{general.db_version ?? "—"}</td></tr>
            <tr><th>Recorded version</th><td>{general.node_recorded_version ?? "—"}</td></tr>
            <tr><th>Harness</th><td>{general.harness}</td></tr>
            <tr><th>Board host</th><td>{general.board_host}</td></tr>
            <tr><th>Board port</th><td>{general.board_port}</td></tr>
            <tr><th>Run dir</th><td>{general.run_dir}</td></tr>
            <tr><th>Banner</th><td><Pill label={general.banner_kind} /></td></tr>
            <tr><th>DB target</th><td>{general.db_target ?? "—"}</td></tr>
          </tbody>
        </table>
      ) : null}
      {tab === "mcp" && mcp ? (
        <>
          {mcpNote ? (
            <p className="banner" role="status">
              {mcpNote}
            </p>
          ) : null}
          <table className="table">
            <thead>
              <tr>
                <th>Harness</th>
                <th>Label</th>
                <th>Detected</th>
                <th>Registered</th>
                <th>Config</th>
                <th>Action</th>
              </tr>
            </thead>
            <tbody>
              {(mcp.harnesses ?? []).map((harness) => (
                <tr key={harness.harness}>
                  <td>{harness.harness}</td>
                  <td>{harness.label}</td>
                  <td><Pill label={harness.detected ? "yes" : "no"} /></td>
                  <td><Pill label={harness.registered ? "yes" : "no"} /></td>
                  <td>{harness.config_ref}</td>
                  <td>
                    <button
                      type="button"
                      className="btn"
                      disabled={mcpCommand.pending}
                      onClick={() => {
                        mcpCommand.clearError();
                        setMcpTarget(harness);
                      }}
                    >
                      {harness.registered ? "Re-register MCP" : "Register MCP"}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      ) : null}
      {mcpTarget ? (
        <Modal
          title="Register MCP"
          onClose={() => {
            mcpKey.clear();
            setMcpTarget(null);
          }}
        >
          <div className="stack">
            <p>
              Register the workflow MCP server globally for{" "}
              <strong>{mcpTarget.harness}</strong>? Writes{" "}
              <code>{mcpTarget.config_ref || mcpTarget.label}</code>; touches
              no project.
            </p>
            {mcpCommand.error ? (
              <p className="banner banner-warn" role="alert">
                {commandErrorText(mcpCommand.error)}
              </p>
            ) : null}
            <div className="cmd-row">
              <button
                type="button"
                className="btn btn-primary"
                disabled={mcpCommand.pending}
                onClick={confirmMcp}
              >
                Confirm MCP register
              </button>
              <button
                type="button"
                className="btn"
                onClick={() => {
                  mcpKey.clear();
                  setMcpTarget(null);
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
