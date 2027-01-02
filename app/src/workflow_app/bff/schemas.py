"""Pydantic response models cho hợp đồng Board BFF v1.

Các dataclass Phase 1 là nguồn dữ liệu; model ở đây phản chiếu đúng hình
dạng JSON (timestamp epoch giây) để sinh OpenAPI và client TypeScript.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

Timestamp = int | str | None


# ---------------------------------------------------------------------------
# Lỗi
# ---------------------------------------------------------------------------


class ErrorDetail(BaseModel):
    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)
    request_id: str


class ErrorResponse(BaseModel):
    error: ErrorDetail


# ---------------------------------------------------------------------------
# Bootstrap
# ---------------------------------------------------------------------------


class BootstrapNode(BaseModel):
    node_id: str | None = None
    registered: bool = False
    paused: bool = False


class BootstrapVersions(BaseModel):
    app: str
    db: str | None = None
    mismatch: bool = False


class BootstrapCapabilities(BaseModel):
    tracks: bool = False
    shared_artifacts: bool = False
    sse: bool = False


class BootstrapResponse(BaseModel):
    server_time: int
    node: BootstrapNode
    versions: BootstrapVersions
    capabilities: BootstrapCapabilities
    csrf_token: str


# ---------------------------------------------------------------------------
# DTO dùng chung
# ---------------------------------------------------------------------------


class Worker(BaseModel):
    agent_id: str
    task_id: str | None = None
    last_heartbeat: Timestamp = None
    node_id: str | None = None
    role: str = "worker"
    area_id: str | None = None
    area_type: str | None = None
    live: bool = True


class Claim(BaseModel):
    claim_id: int
    worker_id: str | None = None
    phase: str | None = None
    status: str | None = None
    reason: str | None = None
    created_at: Timestamp = None
    area_id: str | None = None
    area_type: str | None = None
    step_id: str | None = None


class Decision(BaseModel):
    decision_id: int
    gate: str | None = None
    verdict: str | None = None
    decided_by: str | None = None
    status: str | None = None
    expires_at: Timestamp = None
    created_at: Timestamp = None
    phase: str | None = None
    author: str | None = None
    filled_by: str | None = None
    area_id: str | None = None
    area_type: str | None = None
    step_id: str | None = None
    task_id: str | None = None
    task_status: str | None = None
    task_phase: str | None = None
    task_goal: str | None = None
    form_id: str | None = None


class Review(BaseModel):
    review_id: int
    phase: str | None = None
    reviewer: str | None = None
    verdict: str | None = None
    findings: list[Any] = Field(default_factory=list)
    updated_at: Timestamp = None
    created_at: Timestamp = None
    step_id: str | None = None
    area_id: str | None = None
    area_type: str | None = None


class Artifact(BaseModel):
    artifact_id: int
    name: str
    phase: str | None = None
    kind: str | None = None
    content_ref: str | None = None
    created_at: Timestamp = None
    updated_at: Timestamp = None
    size_chars: int | None = None
    state: str | None = None
    area_id: str | None = None
    area_type: str | None = None
    track_id: str | None = None
    phase_index: int | None = None
    carried_from: str | None = None


class ArtifactSlot(BaseModel):
    phase: str
    phase_index: int
    current_index: int
    name: str
    state: str
    artifact: Artifact | None = None
    required: bool = True
    upcoming: bool = False
    show_phase: bool = False
    show_size: bool = True
    area_id: str | None = None
    area_type: str | None = None
    track_id: str | None = None


class Slot(BaseModel):
    slot_type: str
    slot_ref: str
    slot_id: int
    label: str
    phase: str | None = None
    step_id: str | None = None
    status: str | None = None
    value: str = ""
    prompt: str = ""
    updated_at: Timestamp = None
    author: str | None = None
    filled_by: str | None = None
    attempts: int = 0
    form_field: str = ""
    legacy_ref: str = ""
    finding_ref: str | None = None
    finding_index: int | None = None
    review_id: int | None = None
    review_label: int | None = None
    gate: str | None = None
    area_id: str | None = None
    area_type: str | None = None
    track_id: str | None = None


class TrackPhase(BaseModel):
    phase: str
    phase_index: int
    step_id: str
    state: str
    mark: str
    status: str | None = None
    gate: str | None = None
    area_id: str | None = None
    area_type: str | None = None
    track_id: str | None = None


class Track(BaseModel):
    track_id: str
    area_id: str
    area_type: str | None = None
    project_id: str | None = None
    form_id: str | None = None
    form_version: int | None = None
    phase: str | None = None
    step_id: str | None = None
    status: str | None = None
    phases: list[TrackPhase] = Field(default_factory=list)
    implicit: bool = True
    worker: Worker | None = None


class Phase(BaseModel):
    index: int
    phase: str
    step_id: str
    state: str
    mark: str
    status: str | None = None
    gate: str | None = None
    required: list[str] = Field(default_factory=list)
    slot_states: list[str] = Field(default_factory=list)
    done_count: int = 0
    to_fill: int = 0
    holding_claim: Claim | None = None
    parked: bool = False
    artifact_slots: list[ArtifactSlot] = Field(default_factory=list)
    extra_artifacts: list[Artifact] = Field(default_factory=list)
    slots: list[Slot] = Field(default_factory=list)
    gate_decisions: list[Decision] = Field(default_factory=list)
    reviews: list[Review] = Field(default_factory=list)
    claims: list[Claim] = Field(default_factory=list)
    worklog: list[dict[str, Any]] = Field(default_factory=list)
    area_id: str | None = None
    area_type: str | None = None
    track_id: str | None = None


class PhaseSequence(BaseModel):
    form_found: bool
    entries: list[dict[str, Any]] = Field(default_factory=list)
    names: list[str] = Field(default_factory=list)
    current_index: int = -1
    phases: list[Phase] = Field(default_factory=list)
    track: Track | None = None
    area_id: str | None = None
    area_type: str | None = None


class TaskListFilters(BaseModel):
    statuses: list[str] = Field(default_factory=list)
    form_id: str | None = None
    project_id: str | None = None
    search: str | None = None
    page: int = 1
    per_page: int = 25
    area_type: str | None = None
    raw_statuses: list[str] | None = None
    explicit_none: bool = False


class MigrationWarning(BaseModel):
    kind: str = "form_migration"
    task_id: str = ""
    form_id: str = ""
    form_version: Any = None
    latest: Any = None
    message: str = ""


class TaskListItem(BaseModel):
    task_id: str
    project_id: str
    form_id: str
    form_version: int | None = None
    status: str
    phase: str
    goal: str
    last_action_at: Timestamp = None
    created_at: Timestamp = None
    updated_at: Timestamp = None
    area_id: str | None = None
    area_type: str | None = None
    step_id: str | None = None
    phase_names: list[str] = Field(default_factory=list)
    phase_index: int = -1
    parked: bool = False
    tracks: list[Track] = Field(default_factory=list)
    pending_gates: int = 0
    open_slots: int = 0


class TaskListFacets(BaseModel):
    forms: list[str] = Field(default_factory=list)
    projects: list[str] = Field(default_factory=list)
    area_types: list[str] = Field(default_factory=list)


class TaskListResponse(BaseModel):
    items: list[TaskListItem] = Field(default_factory=list)
    counts: dict[str, int] = Field(default_factory=dict)
    facets: TaskListFacets = Field(default_factory=TaskListFacets)
    page: int = 1
    per_page: int = 25
    total: int = 0
    shown: int = 0
    filters: TaskListFilters = Field(default_factory=TaskListFilters)
    living_workers: list[Worker] = Field(default_factory=list)
    warnings: list[MigrationWarning] = Field(default_factory=list)


class SpawnAffordance(BaseModel):
    allowed: bool
    role: str = "worker"
    phase: str | None = None
    area_id: str | None = None
    reason: str | None = None


class TaskActions(BaseModel):
    can_park: bool = False
    can_resume: bool = False
    can_cancel: bool = False
    can_spawn: bool = True
    spawn: SpawnAffordance | None = None
    refusals: dict[str, str] = Field(default_factory=dict)


class GateForm(BaseModel):
    gate_name: str | None = None
    verdicts: list[str] = Field(default_factory=list)
    is_human_decision: bool = False
    mode: str = "none"
    task_id: str | None = None
    message: str | None = None


class TaskDetailResponse(BaseModel):
    task: dict[str, Any]
    task_id: str
    project_id: str
    area_id: str
    area_type: str | None = None
    tracks: list[Track] = Field(default_factory=list)
    phase_sequence: PhaseSequence | None = None
    phases: list[Phase] = Field(default_factory=list)
    artifacts: list[Artifact] = Field(default_factory=list)
    artifact_slots: list[ArtifactSlot] = Field(default_factory=list)
    extra_artifacts: list[Artifact] = Field(default_factory=list)
    slots: list[Slot] = Field(default_factory=list)
    holding_claim: Claim | None = None
    claims: list[Claim] = Field(default_factory=list)
    decisions: list[Decision] = Field(default_factory=list)
    reviews: list[Review] = Field(default_factory=list)
    workers: list[Worker] = Field(default_factory=list)
    gate_form: GateForm = Field(default_factory=GateForm)
    spawn: SpawnAffordance = Field(
        default_factory=lambda: SpawnAffordance(allowed=True)
    )
    actions: TaskActions = Field(default_factory=TaskActions)
    worklog: list[dict[str, Any]] = Field(default_factory=list)
    questions: list[dict[str, Any]] = Field(default_factory=list)
    audit: list[dict[str, Any]] = Field(default_factory=list)
    pending_items: list[dict[str, Any]] = Field(default_factory=list)
    step_id: str | None = None


class TraceEvent(BaseModel):
    kind: str
    timestamp: Timestamp = None
    actor: str | None = None
    summary: str = ""
    detail: dict[str, Any] = Field(default_factory=dict)
    source_id: int | None = None


class TraceResponse(BaseModel):
    task_id: str
    events: list[TraceEvent] = Field(default_factory=list)
    next_cursor: str | None = None
    has_more: bool = False


class ArtifactContentResponse(BaseModel):
    artifact_id: int
    name: str | None = None
    kind: str | None = None
    area_id: str | None = None
    phase: str | None = None
    content_ref: str | None = None
    markdown: str | None = None
    mode: str = "markdown"
    items: list[Any] = Field(default_factory=list)
    content_ref_display: str | None = None
    inline_length: int = 0
    message: str | None = None
    task_id: str | None = None


class Gate(BaseModel):
    decision_id: int
    task_id: str
    project_id: str | None = None
    area_id: str | None = None
    area_type: str | None = None
    gate: str | None = None
    verdict: str | None = None
    decided_by: str | None = None
    status: str | None = None
    expires_at: Timestamp = None
    created_at: Timestamp = None
    task_status: str | None = None
    task_phase: str | None = None
    task_goal: str | None = None
    form_id: str | None = None


class GatesResponse(BaseModel):
    gates: list[Gate] = Field(default_factory=list)


class SummaryResponse(BaseModel):
    by_status: dict[str, int] = Field(default_factory=dict)
    total: int = 0
    delivered: int = 0
    delivered_pct: int = 0
    on_stale: int = 0
    gates: int = 0
    gate_oldest_age_days: int | None = None
    workers: int = 0
    fresh_today: int = 0
    token_days: list[dict[str, Any]] = Field(default_factory=list)
    trend: list[dict[str, Any]] = Field(default_factory=list)
    projects: list[dict[str, Any]] = Field(default_factory=list)


class LedgerRow(BaseModel):
    resolution_id: int | None = None
    task_id: str | None = None
    slot_type: str | None = None
    slot_ref: str | None = None
    summary: str | None = None
    resolution: str | None = None
    resolved_by: str | None = None
    evidence: str | None = None
    confidence: str | None = None
    status: str | None = None
    author: str | None = None
    filled_by: str | None = None
    created_at: Timestamp = None


class LedgerResponse(BaseModel):
    rows: list[LedgerRow] = Field(default_factory=list)
    counts: dict[str, int] = Field(
        default_factory=lambda: {
            "adopted": 0,
            "escalated": 0,
            "overridden": 0,
        }
    )
    task_filter: str | None = None
    resolver_filter: str | None = None
    available: bool = True
    unavailable_reason: str | None = None


class ControlSummaryEntry(BaseModel):
    task_id: str
    status: str
    phase: str | None = None
    report_link: str = ""
    purpose: str = ""
    blocker: dict[str, Any] | None = None
    next_action: str = ""
    acceptance_outcome: str = ""


class ControlSummaryResponse(BaseModel):
    entries: list[ControlSummaryEntry] = Field(default_factory=list)
    available: bool = True


class PendingItem(BaseModel):
    pending_id: int
    state: str
    source: str | None = None
    author: str | None = None
    project_id: str | None = None
    body: str | None = None
    duplicate_of: int | None = None
    promoted_task_id: str | None = None
    created_at: Timestamp = None
    updated_at: Timestamp = None
    updated_by: str | None = None


class PendingAreaResponse(BaseModel):
    items: list[PendingItem] = Field(default_factory=list)
    available: bool = True
    unavailable_reason: str | None = None


class NodePauseAgent(BaseModel):
    agent_id: str
    role: str | None = None
    task_id: str | None = None
    pid: int | None = None
    harness: str | None = None
    state: str = "stale"
    last_heartbeat: Timestamp = None
    held_at: Timestamp = None


class NodePause(BaseModel):
    node_id: str | None = None
    mode: str = "ready"
    available: bool = True
    unavailable_reason: str | None = None
    paused: bool = False
    paused_at: Timestamp = None
    paused_by: str | None = None
    counts: dict[str, int] = Field(
        default_factory=lambda: {"working": 0, "held": 0, "stale": 0}
    )
    clean: bool = False
    agents: list[NodePauseAgent] = Field(default_factory=list)


class StatusStrip(BaseModel):
    plane_online: bool = False
    living_workers: int = 0
    pending_gates: int = 0
    needs_review: int = 0


class DashboardResponse(BaseModel):
    strip: StatusStrip
    node_pause: NodePause
    warnings: list[MigrationWarning] = Field(default_factory=list)
    living_workers: list[Worker] = Field(default_factory=list)


class StatusVersions(BaseModel):
    app: str
    db: str | None = None
    mismatch: bool = False


class StatusNode(BaseModel):
    node_id: str | None = None
    registered: bool = False
    paused: bool = False


class PausedNode(BaseModel):
    node_id: str
    paused_at: Timestamp = None
    paused_by: str | None = None


class SpawnAlert(BaseModel):
    notice_id: int
    task_id: str | None = None
    notice_type: str = ""
    message: str = ""


class StatusQueue(BaseModel):
    pending_notices: int = 0
    held_decisions: int = 0
    held_inbox: int = 0
    spawn_alerts: list[SpawnAlert] = Field(default_factory=list)


class StatusResponse(BaseModel):
    db_reachable: bool = True
    versions: StatusVersions
    node: StatusNode
    paused_nodes: list[PausedNode] = Field(default_factory=list)
    queue: StatusQueue = Field(default_factory=StatusQueue)
    by_status: list[dict[str, Any]] = Field(default_factory=list)
    agents_by_role: list[dict[str, Any]] = Field(default_factory=list)


class ProjectArea(BaseModel):
    area_id: str
    area_type: str | None = None
    project_id: str = ""
    name: str | None = None
    repo: str | None = None
    harness: str | None = None
    on_this_node: bool = False
    guard_hook_installed: bool | None = None
    guard_status: str = "not on this node"
    location_text: str = "not on this node"


class Project(BaseModel):
    project_id: str
    name: str | None = None
    workflow_version: str | None = None
    area_id: str | None = None
    area_type: str | None = None
    repo: str | None = None
    harness: str | None = None
    on_this_node: bool = False
    guard_hook_installed: bool | None = None
    guard_status: str = "not on this node"
    location_text: str = "not on this node"
    counts: dict[str, int] = Field(default_factory=dict)
    counts_text: str = "no tasks"
    pending_gates: int = 0
    last_activity: Timestamp = None
    areas: list[ProjectArea] = Field(default_factory=list)


class RegistrationOptions(BaseModel):
    node_id: str | None = None
    node_registered: bool = False
    area_types: list[str] = Field(default_factory=lambda: ["backend"])
    harnesses: list[str] = Field(
        default_factory=lambda: ["claude", "codex"]
    )
    projects: list[Project] = Field(default_factory=list)


class HelperBinding(BaseModel):
    agent_id: str | None = None
    pid: int | None = None
    harness: str | None = None
    project_id: str | None = None
    bound_by: str | None = None
    live: bool = False
    role: str = "helper"
    node_id: str | None = None


class HelpersResponse(BaseModel):
    bindings: list[HelperBinding] = Field(default_factory=list)
    projects: list[dict[str, Any]] = Field(default_factory=list)
    node_id: str | None = None


class ProjectsResponse(BaseModel):
    node_id: str | None = None
    projects: list[Project] = Field(default_factory=list)
    registration_options: RegistrationOptions = Field(
        default_factory=RegistrationOptions
    )
    helpers: HelpersResponse = Field(default_factory=HelpersResponse)


class GeneralInfo(BaseModel):
    node_id: str | None = None
    node_version: str = ""
    db_version: str | None = None
    node_recorded_version: str | None = None
    harness: str = ""
    board_host: str = ""
    board_port: int = 0
    run_dir: str = ""
    banner_kind: str = "none"
    db_target: str | None = None


class McpHarness(BaseModel):
    harness: str
    label: str
    detected: bool = False
    registered: bool = False
    entry: Any = None
    config_ref: str = ""


class McpRegistration(BaseModel):
    harnesses: list[McpHarness] = Field(default_factory=list)


class SettingsResponse(BaseModel):
    tab: str = "general"
    general: GeneralInfo | None = None
    mcp: McpRegistration | None = None


# ---------------------------------------------------------------------------
# Lệnh ghi (POST) — hợp đồng §4 (Phase 4)
# ---------------------------------------------------------------------------


class SlotAnswerRequest(BaseModel):
    """Một câu trả lời slot trong batch Submit (Qn/Fn/Dn).

    ``base_updated_at`` là BẮT BUỘC (hợp đồng §4): thiếu → 422
    validation_error, không được lặng lẽ bỏ qua chốt stale cả batch.
    """

    slot_type: str
    slot_id: int
    value: str = ""
    finding_ref: str | None = None
    base_updated_at: int
    review_id: int | None = None
    finding_index: int | None = None
    slot_ref: str | None = None
    legacy_ref: str | None = None


class SlotSubmitRequest(BaseModel):
    answers: list[SlotAnswerRequest] = Field(default_factory=list)


class SlotApplied(BaseModel):
    slot_type: str
    slot_id: int
    slot_ref: str = ""
    legacy_ref: str | None = None
    value: str = ""


class SlotSkipped(BaseModel):
    slot_type: str = ""
    slot_id: int | None = None
    slot_ref: str | None = None
    legacy_ref: str | None = None
    reason: str = ""


class SlotSubmitResponse(BaseModel):
    applied: list[SlotApplied] = Field(default_factory=list)
    skipped: list[SlotSkipped] = Field(default_factory=list)
    task_status: str = ""


class GateFillReleaseRequest(BaseModel):
    task_id: str
    area_id: str | None = None
    gate: str
    verdict: str
    decided_by: str | None = None
    expires_at: str | None = None


class GateFillReleaseResponse(BaseModel):
    decision_id: int
    status: str
    task_id: str
    gate: str
    verdict: str
    decided_by: str | None = None
    expires_at: Timestamp = None


class GateReleaseRequest(BaseModel):
    """Thân rỗng ``{}`` cho lệnh release quyết định."""


class GateReleaseResponse(BaseModel):
    decision_id: int
    status: str
    task_id: str | None = None


class TaskActionRequest(BaseModel):
    """Thân rỗng ``{}`` cho park / resume."""


class CancelTaskRequest(BaseModel):
    evidence: str | None = None


class TaskStatusResponse(BaseModel):
    task_id: str
    status: str
    previous_status: str | None = None


class SpawnTaskRequest(BaseModel):
    area_id: str | None = None
    phase: str


class SpawnTaskResponse(BaseModel):
    task_id: str
    area_id: str | None = None
    phase: str
    notice_id: int | None = None
    spawned: bool = True
    role: str = "worker"
    form_id: str | None = None
    form_version: int | None = None
    review_id: int | None = None
    warning: str | None = None


class PendingPromoteRequest(BaseModel):
    project_id: str | None = None


class PendingDismissRequest(BaseModel):
    reason: str | None = None


class PendingDecisionResponse(BaseModel):
    pending_id: int
    state: str
    status: str = ""
    task_id: str | None = None
    pending: PendingItem | None = None
    task: dict[str, Any] | None = None


class NodePauseCommandRequest(BaseModel):
    """Thân rỗng ``{}`` — node_id luôn do server suy ra từ node cục bộ."""


class NodePauseCommandResponse(BaseModel):
    node_id: str | None = None
    paused: bool = False
    paused_at: Timestamp = None
    paused_by: str | None = None
    counts: dict[str, int] = Field(
        default_factory=lambda: {"working": 0, "held": 0, "stale": 0}
    )
    clean: bool = False
    agents: list[NodePauseAgent] = Field(default_factory=list)


class ProjectAreaInput(BaseModel):
    area_type: str = "backend"
    path: str = ""
    harness: str = ""


class ProjectRegisterRequest(BaseModel):
    project_id: str
    name: str | None = None
    areas: list[ProjectAreaInput] = Field(default_factory=list)


class ProjectRegisterResponse(BaseModel):
    project_id: str
    areas: list[ProjectArea] = Field(default_factory=list)


class GuardInstallRequest(BaseModel):
    area_id: str
    harness: str


class GuardInstallResponse(BaseModel):
    installed: list[str] = Field(default_factory=list)


class McpRegisterRequest(BaseModel):
    harness: str


class McpRegisterResponse(BaseModel):
    harness: str
    note: str = ""


class HelperBindRequest(BaseModel):
    pid: int
    harness: str
    project_id: str


class HelperBindResponse(BaseModel):
    agent_id: str | None = None
    pid: int | None = None
    project_id: str | None = None


class HelperUnbindRequest(BaseModel):
    pid: int
    harness: str | None = None


class HelperUnbindResponse(BaseModel):
    unbound: int = 0


class ProjectAreaAddRequest(BaseModel):
    """Dạng dự phòng cho 7.1 — ``areas:add`` KHÔNG được dựng ở đây.

    Chỉ giữ shape trong schema/comment; không đăng ký route, không handler.
    """

    area_type: str = "backend"
    path: str = ""
    harness: str = ""
