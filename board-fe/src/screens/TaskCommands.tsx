import { useMemo, useRef, useState } from "react";
import { boardClient } from "../api/client";
import type {
  Decision,
  Slot,
  TaskDetailResponse,
} from "../api/board-v1-client";
import {
  commandErrorText,
  errorCode,
  newIdempotencyKey,
  staleDetail,
  useCommand,
} from "../api/command";
import { Modal } from "../components/Modal";
import { Pill } from "../components/Pill";
import { formatEpoch } from "../format";

const TERMINAL_STATUSES = new Set(["CANCEL", "DELIVERED"]);

function isTerminalStatus(status: string): boolean {
  return TERMINAL_STATUSES.has(status);
}

function slotKey(slot: Slot): string {
  return [
    slot.slot_type,
    slot.slot_id,
    slot.finding_index ?? "",
    slot.slot_ref,
  ].join(":");
}

function slotDraftValue(slot: Slot): string {
  return String(slot.value ?? "");
}

function slotBase(slot: Slot): number {
  const parsed = Number(slot.updated_at ?? 0);
  return Number.isFinite(parsed) ? Math.trunc(parsed) : 0;
}

interface SlotGroup {
  key: string;
  areaId: string;
  phase: string;
  slots: Slot[];
}

function groupSlots(
  slots: Slot[],
  fallbackArea: string,
  phaseOrder: string[],
): SlotGroup[] {
  const groups = new Map<string, SlotGroup>();
  for (const slot of slots) {
    const areaId = String(slot.area_id ?? fallbackArea ?? "");
    const phase = String(slot.phase ?? "—");
    const key = `${areaId}::${phase}`;
    let group = groups.get(key);
    if (!group) {
      group = { key, areaId, phase, slots: [] };
      groups.set(key, group);
    }
    group.slots.push(slot);
  }
  const rank = (phase: string) => {
    const index = phaseOrder.indexOf(phase);
    return index < 0 ? Number.MAX_SAFE_INTEGER : index;
  };
  return Array.from(groups.values()).sort((a, b) => {
    if (a.areaId !== b.areaId) return a.areaId.localeCompare(b.areaId);
    const diff = rank(a.phase) - rank(b.phase);
    return diff !== 0 ? diff : a.phase.localeCompare(b.phase);
  });
}

/**
 * Slot editors grouped by area + phase. One Submit writes the whole batch
 * (no autosave); a 409 stale_slot shows current vs draft and asks for an
 * explicit re-submit after the fresh base_updated_at is loaded.
 */
export function SlotsPanel({
  detail,
  readOnly,
  readOnlyReason,
  onDone,
}: {
  detail: TaskDetailResponse;
  readOnly: boolean;
  readOnlyReason: string;
  onDone: () => void;
}) {
  const slots = detail.slots ?? [];
  const command = useCommand();
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [stale, setStale] = useState<{
    slotRef: string;
    currentValue: string;
    yourValue: string;
    updatedAt: number | null;
  } | null>(null);
  const keyRef = useRef<string | null>(null);

  const phaseOrder = useMemo(
    () => (detail.phase_sequence?.entries ?? []).map((entry) => String(entry.phase ?? "")),
    [detail.phase_sequence],
  );
  const groups = useMemo(
    () => groupSlots(slots, String(detail.area_id ?? ""), phaseOrder),
    [slots, detail.area_id, phaseOrder],
  );

  const changed = slots.filter((slot) => {
    const draft = drafts[slotKey(slot)];
    return draft !== undefined && draft !== slotDraftValue(slot);
  });

  const setDraft = (slot: Slot, value: string) => {
    setDrafts((current) => ({ ...current, [slotKey(slot)]: value }));
  };

  const submit = async () => {
    if (changed.length === 0 || readOnly) return;
    if (keyRef.current === null) {
      keyRef.current = newIdempotencyKey("slots");
    }
    const answers = changed.map((slot) => {
      const value = drafts[slotKey(slot)] ?? "";
      const base = {
        slot_type: slot.slot_type,
        slot_id: slot.slot_id,
        value,
        slot_ref: slot.slot_ref,
        legacy_ref: slot.legacy_ref || undefined,
        base_updated_at: slotBase(slot),
      };
      if (slot.slot_type === "F") {
        return {
          ...base,
          review_id: slot.review_id ?? slot.slot_id,
          finding_index: slot.finding_index ?? undefined,
          finding_ref: slot.finding_ref ?? undefined,
        };
      }
      return base;
    });
    const outcome = await command.runResult(() =>
      boardClient.submitSlots(
        detail.task_id,
        { answers },
        { idempotencyKey: keyRef.current ?? undefined },
      ),
    );
    if (outcome.value) {
      keyRef.current = null;
      setDrafts({});
      setStale(null);
      onDone();
      return;
    }
    // A stale 409 is a concurrency guard, not a refusal: show the diff and
    // let the user re-submit explicitly with the refreshed base.
    const detailStale = staleDetail(outcome.error);
    if (detailStale) {
      command.clearError();
      const ref = detailStale.slot_ref ?? "";
      const hit = changed.find(
        (slot) => slot.slot_ref === ref || slot.slot_type === ref.charAt(0),
      );
      keyRef.current = null;
      setStale({
        slotRef: ref,
        currentValue: String(detailStale.current_value ?? ""),
        yourValue: hit ? drafts[slotKey(hit)] ?? "" : "",
        updatedAt:
          typeof detailStale.updated_at === "number"
            ? detailStale.updated_at
            : null,
      });
    }
  };

  return (
    <article className="card">
      <h2>Human slots ({changed.length} changed)</h2>
      <div className="card-body stack">
        {readOnly ? (
          <p className="banner banner-warn" role="status">
            {readOnlyReason || "Task is read-only."}
          </p>
        ) : (
          <p className="muted small">
            Edit and Submit once — the whole batch is written and released
            together. No autosave.
          </p>
        )}
        {slots.length === 0 ? (
          <p className="muted">No human slots.</p>
        ) : (
          groups.map((group) => (
            <section key={group.key} aria-label={`Slots ${group.areaId} ${group.phase}`}>
              <h3 className="group-head">
                {group.areaId} · phase {group.phase}
              </h3>
              <ul className="list">
                {group.slots.map((slot) => {
                  const key = slotKey(slot);
                  const value = drafts[key] ?? slotDraftValue(slot);
                  const dirty = value !== slotDraftValue(slot);
                  return (
                    <li key={key} className="list-row slot-edit">
                      <label className="slot-label">
                        <span>
                          <strong>
                            {slot.slot_type}:{slot.slot_ref}
                          </strong>{" "}
                          {slot.label}
                          {slot.gate ? ` — gate ${slot.gate}` : ""}{" "}
                          <Pill label={slot.status ?? ""} />
                          <span className="muted small">
                            {" "}
                            updated {formatEpoch(slot.updated_at)}
                          </span>
                          {slot.prompt ? (
                            <span className="muted small"> — {slot.prompt}</span>
                          ) : null}
                        </span>
                        <input
                          type="text"
                          aria-label={`slot ${slot.slot_type}:${slot.slot_ref}`}
                          value={value}
                          disabled={readOnly || command.pending}
                          onChange={(event) => setDraft(slot, event.target.value)}
                        />
                        {dirty ? (
                          <span className="muted small">edited — not saved yet</span>
                        ) : null}
                      </label>
                    </li>
                  );
                })}
              </ul>
            </section>
          ))
        )}
        {command.error && !stale ? (
          <p className="banner banner-warn" role="alert">
            {commandErrorText(command.error)}
          </p>
        ) : null}
        <div className="cmd-row">
          <button
            type="button"
            className="btn btn-primary"
            disabled={readOnly || command.pending || changed.length === 0}
            onClick={submit}
          >
            {command.pending ? "Submitting…" : "Submit slots"}
          </button>
          {changed.length === 0 ? (
            <span className="muted small">No changes to submit.</span>
          ) : null}
          {readOnly && readOnlyReason ? (
            <span className="muted small">{readOnlyReason}</span>
          ) : null}
        </div>
      </div>
      {stale ? (
        <Modal title="Slot changed since this screen loaded" onClose={() => setStale(null)}>
          <div className="stack">
            <p className="banner banner-warn" role="alert">
              {stale.slotRef} changed since this screen loaded — the whole
              batch was refused; nothing was written.
            </p>
            <table className="table">
              <thead>
                <tr>
                  <th>Slot</th>
                  <th>Current value</th>
                  <th>Your draft</th>
                </tr>
              </thead>
              <tbody>
                <tr>
                  <td>{stale.slotRef}</td>
                  <td>{stale.currentValue || "—"}</td>
                  <td>{stale.yourValue || "—"}</td>
                </tr>
              </tbody>
            </table>
            {stale.updatedAt !== null ? (
              <p className="muted small">
                current value updated {formatEpoch(stale.updatedAt)}
              </p>
            ) : null}
            <div className="cmd-row">
              <button
                type="button"
                className="btn btn-primary"
                onClick={() => {
                  setStale(null);
                  onDone();
                }}
              >
                Reload current values (keep my draft)
              </button>
              <button
                type="button"
                className="btn"
                onClick={() => {
                  setStale(null);
                  setDrafts({});
                  onDone();
                }}
              >
                Discard my changes
              </button>
            </div>
          </div>
        </Modal>
      ) : null}
    </article>
  );
}

/** Gate Submit: fill + release in one step for the current phase gate. */
export function GateFormPanel({
  detail,
  readOnly,
  readOnlyReason,
  onDone,
}: {
  detail: TaskDetailResponse;
  readOnly: boolean;
  readOnlyReason: string;
  onDone: () => void;
}) {
  const form = detail.gate_form;
  const command = useCommand();
  const verdicts = form?.verdicts ?? [];
  const [verdict, setVerdict] = useState<string>(verdicts[0] ?? "");
  const [decidedBy, setDecidedBy] = useState("human");
  const [expiresAt, setExpiresAt] = useState("");

  if (!form || form.mode !== "human" || !form.gate_name) {
    return null;
  }
  const gateName = form.gate_name;
  const submit = async () => {
    if (readOnly || !verdict) return;
    const result = await command.run(() =>
      boardClient.fillReleaseGate(
        {
          task_id: detail.task_id,
          gate: gateName,
          verdict,
          decided_by: decidedBy || "human",
          expires_at: expiresAt || undefined,
        },
        { idempotencyKey: newIdempotencyKey("gate") },
      ),
    );
    if (result) onDone();
  };

  return (
    <article className="card">
      <h2>Gate form — {gateName}</h2>
      <div className="card-body stack">
        {readOnly ? (
          <p className="banner banner-warn" role="status">
            {readOnlyReason || "Task is read-only."}
          </p>
        ) : (
          <p className="muted small">
            One Submit = the whole batch (fill + release). No autosave.
          </p>
        )}
        <div className="cmd-row">
          <label>
            Verdict{" "}
            <select
              aria-label="Gate verdict"
              value={verdict}
              disabled={readOnly || command.pending}
              onChange={(event) => setVerdict(event.target.value)}
            >
              {verdicts.map((option) => (
                <option key={option} value={option}>
                  {option}
                </option>
              ))}
            </select>
          </label>
          <label>
            Decided by{" "}
            <input
              aria-label="Decided by"
              type="text"
              value={decidedBy}
              disabled={readOnly || command.pending}
              onChange={(event) => setDecidedBy(event.target.value)}
            />
          </label>
          <label>
            Expires at (ISO, optional){" "}
            <input
              aria-label="Expires at"
              type="text"
              value={expiresAt}
              disabled={readOnly || command.pending}
              onChange={(event) => setExpiresAt(event.target.value)}
            />
          </label>
          <button
            type="button"
            className="btn btn-primary"
            disabled={readOnly || command.pending || !verdict}
            onClick={submit}
          >
            {command.pending ? "Submitting…" : "Submit gate"}
          </button>
        </div>
        {command.error ? (
          <p className="banner banner-warn" role="alert">
            {commandErrorText(command.error)}
          </p>
        ) : null}
      </div>
    </article>
  );
}

/** Release a HELD decision (e.g. a gate filled earlier without release). */
export function HeldDecisionRelease({
  decision,
  onDone,
}: {
  decision: Decision;
  onDone: () => void;
}) {
  const command = useCommand();
  const release = async () => {
    const result = await command.run(() =>
      boardClient.releaseGateDecision(decision.decision_id, {}, {
        idempotencyKey: newIdempotencyKey("release"),
      }),
    );
    if (result) onDone();
  };
  return (
    <>
      <button
        type="button"
        className="btn"
        disabled={command.pending}
        onClick={release}
      >
        {command.pending ? "Releasing…" : "Release"}
      </button>
      {command.error ? (
        <span className="banner banner-warn" role="alert">
          {commandErrorText(command.error)}
        </span>
      ) : null}
    </>
  );
}

type ConfirmKind = "park" | "cancel" | "spawn" | null;

/** Park / resume / cancel / spawn controls, disabled-with-reason from TaskActions. */
export function TaskActionBar({
  detail,
  readOnlyReason,
  onDone,
}: {
  detail: TaskDetailResponse;
  readOnlyReason: string;
  onDone: () => void;
}) {
  const actions = detail.actions;
  const task = detail.task as Record<string, unknown>;
  const status = String(task.status ?? "");
  const phase = String(task.phase ?? "");
  const command = useCommand();
  const [confirm, setConfirm] = useState<ConfirmKind>(null);
  const [reason, setReason] = useState("");
  const [spawnPhase, setSpawnPhase] = useState(
    actions?.spawn?.phase ?? phase,
  );
  const cancelled = status === "CANCEL";
  const canPark = Boolean(actions?.can_park) && !cancelled;
  const canResume = Boolean(actions?.can_resume);
  const canCancel = Boolean(actions?.can_cancel) && !cancelled;
  const spawn = actions?.spawn ?? detail.spawn ?? null;
  const canSpawn = Boolean(spawn?.allowed) && !cancelled;
  const spawnReason =
    actions?.refusals?.spawn ?? spawn?.reason ?? (cancelled ? readOnlyReason : "");
  const targetPhase = spawnPhase.trim();
  const missingSpawnPhase = targetPhase === "";
  const spawnBlockedReason = !canSpawn
    ? spawnReason
    : missingSpawnPhase
      ? "spawn phase is required — enter the phase to spawn"
      : "";

  const finish = () => {
    setConfirm(null);
    setReason("");
    onDone();
  };

  const doPark = async () => {
    const result = await command.run(() =>
      boardClient.parkTask(detail.task_id, {}, {
        idempotencyKey: newIdempotencyKey("park"),
      }),
    );
    if (result) finish();
    else setConfirm(null);
  };
  const doResume = async () => {
    const result = await command.run(() =>
      boardClient.resumeTask(detail.task_id, {}, {
        idempotencyKey: newIdempotencyKey("resume"),
      }),
    );
    if (result) finish();
    else setConfirm(null);
  };
  const doCancel = async () => {
    const result = await command.run(() =>
      boardClient.cancelTask(
        detail.task_id,
        { evidence: reason.trim() || undefined },
        { idempotencyKey: newIdempotencyKey("cancel") },
      ),
    );
    if (result) finish();
    else setConfirm(null);
  };
  const doSpawn = async () => {
    if (targetPhase === "") return;
    const result = await command.run(() =>
      boardClient.spawnTaskWorker(
        detail.task_id,
        { phase: targetPhase, area_id: spawn?.area_id ?? undefined },
        { idempotencyKey: newIdempotencyKey("spawn") },
      ),
    );
    if (result) finish();
    else setConfirm(null);
  };

  return (
    <article className="card">
      <h2>Actions</h2>
      <div className="card-body stack">
        {cancelled ? (
          <p className="banner banner-warn" role="status">
            {readOnlyReason || "Task is CANCEL — read-only."}
          </p>
        ) : null}
        <div className="cmd-row">
          {canResume ? (
            <button
              type="button"
              className="btn btn-primary"
              disabled={command.pending}
              onClick={doResume}
            >
              Resume (ON_STALE → phase status)
            </button>
          ) : null}
          <button
            type="button"
            className="btn"
            disabled={!canPark || command.pending}
            title={actions?.refusals?.park ?? (cancelled ? readOnlyReason : "")}
            onClick={() => setConfirm("park")}
          >
            Park (ON_STALE)
          </button>
          {!canPark && actions?.refusals?.park ? (
            <span className="muted small">{actions.refusals.park}</span>
          ) : null}
          <button
            type="button"
            className="btn btn-danger"
            disabled={!canCancel || command.pending}
            title={actions?.refusals?.cancel ?? (cancelled ? readOnlyReason : "")}
            onClick={() => setConfirm("cancel")}
          >
            Cancel task (human order)
          </button>
          {!canCancel && actions?.refusals?.cancel ? (
            <span className="muted small">{actions.refusals.cancel}</span>
          ) : null}
        </div>
        <div className="cmd-row">
          <label>
            Spawn phase{" "}
            <input
              aria-label="Spawn phase"
              type="text"
              value={spawnPhase}
              disabled={!canSpawn || command.pending}
              onChange={(event) => setSpawnPhase(event.target.value)}
            />
          </label>
          <button
            type="button"
            className="btn"
            disabled={!canSpawn || missingSpawnPhase || command.pending}
            title={spawnBlockedReason}
            onClick={() => setConfirm("spawn")}
          >
            Spawn worker
          </button>
          {!canSpawn && spawnReason ? (
            <span className="muted small" data-testid="spawn-reason">
              {spawnReason}
            </span>
          ) : null}
          {canSpawn && missingSpawnPhase ? (
            <span className="muted small" data-testid="spawn-phase-reason">
              {spawnBlockedReason}
            </span>
          ) : null}
        </div>
        {command.error ? (
          <p className="banner banner-warn" role="alert">
            {errorCode(command.error) === "refused"
              ? commandErrorText(command.error)
              : commandErrorText(command.error)}
          </p>
        ) : null}
      </div>

      {confirm === "park" ? (
        <Modal title="Park task" onClose={() => setConfirm(null)}>
          <div className="stack">
            <p>
              Park {detail.task_id} as ON_STALE? A task with a live claim is
              refused by the service.
            </p>
            <div className="cmd-row">
              <button
                type="button"
                className="btn btn-primary"
                disabled={command.pending}
                onClick={doPark}
              >
                Confirm park
              </button>
              <button type="button" className="btn" onClick={() => setConfirm(null)}>
                Cancel
              </button>
            </div>
          </div>
        </Modal>
      ) : null}

      {confirm === "cancel" ? (
        <Modal title="Cancel task" onClose={() => setConfirm(null)}>
          <div className="stack">
            <p>
              Cancel {detail.task_id}? This is the audited human-only override;
              every other command is refused on a cancelled task.
            </p>
            <label>
              Reason (audit evidence){" "}
              <input
                aria-label="Cancel reason"
                type="text"
                value={reason}
                placeholder="human board cancel"
                onChange={(event) => setReason(event.target.value)}
              />
            </label>
            <div className="cmd-row">
              <button
                type="button"
                className="btn btn-danger"
                disabled={command.pending}
                onClick={doCancel}
              >
                Confirm cancel
              </button>
              <button type="button" className="btn" onClick={() => setConfirm(null)}>
                Keep task
              </button>
            </div>
          </div>
        </Modal>
      ) : null}

      {confirm === "spawn" ? (
        <Modal title="Spawn worker" onClose={() => setConfirm(null)}>
          <div className="stack">
            <p>
              Spawn a worker for {detail.task_id} on this node (phase{" "}
              {targetPhase || "—"})? This records the DB spawn intent; the
              node adapter launches the process.
            </p>
            {missingSpawnPhase ? (
              <p className="banner banner-warn" role="status">
                {spawnBlockedReason}
              </p>
            ) : null}
            <div className="cmd-row">
              <button
                type="button"
                className="btn btn-primary"
                disabled={command.pending || missingSpawnPhase}
                onClick={doSpawn}
              >
                Confirm spawn
              </button>
              <button type="button" className="btn" onClick={() => setConfirm(null)}>
                Cancel
              </button>
            </div>
          </div>
        </Modal>
      ) : null}
    </article>
  );
}
