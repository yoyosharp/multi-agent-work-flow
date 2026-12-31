"""Task-list, task-detail, trace, and artifact-content view-models."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

from workflow_app.board_views.context import CallerContext, require_human
from workflow_app.board_views.dto import (
    ALL_STATUSES,
    ART_FILLED,
    ART_TO_FILL,
    DEFAULT_PER_PAGE,
    DEFAULT_STATUSES,
    IMPLICIT_AREA_TYPE,
    MAX_PER_PAGE,
    ArtifactContentView,
    ArtifactSlotView,
    ArtifactView,
    ClaimView,
    DecisionView,
    GateFormView,
    PhaseSequenceView,
    PhaseView,
    ReviewView,
    SlotView,
    SpawnAffordance,
    TaskActions,
    TaskDetailView,
    TaskListItem,
    TaskListFacets,
    TaskListFilters,
    TaskListResult,
    TraceEvent,
    TraceView,
    TrackPhaseView,
    TrackView,
    WorkerView,
    implicit_area,
)
from workflow_app.board_views.errors import (
    BoardNotFoundError,
    db_guard,
    is_db_connection_error,
)
from workflow_app.board_views.queries import (
    artifact_slot_state,
    build_slots,
    entry_for_phase,
    living_workers,
    load_artifacts,
    load_claims,
    load_decisions,
    load_form_definition,
    load_reviews,
    load_task_row,
    migration_warnings,
    phase_names_for,
    step_id_for_phase,
    to_epoch,
)
from workflow_app.db import Engine, parse_json_fields


def _phase_entries_from_task(
    engine: Engine, caller: CallerContext, task: dict[str, Any]
) -> list[dict[str, Any]]:
    if task.get("form_id") is None or task.get("form_version") is None:
        return []
    return load_form_definition(
        engine, caller, task["form_id"], task["form_version"]
    )["phases"]


def _track_for_task(
    task: dict[str, Any],
    entries: list[dict[str, Any]],
    *,
    worker: WorkerView | None = None,
) -> TrackView:
    project_id = str(task.get("project_id") or "")
    area_id = implicit_area(project_id)
    track_id = f"{area_id}:main"
    names = [str(entry.get("phase") or "") for entry in entries]
    current = names.index(task.get("phase")) if task.get("phase") in names else -1
    step_id = step_id_for_phase(entries, task.get("phase"), task)
    track_phases: list[TrackPhaseView] = []
    for index, entry in enumerate(entries):
        phase = str(entry.get("phase") or "")
        if index < current:
            state, mark = "done", "completed"
        elif index == current:
            state, mark = "current", "current"
        else:
            state, mark = "upcoming", "upcoming"
        track_phases.append(
            TrackPhaseView(
                phase=phase,
                phase_index=index,
                step_id=step_id_for_phase(entries, phase, task) or phase,
                state=state,
                mark=mark,
                status=entry.get("status"),
                gate=entry.get("gate"),
                area_id=area_id,
                area_type=IMPLICIT_AREA_TYPE,
                track_id=track_id,
            )
        )
    return TrackView(
        track_id=track_id,
        area_id=area_id,
        area_type=IMPLICIT_AREA_TYPE,
        project_id=project_id,
        form_id=task.get("form_id"),
        form_version=task.get("form_version"),
        phase=task.get("phase"),
        step_id=step_id,
        status=task.get("status"),
        phases=track_phases,
        implicit=True,
        worker=worker,
    )


def _open_slots_for_tasks(
    engine: Engine, task_ids: list[str]
) -> dict[str, int]:
    if not task_ids:
        return {}
    counts: dict[str, int] = {task_id: 0 for task_id in task_ids}
    try:
        qa_rows = engine.fetchall(
            """SELECT task_id, COUNT(*) AS n FROM qa
               WHERE task_id = ANY(%s)
                 AND COALESCE(answer, '') = ''
               GROUP BY task_id""",
            (task_ids,),
        )
        for row in qa_rows:
            counts[str(row["task_id"])] = counts.get(str(row["task_id"]), 0) + int(
                row["n"] or 0
            )
    except Exception as exc:  # noqa: BLE001 — optional table degrade
        if is_db_connection_error(exc):
            raise
    try:
        review_rows = engine.fetchall(
            "SELECT task_id, findings FROM reviews WHERE task_id = ANY(%s)",
            (task_ids,),
        )
        for row in review_rows:
            findings = parse_json_fields(row, "findings").get("findings") or []
            task_id = str(row["task_id"])
            for finding in findings:
                if isinstance(finding, dict) and not (
                    finding.get("verdict") or ""
                ).strip():
                    counts[task_id] = counts.get(task_id, 0) + 1
    except Exception as exc:  # noqa: BLE001 — optional table degrade
        if is_db_connection_error(exc):
            raise
    try:
        decision_rows = engine.fetchall(
            """SELECT task_id, COUNT(*) AS n FROM decisions
               WHERE task_id = ANY(%s) AND status = 'HELD'
               GROUP BY task_id""",
            (task_ids,),
        )
        for row in decision_rows:
            counts[str(row["task_id"])] = counts.get(str(row["task_id"]), 0) + int(
                row["n"] or 0
            )
    except Exception as exc:  # noqa: BLE001 — optional table degrade
        if is_db_connection_error(exc):
            raise
    return counts


def _pending_gate_counts(engine: Engine, task_ids: list[str]) -> dict[str, int]:
    if not task_ids:
        return {}
    try:
        rows = engine.fetchall(
            """SELECT task_id, COUNT(*) AS n FROM decisions
               WHERE task_id = ANY(%s) AND status = 'HELD'
               GROUP BY task_id""",
            (task_ids,),
        )
    except Exception as exc:  # noqa: BLE001 — optional table degrade
        if is_db_connection_error(exc):
            raise
        return {}
    return {str(row["task_id"]): int(row["n"] or 0) for row in rows}


def build_task_list(
    engine: Engine,
    caller: CallerContext,
    filters: TaskListFilters | dict[str, list[str]] | None = None,
    *,
    parse_area_type: bool = True,
) -> TaskListResult:
    require_human(caller)
    if filters is None:
        filters = TaskListFilters.from_query({}, parse_area_type=parse_area_type)
    elif isinstance(filters, dict):
        filters = TaskListFilters.from_query(
            filters, parse_area_type=parse_area_type
        )
    with db_guard():
        area_matches = filters.area_type in (None, "", IMPLICIT_AREA_TYPE)
        extra_where: list[str] = []
        extra_params: list[Any] = []
        if filters.form_id is not None:
            extra_where.append("form_id = %s")
            extra_params.append(filters.form_id)
        if filters.project_id is not None:
            extra_where.append("project_id = %s")
            extra_params.append(filters.project_id)
        if filters.search:
            extra_where.append("(task_id ILIKE %s OR goal ILIKE %s)")
            extra_params.extend([f"%{filters.search}%", f"%{filters.search}%"])
        extra_sql = (" WHERE " + " AND ".join(extra_where)) if extra_where else ""

        counts = {status: 0 for status in ALL_STATUSES}
        if area_matches:
            for row in engine.fetchall(
                "SELECT status, COUNT(*) AS n FROM tasks"
                + extra_sql
                + " GROUP BY status",
                extra_params,
            ):
                if row["status"] in counts:
                    counts[row["status"]] = int(row["n"])

        if filters.statuses and area_matches:
            where = ["t.status = ANY(%s)"] + extra_where
            params: list[Any] = [filters.statuses] + extra_params
            tasks = engine.fetchall(
                """SELECT t.task_id, t.project_id, t.form_id, t.form_version,
                          t.status, t.phase, t.goal, t.last_action_at,
                          t.created_at, t.updated_at,
                          to_jsonb(t) ->> 'step_id' AS step_id
                   FROM tasks t
                   WHERE """
                + " AND ".join(where)
                + """ ORDER BY t.last_action_at DESC NULLS LAST,
                             t.created_at DESC""",
                params,
            )
        else:
            tasks = []
        total = len(tasks)
        shown = tasks[(filters.page - 1) * filters.per_page:
                      filters.page * filters.per_page]

        form_values = [row["form_id"] for row in engine.fetchall(
            "SELECT DISTINCT form_id FROM forms ORDER BY form_id")]
        if filters.form_id and filters.form_id not in form_values:
            form_values.append(filters.form_id)
        project_values = [row["project_id"] for row in engine.fetchall(
            "SELECT project_id FROM projects ORDER BY project_id")]
        if filters.project_id and filters.project_id not in project_values:
            project_values.append(filters.project_id)

        workers = living_workers(engine, caller)
        worker_by_task: dict[str, WorkerView] = {}
        for row in workers:
            worker_view = WorkerView(
                agent_id=row["agent_id"],
                task_id=row.get("task_id"),
                last_heartbeat=row.get("last_heartbeat"),
                live=True,
            )
            if worker_view.task_id:
                worker_by_task.setdefault(worker_view.task_id, worker_view)

        form_cache: dict[tuple[Any, Any], list[dict[str, Any]]] = {}
        phase_names_cache: dict[tuple[Any, Any], list[str]] = {}
        for task in shown:
            key = (task.get("form_id"), task.get("form_version"))
            if key not in form_cache:
                definition = load_form_definition(
                    engine, caller, task["form_id"], task["form_version"]
                )
                form_cache[key] = definition["phases"]
                phase_names_cache[key] = [
                    str(entry.get("phase") or "")
                    for entry in definition["phases"]
                ]

        shown_ids = [str(task["task_id"]) for task in shown]
        pending_counts = _pending_gate_counts(engine, shown_ids)
        open_counts = _open_slots_for_tasks(engine, shown_ids)

        items: list[TaskListItem] = []
        for task in shown:
            key = (task.get("form_id"), task.get("form_version"))
            entries = form_cache.get(key, [])
            names = phase_names_cache.get(key, [])
            phase = str(task.get("phase") or "")
            current = names.index(phase) if phase in names else -1
            project_id = str(task.get("project_id") or "")
            area_id = implicit_area(project_id)
            step_id = task.get("step_id") or step_id_for_phase(
                entries, phase, task
            )
            worker = worker_by_task.get(str(task["task_id"]))
            track = _track_for_task(task, entries, worker=worker)
            items.append(
                TaskListItem(
                    task_id=str(task["task_id"]),
                    project_id=project_id,
                    form_id=str(task.get("form_id") or ""),
                    form_version=task.get("form_version"),
                    status=str(task.get("status") or ""),
                    phase=phase,
                    goal=str(task.get("goal") or ""),
                    last_action_at=task.get("last_action_at"),
                    created_at=task.get("created_at"),
                    updated_at=task.get("updated_at"),
                    area_id=area_id,
                    area_type=IMPLICIT_AREA_TYPE,
                    step_id=step_id,
                    phase_names=names,
                    phase_index=current,
                    parked=task.get("status") == "ON_STALE",
                    tracks=[track],
                    pending_gates=pending_counts.get(str(task["task_id"]), 0),
                    open_slots=open_counts.get(str(task["task_id"]), 0),
                )
            )

        area_types: list[str] = []
        if total or project_values:
            area_types = [IMPLICIT_AREA_TYPE]
        if filters.area_type and filters.area_type not in area_types:
            area_types.append(filters.area_type)

        return TaskListResult(
            items=items,
            counts=counts,
            facets=TaskListFacets(
                forms=form_values,
                projects=project_values,
                area_types=area_types,
            ),
            page=filters.page,
            per_page=filters.per_page,
            total=total,
            shown=len(shown),
            filters=filters,
            living_workers=[
                WorkerView(
                    agent_id=row["agent_id"],
                    task_id=row.get("task_id"),
                    last_heartbeat=row.get("last_heartbeat"),
                    live=True,
                )
                for row in workers
            ],
            warnings=migration_warnings(engine, caller),
        )


def _assemble_phase_sequence(
    engine: Engine, caller: CallerContext, task: dict[str, Any]
) -> tuple[
    PhaseSequenceView,
    list[ClaimView],
    list[DecisionView],
    list[ReviewView],
    list[SlotView],
    list[ArtifactView],
    list[dict[str, Any]],
]:
    task_id = str(task["task_id"])
    definition = load_form_definition(
        engine, caller, task.get("form_id"), task.get("form_version")
    )
    entries = definition["phases"]
    names = [str(entry.get("phase") or "") for entry in entries]
    current = names.index(task["phase"]) if task.get("phase") in names else -1
    project_id = str(task.get("project_id") or "")
    area_id = implicit_area(project_id)
    track_id = f"{area_id}:main"

    artifacts = load_artifacts(engine, caller, task_id, with_size=True)
    for artifact in artifacts:
        artifact.area_id = area_id
        artifact.area_type = IMPLICIT_AREA_TYPE
        artifact.track_id = track_id
    artifact_dicts = [artifact.to_dict() for artifact in artifacts]
    artifact_by_id = {artifact.artifact_id: artifact for artifact in artifacts}
    claims = load_claims(engine, caller, task_id)
    decisions = load_decisions(engine, caller, task_id)
    reviews = load_reviews(engine, caller, task_id)
    for claim in claims:
        claim.area_id = area_id
        claim.area_type = IMPLICIT_AREA_TYPE
        claim.step_id = step_id_for_phase(entries, claim.phase, task)
    for decision in decisions:
        decision.area_id = area_id
        decision.area_type = IMPLICIT_AREA_TYPE
        decision.step_id = step_id_for_phase(entries, decision.phase, task)
        decision.task_id = task_id
        decision.task_status = task.get("status")
        decision.task_phase = task.get("phase")
        decision.task_goal = task.get("goal")
        decision.form_id = task.get("form_id")
    for review in reviews:
        review.area_id = area_id
        review.area_type = IMPLICIT_AREA_TYPE
        review.step_id = (
            review.step_id
            or step_id_for_phase(entries, review.phase, task)
        )
    slots = build_slots(engine, caller, task, entries=entries)
    worklog = engine.fetchall(
        """SELECT agent_id, entry, created_at FROM worklog
           WHERE task_id = %s ORDER BY worklog_id DESC LIMIT 100""",
        (task_id,),
    )

    phases: list[PhaseView] = []
    for index, entry in enumerate(entries):
        phase = str(entry.get("phase") or "")
        if index < current:
            state, mark = "done", "completed"
        elif index == current:
            state, mark = "current", "current"
        else:
            state, mark = "upcoming", "upcoming"
        required = [str(a) for a in (entry.get("artifacts") or [])]
        slot_views: list[ArtifactSlotView] = []
        for name in required:
            slot_state, row = artifact_slot_state(
                index, current, phase, name, artifact_dicts
            )
            artifact = (
                artifact_by_id.get(int(row["artifact_id"]))
                if row is not None
                else None
            )
            slot_views.append(
                ArtifactSlotView(
                    phase=phase,
                    phase_index=index,
                    current_index=current,
                    name=name,
                    state=slot_state,
                    artifact=artifact,
                    required=True,
                    upcoming=(slot_state == ART_TO_FILL and index > current),
                    area_id=area_id,
                    area_type=IMPLICIT_AREA_TYPE,
                    track_id=track_id,
                )
            )
        slot_states = [slot.state for slot in slot_views]
        done_count = sum(1 for st in slot_states if st != ART_TO_FILL)
        to_fill = (
            sum(1 for st in slot_states if st == ART_TO_FILL)
            if index <= current
            else 0
        )
        gate = entry.get("gate")
        holding = next(
            (
                claim
                for claim in reversed(claims)
                if claim.phase == phase
                and claim.status in ("DECLARED", "EXECUTING")
            ),
            None,
        )
        extra = [
            artifact
            for artifact in artifacts
            if artifact.phase == phase and artifact.name not in required
        ]
        phase_slots = [slot for slot in slots if slot.phase == phase]
        gate_decisions = [
            decision
            for decision in decisions
            if gate and decision.gate == gate
        ]
        phase_reviews = [
            review for review in reviews if review.phase == phase
        ]
        phase_claims = [claim for claim in claims if claim.phase == phase]
        claimants = {
            claim.worker_id for claim in phase_claims if claim.worker_id
        }
        phase_log = [
            row
            for row in worklog
            if row.get("agent_id") in claimants
            or phase in str(row.get("entry") or "")
        ][:20]
        phases.append(
            PhaseView(
                index=index,
                phase=phase,
                step_id=step_id_for_phase(entries, phase, task) or phase,
                state=state,
                mark=mark,
                status=entry.get("status"),
                gate=gate,
                required=required,
                slot_states=slot_states,
                done_count=done_count,
                to_fill=to_fill,
                holding_claim=holding,
                parked=(
                    index == current and task.get("status") == "ON_STALE"
                ),
                artifact_slots=slot_views,
                extra_artifacts=extra,
                slots=phase_slots,
                gate_decisions=gate_decisions,
                reviews=phase_reviews,
                claims=phase_claims,
                worklog=phase_log,
                area_id=area_id,
                area_type=IMPLICIT_AREA_TYPE,
                track_id=track_id,
            )
        )

    track = _track_for_task(task, entries)
    sequence = PhaseSequenceView(
        form_found=bool(definition["found"]),
        entries=entries,
        names=names,
        current_index=current,
        phases=phases,
        track=track,
        area_id=area_id,
        area_type=IMPLICIT_AREA_TYPE,
    )
    return sequence, claims, decisions, reviews, slots, artifacts, worklog


def build_phase_sequence(
    engine: Engine, caller: CallerContext, task: dict[str, Any]
) -> PhaseSequenceView:
    require_human(caller)
    with db_guard():
        sequence, *_rest = _assemble_phase_sequence(engine, caller, task)
        return sequence


def _gate_form_view(
    task: dict[str, Any],
    entries: list[dict[str, Any]],
    gates: list[dict[str, Any]],
) -> GateFormView:
    entry = entry_for_phase(entries, task.get("phase"))
    gate_name = entry.get("gate") if entry is not None else None
    gate_verdicts: list[str] = []
    if gate_name is not None:
        gate = next(
            (
                item
                for item in gates
                if item.get("gate") == gate_name
            ),
            None,
        )
        if gate is not None and gate.get("type") == "human decision":
            gate_verdicts = list(gate.get("verdicts") or [])
    if gate_name is not None and gate_verdicts:
        return GateFormView(
            gate_name=str(gate_name),
            verdicts=[str(v) for v in gate_verdicts],
            is_human_decision=True,
            mode="human",
            task_id=str(task["task_id"]),
        )
    if gate_name is not None:
        return GateFormView(
            gate_name=str(gate_name),
            verdicts=[],
            is_human_decision=False,
            mode="non_human",
            task_id=str(task["task_id"]),
            message=(
                f"Current phase's gate {gate_name} is not a human "
                "decision — no gate form here."
            ),
        )
    return GateFormView(task_id=str(task["task_id"]), mode="none")


def _task_actions(
    engine: Engine,
    task: dict[str, Any],
    entries: list[dict[str, Any]],
    *,
    node_id: str | None,
    live_worker_owns: bool,
) -> tuple[TaskActions, SpawnAffordance]:
    status = str(task.get("status") or "")
    phase = str(task.get("phase") or "")
    names = [str(entry.get("phase") or "") for entry in entries]
    can_park = status in (
        "PLANNED",
        "IN_PROGRESS",
        "IN_REVIEW",
        "WAITING_FOR_REVIEW",
        "DONE",
    )
    can_resume = status == "ON_STALE"
    can_cancel = status != "CANCEL"
    spawn_reasons: list[str] = []
    if status in ("CANCEL", "DELIVERED"):
        spawn_reasons.append(f"task is terminal ({status})")
    if status == "ON_STALE":
        spawn_reasons.append("task is parked ON_STALE")
    if names and phase not in names:
        spawn_reasons.append(f"phase {phase!r} is not in the recorded form")
    if live_worker_owns:
        spawn_reasons.append("a live worker already owns the task")
    if node_id:
        try:
            from workflow_app.pause import is_node_paused

            if is_node_paused(engine, node_id):
                spawn_reasons.append(f"node {node_id!r} is paused")
        except Exception as exc:  # noqa: BLE001 — pre-0024 degrade
            if is_db_connection_error(exc):
                raise
    allowed = not spawn_reasons
    spawn = SpawnAffordance(
        allowed=allowed,
        role="worker",
        phase=phase,
        area_id=implicit_area(str(task.get("project_id") or "")),
        reason="; ".join(spawn_reasons) if spawn_reasons else None,
    )
    refusals: dict[str, str] = {}
    if not can_park:
        refusals["park"] = f"task status {status!r} cannot be parked"
    if not can_resume:
        refusals["resume"] = f"task status {status!r} is not ON_STALE"
    if not can_cancel:
        refusals["cancel"] = "task is already CANCEL"
    if not allowed:
        refusals["spawn"] = spawn.reason or "spawn refused"
    actions = TaskActions(
        can_park=can_park,
        can_resume=can_resume,
        can_cancel=can_cancel,
        can_spawn=allowed,
        spawn=spawn,
        refusals=refusals,
    )
    return actions, spawn


def build_task_detail(
    engine: Engine,
    caller: CallerContext,
    task_id: str,
    node_id: str | None = None,
) -> TaskDetailView:
    require_human(caller)
    with db_guard():
        task = load_task_row(engine, caller, task_id)
        if task is None:
            raise BoardNotFoundError(
                f"no such task: {task_id!r}", resource="task", identifier=task_id
            )
        (
            sequence,
            claims,
            decisions,
            reviews,
            slots,
            artifacts,
            worklog,
        ) = _assemble_phase_sequence(engine, caller, task)
        entries = sequence.entries
        definition = load_form_definition(
            engine, caller, task.get("form_id"), task.get("form_version")
        )
        project_id = str(task.get("project_id") or "")
        area_id = implicit_area(project_id)

        holding = next(
            (
                claim
                for claim in reversed(claims)
                if claim.status in ("DECLARED", "EXECUTING")
            ),
            None,
        )
        workers = [
            WorkerView(
                agent_id=row["agent_id"],
                task_id=row.get("task_id"),
                last_heartbeat=row.get("last_heartbeat"),
                area_id=area_id,
                area_type=IMPLICIT_AREA_TYPE,
                live=True,
            )
            for row in living_workers(engine, caller)
            if row.get("task_id") == task_id
        ]
        live_worker = workers[0] if workers else None
        track = _track_for_task(task, entries, worker=live_worker)
        if sequence.track is not None:
            sequence.track.worker = live_worker
        actions, spawn = _task_actions(
            engine,
            task,
            entries,
            node_id=node_id,
            live_worker_owns=live_worker is not None,
        )

        # Danh sách phẳng hiển thị nhãn phase nhưng không hiện kích thước
        # (legacy không chọn size_chars ở danh sách phẳng); slot trong modal
        # giữ show_phase=False, show_size=True. Sao chép thay vì sửa trực
        # tiếp để không ảnh hưởng slot dùng chung.
        detail_artifact_slots: list[ArtifactSlotView] = [
            replace(slot, show_phase=True, show_size=False)
            for phase in sequence.phases
            for slot in phase.artifact_slots
        ]
        extra_artifacts = [
            artifact
            for phase in sequence.phases
            for artifact in phase.extra_artifacts
        ]
        seen: set[int] = {artifact.artifact_id for artifact in extra_artifacts}
        required_pairs = {
            (str(entry.get("phase") or ""), str(name))
            for entry in entries
            for name in (entry.get("artifacts") or [])
        }
        for artifact in artifacts:
            if (artifact.phase, artifact.name) not in required_pairs and (
                artifact.artifact_id not in seen
            ):
                extra_artifacts.append(artifact)
                seen.add(artifact.artifact_id)

        questions = engine.fetchall(
            """SELECT question, answer, status FROM qa
               WHERE task_id = %s ORDER BY qa_id""",
            (task_id,),
        )
        audit = engine.fetchall(
            """SELECT action, actor, created_at FROM audit_trail
               WHERE entity = 'task' AND entity_id = %s
               ORDER BY audit_id DESC LIMIT 20""",
            (task_id,),
        )
        step_id = task.get("step_id") or step_id_for_phase(
            entries, task.get("phase"), task
        )
        return TaskDetailView(
            task=dict(task),
            task_id=task_id,
            project_id=project_id,
            area_id=area_id,
            area_type=IMPLICIT_AREA_TYPE,
            tracks=[track],
            phase_sequence=sequence,
            phases=sequence.phases,
            artifacts=artifacts,
            artifact_slots=detail_artifact_slots,
            extra_artifacts=extra_artifacts,
            slots=slots,
            holding_claim=holding,
            claims=claims,
            decisions=decisions,
            reviews=reviews,
            workers=workers,
            gate_form=_gate_form_view(task, entries, definition["gates"]),
            spawn=spawn,
            actions=actions,
            worklog=list(worklog)[:20],
            questions=questions,
            audit=audit,
            step_id=step_id,
        )


def _cursor_offset(cursor: str | None) -> int:
    if not cursor:
        return 0
    try:
        return max(0, int(str(cursor)))
    except (TypeError, ValueError):
        return 0


def build_task_trace(
    engine: Engine,
    caller: CallerContext,
    task_id: str,
    cursor: str | None = None,
    limit: int = 50,
) -> TraceView:
    """Combined worklog + audit, newest first, cursor-paginated (lazy)."""
    require_human(caller)
    with db_guard():
        task = load_task_row(engine, caller, task_id)
        if task is None:
            raise BoardNotFoundError(
                f"no such task: {task_id!r}", resource="task", identifier=task_id
            )
        try:
            limit_int = int(limit)
        except (TypeError, ValueError):
            limit_int = 50
        limit_int = max(1, min(200, limit_int))
        offset = _cursor_offset(cursor)
        fetch_limit = offset + limit_int + 1
        worklog = engine.fetchall(
            """SELECT worklog_id, agent_id, entry, created_at FROM worklog
               WHERE task_id = %s ORDER BY worklog_id DESC LIMIT %s""",
            (task_id, fetch_limit),
        )
        audit = engine.fetchall(
            """SELECT audit_id, action, actor, created_at FROM audit_trail
               WHERE entity = 'task' AND entity_id = %s
               ORDER BY audit_id DESC LIMIT %s""",
            (task_id, fetch_limit),
        )
        events: list[TraceEvent] = []
        for row in worklog:
            events.append(
                TraceEvent(
                    kind="worklog",
                    timestamp=row.get("created_at"),
                    actor=row.get("agent_id"),
                    summary=str(row.get("entry") or ""),
                    detail=dict(row),
                    source_id=int(row["worklog_id"])
                    if row.get("worklog_id") is not None
                    else None,
                )
            )
        for row in audit:
            events.append(
                TraceEvent(
                    kind="audit",
                    timestamp=row.get("created_at"),
                    actor=row.get("actor"),
                    summary=str(row.get("action") or ""),
                    detail=dict(row),
                    source_id=int(row["audit_id"])
                    if row.get("audit_id") is not None
                    else None,
                )
            )
        events.sort(
            key=lambda event: (
                int(to_epoch(event.timestamp) or 0),
                event.source_id or 0,
            ),
            reverse=True,
        )
        page = events[offset: offset + limit_int]
        has_more = len(events) > offset + limit_int
        next_cursor = str(offset + limit_int) if has_more else None
        return TraceView(
            task_id=task_id,
            events=page,
            next_cursor=next_cursor,
            has_more=has_more,
        )


def build_artifact_content(
    engine: Engine,
    caller: CallerContext,
    task_id: str,
    artifact_id: int,
    node_id: str | None = None,
) -> ArtifactContentView:
    """Artifact modal body metadata/content (renderer turns it into HTML)."""
    require_human(caller)
    with db_guard():
        row = engine.fetchone(
            """SELECT a.artifact_id, a.name, a.phase, a.kind, a.content_ref,
                      t.project_id
               FROM artifacts a JOIN tasks t ON t.task_id = a.task_id
               WHERE a.artifact_id = %s AND a.task_id = %s""",
            (artifact_id, task_id),
        )
        if row is None:
            return ArtifactContentView(
                status=404,
                artifact_id=artifact_id,
                task_id=task_id,
                mode="missing",
                message="No such artifact.",
            )
        project_id = str(row.get("project_id") or "")
        area_id = implicit_area(project_id)
        ref = (row.get("content_ref") or "").strip()
        if "\n" in ref or len(ref) > 120:
            first = ref.splitlines()[0][:80] if ref else ""
            ref_display = f"{first}… (inline document, {len(ref)} chars)"
        else:
            ref_display = ref
        base = dict(
            status=200,
            artifact_id=int(row.get("artifact_id") or artifact_id),
            task_id=task_id,
            name=row.get("name"),
            phase=row.get("phase"),
            kind=row.get("kind"),
            area_id=area_id,
            area_type=IMPLICIT_AREA_TYPE,
            content_ref=ref,
            content_ref_display=ref_display,
        )
        try:
            parsed = json.loads(ref)
        except ValueError:
            parsed = None
        if isinstance(parsed, list):
            return ArtifactContentView(items=list(parsed), mode="commit_list", **base)
        if "\n" in ref:
            if len(ref) > 200_000:
                return ArtifactContentView(
                    mode="inline_too_large",
                    inline_length=len(ref),
                    message=(
                        f"Inline document is {len(ref)} chars, "
                        "over the 200 KB render cap — not rendered."
                    ),
                    **base,
                )
            return ArtifactContentView(
                mode="markdown",
                markdown_text=ref,
                inline_length=len(ref),
                **base,
            )
        location = engine.fetchone(
            """SELECT repo FROM project_locations
               WHERE project_id = %s AND node_id = %s""",
            (row.get("project_id"), node_id),
        ) if node_id else None
        if location and location.get("repo") and ref:
            try:
                repo = Path(location["repo"]).resolve()
                candidate = (
                    (repo / ref).resolve()
                    if not Path(ref).is_absolute()
                    else Path(ref).resolve()
                )
                if candidate.is_file() and repo in candidate.parents:
                    text = candidate.read_text(
                        encoding="utf-8", errors="replace"
                    )[:200_000]
                    return ArtifactContentView(
                        mode="markdown", markdown_text=text, **base
                    )
            except OSError:
                pass
        return ArtifactContentView(
            mode="unreadable",
            message=(
                "The artifact content is not a readable file in this "
                "node's repo — the recorded reference above is what the "
                "app holds."
            ),
            **base,
        )


__all__ = [
    "DEFAULT_PER_PAGE",
    "DEFAULT_STATUSES",
    "MAX_PER_PAGE",
    "TaskListFilters",
    "build_artifact_content",
    "build_phase_sequence",
    "build_task_detail",
    "build_task_list",
    "build_task_trace",
]
