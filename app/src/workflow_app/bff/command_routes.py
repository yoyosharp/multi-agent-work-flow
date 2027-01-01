"""Các route lệnh ghi (POST) của Board BFF — mỏng, gọi Phase 1 services.

Mỗi handler: parse DTO → kiểm tra CSRF → mở engine → gọi đúng một hàm
trong ``workflow_app.board_views.commands`` với ``human_caller`` (actor do
server đặt là ``human``; không đọc actor/role/node từ thân yêu cầu) → ánh
xạ kết quả sang DTO hợp đồng. Mọi quy tắc từ chối/rollback nằm ở service;
BFF chỉ là adapter.
"""

from __future__ import annotations

import secrets
from typing import Any, Callable

from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import JSONResponse

import workflow_app.board_views as bv
from workflow_app.board_views.errors import BoardCommandRefused
from workflow_app.bff import schemas
from workflow_app.bff.errors import BffHttpError
from workflow_app.bff.routes import ERROR_RESPONSES, _engine, _human
from workflow_app.bff.serialise import epochify

# Thông điệp từ chối của service khi node chưa có node_id (hợp đồng §2:
# mã riêng ``node_not_registered`` thay vì ``refused`` chung).
_NODE_NOT_REGISTERED_MARKER = "no node_id on this node"


# ---------------------------------------------------------------------------
# CSRF + Idempotency-Key
# ---------------------------------------------------------------------------


def _require_csrf(request: Request) -> None:
    """Cookie ``board_csrf`` == header ``X-Board-CSRF`` == token của app."""
    token = str(request.app.state.csrf_token or "")
    header = (request.headers.get("x-board-csrf") or "").strip()
    cookie = (request.cookies.get("board_csrf") or "").strip()
    if not token or not header or not cookie:
        raise BffHttpError(
            403,
            "csrf_failed",
            "CSRF token missing — reload the board (bootstrap sets the "
            "cookie) and retry the command.",
        )
    if not (
        secrets.compare_digest(header, token)
        and secrets.compare_digest(cookie, token)
    ):
        raise BffHttpError(
            403,
            "csrf_failed",
            "CSRF token mismatch — the board token rotated or this request "
            "did not come from this board origin.",
        )


# CSRF là dependency cấp router: FastAPI giải dependency TRƯỚC khi validate
# thân yêu cầu, nên thiếu/sai token luôn ra 403 ``csrf_failed`` kể cả khi
# thân yêu cầu cũng sai (không để lỗi 422 che mất chốt CSRF).
command_router = APIRouter(
    prefix="/api/board/v1",
    responses=ERROR_RESPONSES,
    dependencies=[Depends(_require_csrf)],
)


def _command(
    request: Request,
    run: Callable[[Any], schemas.BaseModel],
) -> JSONResponse:
    """Chạy một lệnh với CSRF + dedupe ``Idempotency-Key`` (cửa sổ 10 phút).

    Chỉ cache kết quả 2xx: replay trả nguyên văn, service không chạy lại
    nên không nhân đôi ledger/audit/notice. Từ chối (4xx/5xx) không cache.
    """
    key = (request.headers.get("idempotency-key") or "").strip() or None
    store = request.app.state.idempotency
    now = int(request.app.state.clock())
    method = request.method
    path = request.url.path

    cached = store.get(key, method, path, now)
    if cached is not None:
        status, body = cached
        return JSONResponse(status_code=status, content=body)

    with store.key_lock(key):
        cached = store.get(key, method, path, now)
        if cached is not None:
            status, body = cached
            return JSONResponse(status_code=status, content=body)
        with _engine(request) as engine:
            payload = epochify(run(engine).model_dump(mode="json"))
        store.put(key, method, path, 200, payload, now)
        return JSONResponse(status_code=200, content=payload)


def _translate_refusal(exc: BoardCommandRefused) -> None:
    """Node chưa cài đặt → 409 ``node_not_registered`` (hợp đồng §2)."""
    if _NODE_NOT_REGISTERED_MARKER in str(exc):
        raise BffHttpError(409, "node_not_registered", str(exc)) from exc
    raise exc


# ---------------------------------------------------------------------------
# Slot submit
# ---------------------------------------------------------------------------


@command_router.post(
    "/tasks/{task_id}/slots:submit",
    response_model=schemas.SlotSubmitResponse,
    operation_id="submit_slots",
)
def submit_slots(
    task_id: str,
    request: Request,
    payload: schemas.SlotSubmitRequest = Body(...),
) -> JSONResponse:
    def run(engine: Any) -> schemas.BaseModel:
        result = bv.submit_slots(
            engine,
            _human(request),
            bv.SlotSubmitInput(
                task_id=task_id,
                answers=[
                    bv.SlotAnswerInput(
                        slot_type=item.slot_type,
                        slot_id=item.slot_id,
                        value=item.value,
                        finding_ref=item.finding_ref,
                        base_updated_at=item.base_updated_at,
                        review_id=item.review_id,
                        finding_index=item.finding_index,
                        slot_ref=item.slot_ref,
                        legacy_ref=item.legacy_ref,
                    )
                    for item in payload.answers
                ],
            ),
        )
        return schemas.SlotSubmitResponse(
            applied=[schemas.SlotApplied(**dict(item)) for item in result.applied],
            skipped=[schemas.SlotSkipped(**dict(item)) for item in result.skipped],
            task_status=str(result.task_status or ""),
        )

    return _command(request, run)


@command_router.post(
    "/gates:fill-release",
    response_model=schemas.GateFillReleaseResponse,
    operation_id="fill_release_gate",
)
def fill_release_gate(
    request: Request,
    payload: schemas.GateFillReleaseRequest = Body(...),
) -> JSONResponse:
    def run(engine: Any) -> schemas.BaseModel:
        result = bv.fill_gate(
            engine,
            _human(request),
            bv.GateFillInput(
                task_id=payload.task_id,
                gate=payload.gate,
                verdict=payload.verdict,
                decided_by=payload.decided_by,
                expires_at=payload.expires_at,
                area_id=payload.area_id,
            ),
        )
        return schemas.GateFillReleaseResponse(
            decision_id=result.decision_id,
            status=result.status,
            task_id=result.task_id,
            gate=result.gate,
            verdict=result.verdict,
            decided_by=result.decided_by,
            expires_at=result.expires_at,
        )

    return _command(request, run)


@command_router.post(
    "/gates/{decision_id}/release",
    response_model=schemas.GateReleaseResponse,
    operation_id="release_gate_decision",
)
def release_gate_decision(
    decision_id: int,
    request: Request,
    payload: schemas.GateReleaseRequest = Body(
        default_factory=schemas.GateReleaseRequest
    ),
) -> JSONResponse:
    def run(engine: Any) -> schemas.BaseModel:
        result = bv.release_gate(
            engine,
            _human(request),
            bv.GateReleaseInput(decision_id=decision_id),
        )
        return schemas.GateReleaseResponse(
            decision_id=result.decision_id,
            status=result.status,
            task_id=result.task_id,
        )

    return _command(request, run)


@command_router.post(
    "/tasks/{task_id}/park",
    response_model=schemas.TaskStatusResponse,
    operation_id="park_task",
)
def park_task(
    task_id: str,
    request: Request,
    payload: schemas.TaskActionRequest = Body(
        default_factory=schemas.TaskActionRequest
    ),
) -> JSONResponse:
    def run(engine: Any) -> schemas.BaseModel:
        result = bv.park_task(
            engine, _human(request), bv.TaskIdInput(task_id=task_id)
        )
        return schemas.TaskStatusResponse(
            task_id=result.task_id,
            status=result.status,
            previous_status=result.previous_status,
        )

    return _command(request, run)


@command_router.post(
    "/tasks/{task_id}/resume",
    response_model=schemas.TaskStatusResponse,
    operation_id="resume_task",
)
def resume_task(
    task_id: str,
    request: Request,
    payload: schemas.TaskActionRequest = Body(
        default_factory=schemas.TaskActionRequest
    ),
) -> JSONResponse:
    def run(engine: Any) -> schemas.BaseModel:
        result = bv.resume_task(
            engine, _human(request), bv.TaskIdInput(task_id=task_id)
        )
        return schemas.TaskStatusResponse(
            task_id=result.task_id,
            status=result.status,
            previous_status=result.previous_status,
        )

    return _command(request, run)


@command_router.post(
    "/tasks/{task_id}/cancel",
    response_model=schemas.TaskStatusResponse,
    operation_id="cancel_task",
)
def cancel_task(
    task_id: str,
    request: Request,
    payload: schemas.CancelTaskRequest = Body(
        default_factory=schemas.CancelTaskRequest
    ),
) -> JSONResponse:
    def run(engine: Any) -> schemas.BaseModel:
        result = bv.cancel_task(
            engine,
            _human(request),
            bv.CancelTaskInput(
                task_id=task_id,
                evidence=(payload.evidence or "human board cancel"),
            ),
        )
        return schemas.TaskStatusResponse(
            task_id=result.task_id,
            status=result.status,
            previous_status=result.previous_status,
        )

    return _command(request, run)


@command_router.post(
    "/tasks/{task_id}/spawn",
    response_model=schemas.SpawnTaskResponse,
    operation_id="spawn_task_worker",
)
def spawn_task_worker(
    task_id: str,
    request: Request,
    payload: schemas.SpawnTaskRequest = Body(...),
) -> JSONResponse:
    def run(engine: Any) -> schemas.BaseModel:
        result = bv.spawn_worker(
            engine,
            _human(request),
            bv.SpawnWorkerInput(
                task_id=task_id,
                phase=payload.phase,
                role="worker",
                area_id=payload.area_id,
            ),
        )
        return schemas.SpawnTaskResponse(
            task_id=result.task_id,
            area_id=result.area_id,
            phase=result.phase,
            notice_id=result.notice_id,
            spawned=result.spawned,
            role=result.role,
            form_id=result.form_id,
            form_version=result.form_version,
            review_id=result.review_id,
            warning=result.warning,
        )

    return _command(request, run)


def _pending_response(result: Any) -> schemas.PendingDecisionResponse:
    state = str(result.state or "")
    pending = None
    if result.pending is not None:
        pending = schemas.PendingItem.model_validate(
            epochify(result.pending.to_dict())
        )
    return schemas.PendingDecisionResponse(
        pending_id=int(result.pending_id),
        state=state,
        # Hợp đồng §4: dismiss trả {pending_id, status}; promote giữ thêm
        # state + task_id (trường cộng thêm, hợp đồng §2).
        status=state,
        task_id=result.task_id,
        pending=pending,
        task=result.task,
    )


@command_router.post(
    "/pending-area/{pending_id}/promote",
    response_model=schemas.PendingDecisionResponse,
    operation_id="promote_pending_item",
)
def promote_pending_item(
    pending_id: int,
    request: Request,
    payload: schemas.PendingPromoteRequest = Body(
        default_factory=schemas.PendingPromoteRequest
    ),
) -> JSONResponse:
    def run(engine: Any) -> schemas.BaseModel:
        result = bv.decide_pending(
            engine,
            _human(request),
            bv.PendingDecideInput(
                pending_id=pending_id,
                decision="promote",
                project_id=payload.project_id,
            ),
        )
        return _pending_response(result)

    return _command(request, run)


@command_router.post(
    "/pending-area/{pending_id}/dismiss",
    response_model=schemas.PendingDecisionResponse,
    operation_id="dismiss_pending_item",
)
def dismiss_pending_item(
    pending_id: int,
    request: Request,
    payload: schemas.PendingDismissRequest = Body(
        default_factory=schemas.PendingDismissRequest
    ),
) -> JSONResponse:
    def run(engine: Any) -> schemas.BaseModel:
        result = bv.decide_pending(
            engine,
            _human(request),
            bv.PendingDecideInput(pending_id=pending_id, decision="dismiss"),
        )
        return _pending_response(result)

    return _command(request, run)


def _node_pause_response(result: Any) -> schemas.NodePauseCommandResponse:
    return schemas.NodePauseCommandResponse(
        node_id=result.node_id,
        paused=bool(result.paused),
        paused_at=result.paused_at,
        paused_by=result.paused_by,
        counts=dict(result.counts or {}),
        clean=bool(result.clean),
        agents=[
            schemas.NodePauseAgent(
                agent_id=str(agent.agent_id),
                role=agent.role,
                task_id=agent.task_id,
                pid=agent.pid,
                harness=agent.harness,
                state=str(agent.state or "stale"),
                last_heartbeat=agent.last_heartbeat,
                held_at=agent.held_at,
            )
            for agent in (result.agents or [])
        ],
    )


@command_router.post(
    "/node/pause",
    response_model=schemas.NodePauseCommandResponse,
    operation_id="pause_node",
)
def pause_node(
    request: Request,
    payload: schemas.NodePauseCommandRequest = Body(
        default_factory=schemas.NodePauseCommandRequest
    ),
) -> JSONResponse:
    def run(engine: Any) -> schemas.BaseModel:
        try:
            result = bv.pause_node(engine, _human(request))
        except BoardCommandRefused as exc:
            _translate_refusal(exc)
        return _node_pause_response(result)

    return _command(request, run)


@command_router.post(
    "/node/resume",
    response_model=schemas.NodePauseCommandResponse,
    operation_id="resume_node",
)
def resume_node(
    request: Request,
    payload: schemas.NodePauseCommandRequest = Body(
        default_factory=schemas.NodePauseCommandRequest
    ),
) -> JSONResponse:
    def run(engine: Any) -> schemas.BaseModel:
        try:
            result = bv.resume_node(engine, _human(request))
        except BoardCommandRefused as exc:
            _translate_refusal(exc)
        return _node_pause_response(result)

    return _command(request, run)
