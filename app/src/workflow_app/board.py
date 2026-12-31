"""The board — the app's live UI (design §5.4, Layer 5, feature 17).

Server-side rendered (Layer 3 Q3: static rendered, not a dynamic UI with
API calls). The task list loads all but shows paginated, with filter;
living workers are shown; the task detail page is lazy-loaded (a separate
page, not pre-rendered); related files (artifacts, worklog, qa, audit
trail) are folded by default and opened by button — as <details> elements,
the server-side rendering of "folded by default" (no JS, no API calls; a
JS modal would be a small change if the user wants one). No evidence /
test-result display (he does not manually read them). The audit trail is
kept, as a simple list — its form is TBD (Layer 3 Q3).

The board is the human's action surface for gates, releases, and
spawning: gate forms, release actions, and spawn buttons all hit the app
(the tools), never files. Submit rule (hardcoded): forms write only on
explicit Submit, no autosave; one Submit = whole batch. Serve binding
(127.0.0.1 only) still applies, now to a real server.

The board reads live from the DB on every request — it never serves
cached state. If the DB is unreachable it answers 503 (app down, fail
closed) instead of showing stale data (Layer 3 Q8).
"""

from __future__ import annotations

import contextvars
import html
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

from workflow_app.config import Config, load_config as load_env_config
from workflow_app.db import Engine, connect, epoch_to_iso, now_epoch, use_actor
from workflow_app.board_views import (
    ALL_STATUSES,
    ART_CONSUMED,
    ART_FILLED,
    ART_FRESH,
    ART_TO_FILL,
    DEFAULT_PER_PAGE,
    DEFAULT_STATUSES,
    MAX_PER_PAGE,
    SUMMARY_RANGES,
    TERMINAL_STATUSES,
    ArtifactContentView,
    ArtifactSlotView,
    BoardNotFoundError,
    ControlSummaryView,
    DashboardView,
    GatesView,
    GeneralInfoView,
    GuardInstallView,
    HelpersView,
    LedgerView,
    McpRegistrationView,
    NodePauseView,
    PendingAreaView,
    ProjectView,
    ProjectsView,
    SettingsView,
    SlotView,
    StatusStripView,
    StatusView,
    SummaryView,
    TaskDetailView,
    TaskListResult,
    build_artifact_content,
    build_control_summary,
    build_dashboard,
    build_gates,
    build_general_info,
    build_guard_install,
    build_helpers,
    build_ledger,
    build_mcp_registration,
    build_node_pause,
    build_pending_area,
    build_projects,
    build_settings,
    build_slots,
    build_status,
    build_status_strip,
    build_summary,
    build_summary_csv,
    build_task_detail,
    build_task_list,
    add_pending as cmd_add_pending,
    bind_helper as cmd_bind_helper,
    cancel_task as cmd_cancel_task,
    decide_pending as cmd_decide_pending,
    deregister_agent as cmd_deregister_agent,
    fill_gate as cmd_fill_gate,
    park_task as cmd_park_task,
    parse_slot_form,
    release_gate as cmd_release_gate,
    resume_task as cmd_resume_task,
    set_node_pause as cmd_set_node_pause,
    spawn_worker as cmd_spawn_worker,
    submit_slots as cmd_submit_slots,
    unbind_helper as cmd_unbind_helper,
    CancelTaskInput,
    DeregisterAgentInput,
    GateFillInput,
    GateReleaseInput,
    HelperBindInput,
    HelperUnbindInput,
    NodePauseInput,
    PendingAddInput,
    PendingDecideInput,
    SpawnWorkerInput,
    TaskIdInput,
    artifact_slot_state,
    human_caller,
    node_id_from_config,
    parse_summary_range,
    to_epoch,
)


# Board theme (v7.0.5 Stitch dark palette): ?theme=dark|light sets a
# cookie; the handler stores the choice here for _page. No external
# assets — the dark palette is board CSS with the Stitch tokens.
_THEME: contextvars.ContextVar[str] = contextvars.ContextVar(
    "board_theme", default="light")


def _escape(value: Any) -> str:
    return html.escape("" if value is None else str(value))


def _page(title: str, body: str, active: str = "") -> bytes:
    """One server-rendered page: left menu bar + content, no JS, no API calls.

    Follows the ui_design board design system: canvas #F6F8FB, white
    panels, accent #3B82F6, secondary #6366F1, Inter + JetBrains Mono.
    The left menu bar is 240px with three menus — Dashboard, Projects,
    Setting — and the active menu is the accent color. `active` is the
    menu key ("dashboard", "projects", "setting"; "" marks nothing)."""
    def _nav(key: str, href: str, label: str) -> str:
        cls = ' class="active"' if key == active else ""
        return f'<a href="{href}"{cls}>{label}</a>'
    theme = _THEME.get()
    toggle = "light" if theme == "dark" else "dark"
    return f"""<!DOCTYPE html>
<html lang="en" data-theme="{theme}">
<head><meta charset="utf-8"><title>{_escape(title)} — workflow board</title>
<style>
body {{ font-family: Inter, system-ui, -apple-system, "Segoe UI", sans-serif; background: #F6F8FB; color: #1E293B; margin: 0; font-size: 14px; line-height: 1.45; }}
.layout {{ display: flex; gap: 0; min-height: 100vh; }}
.sidebar {{ width: 240px; flex-shrink: 0; background: #FFFFFF; border-right: 1px solid #E2E8F0; padding: 24px 16px; }}
.sidebar a {{ display: block; padding: 10px 12px; border-radius: 6px; color: #1E293B; text-decoration: none; font-size: 14px; margin-bottom: 4px; }}
.sidebar a.active {{ color: #3B82F6; font-weight: 600; border-left: 3px solid #3B82F6; }}
main {{ flex: 1; min-width: 0; padding: 24px 32px; max-width: 1280px; }}
h1 {{ font-size: 24px; font-weight: 600; letter-spacing: -0.01em; margin: 0 0 24px; }}
h2 {{ font-size: 20px; font-weight: 600; letter-spacing: -0.01em; margin: 0 0 8px; }}
p {{ line-height: 1.6; }}
a {{ color: #3B82F6; }}
code {{ font-family: "JetBrains Mono", ui-monospace, monospace; font-size: 13px; }}
table {{ border-collapse: collapse; }}
th, td {{ border: 1px solid #E2E8F0; padding: 0.5em 0.75em; text-align: left; font-variant-numeric: tabular-nums; }}
.warning {{ background: #fff3cd; border: 1px solid #cc9; padding: 0.5em; }}
section {{ margin-bottom: 1.5em; }}
input[type="submit"] {{ background: #3B82F6; color: #FFFFFF; border: none; border-radius: 6px; padding: 8px 16px; font-size: 14px; font-weight: 500; cursor: pointer; }}
input[type="submit"]:hover {{ opacity: 0.9; }}
select, input[type="text"] {{ padding: 8px; border: 1px solid #E2E8F0; border-radius: 6px; font-size: 14px; background: #FFFFFF; color: #1E293B; }}
select:focus, input:focus {{ outline: 2px solid #3B82F6; outline-offset: 1px; }}
a:focus-visible {{ outline: 2px solid #3B82F6; outline-offset: 2px; }}
.tabs {{ display: flex; gap: 24px; border-bottom: 1px solid #E2E8F0; margin-bottom: 24px; }}
.tabs a {{ display: block; padding: 8px 2px; color: #64748B; text-decoration: none; font-weight: 500; }}
.tabs a.active {{ color: #3B82F6; border-bottom: 2px solid #3B82F6; }}
.version-ok {{ background: #F0FDF4; border: 1px solid #BBF7D0; color: #166534; padding: 12px 16px; border-radius: 8px; }}
.version-bad {{ background: #FEF2F2; border: 1px solid #FECACA; color: #991B1B; padding: 12px 16px; border-radius: 8px; }}
pre {{ background: #F6F8FB; border: 1px solid #E2E8F0; border-radius: 8px; padding: 12px 16px; font-family: "JetBrains Mono", ui-monospace, monospace; font-size: 13px; white-space: pre-wrap; }}
.panel {{ background: #FFFFFF; border: 1px solid #E2E8F0; border-top: 4px solid #3B82F6; border-radius: 8px; padding: 16px 24px 24px; }}
.panel-project {{ border-top-color: #6366F1; }}
.scope-chip {{ display: inline-block; font-size: 13px; font-weight: 600; padding: 2px 10px; border-radius: 999px; border: 1px solid #3B82F6; color: #3B82F6; }}
.scope-chip-project {{ border-color: #6366F1; color: #6366F1; }}
.panel .supporting {{ font-size: 13px; color: #64748B; }}
.supporting {{ font-size: 13px; color: #64748B; }}
.toolbar {{ display: flex; flex-wrap: wrap; align-items: center; gap: 8px; background: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 8px; padding: 10px 12px; margin-bottom: 12px; }}
.toolbar .toolbar-label {{ font-size: 13px; font-weight: 600; color: #64748B; }}
.toolbar form {{ display: inline-flex; align-items: center; gap: 8px; margin: 0; }}
.toolbar select, .toolbar input[type="text"] {{ padding: 5px 8px; font-size: 13px; }}
.toolbar input[type="submit"] {{ padding: 5px 12px; font-size: 13px; }}
.chip {{ display: inline-flex; align-items: center; gap: 6px; font-size: 13px; font-weight: 500; padding: 4px 10px; border-radius: 999px; border: 1px solid #CBD5E1; color: #64748B; background: #FFFFFF; text-decoration: none; }}
.chip:hover {{ border-color: #3B82F6; color: #3B82F6; }}
.chip .chip-count {{ font-variant-numeric: tabular-nums; font-size: 12px; color: inherit; opacity: 0.75; }}
.chip-on {{ background: #3B82F6; border-color: #3B82F6; color: #FFFFFF; }}
.chip-on:hover {{ color: #FFFFFF; opacity: 0.92; }}
.clear-filter {{ font-size: 13px; margin-left: auto; }}
table.grid {{ width: 100%; background: #FFFFFF; font-size: 13px; }}
table.grid th {{ background: #F8FAFC; color: #64748B; font-weight: 600; text-align: left; padding: 6px 10px; }}
table.grid td {{ padding: 6px 10px; vertical-align: top; }}
table.grid tr:hover td {{ background: #F8FAFC; }}
table.grid .row-num {{ color: #94A3B8; text-align: right; width: 2.5em; }}
table.grid .goal-cell {{ color: #475569; max-width: 340px; }}
.row-toggle {{ background: none; border: none; color: #64748B; cursor: pointer; font-size: 12px; padding: 0 4px 0 0; }}
.row-toggle:hover {{ color: #3B82F6; }}
.phase-detail-row td {{ background: #F8FAFC; }}
.mini-phase {{ display: inline-block; font-size: 12px; padding: 2px 8px; margin: 0 4px 4px 0; border: 1px solid #CBD5E1; border-radius: 999px; color: #64748B; background: #FFFFFF; }}
.mini-phase-current {{ border-color: #3B82F6; color: #3B82F6; font-weight: 600; }}
.mini-phase-done {{ border-color: #BBF7D0; color: #166534; }}
.pill {{ display: inline-block; font-size: 12px; font-weight: 600; padding: 2px 9px; border-radius: 999px; border: 1px solid; white-space: nowrap; }}
.pill-planned {{ color: #475569; border-color: #CBD5E1; background: #F8FAFC; }}
.pill-in-progress {{ color: #1D4ED8; border-color: #BFDBFE; background: #EFF6FF; }}
.pill-in-review {{ color: #6D28D9; border-color: #DDD6FE; background: #F5F3FF; }}
.pill-waiting-for-review {{ color: #92400E; border-color: #FDE68A; background: #FFFBEB; }}
.pill-done {{ color: #166534; border-color: #BBF7D0; background: #F0FDF4; }}
.pill-delivered {{ color: #FFFFFF; border-color: #16A34A; background: #16A34A; }}
.pill-cancel {{ color: #991B1B; border-color: #FECACA; background: #FEF2F2; }}
.pill-on-stale {{ color: #92400E; border-color: #FDE68A; background: #FFFBEB; }}
.footer-counts {{ display: flex; flex-wrap: wrap; gap: 14px; font-size: 13px; color: #64748B; margin-top: 10px; font-variant-numeric: tabular-nums; }}
.footer-counts strong {{ color: #1E293B; }}
.pager {{ font-size: 13px; margin-top: 8px; }}
.phase-cards {{ display: flex; flex-wrap: wrap; align-items: stretch; gap: 8px; margin: 12px 0; }}
.phase-card {{ text-align: left; font: inherit; background: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 8px; padding: 10px 12px; min-width: 150px; max-width: 210px; cursor: pointer; color: #1E293B; }}
.phase-card:hover {{ border-color: #3B82F6; }}
.phase-card:focus-visible {{ outline: 2px solid #3B82F6; outline-offset: 2px; }}
.phase-card .phase-name {{ font-weight: 600; font-size: 14px; margin-bottom: 6px; }}
.phase-card .phase-meta {{ font-size: 12px; color: #64748B; margin-top: 6px; line-height: 1.5; }}
.phase-done {{ border-color: #BBF7D0; }}
.phase-done .phase-name {{ color: #166534; }}
.phase-current {{ border: 2px solid #3B82F6; box-shadow: 0 1px 4px rgba(59,130,246,0.18); }}
.phase-upcoming {{ opacity: 0.62; }}
.phase-arrow {{ align-self: center; color: #94A3B8; }}
.gate-badge {{ display: inline-block; font-size: 12px; font-weight: 600; padding: 1px 8px; border-radius: 999px; border: 1px solid #FCA5A5; color: #B91C1C; background: #FEF2F2; }}
dialog.phase-modal, dialog#artifact-modal {{ border: 1px solid #E2E8F0; border-radius: 10px; padding: 20px 24px; max-width: 720px; width: calc(100% - 48px); color: #1E293B; }}
dialog::backdrop {{ background: rgba(15,23,42,0.35); }}
dialog h2 {{ margin-top: 0; }}
.artifact-open {{ background: none; border: none; color: #3B82F6; cursor: pointer; font: inherit; padding: 0; text-decoration: underline; }}
.missing {{ color: #B91C1C; }}
.kpi-strip {{ display: flex; flex-wrap: wrap; background: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 8px; margin: 12px 0; }}
.kpi {{ flex: 1 1 140px; padding: 14px 16px; border-right: 1px solid #E2E8F0; }}
.kpi:last-child {{ border-right: none; }}
.kpi-label {{ font-size: 12px; color: #64748B; font-weight: 600; }}
.kpi-value {{ font-size: 24px; font-weight: 600; letter-spacing: -0.01em; font-variant-numeric: tabular-nums; }}
.kpi-sub {{ font-size: 12px; color: #94A3B8; }}
.summary-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 16px; margin: 12px 0; }}
.summary-panel {{ background: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 8px; padding: 16px 20px; }}
.summary-panel h3 {{ margin: 0 0 12px; font-size: 16px; font-weight: 600; }}
.bar-row {{ display: flex; align-items: center; gap: 10px; font-size: 13px; margin: 6px 0; }}
.bar-label {{ width: 110px; color: #475569; }}
.bar-track {{ flex: 1; height: 10px; background: #F1F5F9; border-radius: 5px; overflow: hidden; display: flex; }}
.bar-fill {{ height: 100%; background: #3B82F6; }}
.bar-fill-alt {{ height: 100%; background: #6366F1; }}
.bar-fill-done {{ height: 100%; background: #16A34A; }}
.bar-value {{ width: 90px; text-align: right; font-variant-numeric: tabular-nums; color: #475569; }}
.segmented {{ display: inline-flex; border: 1px solid #E2E8F0; border-radius: 8px; overflow: hidden; background: #FFFFFF; }}
.segmented a {{ padding: 5px 12px; font-size: 13px; color: #64748B; text-decoration: none; }}
.segmented a.seg-on {{ background: #3B82F6; color: #FFFFFF; font-weight: 600; }}
.progress-track {{ width: 140px; height: 8px; background: #F1F5F9; border-radius: 4px; overflow: hidden; display: inline-block; vertical-align: middle; }}
.health-ok {{ color: #166534; font-weight: 600; }}
.health-warn {{ color: #92400E; font-weight: 600; }}
.status-strip {{ display: flex; flex-wrap: wrap; align-items: center; gap: 8px 18px; background: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 8px; padding: 10px 16px; margin: 0 0 16px; font-size: 13px; }}
.status-strip .strip-item {{ display: inline-flex; align-items: center; gap: 6px; color: #475569; }}
.status-strip .strip-value {{ font-weight: 600; color: #1E293B; font-variant-numeric: tabular-nums; }}
.status-strip .strip-warn {{ color: #92400E; font-weight: 600; }}
.dot {{ display: inline-block; width: 7px; height: 7px; border-radius: 999px; background: currentColor; margin-right: 6px; vertical-align: 1px; }}
.dot-online {{ background: #16A34A; }}
.dot-offline {{ background: #CBD5E1; }}
.pill .dot {{ margin-right: 5px; }}
dl.summary-dl {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 8px 20px; margin: 8px 0 0; }}
dl.summary-dl dt {{ font-size: 12px; font-weight: 600; color: #64748B; }}
dl.summary-dl dd {{ margin: 2px 0 0; font-size: 13px; }}
.summary-entry {{ background: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 8px; padding: 12px 16px; margin: 0 0 10px; }}
.theme-toggle {{ display: block; margin-top: 16px; font-size: 13px; color: #64748B; }}
.ledger-filter {{ display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin: 0 0 10px; font-size: 13px; }}

.art-chip {{ display: inline-block; font-size: 11px; font-weight: 700; letter-spacing: 0.02em; padding: 1px 7px; border-radius: 999px; border: 1px solid; white-space: nowrap; vertical-align: 1px; }}
.art-tofill {{ color: #92400E; border-color: #D97706; border-style: dashed; background: #FFFBEB; }}
.art-tofill-upcoming {{ color: #94A3B8; border-color: #CBD5E1; border-style: dashed; background: #F8FAFC; }}
.art-fresh {{ color: #1D4ED8; border-color: #BFDBFE; background: #EFF6FF; }}
.art-filled {{ color: #475569; border-color: #CBD5E1; background: #FFFFFF; }}
.art-consumed {{ color: #94A3B8; border-color: #E2E8F0; background: #F8FAFC; }}
.art-row-consumed {{ color: #94A3B8; }}
.art-age {{ font-size: 12px; color: #64748B; font-variant-numeric: tabular-nums; }}
ul.art-list {{ list-style: none; padding-left: 0; }}
ul.art-list li {{ margin: 4px 0; }}
.trunc {{ display: inline-block; max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; vertical-align: bottom; cursor: pointer; }}
.trunc:hover, .trunc:focus-visible {{ color: #3B82F6; outline: none; text-decoration: underline dotted; }}
td .trunc {{ max-width: 320px; }}
.goal-cell .trunc {{ max-width: 340px; }}
dd .trunc {{ max-width: 100%; }}
#text-popover {{ position: fixed; z-index: 60; max-width: min(560px, calc(100vw - 32px)); max-height: 60vh; overflow: auto; background: #FFFFFF; color: #1E293B; border: 1px solid #CBD5E1; border-radius: 8px; box-shadow: 0 8px 28px rgba(15,23,42,0.22); padding: 12px 16px; font-size: 13px; line-height: 1.55; white-space: pre-wrap; word-break: break-word; }}
#text-popover[hidden] {{ display: none; }}
dialog.phase-modal, dialog#artifact-modal {{ padding: 0; max-height: 85vh; }}
dialog.phase-modal[open], dialog#artifact-modal[open] {{ display: flex; flex-direction: column; }}
.modal-head {{ display: flex; align-items: center; justify-content: space-between; gap: 16px; padding: 14px 24px; border-bottom: 1px solid #E2E8F0; flex: none; }}
.modal-head h2 {{ margin: 0; font-size: 18px; }}
.modal-body {{ overflow-y: auto; padding: 16px 24px; }}
.modal-foot {{ display: flex; justify-content: flex-end; gap: 8px; padding: 12px 24px; border-top: 1px solid #E2E8F0; flex: none; }}
.modal-close {{ background: none; border: none; font-size: 18px; line-height: 1; color: #64748B; cursor: pointer; padding: 4px 8px; }}
.modal-close:hover {{ color: #1E293B; }}
.slot-row {{ margin: 0 0 12px; }}
.slot-meta {{ font-size: 12px; color: #64748B; }}
html[data-theme="dark"] body {{ background: #0B0F17; color: #F8FAFC; }}
html[data-theme="dark"] .sidebar {{ background: #111827; border-right-color: #1E293B; }}
html[data-theme="dark"] .sidebar a {{ color: #F8FAFC; }}
html[data-theme="dark"] .sidebar a.active {{ color: #60A5FA; border-left-color: #60A5FA; }}
html[data-theme="dark"] a {{ color: #60A5FA; }}
html[data-theme="dark"] th, html[data-theme="dark"] td {{ border-color: #1E293B; }}
html[data-theme="dark"] table.grid, html[data-theme="dark"] .toolbar,
html[data-theme="dark"] .panel, html[data-theme="dark"] .summary-panel,
html[data-theme="dark"] .kpi-strip, html[data-theme="dark"] .status-strip,
html[data-theme="dark"] .summary-entry, html[data-theme="dark"] .segmented,
html[data-theme="dark"] .chip, html[data-theme="dark"] .phase-card,
html[data-theme="dark"] .mini-phase {{ background: #111827; border-color: #1E293B; color: #F8FAFC; }}
html[data-theme="dark"] table.grid th {{ background: #1E293B; color: #94A3B8; }}
html[data-theme="dark"] table.grid tr:hover td {{ background: #1E293B; }}
html[data-theme="dark"] .phase-detail-row td {{ background: #1E293B; }}
html[data-theme="dark"] select, html[data-theme="dark"] input[type="text"] {{ background: #111827; border-color: #334155; color: #F8FAFC; }}
html[data-theme="dark"] pre {{ background: #111827; border-color: #1E293B; }}
html[data-theme="dark"] dialog.phase-modal, html[data-theme="dark"] dialog#artifact-modal {{ background: #111827; border-color: #334155; color: #F8FAFC; }}
html[data-theme="dark"] .supporting, html[data-theme="dark"] .kpi-label,
html[data-theme="dark"] .bar-label, html[data-theme="dark"] .bar-value,
html[data-theme="dark"] .footer-counts, html[data-theme="dark"] .toolbar .toolbar-label,
html[data-theme="dark"] dl.summary-dl dt {{ color: #94A3B8; }}
html[data-theme="dark"] .status-strip .strip-item {{ color: #94A3B8; }}
html[data-theme="dark"] .status-strip .strip-value,
html[data-theme="dark"] .footer-counts strong {{ color: #F8FAFC; }}
html[data-theme="dark"] .bar-track, html[data-theme="dark"] .progress-track {{ background: #1E293B; }}
html[data-theme="dark"] .chip-on {{ background: #2563EB; border-color: #2563EB; color: #FFFFFF; }}
html[data-theme="dark"] .pill-planned {{ color: #94A3B8; border-color: #334155; background: #1E293B; }}
html[data-theme="dark"] .pill-in-progress {{ color: #DBEAFE; border-color: #1E3A8A; background: #1E3A8A; }}
html[data-theme="dark"] .pill-in-review {{ color: #FDE68A; border-color: #78350F; background: #78350F; }}
html[data-theme="dark"] .pill-waiting-for-review {{ color: #FDE68A; border-color: #78350F; background: #451A03; }}
html[data-theme="dark"] .pill-done {{ color: #BBF7D0; border-color: #14532D; background: #14532D; }}
html[data-theme="dark"] .pill-cancel {{ color: #FECACA; border-color: #7F1D1D; background: #7F1D1D; }}
html[data-theme="dark"] .pill-on-stale {{ color: #FDE68A; border-color: #78350F; background: #451A03; }}
html[data-theme="dark"] .warning {{ background: #451A03; border-color: #78350F; color: #FDE68A; }}
</style></head>
<body>
<div class="layout">
<nav class="sidebar">{_nav("dashboard", "/", "Dashboard")}{_nav("projects", "/projects", "Projects")}
{_nav("setting", "/settings", "Setting")}
<a class="theme-toggle" href="?theme={toggle}">{'Light theme' if theme == 'dark' else 'Dark theme'}</a></nav>
<main>
<h1>{_escape(title)}</h1>
{body}
</main>
</div>
<div id="text-popover" hidden role="dialog" aria-label="Full text"></div>
<script>
(function(){{
var pop=document.getElementById('text-popover');
function hide(){{pop.hidden=true;}}
document.addEventListener('click',function(e){{
  var t=e.target.closest?e.target.closest('.trunc'):null;
  if(t){{
    pop.textContent=t.getAttribute('data-full')||t.textContent;
    pop.hidden=false;
    var r=t.getBoundingClientRect();
    pop.style.left=Math.max(8,Math.min(r.left,window.innerWidth-pop.offsetWidth-8))+'px';
    var top=r.bottom+6;
    if(top+pop.offsetHeight>window.innerHeight-8){{top=Math.max(8,r.top-pop.offsetHeight-6);}}
    pop.style.top=top+'px';
    e.stopPropagation();
  }} else if(!pop.contains(e.target)){{hide();}}
}});
document.addEventListener('keydown',function(e){{
  if(e.key==='Escape'){{hide();}}
  if((e.key==='Enter'||e.key===' ')&&document.activeElement&&document.activeElement.classList.contains('trunc')){{
    document.activeElement.click();e.preventDefault();}}
}});
}})();
</script>
</body>
</html>""".encode("utf-8")


def _this_node_id(config: Config) -> str | None:
    """This node's install-generated id (the run dir's node_id file)."""
    return node_id_from_config(config)


def _living_workers(engine: Engine) -> list[dict[str, Any]]:
    """Workers with a live heartbeat (within ladder.stale_after, default 30 min)."""
    from workflow_app.board_views.queries import living_workers

    return living_workers(engine, human_caller())


def _migration_warning(engine: Engine) -> str:
    """The board warning (Layer 1 Q4): a migration happened while tasks
    are still incomplete — the operator may choose not to start a new task
    until all old-version tasks complete."""
    from workflow_app.board_views import build_migration_warnings

    warnings = build_migration_warnings(engine, human_caller())
    return _migration_warning_html(warnings)


def _migration_warning_html(warnings: list[Any]) -> str:
    if not warnings:
        return ""
    names = ", ".join(item.message for item in warnings)
    return (
        "<p class=\"warning\"><strong>Migration warning:</strong> a form "
        "version changed while tasks are still incomplete — "
        f"{_escape(names)}. Consider not starting a new task until the "
        "old-version tasks complete.</p>"
    )


def _status_pill(status: Any) -> str:
    """A workflow status as a colored pill (color is functional: it maps
    to the workflow's own states, same everywhere on the board)."""
    label = str(status or "")
    return (f'<span class="pill pill-{label.lower().replace("_", "-")}">'
            f'<span class="dot"></span>{_escape(label)}</span>')


def _filter_url(statuses: list[str], form_id: str | None,
                project_id: str | None, search: str | None,
                page: int = 1, per_page: int = DEFAULT_PER_PAGE) -> str:
    """A dashboard URL carrying the whole filter, so chips and
    pagination never drop each other's state. An empty status set is
    written as status=NONE (no status param means the default set, so
    "nothing selected" needs its own spelling)."""
    pairs: list[tuple[str, str]] = [("status", s) for s in statuses]
    if not statuses:
        pairs.append(("status", "NONE"))
    if form_id:
        pairs.append(("form_id", form_id))
    if project_id:
        pairs.append(("project_id", project_id))
    if search:
        pairs.append(("q", search))
    if page > 1:
        pairs.append(("page", str(page)))
    if per_page != DEFAULT_PER_PAGE:
        pairs.append(("per_page", str(per_page)))
    return "/?" + urlencode(pairs)


def _idle_text(last_action_at: Any) -> str:
    if last_action_at is None:
        return "—"
    seconds = max(0, now_epoch() - int(last_action_at))
    if seconds < 3600:
        return f"{seconds // 60}m idle"
    if seconds < 86400:
        return f"{seconds // 3600}h idle"
    return f"{seconds // 86400}d idle"


def _age_text(epoch: Any) -> str:
    """Compact age for FRESH artifacts / slot updated stamps."""
    if epoch is None:
        return ""
    seconds = max(0, now_epoch() - int(epoch))
    if seconds < 3600:
        return f"{max(1, seconds // 60)}m ago"
    if seconds < 86400:
        return f"{seconds // 3600}h ago"
    return f"{seconds // 86400}d ago"


def _trunc(text: Any) -> str:
    """Truncated cell text: ellipsis in frame, click opens the floating
    popover with the full text (global script in _page). Short text
    renders plain — no popover affordance where nothing is cut."""
    value = "" if text is None else str(text)
    if len(value) <= 90 and "\n" not in value:
        return _escape(value)
    return (f'<span class="trunc" tabindex="0" role="button" '
            f'title="Click for full text" data-full="{_escape(value)}">'
            f'{_escape(value)}</span>')


# Artifact slot states (v7.0.5 fix): per (phase occurrence, required
# name), never per name alone — forms reuse names across phases.
_ART_LABELS = {ART_TO_FILL: "TO FILL", ART_FRESH: "FRESH",
               ART_FILLED: "FILLED", ART_CONSUMED: "CONSUMED"}

_artifact_slot_state = artifact_slot_state


def _artifact_chip(state: str, index: int, current: int) -> str:
    cls = f"art-chip art-{state}"
    if state == ART_TO_FILL and index > current:
        cls += " art-tofill-upcoming"
    return f'<span class="{cls}">{_ART_LABELS[state]}</span>'


def _artifact_slot_view_html(slot: ArtifactSlotView, task_id: str) -> tuple[str, str]:
    """One artifact slot row from the view-model; returns (state, html)."""
    state = slot.state
    chip = _artifact_chip(state, slot.phase_index, slot.current_index)
    phase_text = (
        f' <span class="art-age">phase {_escape(slot.phase)}</span>'
        if slot.show_phase else ""
    )
    artifact = slot.artifact
    if artifact is None:
        note = " — not yet owed" if slot.upcoming else " — missing"
        return state, (
            f'<li>{chip} {_escape(slot.name)}{phase_text}'
            f'<span class="art-age">{note}</span></li>'
        )
    size = artifact.size_chars
    size_chip = (
        f' <span class="art-size{" art-over" if size and size > 8000 else ""}">'
        f'{size:,}/8,000 chars</span>'
    ) if size is not None and slot.show_size else ""
    extra = size_chip
    if state == ART_FRESH:
        extra = (
            f' <span class="art-age">'
            f'{_age_text(artifact.updated_at or artifact.created_at)}</span>'
        )
    elif state == ART_FILLED and artifact.phase != slot.phase:
        extra = (
            f' <span class="art-age">carried from phase '
            f'{_escape(artifact.phase or "")}</span>'
        )
    li_cls = ' class="art-row-consumed"' if state == ART_CONSUMED else ""
    return state, (
        f'<li{li_cls}>{chip} <button type="button" class="artifact-open" '
        f'data-url="/tasks/{_escape(task_id)}/artifacts/{artifact.artifact_id}">'
        f'{_escape(slot.name)}</button>{phase_text}{extra}</li>'
    )


def _park_resume_form(task: dict[str, Any]) -> str:
    """Manual park/resume (design §5.8): park for eligible statuses,
    resume for parked; final statuses get neither."""
    task_id = _escape(task["task_id"])
    if task["status"] == "ON_STALE":
        return (f"<form method=\"post\" action=\"/tasks/{task_id}/resume\">"
                "<input type=\"submit\" value=\"Resume\"></form>")
    cancel = ""
    if task["status"] != "CANCEL":
        cancel = (f"<form method=\"post\" action=\"/tasks/{task_id}/cancel\">"
                  "<input name=\"evidence\" placeholder=\"human cancel order\" required>"
                  "<input type=\"submit\" value=\"Cancel (human order)\"></form>")
    if task["status"] in ("PLANNED", "IN_PROGRESS", "IN_REVIEW",
                          "WAITING_FOR_REVIEW", "DONE"):
        return (f"<form method=\"post\" action=\"/tasks/{task_id}/park\">"
                "<input type=\"submit\" value=\"Park (ON_STALE)\"></form>") + cancel
    return cancel


def _task_list_html(engine: Engine, query: dict[str, list[str]]) -> str:
    """The task list: status toggle chips with counts (click toggles and
    applies; default excludes DELIVERED and CANCEL), form/project
    dropdowns from actual values, search, dense grid, footer counts,
    ordered by last_action_at desc so parked tasks sink; paginated
    with the filter preserved; living workers shown.

    URL contract unchanged: status=... repeatable. status=NONE is the
    explicit empty set (no status param = the default set)."""
    view = build_task_list(
        engine, human_caller(), query, parse_area_type=False
    )
    return _render_task_list_html(view)


def _render_task_list_html(view: TaskListResult) -> str:
    filters = view.filters
    statuses = filters.statuses
    form_id = filters.form_id
    project_id = filters.project_id
    search = filters.search
    page = view.page
    per_page = view.per_page
    counts = view.counts
    total = view.total

    chips = []
    for st in ALL_STATUSES:
        toggled = [x for x in statuses if x != st] if st in statuses else statuses + [st]
        ordered = [x for x in ALL_STATUSES if x in toggled]
        cls = "chip chip-on" if st in statuses else "chip"
        chips.append(
            f'<a class="{cls}" href="{_escape(_filter_url(ordered, form_id, project_id, search, per_page=per_page))}">'
            f'{_escape(st)} <span class="chip-count">{counts[st]}</span></a>'
        )
    form_values = view.facets.forms
    project_values = view.facets.projects

    def _options(values: list[str], current: str | None, all_label: str) -> str:
        out = [f'<option value="">{_escape(all_label)}</option>']
        for value in values:
            selected = " selected" if value == current else ""
            out.append(f'<option value="{_escape(value)}"{selected}>{_escape(value)}</option>')
        return "".join(out)

    hidden_status = "".join(
        f'<input type="hidden" name="status" value="{_escape(st)}">' for st in statuses
    ) or '<input type="hidden" name="status" value="NONE">'
    parts = [_migration_warning_html(view.warnings)]
    parts.append(
        '<div class="toolbar"><span class="toolbar-label">Status</span>'
        + "".join(chips)
        + '<form method="get" action="/">' + hidden_status
        + f'<select name="form_id">{_options(form_values, form_id, "All forms")}</select>'
        + f'<select name="project_id">{_options(project_values, project_id, "All projects")}</select>'
        + f'<input type="text" name="q" value="{_escape(search or "")}" placeholder="Search task / goal">'
        + '<input type="submit" value="Filter"></form>'
        + '<a class="clear-filter" href="/">Clear filter</a></div>'
        + '<p class="supporting">Default filter excludes DELIVERED and '
          'CANCEL; ordered by last action, newest first. Click a status '
          'chip to toggle it.</p>'
    )
    parts.append(f"<p>{total} task(s), page {page} (showing {view.shown}).</p>")

    parts.append(
        '<table class="grid"><tr><th></th><th>Task</th><th>Status</th><th>Phase</th>'
        "<th>Form</th><th>Project</th><th>Last action</th><th>Goal</th>"
        "<th>Action</th></tr>"
    )
    for index, task in enumerate(view.items):
        names = task.phase_names
        current = task.phase_index
        toggle = (
            f'<button type="button" class="row-toggle" data-target="phases-{index}" '
            f'title="Show phases">&#9656; {len(names)}</button>'
        ) if names else ""
        goal = str(task.goal or "")
        parts.append(
            f'<tr><td class="row-num">{(page - 1) * per_page + index + 1}</td>'
            f'<td>{toggle}<a href="/tasks/{_escape(task.task_id)}">'
            f'{_escape(task.task_id)}</a></td>'
            f"<td>{_status_pill(task.status)}</td><td>{_escape(task.phase)}</td>"
            f"<td>{_escape(task.form_id)} v{task.form_version}</td>"
            f"<td>{_escape(task.project_id)}</td>"
            f"<td>{_escape(epoch_to_iso(task.last_action_at) or '—')} "
            f"({_idle_text(task.last_action_at)})</td>"
            f'<td class="goal-cell">{_trunc(goal)}</td>'
            f"<td>{_park_resume_form({'task_id': task.task_id, 'status': task.status})}</td></tr>"
        )
        if names:
            minis = []
            for i, name in enumerate(names):
                cls = "mini-phase"
                if i < current:
                    cls += " mini-phase-done"
                elif i == current:
                    cls += " mini-phase-current"
                minis.append(f'<span class="{cls}">{_escape(name)}</span>')
            parts.append(
                f'<tr class="phase-detail-row" id="phases-{index}" hidden>'
                f'<td></td><td colspan="8">{"".join(minis)}'
                f'<a href="/tasks/{_escape(task.task_id)}">Open task</a></td></tr>'
            )
    parts.append("</table>")
    parts.append(
        "<script>document.querySelectorAll('.row-toggle').forEach(function(b){"
        "b.addEventListener('click',function(){"
        "var row=document.getElementById(b.dataset.target);"
        "if(row){row.hidden=!row.hidden;}});});</script>"
    )
    pager = []
    if page > 1:
        pager.append(
            f'<a href="{_escape(_filter_url(statuses, form_id, project_id, search, page - 1, per_page))}">Previous page</a>')
    if total > page * per_page:
        pager.append(
            f'<a href="{_escape(_filter_url(statuses, form_id, project_id, search, page + 1, per_page))}">Next page</a>')
    if pager:
        parts.append('<p class="pager">' + " · ".join(pager) + "</p>")
    footer = "".join(
        f"<span>{_escape(st)} <strong>{counts[st]}</strong></span>" for st in ALL_STATUSES
    )
    parts.append(
        f'<div class="footer-counts"><span>All <strong>{sum(counts.values())}</strong></span>'
        + footer + "</div>"
    )
    parts.append("<h2>Living workers</h2>")
    if view.living_workers:
        parts.append("<ul>" + "".join(
            f"<li>{_escape(w.agent_id)} — task {_escape(w.task_id or '')}</li>"
            for w in view.living_workers
        ) + "</ul>")
    else:
        parts.append("<p>No living workers.</p>")
    return "\n".join(parts)


def _phase_cards(engine: Engine, task: dict[str, Any]) -> str:
    """Phase sequence as cards (design §5.5, board fix 2026-12-17):
    one card per phase of the recorded form — completed green-checked,
    current accent-bordered, upcoming muted, gate badge, holding
    claim, artifacts submitted vs required. Clicking a card opens a
    modal with that phase's detail: required artifacts (submitted /
    missing, click-through to the artifact modal), gate decisions,
    reviews, worklog, claim history. Server-rendered; the only JS
    opens the <dialog> (same pattern as the artifact modal)."""
    detail = build_task_detail(
        engine, human_caller(), str(task["task_id"])
    )
    return _render_phase_cards(task, detail, detail.phases)


def _render_phase_cards(
    task: dict[str, Any],
    detail: TaskDetailView,
    phases: list[Any],
) -> str:
    sequence = detail.phase_sequence
    if sequence is None or not sequence.form_found:
        return "<p>Unknown form.</p>"
    task_id = str(detail.task_id)
    task_status = task.get("status")
    last_action_at = task.get("last_action_at")
    order = {
        ART_TO_FILL: 0,
        ART_FRESH: 1,
        ART_FILLED: 2,
        ART_CONSUMED: 3,
    }

    cards: list[str] = []
    dialogs: list[str] = []
    for phase_view in phases:
        index = int(phase_view.index)
        phase = str(phase_view.phase or "")
        state = phase_view.state
        mark = phase_view.mark
        required = list(phase_view.required)
        done_count = phase_view.done_count
        to_fill = phase_view.to_fill
        gate = phase_view.gate
        holding = phase_view.holding_claim
        parked = bool(
            phase_view.parked
            or (state == "current" and task_status == "ON_STALE")
        )
        check = "✓ " if state == "done" else ""
        meta = [f"{_escape(phase_view.status or '')} · {mark}"]
        if required:
            meta.append(
                f"artifacts {done_count}/{len(required)}"
                + (f" · {to_fill} to fill" if to_fill else "")
            )
        if holding is not None:
            meta.append(
                f"claim #{holding.claim_id} {_escape(holding.worker_id or '')}"
                f" ({_escape(holding.status)})"
            )
        if parked:
            meta.append(f"parked ON_STALE · {_idle_text(last_action_at)}")
        gate_html = (
            f'<div><span class="gate-badge">gate: {_escape(gate)}</span></div>'
            if gate else ""
        )
        cards.append(
            f'<button type="button" class="phase-card phase-{state} phase-open" '
            f'data-dialog="phase-modal-{index}">'
            f'<div class="phase-name">{check}{_escape(phase)}</div>'
            f"{_status_pill(phase_view.status)}{gate_html}"
            f'<div class="phase-meta">{"<br>".join(meta)}</div></button>'
        )
        if index < len(phases) - 1:
            cards.append('<div class="phase-arrow">→</div>')

        # --- modal body for this phase ---
        body = [
            f'<p class="supporting">{_escape(phase_view.status or "")} · {mark}'
            + (f" · gate {_escape(gate)}" if gate else "")
            + (
                f" · task parked ON_STALE ({_idle_text(last_action_at)})"
                if parked else ""
            )
            + "</p>",
            "<h3>Required artifacts</h3>",
        ]
        if required:
            rows_html = [
                _artifact_slot_view_html(slot, task_id)
                for slot in phase_view.artifact_slots
            ]
            rows_html.sort(key=lambda item: order[item[0]])
            body.append(
                '<ul class="art-list">'
                + "".join(html for _st, html in rows_html)
                + "</ul>"
            )
        else:
            body.append("<p>None required by the form.</p>")
        extra = list(phase_view.extra_artifacts)
        if extra:
            body.append(
                "<h3>Other artifacts in this phase</h3><ul>"
                + "".join(
                    f'<li><button type="button" class="artifact-open" '
                    f'data-url="/tasks/{_escape(task_id)}/artifacts/'
                    f'{artifact.artifact_id}">'
                    f"{_escape(artifact.name)}</button> "
                    f"({_escape(artifact.kind or '')})</li>"
                    for artifact in extra
                )
                + "</ul>"
            )
        phase_slots = [_slot_html(slot) for slot in phase_view.slots]
        body.append("<h3>Human slots</h3>")
        if phase_slots:
            body.append(
                f'<form method="post" action="/tasks/{_escape(task_id)}/slots">'
                + "".join(phase_slots)
                + '<input type="submit" value="Submit slots"></form>'
            )
        else:
            body.append("<p>No human slots in this phase.</p>")
        gate_decisions = list(phase_view.gate_decisions)
        body.append("<h3>Gate decisions</h3>")
        if gate_decisions:
            body.append(
                "<ul>"
                + "".join(
                    f"<li>#{decision.decision_id} {_escape(decision.gate)} = "
                    f"<strong>{_escape(decision.verdict)}</strong> "
                    f"({_escape(decision.status)})"
                    + (
                        f" by {_escape(decision.decided_by)}"
                        if decision.decided_by else ""
                    )
                    + "</li>"
                    for decision in gate_decisions
                )
                + "</ul>"
            )
        elif gate:
            body.append(
                f"<p>No decision recorded for gate {_escape(gate)} yet.</p>"
            )
        else:
            body.append("<p>This phase has no gate.</p>")
        phase_reviews = list(phase_view.reviews)
        body.append("<h3>Reviews</h3>")
        if phase_reviews:
            body.append(
                "<ul>"
                + "".join(
                    f"<li>review #{review.review_id}: "
                    f"{_escape(review.verdict or 'pending')}"
                    + (
                        f" by {_escape(review.reviewer)}"
                        if review.reviewer else ""
                    )
                    + "</li>"
                    for review in phase_reviews
                )
                + "</ul>"
            )
        else:
            body.append("<p>No reviews in this phase.</p>")
        phase_claims = list(phase_view.claims)
        body.append("<h3>Claim history</h3>")
        if phase_claims:
            body.append(
                "<ul>"
                + "".join(
                    f"<li>claim #{claim.claim_id} "
                    f"{_escape(claim.worker_id or '')} — "
                    f"{_escape(claim.status)}"
                    + (
                        f" · {_escape(epoch_to_iso(claim.created_at))}"
                        if claim.created_at is not None else ""
                    )
                    + (
                        f" · {_escape(claim.reason)}"
                        if claim.reason else ""
                    )
                    + "</li>"
                    for claim in phase_claims
                )
                + "</ul>"
            )
        else:
            body.append("<p>No claims on this phase yet.</p>")
        phase_log = list(phase_view.worklog)
        body.append("<h3>Worklog</h3>")
        if phase_log:
            body.append(
                '<p class="supporting">Entries from this phase\'s claimants '
                "or naming the phase (worklog rows carry no phase).</p><ul>"
                + "".join(
                    f"<li>{_escape(row.get('agent_id') or '')}: "
                    f"{_escape(row.get('entry'))}</li>"
                    for row in phase_log
                )
                + "</ul>"
            )
        else:
            body.append("<p>No worklog entries for this phase.</p>")
        dialogs.append(
            f'<dialog class="phase-modal" id="phase-modal-{index}">'
            f'<div class="modal-head"><h2>Phase {_escape(phase)}</h2>'
            '<form method="dialog"><button class="modal-close" '
            'aria-label="Close">&times;</button></form></div>'
            '<div class="modal-body">' + "".join(body) + "</div>"
            '<div class="modal-foot"><form method="dialog">'
            '<input type="submit" value="Close"></form></div></dialog>'
        )

    script = (
        "<script>document.querySelectorAll('.phase-open').forEach(function(b){"
        "b.addEventListener('click',function(){"
        "var d=document.getElementById(b.dataset.dialog);"
        "if(d){d.showModal();}});});</script>"
    )
    return (
        f"<p><strong>Status:</strong> {_status_pill(task_status)}"
        + (
            f" — parked, {_idle_text(last_action_at)}"
            if task_status == "ON_STALE" else ""
        )
        + '</p><div class="phase-cards">' + "".join(cards) + "</div>"
        + "".join(dialogs) + script
    )


def _render_markdown(text: str) -> str:
    """Minimal, safe markdown rendering for the artifact modal: headings,
    bold, inline code, lists, code fences, paragraphs. Everything is
    escaped first; no raw HTML passes through."""
    import re

    out: list[str] = []
    in_code = False
    in_list = False
    for raw in text.splitlines():
        line = raw.rstrip()
        if line.strip().startswith("```"):
            if in_list:
                out.append("</ul>"); in_list = False
            out.append("</pre>" if in_code else "<pre>")
            in_code = not in_code
            continue
        if in_code:
            out.append(_escape(line))
            continue
        stripped = line.strip()
        if not stripped:
            if in_list:
                out.append("</ul>"); in_list = False
            continue
        def inline(value: str) -> str:
            value = _escape(value)
            value = re.sub(r"`([^`]+)`", r"<code>\1</code>", value)
            value = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", value)
            return value
        heading = re.match(r"^(#{1,4})\s+(.*)$", stripped)
        if heading:
            if in_list:
                out.append("</ul>"); in_list = False
            level = len(heading.group(1)) + 1
            out.append(f"<h{level}>{inline(heading.group(2))}</h{level}>")
        elif re.match(r"^[-*]\s+", stripped):
            if not in_list:
                out.append("<ul>"); in_list = True
            out.append(f"<li>{inline(re.sub(r'^[-*]\\s+', '', stripped))}</li>")
        else:
            if in_list:
                out.append("</ul>"); in_list = False
            out.append(f"<p>{inline(stripped)}</p>")
    if in_list:
        out.append("</ul>")
    if in_code:
        out.append("</pre>")
    return "\n".join(out)


def _artifact_content_html(engine: Engine, task_id: str, artifact_id: int,
                           node_id: str | None) -> tuple[int, str]:
    """Lazy-loaded artifact body for the modal: rendered markdown when
    the content_ref is a readable file inside the project's repo on this
    node; the recorded reference otherwise (never invented content)."""
    view = build_artifact_content(
        engine,
        human_caller(node_id=node_id),
        task_id,
        artifact_id,
        node_id,
    )
    return _render_artifact_content_html(view)


def _render_artifact_content_html(view: ArtifactContentView) -> tuple[int, str]:
    if view.mode == "missing":
        return 404, "<p>No such artifact.</p>"
    head = (
        f"<h2>{_escape(view.name)}</h2>"
        f'<p class="supporting">phase {_escape(view.phase or "")} · '
        f'{_escape(view.kind or "")} · ref '
        f'<code>{_escape(view.content_ref_display or "")}</code></p>'
    )
    if view.mode == "commit_list":
        items = "".join(
            f"<li><code>{_escape(item)}</code></li>" for item in view.items
        )
        body = f"<ul>{items}</ul>"
    elif view.mode == "inline_too_large":
        body = f"<p>{_escape(view.message or '')}</p>"
    elif view.mode == "markdown":
        body = _render_markdown(view.markdown_text or "")
    elif view.mode == "unreadable":
        body = f"<p>{_escape(view.message or '')}</p>"
    else:
        body = f"<p>{_escape(view.message or '')}</p>"
    return int(view.status or 200), head + body


def _slot_html(slot: SlotView) -> str:
    slot_type = str(slot.slot_type or "").upper()
    updated = _age_text(slot.updated_at)
    if slot_type == "Q":
        return (
            f'<div class="slot-row"><label>{_escape(slot.label)} '
            f'({_escape(slot.status)}) '
            f'<span class="slot-meta">updated {updated}</span><br>'
            f'{_trunc(slot.prompt)}<br>'
            f'<input type="text" name="{_escape(slot.form_field)}" '
            f'value="{_escape(slot.value)}" size="80"></label></div>'
        )
    if slot_type == "F":
        form_field = slot.form_field or (
            f"fn_{slot.review_id}_{slot.finding_index}"
        )
        return (
            f'<div class="slot-row"><label>{_escape(slot.label)} '
            f'(review #{slot.review_id}, phase {_escape(slot.phase or "")}) '
            f'<span class="slot-meta">updated {updated}</span><br>'
            f'{_trunc(slot.prompt)}<br>'
            f'Verdict <input type="text" name="{_escape(form_field)}" '
            f'value="{_escape(slot.value)}"></label></div>'
        )
    if slot_type == "D":
        form_field = slot.form_field or f"dn_{slot.slot_id}"
        return (
            f'<div class="slot-row"><label>{_escape(slot.label)} — gate '
            f'{_escape(slot.gate or "")} ({_escape(slot.status)}) '
            f'<span class="slot-meta">updated {updated}</span>: '
            f'verdict <input type="text" name="{_escape(form_field)}" '
            f'value="{_escape(slot.value)}"></label></div>'
        )
    return ""


def _slot_fields(engine: Engine, task: dict[str, Any]) -> list[tuple[str | None, int, str]]:
    """Human slot editors as (phase, updated_at, html), last-updated
    first. Labels (Qn/Dn) are stable by row order, not display order."""
    return [
        (
            slot.phase,
            int(to_epoch(slot.updated_at) or 0),
            _slot_html(slot),
        )
        for slot in build_slots(engine, human_caller(), task)
    ]


def _slots_html_from_slots(task: dict[str, Any], slots: list[SlotView]) -> str:
    fields = [_slot_html(slot) for slot in slots]
    fields = [field for field in fields if field]
    if not fields:
        return ""
    task_id = task["task_id"]
    return (
        "<h2>Human slots (Qn / Fn / Dn)</h2>"
        "<p>Edit and Submit once — the batch is written and released "
        "together. No autosave."
        + (
            " Submitting resumes this parked task."
            if task["status"] == "ON_STALE" else ""
        )
        + "</p>"
        f"<form method=\"post\" action=\"/tasks/{_escape(task_id)}/slots\">"
        + "".join(fields)
        + "<input type=\"submit\" value=\"Submit slots\"></form>"
    )


def _slots_html(engine: Engine, task: dict[str, Any]) -> str:
    """Human slots (Qn / Fn / Dn) in task detail: the complete list,
    last-updated first, one Submit writes the batch and releases it.
    No autosave. Submitting on a parked task resumes it. Phase modals
    show their subset of the same editors."""
    return _slots_html_from_slots(task, build_slots(engine, human_caller(), task))

def _submit_slots(
    engine: Engine, task_id: str, form: dict[str, str]
):
    """Write the slot batch and release it (one transaction)."""
    return cmd_submit_slots(
        engine,
        human_caller(),
        parse_slot_form(task_id, form),
    )



def _task_detail_html(engine: Engine, task_id: str,
                      node_id: str | None = None) -> tuple[int, str]:
    """The task detail screen (design §5.5): phase sequence chart,
    artifacts collapsed opening in a modal (lazy-loaded), human slots
    editable with one Submit. Viewing a parked task is not a touch."""
    try:
        view = build_task_detail(
            engine, human_caller(node_id=node_id), task_id, node_id
        )
    except BoardNotFoundError:
        return 404, f"<p>No such task: {_escape(task_id)}</p>"
    return 200, _render_task_detail_html(view)


def _render_task_detail_html(view: TaskDetailView) -> str:
    task = view.task
    task_id = view.task_id
    parts = [
        f"<p><strong>Status:</strong> {_escape(task['status'])} — "
        f"<strong>Phase:</strong> {_escape(task['phase'])} — "
        f"<strong>Form:</strong> {_escape(task['form_id'])} v{task['form_version']} — "
        f"<strong>Project:</strong> {_escape(task['project_id'])} — "
        f"<strong>Last action:</strong> "
        f"{_escape(epoch_to_iso(task['last_action_at']) or '—')} "
        f"({_idle_text(task.get('last_action_at'))})</p>",
        f"<p><strong>Goal:</strong> {_escape(task.get('goal') or '')}</p>",
        _park_resume_form(task),
        "<h2>Phases</h2>",
        _render_phase_cards(task, view, view.phases),
    ]
    claim = view.holding_claim
    if claim is not None:
        parts.append(
            f"<p><strong>Holding claim:</strong> #{claim.claim_id} by "
            f"{_escape(claim.worker_id or '')} on phase "
            f"{_escape(claim.phase or '')} ({_escape(claim.status)})</p>"
        )
    parts.append("<h2>Gate verdicts</h2>")
    if view.decisions:
        parts.append("<ul>" + "".join(
            f"<li>decision #{decision.decision_id}: gate {_escape(decision.gate)} = "
            f"{_escape(decision.verdict)} ({_escape(decision.status)})"
            + (
                f", expires {_escape(epoch_to_iso(decision.expires_at))}"
                if decision.expires_at else ""
            )
            + "</li>"
            for decision in view.decisions
        ) + "</ul>")
    else:
        parts.append("<p>No decisions recorded.</p>")
    if view.reviews:
        parts.append("<ul>" + "".join(
            f"<li>review #{review.review_id}: phase {_escape(review.phase or '')} = "
            f"{_escape(review.verdict or 'pending')}</li>"
            for review in view.reviews
        ) + "</ul>")
    slots = _slots_html_from_slots(task, view.slots)
    if slots:
        parts.append(slots)
    gate_form = view.gate_form
    if gate_form.mode == "human":
        gate_name = gate_form.gate_name or ""
        options = "".join(
            f"<option value=\"{_escape(v)}\">{_escape(v)}</option>"
            for v in gate_form.verdicts
        )
        parts.append(
            f"<h2>Gate form — {_escape(gate_name)}</h2>"
            "<p>One Submit = the whole batch (fill + release). No autosave.</p>"
            "<form method=\"post\" action=\"/decisions\">"
            f"<input type=\"hidden\" name=\"task_id\" value=\"{_escape(task_id)}\">"
            f"<input type=\"hidden\" name=\"gate\" value=\"{_escape(gate_name)}\">"
            f"Verdict <select name=\"verdict\">{options}</select> "
            "Decided by <input name=\"decided_by\" value=\"human\"> "
            "Expires at (ISO, optional) <input name=\"expires_at\"> "
            "<input type=\"submit\" value=\"Submit\"></form>"
        )
    elif gate_form.mode == "non_human":
        parts.append(f"<p>{_escape(gate_form.message or '')}</p>")
    parts.append(
        "<h2>Spawn</h2>"
        "<form method=\"post\" action=\"/tasks/" + _escape(task_id) + "/spawn\">"
        f"<input type=\"hidden\" name=\"phase\" value=\"{_escape(task['phase'])}\">"
        "<label>Role <select name=\"role\">"
        "<option value=\"worker\">worker</option>"
        "<option value=\"reviewer\">reviewer (creates a review slot "
        "if none pending)</option></select></label> "
        "<input type=\"submit\" value=\"Spawn for this phase\"></form>"
    )
    parts.append("<h2>Artifacts</h2>")
    order = {ART_TO_FILL: 0, ART_FRESH: 1, ART_FILLED: 2, ART_CONSUMED: 3}
    current = (
        view.phase_sequence.current_index
        if view.phase_sequence is not None else -1
    )
    slot_rows: list[tuple[int, str]] = []
    for slot in view.artifact_slots:
        state, row_html = _artifact_slot_view_html(slot, task_id)
        slot_rows.append((order[state], row_html))
    for artifact in view.extra_artifacts:
        slot_rows.append((order[ART_FILLED],
            f'<li>{_artifact_chip(ART_FILLED, current, current)} '
            f'<button type="button" class="artifact-open" '
            f'data-url="/tasks/{_escape(task_id)}/artifacts/{artifact.artifact_id}">'
            f'{_escape(artifact.name)}</button> '
            f'<span class="art-age">phase {_escape(artifact.phase or "")} '
            f'({_escape(artifact.kind or "")})</span></li>'))
    if slot_rows:
        slot_rows.sort(key=lambda item: item[0])
        parts.append('<ul class="art-list">'
                     + "".join(html for _o, html in slot_rows) + "</ul>")
    else:
        parts.append("<p>No artifacts recorded.</p>")
    parts.append(
        '<dialog id="artifact-modal">'
        '<div class="modal-head"><h2>Artifact</h2>'
        '<form method="dialog"><button class="modal-close" '
        'aria-label="Close">&times;</button></form></div>'
        '<div class="modal-body" id="artifact-body"><p>Loading…</p></div>'
        '<div class="modal-foot"><form method="dialog">'
        '<input type="submit" value="Close"></form></div></dialog>'
        "<script>"
        "document.querySelectorAll('.artifact-open').forEach(function(b){"
        "b.addEventListener('click',function(){"
        "var d=document.getElementById('artifact-modal');"
        "var body=document.getElementById('artifact-body');"
        "body.innerHTML='<p>Loading…</p>';d.showModal();"
        "fetch(b.dataset.url).then(function(r){return r.text();})"
        ".then(function(t){body.innerHTML=t;})"
        ".catch(function(e){body.innerHTML='<p>Failed to load: '+e+'</p>';});"
        "});});"
        "</script>"
    )
    parts.append("<details><summary>Worklog</summary>")
    if view.worklog:
        parts.append("<ul>" + "".join(
            f"<li>{_escape(row.get('agent_id') or '')}: {_escape(row.get('entry'))}</li>"
            for row in view.worklog
        ) + "</ul>")
    else:
        parts.append("<p>No worklog entries.</p>")
    parts.append("</details>")
    parts.append("<details><summary>Questions (qa)</summary>")
    if view.questions:
        parts.append("<ul>" + "".join(
            f"<li>{_escape(row['question'])} — {html.escape(row['status'])}"
            + (f": {_escape(row['answer'])}" if row.get("answer") else "")
            + "</li>"
            for row in view.questions
        ) + "</ul>")
    else:
        parts.append("<p>No questions.</p>")
    parts.append("</details>")
    parts.append("<details><summary>Audit trail</summary>")
    if view.audit:
        parts.append("<ul>" + "".join(
            f"<li>{_escape(epoch_to_iso(row['created_at'])) if row.get('created_at') is not None else ''} — {_escape(row['action'])} "
            f"by {_escape(row['actor'] or '')}</li>"
            for row in view.audit
        ) + "</ul>")
    else:
        parts.append("<p>No audit entries.</p>")
    parts.append("</details>")
    return "\n".join(parts)



def _pending_gates_html(engine: Engine) -> str:
    """The gates inbox: HELD decisions with their context, and a release action."""
    view = build_gates(engine, human_caller())
    return _render_gates_html(view)


def _render_gates_html(view: GatesView) -> str:
    if not view.gates:
        return "<p>No gates waiting for a human decision.</p>"
    parts = ["<table><tr><th>Decision</th><th>Task</th><th>Gate</th>"
             "<th>Verdict</th><th>By</th><th>Expires</th><th>Action</th></tr>"]
    for row in view.gates:
        parts.append(
            f"<tr><td>#{row.decision_id}</td>"
            f"<td><a href=\"/tasks/{_escape(row.task_id)}\">{_escape(row.task_id)}</a></td>"
            f"<td>{_escape(row.gate)}</td><td>{_escape(row.verdict)}</td>"
            f"<td>{_escape(row.decided_by or '')}</td>"
            f"<td>{_escape(row.expires_at or '')}</td>"
            f"<td><form method=\"post\" action=\"/decisions/{row.decision_id}/release\">"
            "<input type=\"submit\" value=\"Release\"></form></td></tr>"
        )
    parts.append("</table>")
    return "\n".join(parts)


def _status_strip_html(engine: Engine) -> str:
    """Top status strip (Stitch baseline): the five-second check —
    plane online, living workers, pending gates, needs review."""
    # Needs-review counts IN_REVIEW and WAITING_FOR_REVIEW (contract v1).
    view = build_status_strip(engine, human_caller())
    return _render_status_strip_html(view)


def _render_status_strip_html(view: StatusStripView) -> str:
    return (
        '<div class="status-strip">'
        f'<span class="strip-item"><span class="dot '
        f'{"dot-online" if view.plane_online else "dot-offline"}"></span>'
        f'Plane {"online" if view.plane_online else "offline"}</span>'
        f'<span class="strip-item">Living workers: '
        f'<span class="strip-value">{view.living_workers}</span></span>'
        f'<span class="strip-item">Pending gates: '
        f'<span class="strip-value{" strip-warn" if view.pending_gates else ""}">'
        f'{view.pending_gates}</span></span>'
        f'<span class="strip-item">Needs review: '
        f'<span class="strip-value{" strip-warn" if view.needs_review else ""}">'
        f'{view.needs_review}</span></span>'
        "</div>"
    )


def _ledger_html(engine: Engine, query: dict[str, list[str]]) -> str:
    """Decisiveness ledger (v7.0.5): self-resolved + escalated slots,
    filterable by task and resolver. Review by exception."""
    view = build_ledger(engine, human_caller(), query)
    return _render_ledger_html(view)


def _render_ledger_html(view: LedgerView) -> str:
    counts = view.counts
    task_filter = view.task_filter
    resolver_filter = view.resolver_filter
    parts = [
        '<p class="supporting">Slots agents resolved without prompting '
        "the human, and escalations with the record that justified "
        f"asking. Adopted {counts['adopted']} · escalated "
        f"{counts['escalated']} · overridden {counts['overridden']} "
        "(shown rows).</p>",
        '<form class="ledger-filter" method="get" action="/">'
        f'<label>Task <input type="text" name="ledger_task" '
        f'value="{_escape(task_filter or "")}"></label>'
        '<label>Resolver <select name="ledger_resolver">'
        + "".join(
            f'<option value="{name}"'
            f'{" selected" if resolver_filter == name else ""}>'
            f'{name or "all"}</option>'
            for name in ("", "worker", "plane", "human"))
        + '</select></label><input type="submit" value="Filter ledger">'
        "</form>",
    ]
    if not view.rows:
        parts.append("<p>No slot resolutions recorded yet.</p>")
        return "\n".join(parts)
    parts.append(
        '<table class="grid"><tr><th>Slot</th><th>Task</th><th>Summary</th>'
        "<th>Resolution</th><th>Resolved by</th><th>Evidence</th>"
        "<th>Confidence</th><th>Status</th></tr>")
    for row in view.rows:
        parts.append(
            f"<tr><td><code>{_escape(row.slot_type)}{_escape(row.slot_ref)}</code></td>"
            f'<td><a href="/tasks/{_escape(row.task_id)}">'
            f"{_escape(row.task_id)}</a></td>"
            f"<td>{_trunc(row.summary or '')}</td>"
            f"<td>{_trunc(row.resolution or '')}</td>"
            f"<td>{_escape(row.resolved_by or '')}</td>"
            f"<td>{_trunc(row.evidence or '')}</td>"
            f"<td>{_escape(row.confidence or '')}</td>"
            f"<td>{_escape(row.status or '')}</td></tr>")
    parts.append("</table>")
    return "\n".join(parts)


def _control_summary_html(engine: Engine) -> str:
    """Control-plane summary as structured definition lists (Stitch
    baseline; compose_summary data, the app does not judge)."""
    view = build_control_summary(engine, human_caller())
    return _render_control_summary_html(view)


def _render_control_summary_html(view: ControlSummaryView) -> str:
    if not view.entries:
        return "<p>No open tasks.</p>"
    parts = ['<p class="supporting">The app composes this from the DB; '
             "it does not judge. Judge from the summary; if you cannot, "
             "tell the plane to do it.</p>"]
    for entry in view.entries:
        blocker = entry.blocker
        blocker_text = (
            f"{blocker['text']} ({blocker['ref']})"
            if isinstance(blocker, dict) and blocker else "none recorded"
        )
        parts.append(
            '<div class="summary-entry">'
            f'<a href="{_escape(entry.report_link)}">'
            f"<code>{_escape(entry.task_id)}</code></a> "
            + _status_pill(entry.status)
            + f' <span class="supporting">/ {_escape(entry.phase)}</span>'
            '<dl class="summary-dl">'
            f"<div><dt>Purpose</dt><dd>{_trunc(entry.purpose or '')}</dd></div>"
            f"<div><dt>Blocker / risk</dt><dd>{_trunc(blocker_text)}</dd></div>"
            f"<div><dt>Next action</dt><dd>{_trunc(entry.next_action or '')}</dd></div>"
            f"<div><dt>Acceptance</dt><dd>{_trunc(entry.acceptance_outcome or '')}</dd></div>"
            "</dl></div>")
    return "\n".join(parts)


def _node_pause_html(engine: Engine, node_id: str | None) -> str:
    """Node pause (v7.0.5 fix): pause everything on this node cleanly —
    prepare for update / machine shutdown. Per-agent working / held /
    stale; clean = paused with nobody still working."""
    view = build_node_pause(
        engine, human_caller(node_id=node_id), node_id
    )
    return _render_node_pause_html(view)


def _render_node_pause_html(view: NodePauseView) -> str:
    if view.mode == "no_node":
        return ("<p>No node_id on this node — run "
                "<code>workflow-app install</code> first.</p>")
    if view.mode == "unavailable":
        return (
            f"<p>Node pause unavailable: "
            f"{_escape(view.unavailable_reason or '')}</p>"
        )
    counts = view.counts
    if view.paused:
        head = (f'<p><strong>Node paused</strong> since '
                f'{_escape(view.paused_at)} by '
                f'{_escape(view.paused_by)}. '
                f'{counts["working"]} working · {counts["held"]} held · '
                f'{counts["stale"]} stale'
                + (" — <strong>clean: safe to update / shut down</strong>."
                   if view.clean else
                   " — waiting for agents to report held.")
                + "</p>"
                '<form method="post" action="/node/resume">'
                '<input type="submit" value="Resume node"></form>')
    else:
        head = ("<p>Node is not paused. Pausing winds every agent on "
                "this node down cleanly: finish the current step, "
                "report held, start no new work (claim / transition / "
                "spawn refused). The flag survives a daemon restart.</p>"
                '<form method="post" action="/node/pause">'
                '<input type="submit" value="Pause node"></form>')
    if not view.agents:
        return head + "<p>No agents registered on this node.</p>"
    rows = "".join(
        f"<tr><td>{_escape(agent.state)}</td>"
        f"<td>{_escape(agent.role or '')}</td>"
        f"<td><code>{_escape(agent.agent_id)}</code></td>"
        f"<td>{_escape(agent.task_id or '')}</td>"
        f"<td>{_escape(agent.last_heartbeat or '')}</td>"
        f"<td>{_escape(agent.held_at or '')}</td></tr>"
        for agent in view.agents)
    return (head + '<table class="grid"><tr><th>State</th><th>Role</th>'
            "<th>Agent</th><th>Task</th><th>Last heartbeat</th>"
            f"<th>Held at</th></tr>{rows}</table>")


def _pending_inbox_html(engine: Engine) -> str:
    """Pending inbox (migration 0039): pre-task items awaiting one
    decision — promote (creates the intake task), hold, dismiss, or
    duplicate of another item. Minimal: add form + one decide form
    per open item; the decision logic is pending.decide_pending."""
    view = build_pending_area(engine, human_caller())
    return _render_pending_area_html(view)


def _render_pending_area_html(view: PendingAreaView) -> str:
    add_form = (
        '<form method="post" action="/pending">'
        '<label>New item <input type="text" name="body" size="60"></label> '
        '<label>Project <input type="text" name="project_id" size="16"></label> '
        '<input type="submit" value="Add to pending"></form>'
    )
    if not view.available:
        return (
            add_form
            + f"<p>Pending inbox unavailable: "
              f"{_escape(view.unavailable_reason or '')}</p>"
        )
    if not view.items:
        return add_form + "<p>No pending items.</p>"
    parts = [add_form,
             '<table class="grid"><tr><th>#</th><th>State</th><th>Source</th>'
             "<th>Author</th><th>Project</th><th>Item</th><th>Added</th>"
             "<th>Decide</th></tr>"]
    for item in view.items:
        pid = item.pending_id
        parts.append(
            f"<tr><td>#{pid}</td><td>{_escape(item.state)}</td>"
            f"<td>{_escape(item.source or '')}</td>"
            f"<td>{_escape(item.author or '')}</td>"
            f"<td>{_escape(item.project_id or '')}</td>"
            f"<td>{_trunc(item.body or '')}</td>"
            f"<td>{_escape(item.created_at or '')}</td>"
            f'<td><form method="post" action="/pending/{pid}/decide">'
            '<select name="decision">'
            '<option value="promote">promote</option>'
            '<option value="hold">hold</option>'
            '<option value="dismiss">dismiss</option>'
            '<option value="duplicate">duplicate of</option></select> '
            f'<input type="text" name="project_id" size="12" '
            f'value="{_escape(item.project_id or "")}" '
            'title="project (promote)"> '
            '<input type="text" name="duplicate_of" size="6" '
            'title="duplicate of pending #"> '
            '<input type="submit" value="Decide"></form></td></tr>'
        )
    parts.append("</table>")
    return "\n".join(parts)


def _dashboard_html(engine: Engine, query: dict[str, list[str]],
                    node_id: str | None = None) -> str:
    """The Dashboard: the old contents first, as-is, in one page —
    Tasks, then Pending gates, then Summary, then Status. Same data,
    same tables; the old /decisions, /summary and /status URLs redirect
    to the matching section here."""
    view = build_dashboard(
        engine, human_caller(node_id=node_id), node_id, query=query
    )
    return _render_dashboard_html(view, query)


def _render_dashboard_html(
    view: DashboardView, query: dict[str, list[str]]
) -> str:
    label, _days = parse_summary_range(query)
    return "\n".join([
        _render_status_strip_html(view.strip),
        '<h2 id="node-pause">Node pause</h2>',
        _render_node_pause_html(view.node_pause),
        '<h2 id="tasks">Tasks</h2>',
        _render_task_list_html(view.task_list),
        '<h2 id="gates">Pending gates</h2>',
        _render_gates_html(view.gates),
        '<h2 id="pending">Pending inbox</h2>',
        _render_pending_area_html(view.pending_area),
        '<div id="summary">',
        _render_summary_html(view.summary, label),
        "</div>",
        '<h2 id="ledger">Decisiveness ledger</h2>',
        _render_ledger_html(view.ledger),
        '<h2 id="control-summary">Control-plane summary</h2>',
        _render_control_summary_html(view.control_summary),
        '<h2 id="status">Status</h2>',
        _render_status_html(view.status),
    ])


def _projects_list_html(engine: Engine, node_id: str | None = None) -> str:
    """Registered projects with per-project metrics (design §5.5): task
    counts by status, pending gates, last task activity, repo path +
    harness on this node, workflow version, guard/hook install status.
    No location on this node = not-on-this-node; metrics still show."""
    view = build_projects(engine, human_caller(node_id=node_id), node_id)
    return _render_projects_list_html(view)


def _render_projects_list_html(view: ProjectsView) -> str:
    if not view.projects:
        return ("<h2>Registered projects</h2>"
                "<p>No projects registered yet.</p>")
    rows = []
    for project in view.projects:
        pid = project.project_id
        if not project.repo:
            location_text = "not on this node"
            guard_text = "not on this node"
        else:
            location_text = (
                f"<code>{_trunc(project.repo)}</code> "
                f"({_escape(project.harness or '')})"
            )
            guard_text = project.guard_status
        rows.append(
            f"<tr><td>{_escape(pid)}</td><td>{_escape(project.name or '')}</td>"
            f"<td>{_trunc(project.counts_text)}</td><td>{project.pending_gates}</td>"
            f"<td>{_escape(epoch_to_iso(project.last_activity) or '—')}</td>"
            f"<td>{location_text}</td>"
            f"<td>{_escape(project.workflow_version or '—')}</td>"
            f"<td>{guard_text}</td></tr>"
        )
    return (
        "<h2>Registered projects</h2>"
        '<table class="grid"><tr><th>Project</th><th>Name</th><th>Tasks by status</th>'
        "<th>Pending gates</th><th>Last task activity</th>"
        "<th>Repo on this node</th><th>Workflow version</th>"
        "<th>Guard/hook</th></tr>" + "".join(rows) + "</table>"
    )


def _mcp_panel() -> str:
    """MCP registration (global): detected harnesses on this node with
    their register status and the registered entry, plus the register
    action (unchanged). One server serves all projects."""
    view = build_mcp_registration(human_caller())
    return _render_mcp_panel_html(view)


def _render_mcp_panel_html(view: McpRegistrationView) -> str:
    rows = []
    for harness in view.harnesses:
        entry_html = (
            f"<pre>{_escape(json.dumps(harness.entry, indent=2))}</pre>"
            if harness.entry is not None else "—"
        )
        rows.append(
            f"<tr><td>{_escape(harness.label)}</td>"
            f"<td>{'detected' if harness.detected else 'not detected'}</td>"
            f"<td>{'registered' if harness.registered else 'not registered'}</td>"
            f"<td><code>{_escape(harness.config_ref)}</code>{entry_html}</td></tr>"
        )
    return (
        '<div class="panel">'
        '<p><span class="scope-chip">Global</span></p>'
        "<h2>MCP registration (global)</h2>"
        "<p>The workflow MCP server is registered once, in the harness's "
        "global config. One server serves all projects, so no project is "
        "picked here. The harness reaches the app's MCP tools through this "
        "registration.</p>"
        "<table><tr><th>Harness</th><th>Detected on this node</th>"
        "<th>MCP register status</th><th>Registered entry</th></tr>"
        + "".join(rows) + "</table>"
        "<form method=\"post\" action=\"/settings/mcp-install\">"
        "Harness <select name=\"harness\"><option value=\"claude\">Claude Code</option>"
        "<option value=\"codex\">Codex</option></select> "
        "<input type=\"submit\" value=\"Register\"></form>"
        "<p class=\"supporting\">Touches: <code>~/.claude.json</code> "
        "(Claude Code) or <code>~/.codex/config.toml</code> (Codex). "
        "No project is touched.</p>"
        "</div>"
    )



def _hooks_panel(engine: Engine, node_id: str | None = None) -> str:
    """Guard/hook install (project-scoped): the user picks a project
    (explicitly — that is the confirmation of which project the hooks
    target) and a harness, then clicks Install. The hooks/guard are
    installed into the project's repo directory only (Claude:
    <code>.claude/settings.json</code> and hooks; Codex:
    <code>.codex/config.toml</code> <code>[features]</code> and
    <code>.codex/hooks.json</code>). The guard is project-scoped only,
    never global. The repo location is per (project_id, node_id): the
    install targets the repo THIS node holds for the project."""
    view = build_guard_install(
        engine, human_caller(node_id=node_id), node_id
    )
    return _render_hooks_panel_html(view)


def _render_hooks_panel_html(view: GuardInstallView) -> str:
    if not view.projects:
        return (
            '<div class="panel panel-project">'
            '<p><span class="scope-chip scope-chip-project">Project-scoped</span></p>'
            "<h2>Guard/hook install (project-scoped)</h2>"
            "<p>The hooks and guard are installed into the picked project's "
            "repo directory only. They only fire for that project — the "
            "guard is project-scoped only, never global.</p>"
            "<p>No projects registered yet — register one on the "
            "Register project tab first.</p>"
            "</div>"
        )
    options = "".join(
        f"<option value=\"{_escape(row.project_id)}\">{_escape(row.project_id)} — "
        f"{_escape(row.name or '')} ({_escape(row.repo or 'no repo dir')})</option>"
        for row in view.projects
    )
    return (
        '<div class="panel panel-project">'
        '<p><span class="scope-chip scope-chip-project">Project-scoped</span></p>'
        "<h2>Guard/hook install (project-scoped)</h2>"
        "<p>The hooks and guard are installed into the picked project's "
        "repo directory only. They only fire for that project — the "
        "guard is project-scoped only, never global.</p>"
        "<form method=\"post\" action=\"/settings/hooks-install\">"
        "Project <select name=\"project_id\">" + options + "</select> "
        "Harness <select name=\"harness\"><option value=\"claude\">Claude Code</option>"
        "<option value=\"codex\">Codex</option></select> "
        "<input type=\"submit\" value=\"Install\"></form>"
        "<p class=\"supporting\">Touches: <code>.claude/settings.json</code> "
        "and hooks (Claude Code), or <code>.codex/config.toml</code> "
        "<code>[features]</code> and <code>.codex/hooks.json</code> (Codex). "
        "No global harness config is touched.</p>"
        "<p class=\"supporting\">Codex loads a project "
        "<code>.codex/config.toml</code> only for trusted projects — trust "
        "the project in Codex or the hooks are silently ignored.</p>"
        "</div>"
    )


def _helper_panel(engine: Engine, node_id: str | None = None) -> str:
    """Helper binding (human only): helper is human-declarable only — an
    agent cannot declare itself helper. The human binds a live session
    pid here (or via `workflow-app bind-helper`); the binding records the
    process start time, so pid reuse does not inherit the grant, and it
    is exempt from heartbeat freshness. Unbind revokes it; the session
    falls back to the plane default."""
    view = build_helpers(engine, human_caller(node_id=node_id), node_id)
    return _render_helper_panel_html(view)


def _render_helper_panel_html(view: HelpersView) -> str:
    if view.bindings:
        rows = []
        for row in view.bindings:
            rows.append(
                f"<tr><td>{_escape(row.pid)}</td>"
                f"<td>{_escape(row.harness or '')}</td>"
                f"<td>{_escape(row.project_id or '')}</td>"
                f"<td>{_escape(row.bound_by or '—')}</td>"
                f"<td>{'live' if row.live else 'dead'}</td>"
                "<td><form method=\"post\" action=\"/helper/unbind\">"
                f"<input type=\"hidden\" name=\"pid\" value=\"{_escape(row.pid)}\">"
                f"<input type=\"hidden\" name=\"harness\" value=\"{_escape(row.harness or '')}\">"
                "<input type=\"submit\" value=\"Unbind\"></form></td></tr>"
            )
        table = (
            "<table><tr><th>Pid</th><th>Harness</th><th>Project</th>"
            "<th>Bound by</th><th>Process</th><th></th></tr>"
            + "".join(rows) + "</table>"
        )
    else:
        table = "<p>No helper bindings.</p>"
    options = "".join(
        f"<option value=\"{_escape(row['project_id'])}\">{_escape(row['project_id'])} — "
        f"{_escape(row.get('name') or '')}</option>"
        for row in view.projects
    )
    return (
        '<div class="panel panel-project">'
        '<p><span class="scope-chip scope-chip-project">Human only</span></p>'
        "<h2>Helper binding</h2>"
        "<p>Helper is human-declarable only: an agent cannot declare "
        "itself helper. Bind a live session pid here and the domain guard "
        "governs that session as helper (workflow files allowed, project "
        "files denied) until you unbind it. The binding names the process "
        "itself, so a reused pid does not inherit it.</p>"
        + table +
        "<form method=\"post\" action=\"/helper/bind\">"
        "Session pid <input type=\"text\" name=\"pid\"> "
        "Harness <select name=\"harness\"><option value=\"claude\">Claude Code</option>"
        "<option value=\"codex\">Codex</option></select> "
        "Project <select name=\"project_id\">" + options + "</select> "
        "<input type=\"submit\" value=\"Bind as helper\"></form>"
        "<p class=\"supporting\">CLI form: <code>workflow-app bind-helper "
        "--pid &lt;pid&gt; --harness &lt;harness&gt; --project-id "
        "&lt;project-id&gt;</code>; revoke with <code>unbind-helper</code>.</p>"
        "</div>"
    )


def _projects_html(engine: Engine, node_id: str | None = None, tab: str = "register") -> str:
    """The Projects menu, three tabs: Register project (a board form
    calling the same init logic the CLI uses), Install guard/hook
    (the project-scoped hooks-install form), and Helper binding
    (human-only pid binding)."""
    def _tab(href: str, label: str, key: str) -> str:
        cls = ' class="active"' if key == tab else ""
        return f'<a href="{href}"{cls}>{label}</a>'
    tabs = (
        '<nav class="tabs">'
        + _tab("/projects?tab=register", "Register project", "register")
        + _tab("/projects?tab=hooks", "Install guard/hook", "hooks")
        + _tab("/projects?tab=helper", "Helper binding", "helper")
        + "</nav>"
    )
    if tab == "hooks":
        return tabs + _hooks_panel(engine, node_id)
    if tab == "helper":
        return tabs + _helper_panel(engine, node_id)
    node_note = (
        f"<p>This node: <code>{_escape(node_id)}</code></p>" if node_id
        else "<p class=\"warning\"><strong>This node is not registered</strong> — "
        "no node_id file in the run dir. Run "
        "<code>workflow-app install</code> first; registration refuses until then.</p>"
    )
    register = (
        '<div class="panel panel-project">'
        '<p><span class="scope-chip scope-chip-project">Project-scoped</span></p>'
        "<h2>Register project</h2>"
        "<p>Registers a project on this node: the project row (global), "
        "this node's repo location, and the guard/hooks served into the "
        "repo dir — the same init the CLI runs "
        "(<code>workflow-app init</code>). A project already registered "
        "on this node is refused.</p>"
        + node_note +
        "<form method=\"post\" action=\"/projects/register\">"
        "Project id <input type=\"text\" name=\"project_id\"> "
        "Repo path <input type=\"text\" name=\"repo_path\"> "
        "Harness <select name=\"harness\"><option value=\"claude\">Claude Code</option>"
        "<option value=\"codex\">Codex</option></select> "
        "<input type=\"submit\" value=\"Register\"></form>"
        "<p class=\"supporting\">Touches: the projects and project_locations "
        "rows for this node, plus the repo dir's guard/hook files. "
        "No global harness config is touched.</p>"
        "</div>"
    )
    return tabs + _projects_list_html(engine, node_id) + register


def _general_info_html(engine: Engine, config: Config) -> str:
    """General info: this node's app version vs the DB's app_version,
    plus node_id, harness, and facts the app already knows.

    The version display is the operator's view of the MCP version gate:
    the MCP server refuses to serve when this node's version is lower
    than app_meta.app_version, so a mismatch reads here as a red banner,
    not a quiet row."""
    view = build_general_info(
        engine, human_caller(node_id=_this_node_id(config)), config
    )
    return _render_general_info_html(view)


def _render_general_info_html(view: GeneralInfoView) -> str:
    node_id = view.node_id
    db_version = view.db_version
    node_version = view.node_version
    if view.banner_kind == "none":
        banner = (
            "<p>The DB records no app_version yet — no update has run, "
            "so there is nothing to be behind.</p>"
        )
    elif view.banner_kind == "bad":
        banner = (
            "<p class=\"version-bad\"><strong>Version mismatch:</strong> this node "
            f"runs {_escape(node_version)} but the DB records "
            f"{_escape(db_version)}. The MCP server refuses to serve until "
            "the app is updated to the DB version.</p>"
        )
    elif view.banner_kind == "ok_ahead":
        banner = (
            "<p class=\"version-ok\">This node runs "
            f"{_escape(node_version)}, ahead of the DB's "
            f"{_escape(db_version)} — the MCP server serves.</p>"
        )
    else:
        banner = (
            "<p class=\"version-ok\">This node runs "
            f"{_escape(node_version)}, matching the DB — the MCP server serves.</p>"
        )
    facts = [
        ("Node id", f"<code>{_escape(node_id)}</code>" if node_id else
         "not registered — run <code>workflow-app install</code> first"),
        ("Harness", _escape(view.harness)),
        ("This node's app version", f"<code>{_escape(node_version)}</code>"),
        ("DB app_version (app_meta)", f"<code>{_escape(db_version)}</code>" if db_version else "not recorded"),
        ("Version recorded for this node (nodes)",
         f"<code>{_escape(view.node_recorded_version)}</code>"
         if view.node_recorded_version else "—"),
        ("Board", f"<code>{_escape(view.board_host)}:{view.board_port}</code> (127.0.0.1 only)"),
        ("Run dir", f"<code>{_escape(view.run_dir)}</code>"),
    ]
    rows = "".join(
        f"<tr><th>{label}</th><td>{value}</td></tr>" for label, value in facts
    )
    return banner + f"<table>{rows}</table>"


def _setting_html(engine: Engine, config: Config, tab: str = "general") -> str:
    """The Setting menu, two tabs: General info (this node, versions)
    and Register MCP server (the global MCP registration form)."""
    view = build_settings(
        engine,
        human_caller(node_id=_this_node_id(config)),
        config,
        tab,
    )
    return _render_setting_html(view)


def _render_setting_html(view: SettingsView) -> str:
    def _tab(href: str, label: str, key: str) -> str:
        cls = ' class="active"' if key == view.tab else ""
        return f'<a href="{href}"{cls}>{label}</a>'
    tabs = (
        '<nav class="tabs">'
        + _tab("/settings?tab=general", "General info", "general")
        + _tab("/settings?tab=mcp", "Register MCP server", "mcp")
        + "</nav>"
    )
    if view.tab == "mcp" and view.mcp is not None:
        return tabs + _render_mcp_panel_html(view.mcp)
    if view.general is not None:
        return tabs + _render_general_info_html(view.general)
    return tabs


def _summary_range(query: dict[str, list[str]]) -> tuple[str, int | None]:
    return parse_summary_range(query)


def _fmt_tokens(value: int) -> str:
    if value >= 1_000_000:
        return f"{value / 1_000_000:.1f}M"
    if value >= 1_000:
        return f"{value / 1_000:.1f}k"
    return str(value)


def _summary_data(engine: Engine, days: int | None) -> dict[str, Any]:
    return build_summary(engine, human_caller(), days).to_dict()


def _summary_html(engine: Engine, query: dict[str, list[str]]) -> str:
    """Summary redesign: KPI strip, status distribution, weekly trend,
    token panel, project health — aggregates only, server-rendered."""
    label, days = _summary_range(query)
    view = build_summary(engine, human_caller(), days)
    return _render_summary_html(view, label)


def _render_summary_html(view: SummaryView, label: str) -> str:
    segmented = '<span class="segmented">' + "".join(
        f'<a href="/?range={name}#summary"'
        f'{" class=\"seg-on\"" if name == label else ""}>'
        f'{"All" if name == "all" else name + " days"}</a>'
        for name, _days in SUMMARY_RANGES) + "</span>"
    gate_sub = (f"oldest {view.gate_oldest_age_days}d"
                if view.gate_oldest_age_days is not None else "none waiting")
    kpis = [
        ("Total tasks", view.total, f"{view.delivered} delivered"),
        ("Delivered", f"{view.delivered_pct}%",
         f"{view.delivered} / {view.total}"),
        ("ON_STALE", view.on_stale, "parked, idle"),
        ("Pending gates", view.gates, gate_sub),
        ("Living workers", view.workers, "heartbeat fresh"),
        ("Fresh tokens today", _fmt_tokens(view.fresh_today),
         "transcript ground truth"),
    ]
    parts = [
        f'<div class="toolbar"><span class="toolbar-label">Range</span>'
        f'{segmented}<a class="clear-filter" '
        f'href="/summary.csv?range={label}">Export CSV</a></div>',
        '<div class="kpi-strip">' + "".join(
            f'<div class="kpi"><div class="kpi-label">{_escape(name)}</div>'
            f'<div class="kpi-value">{_escape(value)}</div>'
            f'<div class="kpi-sub">{_escape(sub)}</div></div>'
            for name, value, sub in kpis) + "</div>",
    ]
    # Status distribution
    max_status = max(view.by_status.values(), default=0) or 1
    status_bars = "".join(
        f'<div class="bar-row"><span class="bar-label">{_escape(status)}</span>'
        f'<span class="bar-track"><span class="bar-fill" '
        f'style="width:{round(100 * count / max_status)}%"></span></span>'
        f'<span class="bar-value">{count}</span></div>'
        for status, count in sorted(view.by_status.items()))
    # Weekly trend
    max_trend = max([max(t["created"], t["delivered"]) for t in view.trend],
                    default=0) or 1
    trend_bars = "".join(
        f'<div class="bar-row"><span class="bar-label">'
        f'{_escape((epoch_to_iso(t["week_start"]) or "")[:10])}</span>'
        f'<span class="bar-track">'
        f'<span class="bar-fill" style="width:{round(50 * t["created"] / max_trend)}%"></span>'
        f'<span class="bar-fill-done" style="width:{round(50 * t["delivered"] / max_trend)}%"></span>'
        f'</span><span class="bar-value">{t["created"]} created · '
        f'{t["delivered"]} delivered</span></div>'
        for t in view.trend)
    # Token panel
    token_days = view.token_days
    if token_days:
        totals = {key: sum(int(r[key] or 0) for r in token_days)
                  for key in ("fresh", "cache_read", "output_tokens", "calls")}
        idle_floor = min(int(r["fresh"] or 0) for r in token_days)
        max_fresh = max(int(r["fresh"] or 0) for r in token_days) or 1
        token_bars = "".join(
            f'<div class="bar-row"><span class="bar-label">'
            f'{_escape((epoch_to_iso(r["day_epoch"]) or "")[:10])}</span>'
            f'<span class="bar-track"><span class="bar-fill-alt" '
            f'style="width:{round(100 * int(r["fresh"] or 0) / max_fresh)}%"></span></span>'
            f'<span class="bar-value">{_fmt_tokens(int(r["fresh"] or 0))} fresh</span></div>'
            for r in token_days[-14:])
        token_panel = (
            f'<p class="supporting">Fresh {_fmt_tokens(totals["fresh"])} · '
            f'cache-read {_fmt_tokens(totals["cache_read"])} · '
            f'output {_fmt_tokens(totals["output_tokens"])} · '
            f'{totals["calls"]} calls · idle floor '
            f'{_fmt_tokens(idle_floor)} fresh/day (lowest day in range)</p>'
            + token_bars)
    else:
        token_panel = ('<p class="supporting">No token usage collected yet — '
                       'the daemon collects Claude transcripts each heartbeat, '
                       'or run <code>workflow-app collect-tokens</code>.</p>')
    parts.append(
        '<div class="summary-grid">'
        f'<div class="summary-panel"><h3>Status distribution</h3>'
        f'{status_bars or "<p class=supporting>No tasks in range.</p>"}</div>'
        f'<div class="summary-panel"><h3>Weekly trend</h3>'
        f'<p class="supporting">Created (blue) vs delivered (green) per week.</p>'
        f'{trend_bars}</div>'
        f'<div class="summary-panel"><h3>Token usage</h3>{token_panel}</div>'
        "</div>")
    # Project health
    rows = []
    for project in view.projects:
        total_p = project["total"] or 0
        delivered_p = project["delivered"] or 0
        pct = round(100 * delivered_p / total_p) if total_p else 0
        warn = bool(project["stale"] or project["gates"])
        verdict = "Needs attention" if warn else "On track"
        rows.append(
            f'<tr><td>{_escape(project["project_id"])}</td>'
            f'<td class="{"health-warn" if warn else "health-ok"}">{verdict}</td>'
            f'<td><span class="progress-track"><span class="bar-fill-done" '
            f'style="display:block;width:{pct}%"></span></span> {pct}% '
            f'({delivered_p}/{total_p})</td>'
            f'<td>{project["stale"] or 0}</td><td>{project["gates"] or 0}</td>'
            f'<td><a href="/projects">Detail</a></td></tr>')
    parts.append(
        '<div class="summary-panel"><h3>Project health</h3>'
        '<table class="grid"><tr><th>Project</th><th>Health</th>'
        '<th>Progress</th><th>ON_STALE</th><th>Pending gates</th><th></th></tr>'
        + "".join(rows) + "</table></div>")
    return "\n".join(parts)


def _summary_csv(engine: Engine, query: dict[str, list[str]]) -> str:
    return build_summary_csv(engine, human_caller(), query)


def _status_html(engine: Engine) -> str:
    """Live counts: tasks by status, running agents, pending notices, HELD decisions."""
    view = build_status(engine, human_caller())
    return _render_status_html(view)


def _render_status_html(view: StatusView) -> str:
    parts = ["<h2>Tasks by status</h2><ul>" + "".join(
        f"<li>{_escape(row['status'])}: {row['n']}</li>"
        for row in view.by_status
    ) + "</ul>" if view.by_status else "<p>No tasks.</p>"]
    parts.append("<h2>Agents by role</h2><ul>" + "".join(
        f"<li>{_escape(row['role'])}: {row['n']}</li>"
        for row in view.agents_by_role
    ) + "</ul>" if view.agents_by_role else "<p>No agents registered.</p>")
    parts.append(
        f"<p>Pending notices: {view.pending_notices}. "
        f"HELD decisions: {view.held_decisions}. "
        f"HELD inbox entries: {view.held_inbox}.</p>"
    )
    if view.spawn_alerts:
        items = []
        for row in view.spawn_alerts:
            items.append(
                f"<li>{_escape(row.notice_type)}"
                + (f" task {_escape(row.task_id)}" if row.task_id else "")
                + f": {_escape(row.message)}</li>")
        parts.append("<h2>Spawn alerts</h2><ul>" + "".join(items) + "</ul>")
    parts.append(
        "<p>Token usage is collected from harness transcripts into "
        "token_usage and shown in Summary above.</p>"
    )
    return "\n".join(parts)


class BoardHandler(BaseHTTPRequestHandler):
    """One request, one fresh engine connection, live from the DB."""

    config: Config = load_env_config()  # set by serve_board

    def log_message(self, *args: Any) -> None:  # keep the board quiet
        pass

    def _engine(self) -> Engine:
        return connect(self.config.db_dsn)

    def _send(self, status: int, body: bytes, content_type: str = "text/html; charset=utf-8") -> None:
        self.send_response(status)
        theme = getattr(self, "_theme_cookie", None)
        if theme:
            self.send_header(
                "Set-Cookie", f"board_theme={theme}; Path=/; SameSite=Lax")
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _redirect(self, location: str) -> None:
        self.send_response(303)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _read_form(self) -> dict[str, str]:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8") if length else ""
        return {key: values[0] for key, values in parse_qs(raw).items() if values}

    def do_GET(self) -> None:  # noqa: N802 — BaseHTTPRequestHandler's name
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        theme = (query.get("theme") or [""])[0]
        if theme in ("dark", "light"):
            _THEME.set(theme)
            self._theme_cookie = theme
        elif "board_theme=dark" in (self.headers.get("Cookie") or ""):
            _THEME.set("dark")
        else:
            _THEME.set("light")
        try:
            engine = self._engine()
        except Exception as exc:  # noqa: BLE001 — the DB is down: fail closed
            self._send(503, _page("App down", f"<p>The app is down (the DB is unreachable: {_escape(exc)}). No cached state is shown — workflow work is stalled until the app is back.</p>"))
            return
        try:
            if parsed.path == "/":
                self._send(200, _page("Dashboard", _dashboard_html(engine, query, _this_node_id(self.config)), active="dashboard"))
            elif parsed.path.startswith("/tasks/") and "/artifacts/" in parsed.path:
                task_id, _, artifact_id = parsed.path[len("/tasks/"):].partition("/artifacts/")
                status, body = _artifact_content_html(
                    engine, task_id.strip("/"), int(artifact_id.strip("/")),
                    _this_node_id(self.config))
                self._send(status, body.encode("utf-8"))
            elif parsed.path.startswith("/tasks/"):
                task_id = parsed.path[len("/tasks/"):].strip("/")
                status, body = _task_detail_html(
                    engine, task_id, _this_node_id(self.config))
                self._send(status, _page(f"Task {task_id}", body, active="dashboard"))
            elif parsed.path == "/decisions":
                self._redirect("/#gates")
            elif parsed.path == "/summary.csv":
                self._send(200, _summary_csv(engine, query).encode("utf-8"),
                           content_type="text/csv; charset=utf-8")
            elif parsed.path == "/summary":
                self._redirect("/#summary")
            elif parsed.path == "/status":
                self._redirect("/#status")
            elif parsed.path == "/projects":
                tab = (query.get("tab") or ["register"])[0]
                tab = tab if tab in ("register", "hooks", "helper") else "register"
                self._send(200, _page("Projects", _projects_html(engine, _this_node_id(self.config), tab), active="projects"))
            elif parsed.path == "/projects/register":
                self._redirect("/projects?tab=register")
            elif parsed.path == "/settings":
                tab = (query.get("tab") or ["general"])[0]
                tab = tab if tab in ("general", "mcp") else "general"
                self._send(200, _page("Setting", _setting_html(engine, self.config, tab), active="setting"))
            else:
                self._send(404, _page("Not found", f"<p>No such page: {_escape(parsed.path)}</p>"))
        except Exception as exc:  # noqa: BLE001 — a failed read is not a page
            self._send(500, _page("Error", f"<p>The board failed to read the state: {_escape(exc)}</p>"))
        finally:
            engine.close()

    def do_POST(self) -> None:  # noqa: N802 — BaseHTTPRequestHandler's name
        parsed = urlparse(self.path)
        form = self._read_form()
        try:
            engine = self._engine()
        except Exception as exc:  # noqa: BLE001 — the DB is down: fail closed
            self._send(503, _page("App down", f"<p>The app is down (the DB is unreachable: {_escape(exc)}). The Submit was not recorded.</p>"))
            return
        use_actor("human")
        try:
            caller = human_caller(node_id=_this_node_id(self.config))
            if parsed.path == "/decisions":
                # The gate form Submit: fill + release in one step.
                task_id = form.get("task_id", "")
                gate = form.get("gate", "")
                verdict = form.get("verdict", "")
                decided_by = form.get("decided_by") or None
                expires_at = form.get("expires_at") or None
                cmd_fill_gate(
                    engine,
                    caller,
                    GateFillInput(
                        task_id=task_id,
                        gate=gate,
                        verdict=verdict,
                        decided_by=decided_by,
                        expires_at=expires_at,
                    ),
                )
                self._redirect(f"/tasks/{task_id}")
            elif parsed.path.startswith("/decisions/") and parsed.path.endswith("/release"):
                decision_id = int(parsed.path.split("/")[2])
                cmd_release_gate(engine, caller, GateReleaseInput(decision_id))
                self._redirect("/decisions")
            elif parsed.path.startswith("/tasks/") and parsed.path.endswith("/park"):
                task_id = parsed.path.split("/")[2]
                cmd_park_task(engine, caller, TaskIdInput(task_id))
                self._redirect(f"/tasks/{task_id}")
            elif parsed.path.startswith("/tasks/") and parsed.path.endswith("/cancel"):
                task_id = parsed.path.split("/")[2]
                cmd_cancel_task(
                    engine,
                    caller,
                    CancelTaskInput(
                        task_id=task_id,
                        evidence=form.get("evidence", "human board cancel"),
                    ),
                )
                self._redirect(f"/tasks/{task_id}")
            elif parsed.path.startswith("/tasks/") and parsed.path.endswith("/resume"):
                task_id = parsed.path.split("/")[2]
                cmd_resume_task(engine, caller, TaskIdInput(task_id))
                self._redirect(f"/tasks/{task_id}")
            elif parsed.path.startswith("/tasks/") and parsed.path.endswith("/slots"):
                task_id = parsed.path.split("/")[2]
                _submit_slots(engine, task_id, form)
                self._redirect(f"/tasks/{task_id}")
            elif parsed.path.startswith("/tasks/") and parsed.path.endswith("/spawn"):
                task_id = parsed.path.split("/")[2]
                phase = form.get("phase", "")
                role = form.get("role", "worker")
                cmd_spawn_worker(
                    engine,
                    caller,
                    SpawnWorkerInput(
                        task_id=task_id,
                        phase=phase,
                        role=role,
                        node_id=_this_node_id(self.config),
                    ),
                )
                self._redirect(f"/tasks/{task_id}")
            elif parsed.path.startswith("/agents/") and parsed.path.endswith("/deregister"):
                cmd_deregister_agent(
                    engine,
                    caller,
                    DeregisterAgentInput(parsed.path.split("/")[2]),
                )
                self._redirect("/")
            elif parsed.path == "/pending":
                # Pending inbox add (human action).
                cmd_add_pending(
                    engine,
                    caller,
                    PendingAddInput(
                        body=form.get("body", ""),
                        project_id=form.get("project_id") or None,
                        source="board",
                        author="human",
                    ),
                )
                self._redirect("/#pending")
            elif parsed.path.startswith("/pending/") and parsed.path.endswith("/decide"):
                # Pending inbox decide: promote / hold / dismiss /
                # duplicate (human action; promote creates the task).
                pending_id = int(parsed.path.split("/")[2])
                duplicate_of = form.get("duplicate_of") or None
                cmd_decide_pending(
                    engine,
                    caller,
                    PendingDecideInput(
                        pending_id=pending_id,
                        decision=form.get("decision", ""),
                        duplicate_of=(
                            int(duplicate_of) if duplicate_of else None
                        ),
                        project_id=form.get("project_id") or None,
                    ),
                )
                self._redirect("/#pending")
            elif parsed.path in ("/node/pause", "/node/resume"):
                # Node pause (human action): wind this node down cleanly
                # or release it. Human board actions are never refused
                # by the pause itself.
                cmd_set_node_pause(
                    engine,
                    caller,
                    NodePauseInput(
                        paused=parsed.path == "/node/pause",
                        node_id=_this_node_id(self.config),
                    ),
                )
                self._redirect("/#node-pause")
            elif parsed.path == "/projects/register":
                # Register project: the board form for the CLI's init —
                # the same cmd_init, not a reimplementation. It reads the
                # install-generated node_id and refuses when the node is
                # not registered (no node_id file, or no nodes row).
                import argparse
                import contextlib
                import io

                from workflow_app.bootstrap import HARNESSES
                from workflow_app.cli import cmd_init

                project_id = form.get("project_id", "").strip()
                repo_path = form.get("repo_path", "").strip()
                harness = form.get("harness", "")
                if not project_id or not repo_path:
                    raise ValueError(
                        "project id and repo path are both required"
                    )
                if harness not in HARNESSES:
                    raise ValueError(
                        f"unknown harness {harness!r} (only claude and codex)"
                    )
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    rc = cmd_init(argparse.Namespace(
                        name=project_id, location=repo_path, harness=harness))
                log = (out.getvalue() + err.getvalue()).strip()
                if rc != 0:
                    self._send(400, _page(
                        "Refused",
                        "<p>Project registration was refused:</p>"
                        f"<pre>{_escape(log)}</pre>"
                        "<p><a href=\"/projects?tab=register\">Back to Projects</a></p>",
                        active="projects"))
                else:
                    self._send(200, _page(
                        "Project registered",
                        f"<p>Project <strong>{_escape(project_id)}</strong> "
                        "registered on this node.</p>"
                        f"<pre>{_escape(log)}</pre>"
                        "<p><a href=\"/projects?tab=register\">Back to Projects</a></p>",
                        active="projects"))
            elif parsed.path == "/settings/mcp-install":
                # MCP registration only, global: the harness picks no
                # project — one workflow MCP server serves all projects.
                # No hook or guard file is touched here.
                from workflow_app.bootstrap import HARNESSES, register_mcp_global

                harness = form.get("harness", "")
                if harness not in HARNESSES:
                    raise ValueError(
                        f"unknown harness {harness!r} (only claude and codex)"
                    )
                mcp_note = register_mcp_global(harness)
                body = (
                    f"<p>Registered the MCP server <strong>globally</strong> "
                    f"for harness <strong>{_escape(harness)}</strong> "
                    f"({_escape(mcp_note)}). No project was touched — the "
                    f"hooks/guard are installed separately, per project.</p>"
                    "<p><a href=\"/settings?tab=mcp\">Back to Setting</a></p>"
                )
                self._send(200, _page("MCP registered", body, active="setting"))
            elif parsed.path == "/settings/hooks-install":
                # Guard/hook install only, project-scoped: the project
                # select IS the confirmation of which project the hooks
                # target. No MCP registration is done here.
                from workflow_app.bootstrap import (
                    HARNESSES,
                    install_static_resources,
                )

                project_id = form.get("project_id", "")
                harness = form.get("harness", "")
                if harness not in HARNESSES:
                    raise ValueError(
                        f"unknown harness {harness!r} (only claude and codex)"
                    )
                row = engine.fetchone(
                    """SELECT p.project_id, p.name, pl.repo FROM projects p
                       LEFT JOIN project_locations pl
                         ON pl.project_id = p.project_id AND pl.node_id = %s
                       WHERE p.project_id = %s""",
                    (_this_node_id(self.config), project_id),
                )
                if row is None:
                    raise ValueError(f"no such project: {project_id!r}")
                repo = row.get("repo") or ""
                if not repo or not Path(repo).is_dir():
                    raise ValueError(
                        f"project {project_id!r} has no repo directory on this "
                        f"machine (repo: {repo!r}) — record the repo for the project first, "
                        "or install by hand"
                    )
                installed = install_static_resources(harness, repo)
                body = (
                    f"<p>Installed the hooks/guard <strong>project-scoped</strong> "
                    f"for project <strong>{_escape(project_id)}</strong> "
                    f"({_escape(row.get('name') or '')}) into "
                    f"<code>{_escape(repo)}</code>. The guard only fires for "
                    f"this project — no global harness config was touched.</p><ul>"
                    + "".join(f"<li>{_escape(item)}</li>" for item in installed)
                    + "</ul><p><a href=\"/projects?tab=hooks\">Back to Projects</a></p>"
                )
                self._send(200, _page("Hooks installed", body, active="projects"))
            elif parsed.path == "/helper/bind":
                # Helper binding (human only): bind a live session pid.
                pid = int(form.get("pid", ""))
                result = cmd_bind_helper(
                    engine,
                    caller,
                    HelperBindInput(
                        pid=pid,
                        harness=form.get("harness", ""),
                        project_id=form.get("project_id", ""),
                        node_id=_this_node_id(self.config),
                    ),
                )
                body = (
                    f"<p>Bound pid <strong>{pid}</strong> "
                    f"({_escape(result.agent_id)}) as helper for project "
                    f"<strong>{_escape(result.project_id or '')}</strong>.</p>"
                    "<p><a href=\"/projects?tab=helper\">Back to Helper binding</a></p>"
                )
                self._send(200, _page("Helper bound", body, active="projects"))
            elif parsed.path == "/helper/unbind":
                pid = int(form.get("pid", ""))
                result = cmd_unbind_helper(
                    engine,
                    caller,
                    HelperUnbindInput(
                        pid=pid,
                        harness=form.get("harness") or None,
                    ),
                )
                body = (
                    f"<p>Unbound pid <strong>{pid}</strong> "
                    f"({result.count} binding(s) revoked). The "
                    "session falls back to the plane default.</p>"
                    "<p><a href=\"/projects?tab=helper\">Back to Helper binding</a></p>"
                )
                self._send(200, _page("Helper unbound", body, active="projects"))
            else:
                self._send(404, _page("Not found", f"<p>No such action: {_escape(parsed.path)}</p>"))
        except Exception as exc:  # noqa: BLE001 — show the refusal, don't swallow it
            self._send(400, _page("Refused", f"<p>The action was refused: {_escape(exc)}</p>"))
        finally:
            engine.close()


def serve_board(config: Config | None = None, port: int | None = None) -> None:
    """Serve the board on 127.0.0.1 (the daemon's shape). Blocks."""
    cfg = config or load_env_config()
    BoardHandler.config = cfg
    server = ThreadingHTTPServer((cfg.board_host, port or cfg.board_port), BoardHandler)
    server.serve_forever()
