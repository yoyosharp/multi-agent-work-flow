import { useState } from "react";
import { boardClient } from "../api/client";
import type { SettingsResponse } from "../api/board-v1-client";
import { errorMessage, useApi } from "../api/useApi";
import { DbDownPanel } from "../components/DbDownBanner";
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
        <table className="table">
          <thead>
            <tr><th>Harness</th><th>Label</th><th>Detected</th><th>Registered</th><th>Config</th></tr>
          </thead>
          <tbody>
            {(mcp.harnesses ?? []).map((harness) => (
              <tr key={harness.harness}>
                <td>{harness.harness}</td>
                <td>{harness.label}</td>
                <td><Pill label={harness.detected ? "yes" : "no"} /></td>
                <td><Pill label={harness.registered ? "yes" : "no"} /></td>
                <td>{harness.config_ref}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
    </section>
  );
}