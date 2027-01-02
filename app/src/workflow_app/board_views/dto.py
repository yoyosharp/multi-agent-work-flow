"""Contract-shaped view-model DTOs for the board screens.

Field names follow ``docs/board-bff/endpoint-contract.md``. DTOs are
area-ready: every task/artifact/slot carries ``area_id`` / ``area_type`` and
``tracks[]``; until the 7.1 track schema exists one implicit ``backend``
track is synthesised per project.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Iterator

ALL_STATUSES = (
    "PLANNED",
    "IN_PROGRESS",
    "IN_REVIEW",
    "WAITING_FOR_REVIEW",
    "DONE",
    "DELIVERED",
    "CANCEL",
    "ON_STALE",
)
DEFAULT_STATUSES = tuple(
    status for status in ALL_STATUSES if status not in ("DELIVERED", "CANCEL")
)
SUMMARY_RANGES = (("all", None), ("7", 7), ("14", 14), ("30", 30))
DEFAULT_PER_PAGE = 20
MAX_PER_PAGE = 100
TERMINAL_STATUSES = ("DONE", "DELIVERED", "CANCEL")

IMPLICIT_AREA_TYPE = "backend"

ART_TO_FILL = "to-fill"
ART_FRESH = "fresh"
ART_FILLED = "filled"
ART_CONSUMED = "consumed"
ART_LABELS = {
    ART_TO_FILL: "TO FILL",
    ART_FRESH: "FRESH",
    ART_FILLED: "FILLED",
    ART_CONSUMED: "CONSUMED",
}


def implicit_area(project_id: str) -> str:
    return f"{project_id}:{IMPLICIT_AREA_TYPE}"


class ViewModel:
    """Dataclass base with dict-like compatibility for SSR renderers."""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)  # type: ignore[arg-type]

    def get(self, key: str, default: Any = None) -> Any:
        if hasattr(self, key):
            return getattr(self, key)
        return self.to_dict().get(key, default)

    def __getitem__(self, key: str) -> Any:
        if hasattr(self, key):
            return getattr(self, key)
        return self.to_dict()[key]

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and key in self.to_dict()

    def keys(self):
        return self.to_dict().keys()

    def items(self):
        return self.to_dict().items()

    def __iter__(self) -> Iterator[str]:
        return iter(self.to_dict())


@dataclass
class AreaRef(ViewModel):
    area_id: str
    area_type: str
    project_id: str
    repo: str | None = None
    harness: str | None = None
    on_this_node: bool = False
    guard_hook_installed: bool | None = None


@dataclass
class WorkerView(ViewModel):
    agent_id: str
    task_id: str | None = None
    last_heartbeat: Any = None
    node_id: str | None = None
    role: str = "worker"
    area_id: str | None = None
    area_type: str | None = None
    live: bool = True


@dataclass
class ClaimView(ViewModel):
    claim_id: int
    worker_id: str | None = None
    phase: str | None = None
    status: str | None = None
    reason: str | None = None
    created_at: Any = None
    area_id: str | None = None
    area_type: str = IMPLICIT_AREA_TYPE
    step_id: str | None = None


@dataclass
class DecisionView(ViewModel):
    decision_id: int
    gate: str | None = None
    verdict: str | None = None
    decided_by: str | None = None
    status: str | None = None
    expires_at: Any = None
    created_at: Any = None
    phase: str | None = None
    author: str | None = None
    filled_by: str | None = None
    area_id: str | None = None
    area_type: str = IMPLICIT_AREA_TYPE
    step_id: str | None = None
    task_id: str | None = None
    task_status: str | None = None
    task_phase: str | None = None
    task_goal: str | None = None
    form_id: str | None = None


@dataclass
class ReviewView(ViewModel):
    review_id: int
    phase: str | None = None
    reviewer: str | None = None
    verdict: str | None = None
    findings: list[Any] = field(default_factory=list)
    updated_at: Any = None
    created_at: Any = None
    step_id: str | None = None
    area_id: str | None = None
    area_type: str = IMPLICIT_AREA_TYPE


@dataclass
class ArtifactView(ViewModel):
    artifact_id: int
    name: str
    phase: str | None = None
    kind: str | None = None
    content_ref: str | None = None
    created_at: Any = None
    updated_at: Any = None
    size_chars: int | None = None
    state: str | None = None
    area_id: str | None = None
    area_type: str = IMPLICIT_AREA_TYPE
    track_id: str | None = None
    phase_index: int | None = None
    carried_from: str | None = None


@dataclass
class ArtifactSlotView(ViewModel):
    phase: str
    phase_index: int
    current_index: int
    name: str
    state: str
    artifact: ArtifactView | None = None
    required: bool = True
    upcoming: bool = False
    show_phase: bool = False
    show_size: bool = True
    area_id: str | None = None
    area_type: str = IMPLICIT_AREA_TYPE
    track_id: str | None = None


@dataclass
class SlotView(ViewModel):
    slot_type: str
    slot_ref: str
    slot_id: int
    label: str
    phase: str | None = None
    step_id: str | None = None
    status: str | None = None
    value: str = ""
    prompt: str = ""
    updated_at: Any = None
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
    area_type: str = IMPLICIT_AREA_TYPE
    track_id: str | None = None


@dataclass
class TrackPhaseView(ViewModel):
    phase: str
    phase_index: int
    step_id: str
    state: str
    mark: str
    status: str | None = None
    gate: str | None = None
    area_id: str | None = None
    area_type: str = IMPLICIT_AREA_TYPE
    track_id: str | None = None


@dataclass
class TrackView(ViewModel):
    track_id: str
    area_id: str
    area_type: str = IMPLICIT_AREA_TYPE
    project_id: str | None = None
    form_id: str | None = None
    form_version: int | None = None
    phase: str | None = None
    step_id: str | None = None
    status: str | None = None
    phases: list[TrackPhaseView] = field(default_factory=list)
    implicit: bool = True
    worker: WorkerView | None = None


@dataclass
class PhaseView(ViewModel):
    index: int
    phase: str
    step_id: str
    state: str
    mark: str
    status: str | None = None
    gate: str | None = None
    required: list[str] = field(default_factory=list)
    slot_states: list[str] = field(default_factory=list)
    done_count: int = 0
    to_fill: int = 0
    holding_claim: ClaimView | None = None
    parked: bool = False
    artifact_slots: list[ArtifactSlotView] = field(default_factory=list)
    extra_artifacts: list[ArtifactView] = field(default_factory=list)
    slots: list[SlotView] = field(default_factory=list)
    gate_decisions: list[DecisionView] = field(default_factory=list)
    reviews: list[ReviewView] = field(default_factory=list)
    claims: list[ClaimView] = field(default_factory=list)
    worklog: list[dict[str, Any]] = field(default_factory=list)
    area_id: str | None = None
    area_type: str = IMPLICIT_AREA_TYPE
    track_id: str | None = None


@dataclass
class PhaseSequenceView(ViewModel):
    form_found: bool
    entries: list[dict[str, Any]] = field(default_factory=list)
    names: list[str] = field(default_factory=list)
    current_index: int = -1
    phases: list[PhaseView] = field(default_factory=list)
    track: TrackView | None = None
    area_id: str | None = None
    area_type: str = IMPLICIT_AREA_TYPE


@dataclass
class TaskListFilters(ViewModel):
    statuses: list[str] = field(default_factory=lambda: list(DEFAULT_STATUSES))
    form_id: str | None = None
    project_id: str | None = None
    search: str | None = None
    page: int = 1
    per_page: int = DEFAULT_PER_PAGE
    area_type: str | None = None
    raw_statuses: list[str] | None = None
    explicit_none: bool = False

    @classmethod
    def from_query(
        cls,
        query: dict[str, list[str]] | None,
        *,
        parse_area_type: bool = True,
    ) -> "TaskListFilters":
        query = query or {}
        raw_statuses = query.get("status")
        explicit_none = raw_statuses == ["NONE"]
        if raw_statuses is None:
            statuses = list(DEFAULT_STATUSES)
        elif explicit_none:
            statuses = []
        else:
            statuses = [st for st in raw_statuses if st in ALL_STATUSES] or list(
                DEFAULT_STATUSES
            )
        form_id = (query.get("form_id") or [None])[0] or None
        project_id = (query.get("project_id") or [None])[0] or None
        search = (query.get("q") or [None])[0] or None
        try:
            page = max(1, int((query.get("page") or ["1"])[0]))
        except (TypeError, ValueError):
            page = 1
        try:
            per_page = min(
                MAX_PER_PAGE,
                max(
                    1,
                    int((query.get("per_page") or [str(DEFAULT_PER_PAGE)])[0]),
                ),
            )
        except (TypeError, ValueError):
            per_page = DEFAULT_PER_PAGE
        area_type = None
        if parse_area_type:
            area_type = (query.get("area_type") or [None])[0] or None
        return cls(
            statuses=statuses,
            form_id=form_id,
            project_id=project_id,
            search=search,
            page=page,
            per_page=per_page,
            area_type=area_type,
            raw_statuses=list(raw_statuses) if raw_statuses is not None else None,
            explicit_none=explicit_none,
        )


@dataclass
class TaskListItem(ViewModel):
    task_id: str
    project_id: str
    form_id: str
    form_version: int
    status: str
    phase: str
    goal: str
    last_action_at: Any = None
    created_at: Any = None
    updated_at: Any = None
    area_id: str | None = None
    area_type: str = IMPLICIT_AREA_TYPE
    step_id: str | None = None
    phase_names: list[str] = field(default_factory=list)
    phase_index: int = -1
    parked: bool = False
    tracks: list[TrackView] = field(default_factory=list)
    pending_gates: int = 0
    open_slots: int = 0


@dataclass
class TaskListFacets(ViewModel):
    forms: list[str] = field(default_factory=list)
    projects: list[str] = field(default_factory=list)
    area_types: list[str] = field(default_factory=list)


@dataclass
class TaskListResult(ViewModel):
    items: list[TaskListItem] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)
    facets: TaskListFacets = field(default_factory=TaskListFacets)
    page: int = 1
    per_page: int = DEFAULT_PER_PAGE
    total: int = 0
    shown: int = 0
    filters: TaskListFilters = field(default_factory=TaskListFilters)
    living_workers: list[WorkerView] = field(default_factory=list)
    warnings: list["MigrationWarning"] = field(default_factory=list)


@dataclass
class SummaryView(ViewModel):
    by_status: dict[str, int] = field(default_factory=dict)
    total: int = 0
    delivered: int = 0
    delivered_pct: int = 0
    on_stale: int = 0
    gates: int = 0
    gate_oldest_age_days: int | None = None
    workers: int = 0
    fresh_today: int = 0
    token_days: list[dict[str, Any]] = field(default_factory=list)
    trend: list[dict[str, Any]] = field(default_factory=list)
    projects: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class SpawnAffordance(ViewModel):
    allowed: bool
    role: str = "worker"
    phase: str | None = None
    area_id: str | None = None
    reason: str | None = None


@dataclass
class TaskActions(ViewModel):
    can_park: bool = False
    can_resume: bool = False
    can_cancel: bool = False
    can_spawn: bool = True
    spawn: SpawnAffordance | None = None
    refusals: dict[str, str] = field(default_factory=dict)


@dataclass
class GateFormView(ViewModel):
    gate_name: str | None = None
    verdicts: list[str] = field(default_factory=list)
    is_human_decision: bool = False
    mode: str = "none"
    task_id: str | None = None
    message: str | None = None


@dataclass
class TaskDetailView(ViewModel):
    task: dict[str, Any]
    task_id: str
    project_id: str
    area_id: str
    area_type: str = IMPLICIT_AREA_TYPE
    tracks: list[TrackView] = field(default_factory=list)
    phase_sequence: PhaseSequenceView | None = None
    phases: list[PhaseView] = field(default_factory=list)
    artifacts: list[ArtifactView] = field(default_factory=list)
    artifact_slots: list[ArtifactSlotView] = field(default_factory=list)
    extra_artifacts: list[ArtifactView] = field(default_factory=list)
    slots: list[SlotView] = field(default_factory=list)
    holding_claim: ClaimView | None = None
    claims: list[ClaimView] = field(default_factory=list)
    decisions: list[DecisionView] = field(default_factory=list)
    reviews: list[ReviewView] = field(default_factory=list)
    workers: list[WorkerView] = field(default_factory=list)
    gate_form: GateFormView = field(default_factory=GateFormView)
    spawn: SpawnAffordance = field(
        default_factory=lambda: SpawnAffordance(allowed=True)
    )
    actions: TaskActions = field(default_factory=TaskActions)
    worklog: list[dict[str, Any]] = field(default_factory=list)
    questions: list[dict[str, Any]] = field(default_factory=list)
    audit: list[dict[str, Any]] = field(default_factory=list)
    pending_items: list[dict[str, Any]] = field(default_factory=list)
    step_id: str | None = None


@dataclass
class TraceEvent(ViewModel):
    kind: str
    timestamp: Any
    actor: str | None = None
    summary: str = ""
    detail: dict[str, Any] = field(default_factory=dict)
    source_id: int | None = None


@dataclass
class TraceView(ViewModel):
    task_id: str
    events: list[TraceEvent] = field(default_factory=list)
    next_cursor: str | None = None
    has_more: bool = False


@dataclass
class ArtifactContentView(ViewModel):
    status: int
    artifact_id: int
    task_id: str
    mode: str
    name: str | None = None
    phase: str | None = None
    kind: str | None = None
    area_id: str | None = None
    area_type: str = IMPLICIT_AREA_TYPE
    content_ref: str | None = None
    content_ref_display: str | None = None
    items: list[Any] = field(default_factory=list)
    markdown_text: str | None = None
    inline_length: int = 0
    message: str | None = None


@dataclass
class MigrationWarning(ViewModel):
    kind: str = "form_migration"
    task_id: str = ""
    form_id: str = ""
    form_version: Any = None
    latest: Any = None
    message: str = ""


@dataclass
class StatusStripView(ViewModel):
    plane_online: bool = False
    living_workers: int = 0
    pending_gates: int = 0
    needs_review: int = 0


@dataclass
class GateView(ViewModel):
    decision_id: int
    task_id: str
    project_id: str | None = None
    area_id: str | None = None
    area_type: str = IMPLICIT_AREA_TYPE
    gate: str | None = None
    verdict: str | None = None
    decided_by: str | None = None
    status: str | None = None
    expires_at: Any = None
    created_at: Any = None
    task_status: str | None = None
    task_phase: str | None = None
    task_goal: str | None = None
    form_id: str | None = None


@dataclass
class GatesView(ViewModel):
    gates: list[GateView] = field(default_factory=list)

    def __iter__(self) -> Iterator[GateView]:
        return iter(self.gates)

    def __len__(self) -> int:
        return len(self.gates)

    def __getitem__(self, index: Any) -> Any:
        return self.gates[index]


@dataclass
class PendingItemView(ViewModel):
    pending_id: int
    state: str
    source: str | None = None
    author: str | None = None
    project_id: str | None = None
    body: str | None = None
    duplicate_of: int | None = None
    promoted_task_id: str | None = None
    created_at: Any = None
    updated_at: Any = None
    updated_by: str | None = None


@dataclass
class PendingAreaView(ViewModel):
    items: list[PendingItemView] = field(default_factory=list)
    available: bool = True
    unavailable_reason: str | None = None

    def __iter__(self) -> Iterator[PendingItemView]:
        return iter(self.items)

    def __len__(self) -> int:
        return len(self.items)


@dataclass
class NodePauseAgentView(ViewModel):
    agent_id: str
    role: str | None = None
    task_id: str | None = None
    pid: int | None = None
    harness: str | None = None
    state: str = "stale"
    last_heartbeat: Any = None
    held_at: Any = None


@dataclass
class NodePauseView(ViewModel):
    node_id: str | None = None
    mode: str = "ready"
    available: bool = True
    unavailable_reason: str | None = None
    paused: bool = False
    paused_at: Any = None
    paused_by: str | None = None
    counts: dict[str, int] = field(
        default_factory=lambda: {"working": 0, "held": 0, "stale": 0}
    )
    clean: bool = False
    agents: list[NodePauseAgentView] = field(default_factory=list)


@dataclass
class LedgerRow(ViewModel):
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
    created_at: Any = None


@dataclass
class LedgerView(ViewModel):
    rows: list[LedgerRow] = field(default_factory=list)
    counts: dict[str, int] = field(
        default_factory=lambda: {"adopted": 0, "escalated": 0, "overridden": 0}
    )
    task_filter: str | None = None
    resolver_filter: str | None = None
    available: bool = True
    unavailable_reason: str | None = None


@dataclass
class ControlSummaryEntry(ViewModel):
    task_id: str
    status: str
    phase: str | None = None
    report_link: str = ""
    purpose: str = ""
    blocker: dict[str, Any] | None = None
    next_action: str = ""
    acceptance_outcome: str = ""


@dataclass
class ControlSummaryView(ViewModel):
    entries: list[ControlSummaryEntry] = field(default_factory=list)
    available: bool = True


@dataclass
class SpawnAlertView(ViewModel):
    notice_id: int
    task_id: str | None = None
    notice_type: str = ""
    message: str = ""


@dataclass
class StatusView(ViewModel):
    by_status: list[dict[str, Any]] = field(default_factory=list)
    agents_by_role: list[dict[str, Any]] = field(default_factory=list)
    pending_notices: int = 0
    held_decisions: int = 0
    held_inbox: int = 0
    spawn_alerts: list[SpawnAlertView] = field(default_factory=list)


@dataclass
class DashboardView(ViewModel):
    node_id: str | None = None
    strip: StatusStripView = field(default_factory=StatusStripView)
    node_pause: NodePauseView = field(default_factory=NodePauseView)
    warnings: list[MigrationWarning] = field(default_factory=list)
    living_workers: list[WorkerView] = field(default_factory=list)
    task_list: TaskListResult = field(default_factory=TaskListResult)
    gates: GatesView = field(default_factory=GatesView)
    pending_area: PendingAreaView = field(default_factory=PendingAreaView)
    summary: Any = None
    ledger: LedgerView = field(default_factory=LedgerView)
    control_summary: ControlSummaryView = field(
        default_factory=ControlSummaryView
    )
    status: StatusView = field(default_factory=StatusView)


@dataclass
class ProjectAreaView(ViewModel):
    area_id: str
    area_type: str = IMPLICIT_AREA_TYPE
    project_id: str = ""
    name: str | None = None
    repo: str | None = None
    harness: str | None = None
    on_this_node: bool = False
    guard_hook_installed: bool | None = None
    guard_status: str = "not on this node"
    location_text: str = "not on this node"


@dataclass
class ProjectView(ViewModel):
    project_id: str
    name: str | None = None
    workflow_version: str | None = None
    area_id: str | None = None
    area_type: str = IMPLICIT_AREA_TYPE
    repo: str | None = None
    harness: str | None = None
    on_this_node: bool = False
    guard_hook_installed: bool | None = None
    guard_status: str = "not on this node"
    location_text: str = "not on this node"
    counts: dict[str, int] = field(default_factory=dict)
    counts_text: str = "no tasks"
    pending_gates: int = 0
    last_activity: Any = None
    areas: list[ProjectAreaView] = field(default_factory=list)


@dataclass
class RegistrationOptionsView(ViewModel):
    node_id: str | None = None
    node_registered: bool = False
    area_types: list[str] = field(default_factory=lambda: [IMPLICIT_AREA_TYPE])
    harnesses: list[str] = field(default_factory=lambda: ["claude", "codex"])
    projects: list[ProjectView] = field(default_factory=list)


@dataclass
class HelperBindingView(ViewModel):
    agent_id: str | None = None
    pid: int | None = None
    harness: str | None = None
    project_id: str | None = None
    bound_by: str | None = None
    live: bool = False
    role: str = "helper"
    node_id: str | None = None


@dataclass
class HelpersView(ViewModel):
    bindings: list[HelperBindingView] = field(default_factory=list)
    projects: list[dict[str, Any]] = field(default_factory=list)
    node_id: str | None = None


@dataclass
class ProjectsView(ViewModel):
    node_id: str | None = None
    projects: list[ProjectView] = field(default_factory=list)
    registration_options: RegistrationOptionsView = field(
        default_factory=RegistrationOptionsView
    )
    helpers: HelpersView = field(default_factory=HelpersView)


@dataclass
class GuardInstallView(ViewModel):
    node_id: str | None = None
    projects: list[ProjectView] = field(default_factory=list)
    harnesses: list[str] = field(default_factory=lambda: ["claude", "codex"])


@dataclass
class GeneralInfoView(ViewModel):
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


@dataclass
class McpHarnessView(ViewModel):
    harness: str
    label: str
    detected: bool = False
    registered: bool = False
    entry: Any = None
    config_ref: str = ""


@dataclass
class McpRegistrationView(ViewModel):
    harnesses: list[McpHarnessView] = field(default_factory=list)


@dataclass
class SettingsView(ViewModel):
    tab: str = "general"
    general: GeneralInfoView | None = None
    mcp: McpRegistrationView | None = None


@dataclass
class GateFillResult(ViewModel):
    decision_id: int
    task_id: str
    gate: str
    verdict: str
    status: str
    decided_by: str | None = None
    expires_at: Any = None


@dataclass
class GateReleaseResult(ViewModel):
    decision_id: int
    status: str
    task_id: str | None = None


@dataclass
class TaskStatusResult(ViewModel):
    task_id: str
    status: str
    previous_status: str | None = None


@dataclass
class SpawnResult(ViewModel):
    task_id: str
    area_id: str | None
    phase: str
    notice_id: int | None
    spawned: bool = True
    role: str = "worker"
    form_id: str | None = None
    form_version: int | None = None
    review_id: int | None = None
    warning: str | None = None


@dataclass
class AgentDeregisterResult(ViewModel):
    agent_id: str
    role: str | None = None
    deregistered: bool = True


@dataclass
class PendingAddResult(ViewModel):
    pending: PendingItemView | None = None
    pending_id: int | None = None


@dataclass
class PendingDecideResult(ViewModel):
    pending: PendingItemView | None = None
    pending_id: int | None = None
    state: str | None = None
    task_id: str | None = None
    task: dict[str, Any] | None = None


@dataclass
class NodePauseResult(ViewModel):
    node_id: str | None = None
    paused: bool = False
    paused_at: Any = None
    paused_by: str | None = None
    counts: dict[str, int] = field(
        default_factory=lambda: {"working": 0, "held": 0, "stale": 0}
    )
    clean: bool = False
    agents: list[NodePauseAgentView] = field(default_factory=list)


@dataclass
class HelperBindResult(ViewModel):
    agent_id: str | None = None
    pid: int | None = None
    harness: str | None = None
    project_id: str | None = None
    node_id: str | None = None
    bound_by: str | None = None


@dataclass
class HelperUnbindResult(ViewModel):
    pid: int
    unbound: list[str] = field(default_factory=list)
    count: int = 0


@dataclass
class SlotAnswerInput(ViewModel):
    slot_type: str
    slot_id: int
    value: str = ""
    finding_ref: str | None = None
    base_updated_at: int | None = None
    legacy_ref: str | None = None
    finding_index: int | None = None
    review_id: int | None = None
    slot_ref: str | None = None


@dataclass
class SlotSubmitInput(ViewModel):
    task_id: str
    answers: list[SlotAnswerInput] = field(default_factory=list)
    legacy_ledger: bool = False


@dataclass
class SlotSubmitResult(ViewModel):
    applied: list[dict[str, Any]] = field(default_factory=list)
    skipped: list[dict[str, Any]] = field(default_factory=list)
    task_status: str = ""


@dataclass
class GateFillInput(ViewModel):
    task_id: str
    gate: str
    verdict: str
    decided_by: str | None = None
    expires_at: str | None = None
    area_id: str | None = None


@dataclass
class GateReleaseInput(ViewModel):
    decision_id: int


@dataclass
class TaskIdInput(ViewModel):
    task_id: str


@dataclass
class CancelTaskInput(ViewModel):
    task_id: str
    evidence: str = "human board cancel"


@dataclass
class SpawnWorkerInput(ViewModel):
    task_id: str
    phase: str
    role: str = "worker"
    area_id: str | None = None
    worker_id: str | None = None
    node_id: str | None = None


@dataclass
class DeregisterAgentInput(ViewModel):
    agent_id: str


@dataclass
class PendingAddInput(ViewModel):
    body: str
    project_id: str | None = None
    source: str = "board"
    author: str = "human"


@dataclass
class PendingDecideInput(ViewModel):
    pending_id: int
    decision: str
    duplicate_of: int | None = None
    project_id: str | None = None
    form_id: str = "feature"
    task_id: str | None = None
    goal: str | None = None


@dataclass
class NodePauseInput(ViewModel):
    paused: bool
    node_id: str | None = None


@dataclass
class HelperBindInput(ViewModel):
    pid: int
    harness: str
    project_id: str
    node_id: str | None = None


@dataclass
class HelperUnbindInput(ViewModel):
    pid: int
    harness: str | None = None


@dataclass
class ProjectAreaInput(ViewModel):
    """Một area trong thân yêu cầu ``projects:register`` (pre-7.1: backend)."""

    area_type: str = IMPLICIT_AREA_TYPE
    path: str = ""
    harness: str = ""


@dataclass
class ProjectRegisterInput(ViewModel):
    project_id: str
    name: str | None = None
    areas: list[ProjectAreaInput] = field(default_factory=list)
    node_id: str | None = None


@dataclass
class ProjectRegisterResult(ViewModel):
    project_id: str
    areas: list[ProjectAreaView] = field(default_factory=list)


@dataclass
class GuardInstallInput(ViewModel):
    project_id: str
    area_id: str
    harness: str
    node_id: str | None = None


@dataclass
class GuardInstallResult(ViewModel):
    installed: list[str] = field(default_factory=list)


@dataclass
class McpRegisterInput(ViewModel):
    harness: str


@dataclass
class McpRegisterResult(ViewModel):
    harness: str
    note: str = ""
