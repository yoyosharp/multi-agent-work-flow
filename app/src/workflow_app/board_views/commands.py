"""Typed human board commands (HTML-free, one transaction each).

Every command takes an explicit ``CallerContext``, refuses declared agents,
keeps the service's exact refusal text, and maps only DB connection failures
to ``BoardDbUnavailableError``. ``submit_slots`` pre-validates the whole
batch (including optional ``base_updated_at`` stale checks) before any
write so a stale answer leaves zero partial writes.
"""

from __future__ import annotations

import json
from typing import Any

from workflow_app.board_views.context import CallerContext, require_human
from workflow_app.board_views.dto import (
    AgentDeregisterResult,
    CancelTaskInput,
    DeregisterAgentInput,
    GateFillInput,
    GateFillResult,
    GateReleaseInput,
    GateReleaseResult,
    HelperBindInput,
    HelperBindResult,
    HelperUnbindInput,
    HelperUnbindResult,
    NodePauseAgentView,
    NodePauseInput,
    NodePauseResult,
    PendingAddInput,
    PendingAddResult,
    PendingDecideInput,
    PendingDecideResult,
    PendingItemView,
    SlotAnswerInput,
    SlotSubmitInput,
    SlotSubmitResult,
    SpawnResult,
    SpawnWorkerInput,
    TaskIdInput,
    TaskStatusResult,
    implicit_area,
)
from workflow_app.board_views.errors import (
    BoardCommandRefused,
    BoardDbUnavailableError,
    BoardNotFoundError,
    BoardViewError,
    StaleSlotError,
    is_db_connection_error,
)
from workflow_app.db import Engine, now_epoch, parse_json_fields, use_actor


def _map_command_error(exc: Exception) -> None:
    """Re-raise domain/DB errors in their typed board form."""
    if isinstance(exc, BoardViewError):
        raise exc
    if is_db_connection_error(exc):
        raise BoardDbUnavailableError(str(exc)) from exc
    try:
        from workflow_app.roles import RoleError
    except Exception:  # noqa: BLE001
        RoleError = ()  # type: ignore[assignment,misc]
    if isinstance(exc, (RoleError, ValueError)):
        raise BoardCommandRefused(str(exc)) from exc
    raise exc


def _require_task(
    engine: Engine,
    task_id: str,
    *,
    action: str,
    allow_cancel: bool = False,
) -> dict[str, Any]:
    task = engine.fetchone(
        """SELECT task_id, project_id, form_id, form_version, status,
                  phase, goal
           FROM tasks WHERE task_id = %s""",
        (task_id,),
    )
    if task is None:
        raise BoardNotFoundError(
            f"no such task: {task_id!r}", resource="task", identifier=task_id
        )
    if not allow_cancel and task.get("status") == "CANCEL":
        raise BoardCommandRefused(
            f"task {task_id!r} is CANCEL (terminal) — {action} is refused "
            "on a cancelled task"
        )
    return task


def _pending_item_view(item: dict[str, Any]) -> PendingItemView:
    return PendingItemView(
        pending_id=int(item["pending_id"]),
        state=str(item.get("state") or ""),
        source=item.get("source"),
        author=item.get("author"),
        project_id=item.get("project_id"),
        body=item.get("body"),
        duplicate_of=item.get("duplicate_of"),
        promoted_task_id=item.get("promoted_task_id"),
        created_at=item.get("created_at"),
        updated_at=item.get("updated_at"),
        updated_by=item.get("updated_by"),
    )


def _coerce_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _column_exists(engine: Engine, table: str, column: str) -> bool:
    row = engine.fetchone(
        """SELECT 1 AS ok FROM information_schema.columns
           WHERE table_name = %s AND column_name = %s""",
        (table, column),
    )
    return row is not None


def _qa_current(
    engine: Engine, qa_id: int, task_id: str
) -> dict[str, Any] | None:
    return engine.fetchone(
        """SELECT qa_id, question, answer, status, updated_at,
                  to_jsonb(q) ->> 'phase' AS phase,
                  to_jsonb(q) ->> 'author' AS author,
                  to_jsonb(q) ->> 'filled_by' AS filled_by
           FROM qa q WHERE q.qa_id = %s AND q.task_id = %s""",
        (qa_id, task_id),
    )


def _decision_current(
    engine: Engine, decision_id: int, task_id: str
) -> dict[str, Any] | None:
    return engine.fetchone(
        """SELECT decision_id, gate, verdict, status, updated_at,
                  to_jsonb(d) ->> 'phase' AS phase,
                  to_jsonb(d) ->> 'author' AS author,
                  to_jsonb(d) ->> 'filled_by' AS filled_by
           FROM decisions d
           WHERE d.decision_id = %s AND d.task_id = %s""",
        (decision_id, task_id),
    )


def _review_current(
    engine: Engine, review_id: int, task_id: str
) -> dict[str, Any] | None:
    return engine.fetchone(
        """SELECT review_id, phase, findings, updated_at
           FROM reviews
           WHERE review_id = %s AND task_id = %s""",
        (review_id, task_id),
    )


def _ordinal_maps(
    engine: Engine, task_id: str
) -> tuple[dict[int, int], dict[int, int]]:
    qa_ordinals: dict[int, int] = {}
    decision_ordinals: dict[int, int] = {}
    try:
        for index, row in enumerate(
            engine.fetchall(
                "SELECT qa_id FROM qa WHERE task_id = %s ORDER BY qa_id",
                (task_id,),
            ),
            1,
        ):
            qa_ordinals[int(row["qa_id"])] = index
        for index, row in enumerate(
            engine.fetchall(
                """SELECT decision_id FROM decisions
                   WHERE task_id = %s ORDER BY decision_id""",
                (task_id,),
            ),
            1,
        ):
            decision_ordinals[int(row["decision_id"])] = index
    except Exception as exc:  # noqa: BLE001 — optional display ordinals
        if is_db_connection_error(exc):
            raise
    return qa_ordinals, decision_ordinals


def _find_finding_index(
    findings: list[Any], finding_ref: str | None
) -> int | None:
    if finding_ref is None:
        return None
    wanted = str(finding_ref).strip()
    for index, finding in enumerate(findings):
        if not isinstance(finding, dict):
            continue
        raw = str(finding.get("finding") or index)
        label = raw if raw.startswith("F") else f"F{raw}"
        if wanted in (raw, label, str(index), f"F{index}"):
            return index
    if wanted.isdigit():
        index = int(wanted)
        if 0 <= index < len(findings) and isinstance(findings[index], dict):
            return index
    return None


def _parse_finding_target(
    answer: SlotAnswerInput, findings: list[Any]
) -> tuple[int | None, int | None]:
    review_id = _coerce_int(answer.review_id)
    if review_id is None:
        review_id = _coerce_int(answer.slot_id)
    index = _coerce_int(answer.finding_index)
    if answer.legacy_ref and "_" in str(answer.legacy_ref):
        parts = str(answer.legacy_ref).split("_", 1)
        legacy_review = _coerce_int(parts[0])
        legacy_index = _coerce_int(parts[1])
        if review_id is None:
            review_id = legacy_review
        if index is None:
            index = legacy_index
    if index is None and answer.finding_ref is not None:
        index = _find_finding_index(findings, answer.finding_ref)
    if index is not None and (
        index < 0 or index >= len(findings) or not isinstance(findings[index], dict)
    ):
        index = None
    return review_id, index


def parse_slot_form(
    task_id: str, form: dict[str, str], *, legacy_ledger: bool = True
) -> SlotSubmitInput:
    """Translate the legacy SSR form keys into a typed SlotSubmitInput."""
    answers: list[SlotAnswerInput] = []
    for key, raw_value in form.items():
        value = raw_value.strip() if isinstance(raw_value, str) else str(raw_value)
        if key.startswith("qa_"):
            slot_id = _coerce_int(key[3:])
            if slot_id is None:
                continue
            answers.append(
                SlotAnswerInput(
                    slot_type="Q",
                    slot_id=slot_id,
                    value=value,
                    legacy_ref=key[3:],
                )
            )
        elif key.startswith("fn_"):
            parts = key.split("_", 2)
            if len(parts) != 3:
                continue
            review_id = _coerce_int(parts[1])
            finding_index = _coerce_int(parts[2])
            if review_id is None or finding_index is None:
                continue
            answers.append(
                SlotAnswerInput(
                    slot_type="F",
                    slot_id=review_id,
                    value=value,
                    review_id=review_id,
                    finding_index=finding_index,
                    legacy_ref=f"{parts[1]}_{parts[2]}",
                )
            )
        elif key.startswith("dn_"):
            slot_id = _coerce_int(key[3:])
            if slot_id is None:
                continue
            answers.append(
                SlotAnswerInput(
                    slot_type="D",
                    slot_id=slot_id,
                    value=value,
                    legacy_ref=key[3:],
                )
            )
    return SlotSubmitInput(
        task_id=task_id, answers=answers, legacy_ledger=legacy_ledger
    )


def _prepare_slot_answers(
    engine: Engine,
    task_id: str,
    answers: list[SlotAnswerInput],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Pre-validate the whole batch; raise StaleSlotError before any write."""
    qa_ordinals, decision_ordinals = _ordinal_maps(engine, task_id)
    prepared: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    def _skip(answer: SlotAnswerInput, slot_ref: str, reason: str) -> None:
        skipped.append(
            {
                "slot_type": answer.slot_type,
                "slot_id": answer.slot_id,
                "slot_ref": slot_ref,
                "legacy_ref": answer.legacy_ref,
                "reason": reason,
            }
        )

    for answer in answers:
        slot_type = str(answer.slot_type or "").upper()
        answer.slot_type = slot_type
        slot_id = _coerce_int(answer.slot_id)
        if slot_id is None:
            _skip(answer, answer.slot_ref or "", "missing")
            continue
        answer.slot_id = slot_id
        value = str(answer.value or "").strip()
        if not value:
            slot_ref = answer.slot_ref or (
                f"Q{qa_ordinals.get(slot_id, slot_id)}"
                if slot_type == "Q"
                else f"D{decision_ordinals.get(slot_id, slot_id)}"
                if slot_type == "D"
                else str(answer.finding_ref or slot_id)
            )
            _skip(answer, slot_ref, "empty")
            continue
        if slot_type == "Q":
            row = _qa_current(engine, slot_id, task_id)
            if row is None:
                _skip(answer, answer.slot_ref or f"Q{slot_id}", "missing")
                continue
            slot_ref = answer.slot_ref or answer.legacy_ref or (
                f"Q{qa_ordinals.get(slot_id, slot_id)}"
            )
            if slot_ref.isdigit():
                slot_ref = f"Q{qa_ordinals.get(slot_id, slot_id)}"
            current_value = str(row.get("answer") or "")
            updated_at = row.get("updated_at")
            base = _coerce_int(answer.base_updated_at)
            if base is not None and base != int(updated_at or 0):
                raise StaleSlotError(
                    slot_ref,
                    current_value=current_value,
                    updated_at=updated_at,
                )
            if current_value == value:
                _skip(answer, slot_ref, "unchanged")
                continue
            prepared.append(
                {
                    "answer": answer,
                    "slot_type": "Q",
                    "slot_ref": slot_ref,
                    "legacy_ref": answer.legacy_ref or str(slot_id),
                    "value": value,
                    "row": row,
                    "finding_index": None,
                    "review_id": None,
                }
            )
            continue
        if slot_type == "F":
            review_id = _coerce_int(answer.review_id)
            if review_id is None:
                review_id = _coerce_int(answer.slot_id)
            index = _coerce_int(answer.finding_index)
            if answer.legacy_ref and "_" in str(answer.legacy_ref):
                parts = str(answer.legacy_ref).split("_", 1)
                legacy_review = _coerce_int(parts[0])
                legacy_index = _coerce_int(parts[1])
                if review_id is None:
                    review_id = legacy_review
                if index is None:
                    index = legacy_index
            if review_id is None:
                _skip(answer, answer.slot_ref or str(answer.finding_ref or ""), "missing")
                continue
            review = _review_current(engine, review_id, task_id)
            if review is None:
                _skip(answer, answer.slot_ref or str(answer.finding_ref or ""), "missing")
                continue
            findings = parse_json_fields(review, "findings").get("findings") or []
            if index is None and answer.finding_ref is not None:
                index = _find_finding_index(findings, answer.finding_ref)
            if index is None and answer.finding_ref and str(answer.finding_ref).isdigit():
                candidate = int(str(answer.finding_ref))
                if 0 <= candidate < len(findings) and isinstance(
                    findings[candidate], dict
                ):
                    index = candidate
            if (
                index is None
                or index < 0
                or index >= len(findings)
                or not isinstance(findings[index], dict)
            ):
                _skip(answer, answer.slot_ref or str(answer.finding_ref or ""), "missing")
                continue
            finding = findings[index]
            raw_ref = str(finding.get("finding") or index)
            label = raw_ref if raw_ref.startswith("F") else f"F{raw_ref}"
            slot_ref = answer.slot_ref or answer.finding_ref or label
            current_value = str(finding.get("verdict") or "")
            updated_at = review.get("updated_at")
            base = _coerce_int(answer.base_updated_at)
            if base is not None and base != int(updated_at or 0):
                raise StaleSlotError(
                    slot_ref,
                    current_value=current_value,
                    updated_at=updated_at,
                )
            if current_value == value:
                _skip(answer, slot_ref, "unchanged")
                continue
            prepared.append(
                {
                    "answer": answer,
                    "slot_type": "F",
                    "slot_ref": slot_ref,
                    "legacy_ref": answer.legacy_ref
                    or f"{review_id}_{index}",
                    "value": value,
                    "row": review,
                    "finding_index": index,
                    "review_id": review_id,
                    "findings": findings,
                    "raw_ref": raw_ref,
                }
            )
            continue
        if slot_type == "D":
            row = _decision_current(engine, slot_id, task_id)
            if row is None:
                _skip(answer, answer.slot_ref or f"D{slot_id}", "missing")
                continue
            slot_ref = answer.slot_ref or answer.legacy_ref or (
                f"D{decision_ordinals.get(slot_id, slot_id)}"
            )
            if slot_ref.isdigit():
                slot_ref = f"D{decision_ordinals.get(slot_id, slot_id)}"
            current_value = str(row.get("verdict") or "")
            updated_at = row.get("updated_at")
            base = _coerce_int(answer.base_updated_at)
            if base is not None and base != int(updated_at or 0):
                raise StaleSlotError(
                    slot_ref,
                    current_value=current_value,
                    updated_at=updated_at,
                )
            if current_value == value:
                _skip(answer, slot_ref, "unchanged")
                continue
            prepared.append(
                {
                    "answer": answer,
                    "slot_type": "D",
                    "slot_ref": slot_ref,
                    "legacy_ref": answer.legacy_ref or str(slot_id),
                    "value": value,
                    "row": row,
                    "finding_index": None,
                    "review_id": None,
                }
            )
            continue
        _skip(answer, answer.slot_ref or "", "unknown_slot_type")
    return prepared, skipped


def _apply_prepared_slots(
    engine: Engine, task_id: str, prepared: list[dict[str, Any]]
) -> None:
    from workflow_app.human import fill_decision

    qa_has_filled_by = _column_exists(engine, "qa", "filled_by")
    # Bản sao findings đang tiến hoá theo từng review: nhiều câu Fn trong
    # cùng một batch phải áp dụng tuần tự, không được ghi đè lẫn nhau.
    working_findings: dict[int, list[dict[str, Any]]] = {}
    for item in prepared:
        slot_type = item["slot_type"]
        value = item["value"]
        if slot_type == "Q":
            qa_id = int(item["answer"].slot_id)
            if qa_has_filled_by:
                engine.execute(
                    """UPDATE qa SET answer = %s, status = 'ANSWERED',
                           filled_by = 'human' WHERE qa_id = %s""",
                    (value, qa_id),
                )
            else:
                engine.execute(
                    """UPDATE qa SET answer = %s, status = 'ANSWERED'
                       WHERE qa_id = %s""",
                    (value, qa_id),
                )
            engine.execute(
                """INSERT INTO inbox (task_id, sender, recipient_role,
                                      message_type, body, status, created_at)
                   VALUES (%s, 'human', 'worker', 'qa_answer', %s,
                           'RELEASED', %s)""",
                (
                    task_id,
                    json.dumps(
                        {
                            "qa_id": qa_id,
                            "question": item["row"].get("question"),
                            "answer": value,
                        }
                    ),
                    now_epoch(),
                ),
            )
        elif slot_type == "F":
            review_id = int(item["review_id"])
            index = int(item["finding_index"])
            findings = working_findings.get(review_id)
            if findings is None:
                current = _review_current(engine, review_id, task_id)
                if current is not None:
                    findings = (
                        parse_json_fields(current, "findings").get("findings")
                        or []
                    )
                else:
                    findings = json.loads(json.dumps(item["findings"]))
                working_findings[review_id] = findings
            findings[index]["verdict"] = value
            findings[index]["filled_by"] = "human"
            engine.execute(
                "UPDATE reviews SET findings = %s WHERE review_id = %s",
                (json.dumps(findings), review_id),
            )
            if value == "DEFER":
                raw_ref = str(findings[index].get("finding") or index)
                fill_decision(
                    engine,
                    task_id,
                    f"waive:{review_id}:{raw_ref}",
                    "WAIVE",
                    decided_by="human",
                    release=True,
                )
        elif slot_type == "D":
            row = item["row"]
            fill_decision(
                engine,
                task_id,
                str(row["gate"]),
                value,
                decided_by="human",
                release=True,
            )


def _record_slot_ledger(
    engine: Engine,
    task_id: str,
    entries: list[tuple[str, str, str]],
) -> None:
    """Record human resolutions + audits; degrade only pre-0022 schemas."""
    try:
        from workflow_app.audit import record_audit
        from workflow_app.decisiveness import record_resolution, slot_author

        for slot_type, legacy_ref, value in entries:
            record_resolution(
                engine,
                task_id,
                slot_type,
                legacy_ref,
                "human slot fill",
                value,
                "human",
                None,
                None,
                "adopted",
                author=slot_author(engine, task_id, slot_type, legacy_ref),
                filled_by="human",
            )
            record_audit(
                engine,
                "task",
                task_id,
                f"slot:{slot_type}{legacy_ref}:human-fill",
                "human",
            )
    except BoardViewError:
        raise
    except Exception as exc:  # noqa: BLE001 — ledger is a record, not a gate
        if is_db_connection_error(exc):
            raise


def submit_slots(
    engine: Engine,
    caller: CallerContext,
    payload: SlotSubmitInput,
) -> SlotSubmitResult:
    require_human(caller)
    use_actor("human")
    try:
        with engine.transaction():
            task = _require_task(engine, payload.task_id, action="slot submit")
            prepared, skipped = _prepare_slot_answers(
                engine, payload.task_id, list(payload.answers)
            )
            _apply_prepared_slots(engine, payload.task_id, prepared)
            from workflow_app.stale import touch_task

            touch_task(engine, payload.task_id, "human")

            ledger_entries: list[tuple[str, str, str]] = []
            if payload.legacy_ledger:
                for answer in payload.answers:
                    value = str(answer.value or "").strip()
                    if not value:
                        continue
                    slot_type = str(answer.slot_type or "").upper()
                    if slot_type not in ("Q", "F", "D"):
                        continue
                    if answer.legacy_ref:
                        legacy_ref = str(answer.legacy_ref)
                    elif slot_type == "F":
                        legacy_ref = (
                            f"{int(answer.review_id or answer.slot_id)}_"
                            f"{int(answer.finding_index or 0)}"
                        )
                    else:
                        legacy_ref = str(answer.slot_id)
                    ledger_entries.append((slot_type, legacy_ref, value))
            else:
                for item in prepared:
                    ledger_entries.append(
                        (item["slot_type"], item["legacy_ref"], item["value"])
                    )
            _record_slot_ledger(engine, payload.task_id, ledger_entries)
            from workflow_app.audit import record_audit

            record_audit(
                engine, "task", payload.task_id, "slots:submit", "human"
            )
            status_row = engine.fetchone(
                "SELECT status FROM tasks WHERE task_id = %s",
                (payload.task_id,),
            )
            task_status = (
                str(status_row["status"])
                if status_row is not None
                else str(task.get("status") or "")
            )
            applied = [
                {
                    "slot_type": item["slot_type"],
                    "slot_id": int(item["answer"].slot_id),
                    "slot_ref": item["slot_ref"],
                    "legacy_ref": item["legacy_ref"],
                    "value": item["value"],
                }
                for item in prepared
            ]
            return SlotSubmitResult(
                applied=applied, skipped=skipped, task_status=task_status
            )
    except Exception as exc:  # noqa: BLE001 — classified, then re-raised
        _map_command_error(exc)
        raise  # pragma: no cover — _map_command_error always raises


def _run_single(
    engine: Engine,
    caller: CallerContext,
    fn,
) -> Any:
    require_human(caller)
    use_actor("human")
    try:
        with engine.transaction():
            return fn()
    except Exception as exc:  # noqa: BLE001 — classified, then re-raised
        _map_command_error(exc)
        raise  # pragma: no cover


def fill_gate(
    engine: Engine, caller: CallerContext, payload: GateFillInput
) -> GateFillResult:
    def _run() -> GateFillResult:
        task = _require_task(engine, payload.task_id, action="gate fill")
        from workflow_app.human import fill_decision

        result = fill_decision(
            engine,
            payload.task_id,
            payload.gate,
            payload.verdict,
            decided_by=payload.decided_by,
            expires_at=payload.expires_at,
            release=True,
        )
        return GateFillResult(
            decision_id=int(result["decision_id"]),
            task_id=payload.task_id,
            gate=payload.gate,
            verdict=payload.verdict,
            status=str(result.get("status") or "RELEASED"),
            decided_by=result.get("decided_by") or payload.decided_by or "human",
            expires_at=result.get("expires_at"),
        )

    return _run_single(engine, caller, _run)


def release_gate(
    engine: Engine, caller: CallerContext, payload: GateReleaseInput
) -> GateReleaseResult:
    def _run() -> GateReleaseResult:
        decision = engine.fetchone(
            "SELECT decision_id, task_id FROM decisions WHERE decision_id = %s",
            (payload.decision_id,),
        )
        if decision is None:
            raise BoardNotFoundError(
                f"no such decision: {payload.decision_id}",
                resource="decision",
                identifier=payload.decision_id,
            )
        task = _require_task(
            engine, str(decision["task_id"]), action="decision release"
        )
        from workflow_app.human import release_decision

        result = release_decision(engine, payload.decision_id)
        return GateReleaseResult(
            decision_id=int(result.get("decision_id") or payload.decision_id),
            status=str(result.get("status") or "RELEASED"),
            task_id=str(task["task_id"]),
        )

    return _run_single(engine, caller, _run)


def park_task(
    engine: Engine, caller: CallerContext, payload: TaskIdInput
) -> TaskStatusResult:
    def _run() -> TaskStatusResult:
        task = _require_task(engine, payload.task_id, action="park")
        from workflow_app.stale import park_task as stale_park_task

        result = stale_park_task(engine, payload.task_id, actor="human")
        return TaskStatusResult(
            task_id=payload.task_id,
            status=str(result.get("status") or "ON_STALE"),
            previous_status=str(task.get("status") or ""),
        )

    return _run_single(engine, caller, _run)


def resume_task(
    engine: Engine, caller: CallerContext, payload: TaskIdInput
) -> TaskStatusResult:
    def _run() -> TaskStatusResult:
        task = _require_task(engine, payload.task_id, action="resume")
        from workflow_app.stale import resume_task as stale_resume_task

        result = stale_resume_task(engine, payload.task_id, actor="human")
        return TaskStatusResult(
            task_id=payload.task_id,
            status=str(result.get("status") or ""),
            previous_status=str(task.get("status") or ""),
        )

    return _run_single(engine, caller, _run)


def cancel_task(
    engine: Engine, caller: CallerContext, payload: CancelTaskInput
) -> TaskStatusResult:
    def _run() -> TaskStatusResult:
        task = _require_task(
            engine, payload.task_id, action="cancel", allow_cancel=True
        )
        from workflow_app.plane import transition

        transition(
            engine,
            payload.task_id,
            to_status="CANCEL",
            evidence=payload.evidence,
            agent_id="human",
            human_order=True,
        )
        return TaskStatusResult(
            task_id=payload.task_id,
            status="CANCEL",
            previous_status=str(task.get("status") or ""),
        )

    return _run_single(engine, caller, _run)


def spawn_worker(
    engine: Engine, caller: CallerContext, payload: SpawnWorkerInput
) -> SpawnResult:
    def _run() -> SpawnResult:
        task = _require_task(engine, payload.task_id, action="spawn")
        if payload.role not in ("worker",):
            raise BoardCommandRefused(
                "board spawn role must be worker (review = "
                f"review-subagent), got {payload.role!r}"
            )
        from workflow_app.plane import spawn

        result = spawn(
            engine,
            payload.role,
            payload.task_id,
            payload.phase,
            node_id=payload.node_id or caller.node_id,
            human_spawn=True,
            worker_id=payload.worker_id,
        )
        notice = engine.fetchone(
            """SELECT notice_id FROM notices
               WHERE task_id = %s AND notice_type = 'spawn'
               ORDER BY notice_id DESC LIMIT 1""",
            (payload.task_id,),
        )
        area_id = payload.area_id or implicit_area(
            str(task.get("project_id") or "")
        )
        return SpawnResult(
            task_id=payload.task_id,
            area_id=area_id,
            phase=payload.phase,
            notice_id=int(notice["notice_id"]) if notice is not None else None,
            spawned=bool(result.get("spawned", True)),
            role=str(result.get("role") or payload.role),
            form_id=result.get("form_id"),
            form_version=result.get("form_version"),
            review_id=result.get("review_id"),
            warning=result.get("warning"),
        )

    return _run_single(engine, caller, _run)


def deregister_agent(
    engine: Engine, caller: CallerContext, payload: DeregisterAgentInput
) -> AgentDeregisterResult:
    def _run() -> AgentDeregisterResult:
        row = engine.fetchone(
            "SELECT agent_id, role FROM agents WHERE agent_id = %s",
            (payload.agent_id,),
        )
        if row is None:
            raise BoardNotFoundError(
                f"no such agent: {payload.agent_id!r}",
                resource="agent",
                identifier=payload.agent_id,
            )
        from workflow_app.roles import force_deregister

        result = force_deregister(engine, payload.agent_id, actor="human")
        return AgentDeregisterResult(
            agent_id=str(result.get("agent_id") or payload.agent_id),
            role=result.get("role") or row.get("role"),
            deregistered=bool(result.get("deregistered", True)),
        )

    return _run_single(engine, caller, _run)


def add_pending(
    engine: Engine, caller: CallerContext, payload: PendingAddInput
) -> PendingAddResult:
    def _run() -> PendingAddResult:
        from workflow_app.pending import add_pending as pending_add

        item = pending_add(
            engine,
            payload.body,
            source=payload.source or "board",
            author=payload.author or "human",
            project_id=payload.project_id,
            actor="human",
        )
        view = _pending_item_view(item)
        return PendingAddResult(pending=view, pending_id=view.pending_id)

    return _run_single(engine, caller, _run)


def decide_pending(
    engine: Engine, caller: CallerContext, payload: PendingDecideInput
) -> PendingDecideResult:
    def _run() -> PendingDecideResult:
        from workflow_app.pending import decide_pending as pending_decide

        result = pending_decide(
            engine,
            payload.pending_id,
            payload.decision,
            actor="human",
            duplicate_of=payload.duplicate_of,
            form_id=payload.form_id,
            project_id=payload.project_id,
            task_id=payload.task_id,
            goal=payload.goal,
        )
        view = _pending_item_view(result)
        task = result.get("task")
        return PendingDecideResult(
            pending=view,
            pending_id=view.pending_id,
            state=view.state,
            task_id=(
                view.promoted_task_id
                or (task.get("task_id") if isinstance(task, dict) else None)
            ),
            task=task if isinstance(task, dict) else None,
        )

    return _run_single(engine, caller, _run)


def _node_pause_result(status: dict[str, Any]) -> NodePauseResult:
    agents = [
        NodePauseAgentView(
            agent_id=str(agent.get("agent_id") or ""),
            role=agent.get("role"),
            task_id=agent.get("task_id"),
            pid=agent.get("pid"),
            harness=agent.get("harness"),
            state=str(agent.get("state") or "stale"),
            last_heartbeat=agent.get("last_heartbeat"),
            held_at=agent.get("held_at"),
        )
        for agent in status.get("agents") or []
    ]
    return NodePauseResult(
        node_id=status.get("node_id"),
        paused=bool(status.get("paused")),
        paused_at=status.get("paused_at"),
        paused_by=status.get("paused_by"),
        counts=dict(
            status.get("counts") or {"working": 0, "held": 0, "stale": 0}
        ),
        clean=bool(status.get("clean")),
        agents=agents,
    )


def set_node_pause(
    engine: Engine, caller: CallerContext, payload: NodePauseInput
) -> NodePauseResult:
    def _run() -> NodePauseResult:
        node_id = payload.node_id or caller.node_id
        if not node_id:
            raise BoardCommandRefused(
                "no node_id on this node — run `workflow-app install` first"
            )
        from workflow_app.pause import set_node_paused

        status = set_node_paused(
            engine, node_id, bool(payload.paused), "human"
        )
        return _node_pause_result(status)

    return _run_single(engine, caller, _run)


def pause_node(
    engine: Engine, caller: CallerContext, payload: NodePauseInput | None = None
) -> NodePauseResult:
    payload = payload or NodePauseInput(paused=True)
    return set_node_pause(
        engine,
        caller,
        NodePauseInput(paused=True, node_id=payload.node_id),
    )


def resume_node(
    engine: Engine, caller: CallerContext, payload: NodePauseInput | None = None
) -> NodePauseResult:
    payload = payload or NodePauseInput(paused=False)
    return set_node_pause(
        engine,
        caller,
        NodePauseInput(paused=False, node_id=payload.node_id),
    )


node_pause = set_node_pause


def bind_helper(
    engine: Engine, caller: CallerContext, payload: HelperBindInput
) -> HelperBindResult:
    """Bind a live session pid as helper.

    Roles.bind_helper performs read-only OS checks before its own DB
    transaction (pid alive, cmdline is an agent CLI, start time). We do not
    wrap it in an outer transaction so those OS checks stay outside it.
    """
    require_human(caller)
    use_actor("human")
    try:
        from workflow_app.roles import bind_helper as roles_bind_helper

        row = roles_bind_helper(
            engine,
            int(payload.pid),
            payload.harness,
            payload.project_id,
            node_id=payload.node_id or caller.node_id,
        )
        return HelperBindResult(
            agent_id=row.get("agent_id"),
            pid=row.get("pid"),
            harness=row.get("harness"),
            project_id=row.get("project_id"),
            node_id=row.get("node_id"),
            bound_by=row.get("bound_by"),
        )
    except Exception as exc:  # noqa: BLE001 — classified, then re-raised
        _map_command_error(exc)
        raise  # pragma: no cover


def unbind_helper(
    engine: Engine, caller: CallerContext, payload: HelperUnbindInput
) -> HelperUnbindResult:
    def _run() -> HelperUnbindResult:
        from workflow_app.roles import unbind_helper as roles_unbind_helper

        result = roles_unbind_helper(
            engine, int(payload.pid), payload.harness
        )
        unbound = [str(item) for item in result.get("unbound") or []]
        return HelperUnbindResult(
            pid=int(result.get("pid") or payload.pid),
            unbound=unbound,
            count=len(unbound),
        )

    return _run_single(engine, caller, _run)


__all__ = [
    "add_pending",
    "bind_helper",
    "cancel_task",
    "decide_pending",
    "deregister_agent",
    "fill_gate",
    "node_pause",
    "parse_slot_form",
    "park_task",
    "pause_node",
    "release_gate",
    "resume_node",
    "resume_task",
    "set_node_pause",
    "spawn_worker",
    "submit_slots",
    "unbind_helper",
]
