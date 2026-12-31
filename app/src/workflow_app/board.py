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
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

from workflow_app.config import Config, load_config as load_env_config
from workflow_app.audit import record_audit
from workflow_app.db import Engine, connect, epoch_to_iso, now_epoch, parse_json, parse_json_fields, use_actor
from workflow_app.stale import park_task, resume_task, touch_task
from workflow_app.human import fill_decision, pending_gates, release_decision
from workflow_app.plane import spawn as spawn_tool
from workflow_app.roles import agent_live

# The board's page size (the list loads all, shows paginated).
DEFAULT_PER_PAGE = 20
MAX_PER_PAGE = 100

# Terminal statuses (a migration warning only concerns incomplete tasks).
TERMINAL_STATUSES = ("DONE", "DELIVERED", "CANCEL")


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
.src-badge {{ display: inline-block; font-size: 11px; font-weight: 700; padding: 1px 8px; border-radius: 999px; border: 1px solid; white-space: nowrap; }}
.src-assembled {{ color: #1D4ED8; border-color: #BFDBFE; background: #EFF6FF; }}
.src-hardcoded {{ color: #92400E; border-color: #FDE68A; background: #FFFBEB; }}
.seq-wrap {{ overflow-x: auto; border: 1px solid #E2E8F0; border-radius: 8px; background: #FFFFFF; }}
.instr-section {{ margin: 0 0 14px; }}
.instr-section h3 {{ font-size: 15px; margin: 0 0 6px; }}
.instr-section pre {{ max-height: 440px; overflow: auto; margin: 0; }}
textarea.form-json {{ width: 100%; box-sizing: border-box; height: 340px; font-family: "JetBrains Mono", ui-monospace, monospace; font-size: 12px; line-height: 1.45; border: 1px solid #CBD5E1; border-radius: 8px; padding: 12px; background: #F8FAFC; color: #1E293B; }}
.diff-add {{ color: #166534; }} .diff-del {{ color: #991B1B; }} .diff-chg {{ color: #92400E; }}
html[data-theme="dark"] .seq-wrap {{ background: #111827; border-color: #1E293B; }}
html[data-theme="dark"] textarea.form-json {{ background: #0B0F17; border-color: #334155; color: #F8FAFC; }}
.goal-card {{ background: #FFFFFF; border: 1px solid #E2E8F0; border-left: 4px solid #3B82F6; border-radius: 8px; padding: 16px 20px; margin: 12px 0; max-width: 860px; }}
.goal-card h2 {{ font-size: 15px; margin: 0 0 8px; }}
.goal-summary {{ font-size: 15px; line-height: 1.65; margin: 0 0 8px; }}
.goal-points {{ margin: 8px 0; padding-left: 20px; line-height: 1.65; }}
.goal-full {{ margin-top: 10px; }}
.goal-full summary {{ cursor: pointer; color: #3B82F6; font-weight: 600; }}
.goal-full .goal-body {{ max-width: 760px; line-height: 1.65; }}
html[data-theme="dark"] .goal-card {{ background: #111827; border-color: #1E293B; border-left-color: #60A5FA; }}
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
<nav class="sidebar">{_nav("dashboard", "/", "Dashboard")}{_nav("forms", "/forms", "Forms")}{_nav("projects", "/projects", "Projects")}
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
    node_file = Path(config.run_dir) / "node_id"
    if not node_file.is_file():
        return None
    value = node_file.read_text(encoding="utf-8").strip()
    return value or None


def _living_workers(engine: Engine) -> list[dict[str, Any]]:
    """Workers live by the shared heartbeat/worklog/process verdict."""
    row = engine.fetchone(
        "SELECT config_value FROM config WHERE scope = 'global' AND config_key = %s",
        ("ladder.stale_after",),
    )
    try:
        stale_after = int(row["config_value"]) if row is not None else 30
    except (TypeError, ValueError):
        stale_after = 30
    rows = engine.fetchall(
        """SELECT a.agent_id, a.task_id, a.pid, a.harness, a.node_id,
                  a.last_heartbeat,
                  (SELECT MAX(w.created_at) FROM worklog w
                   WHERE w.agent_id = a.agent_id) AS last_worklog
           FROM agents a WHERE a.role = 'worker'
           ORDER BY a.last_heartbeat DESC NULLS LAST""",
    )
    now = now_epoch()
    return [
        row for row in rows
        if agent_live(
            row, now=now, stale_after=stale_after,
            worklog_at=row.get("last_worklog"),
        )
    ]


def _migration_warning(engine: Engine) -> str:
    """The board warning (Layer 1 Q4): a migration happened while tasks
    are still incomplete — the operator may choose not to start a new task
    until all old-version tasks complete."""
    rows = engine.fetchall(
        """SELECT t.task_id, t.form_id, t.form_version, f.latest
           FROM tasks t
           JOIN (SELECT form_id, MAX(form_version) AS latest FROM forms
                 GROUP BY form_id) f ON f.form_id = t.form_id
           WHERE t.status NOT IN ('DONE', 'DELIVERED', 'CANCEL')
           AND t.form_version < f.latest"""
    )
    if not rows:
        return ""
    names = ", ".join(
        f"{row['task_id']} (form {row['form_id']} v{row['form_version']}, "
        f"latest v{row['latest']})" for row in rows
    )
    return (
        "<p class=\"warning\"><strong>Migration warning:</strong> a form "
        "version changed while tasks are still incomplete — "
        f"{_escape(names)}. Consider not starting a new task until the "
        "old-version tasks complete.</p>"
    )


ALL_STATUSES = ("PLANNED", "IN_PROGRESS", "IN_REVIEW", "WAITING_FOR_REVIEW",
                "DONE", "DELIVERED", "CANCEL", "ON_STALE")
DEFAULT_STATUSES = tuple(s for s in ALL_STATUSES if s not in ("DELIVERED", "CANCEL"))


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
ART_TO_FILL = "to-fill"
ART_FRESH = "fresh"
ART_FILLED = "filled"
ART_CONSUMED = "consumed"
_ART_LABELS = {ART_TO_FILL: "TO FILL", ART_FRESH: "FRESH",
               ART_FILLED: "FILLED", ART_CONSUMED: "CONSUMED"}


def _artifact_slot_state(index: int, current: int, phase: str, name: str,
                         artifacts: list[dict[str, Any]]) -> tuple[str, dict[str, Any] | None]:
    """State of one required artifact slot in one phase occurrence.

    Same-phase row: FRESH in the current phase, CONSUMED before it,
    FILLED if somehow submitted ahead. No same-phase row but the name
    exists under another phase: FILLED (carried — matches the app's
    by-name gate check). Nothing at all: TO FILL."""
    same = [r for r in artifacts if r["name"] == name and r.get("phase") == phase]
    if same:
        row = same[-1]
        if index == current:
            return ART_FRESH, row
        if index < current:
            return ART_CONSUMED, row
        return ART_FILLED, row
    carried = [r for r in artifacts if r["name"] == name]
    if carried:
        return ART_FILLED, carried[-1]
    return ART_TO_FILL, None


def _artifact_chip(state: str, index: int, current: int) -> str:
    cls = f"art-chip art-{state}"
    if state == ART_TO_FILL and index > current:
        cls += " art-tofill-upcoming"
    return f'<span class="{cls}">{_ART_LABELS[state]}</span>'


def _artifact_slot_html(task_id: str, index: int, current: int, phase: str,
                        name: str, artifacts: list[dict[str, Any]],
                        show_phase: bool = False) -> tuple[str, str]:
    """One artifact slot row; returns (state, html)."""
    state, row = _artifact_slot_state(index, current, phase, name, artifacts)
    chip = _artifact_chip(state, index, current)
    phase_text = f' <span class="art-age">phase {_escape(phase)}</span>' if show_phase else ""
    if row is None:
        note = " — not yet owed" if index > current else " — missing"
        return state, (f'<li>{chip} {_escape(name)}{phase_text}'
                       f'<span class="art-age">{note}</span></li>')
    size = row.get("size_chars")
    size_chip = (f' <span class="art-size{" art-over" if size and size>8000 else ""}">'
                 f'{size:,}/8,000 chars</span>') if size is not None else ""
    extra = size_chip
    if state == ART_FRESH:
        extra = f' <span class="art-age">{_age_text(row.get("updated_at") or row.get("created_at"))}</span>'
    elif state == ART_FILLED and row.get("phase") != phase:
        extra = (f' <span class="art-age">carried from phase '
                 f'{_escape(row.get("phase") or "")}</span>')
    li_cls = ' class="art-row-consumed"' if state == ART_CONSUMED else ""
    return state, (f'<li{li_cls}>{chip} <button type="button" class="artifact-open" '
                   f'data-url="/tasks/{_escape(task_id)}/artifacts/{row["artifact_id"]}">'
                   f'{_escape(name)}</button>{phase_text}{extra}</li>')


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
    raw_statuses = query.get("status")
    if raw_statuses is None:
        statuses = list(DEFAULT_STATUSES)
    elif raw_statuses == ["NONE"]:
        statuses = []
    else:
        statuses = [st for st in raw_statuses if st in ALL_STATUSES] or list(DEFAULT_STATUSES)
    form_id = (query.get("form_id") or [None])[0] or None
    project_id = (query.get("project_id") or [None])[0] or None
    search = (query.get("q") or [None])[0] or None
    try:
        page = max(1, int((query.get("page") or ["1"])[0]))
    except ValueError:
        page = 1
    try:
        per_page = min(MAX_PER_PAGE, max(1, int((query.get("per_page") or [str(DEFAULT_PER_PAGE)])[0])))
    except ValueError:
        per_page = DEFAULT_PER_PAGE

    # Non-status filters apply to the list, the chip counts, and the
    # footer alike, so every number on the page agrees.
    extra_where: list[str] = []
    extra_params: list[Any] = []
    if form_id is not None:
        extra_where.append("form_id = %s")
        extra_params.append(form_id)
    if project_id is not None:
        extra_where.append("project_id = %s")
        extra_params.append(project_id)
    if search:
        extra_where.append("(task_id ILIKE %s OR goal ILIKE %s)")
        extra_params.extend([f"%{search}%", f"%{search}%"])
    extra_sql = (" WHERE " + " AND ".join(extra_where)) if extra_where else ""

    counts = {st: 0 for st in ALL_STATUSES}
    for row in engine.fetchall(
        "SELECT status, COUNT(*) AS n FROM tasks" + extra_sql + " GROUP BY status",
        extra_params,
    ):
        if row["status"] in counts:
            counts[row["status"]] = int(row["n"])

    if statuses:
        where = ["status = ANY(%s)"] + extra_where
        params: list[Any] = [statuses] + extra_params
        tasks = engine.fetchall(
            """SELECT task_id, project_id, form_id, form_version, status, phase, goal,
                      last_action_at
               FROM tasks
               WHERE """ + " AND ".join(where) + """
               ORDER BY last_action_at DESC NULLS LAST, created_at DESC""",
            params,
        )
    else:
        tasks = []
    total = len(tasks)
    shown = tasks[(page - 1) * per_page: page * per_page]

    # Toolbar: status chips (links that toggle), then form/project/search.
    chips = []
    for st in ALL_STATUSES:
        toggled = [x for x in statuses if x != st] if st in statuses else statuses + [st]
        ordered = [x for x in ALL_STATUSES if x in toggled]
        cls = "chip chip-on" if st in statuses else "chip"
        chips.append(
            f'<a class="{cls}" href="{_escape(_filter_url(ordered, form_id, project_id, search, per_page=per_page))}">'
            f'{_escape(st)} <span class="chip-count">{counts[st]}</span></a>'
        )
    form_values = [row["form_id"] for row in engine.fetchall(
        "SELECT DISTINCT form_id FROM forms ORDER BY form_id")]
    if form_id and form_id not in form_values:
        form_values.append(form_id)
    project_values = [row["project_id"] for row in engine.fetchall(
        "SELECT project_id FROM projects ORDER BY project_id")]
    if project_id and project_id not in project_values:
        project_values.append(project_id)

    def _options(values: list[str], current: str | None, all_label: str) -> str:
        out = [f'<option value="">{_escape(all_label)}</option>']
        for value in values:
            selected = " selected" if value == current else ""
            out.append(f'<option value="{_escape(value)}"{selected}>{_escape(value)}</option>')
        return "".join(out)

    hidden_status = "".join(
        f'<input type="hidden" name="status" value="{_escape(st)}">' for st in statuses
    ) or '<input type="hidden" name="status" value="NONE">'
    parts = [_migration_warning(engine)]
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
    parts.append(f"<p>{total} task(s), page {page} (showing {len(shown)}).</p>")

    # Phase names per (form, version) for the expandable rows.
    phase_names: dict[tuple[str, int], list[str]] = {}
    for task in shown:
        key = (task["form_id"], task["form_version"])
        if key in phase_names:
            continue
        form = engine.fetchone(
            "SELECT phases FROM forms WHERE form_id = %s AND form_version = %s", key)
        entries = parse_json_fields(form, "phases").get("phases") or [] if form else []
        phase_names[key] = [str(e.get("phase") or "") for e in entries]

    parts.append(
        '<table class="grid"><tr><th></th><th>Task</th><th>Status</th><th>Phase</th>'
        "<th>Form</th><th>Project</th><th>Last action</th><th>Goal</th>"
        "<th>Action</th></tr>"
    )
    for index, task in enumerate(shown):
        names = phase_names.get((task["form_id"], task["form_version"]), [])
        current = names.index(task["phase"]) if task["phase"] in names else -1
        toggle = (
            f'<button type="button" class="row-toggle" data-target="phases-{index}" '
            f'title="Show phases">&#9656; {len(names)}</button>'
        ) if names else ""
        goal = str(task["goal"] or "")
        parts.append(
            f'<tr><td class="row-num">{(page - 1) * per_page + index + 1}</td>'
            f'<td>{toggle}<a href="/tasks/{_escape(task["task_id"])}">'
            f'{_escape(task["task_id"])}</a></td>'
            f"<td>{_status_pill(task['status'])}</td><td>{_escape(task['phase'])}</td>"
            f"<td>{_escape(task['form_id'])} v{task['form_version']}</td>"
            f"<td>{_escape(task['project_id'])}</td>"
            f"<td>{_escape(epoch_to_iso(task['last_action_at']) or '—')} "
            f"({_idle_text(task.get('last_action_at'))})</td>"
            f'<td class="goal-cell">{_trunc(goal)}</td>'
            f"<td>{_park_resume_form(task)}</td></tr>"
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
                f'<a href="/tasks/{_escape(task["task_id"])}">Open task</a></td></tr>'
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
    workers = _living_workers(engine)
    parts.append("<h2>Living workers</h2>")
    if workers:
        parts.append("<ul>" + "".join(
            f"<li>{_escape(w['agent_id'])} — task {_escape(w['task_id'] or '')}</li>"
            for w in workers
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
    form = engine.fetchone(
        "SELECT phases FROM forms WHERE form_id = %s AND form_version = %s",
        (task["form_id"], task["form_version"]),
    )
    if form is None:
        return "<p>Unknown form.</p>"
    entries = parse_json_fields(form, "phases").get("phases") or []
    names = [entry.get("phase") for entry in entries]
    current = names.index(task["phase"]) if task["phase"] in names else -1
    task_id = task["task_id"]

    artifacts = engine.fetchall(
        """SELECT artifact_id, name, phase, kind, created_at, updated_at,
                  length(COALESCE(content_ref,'')) AS size_chars
           FROM artifacts WHERE task_id = %s ORDER BY artifact_id""",
        (task_id,),
    )
    claims = engine.fetchall(
        """SELECT claim_id, worker_id, phase, status, reason, created_at
           FROM claims WHERE task_id = %s ORDER BY claim_id""",
        (task_id,),
    )
    decisions = engine.fetchall(
        """SELECT decision_id, gate, verdict, decided_by, status
           FROM decisions WHERE task_id = %s ORDER BY decision_id""",
        (task_id,),
    )
    reviews = engine.fetchall(
        """SELECT review_id, phase, reviewer, verdict FROM reviews
           WHERE task_id = %s ORDER BY review_id""",
        (task_id,),
    )
    slot_fields = _slot_fields(engine, task)
    worklog = engine.fetchall(
        """SELECT agent_id, entry, created_at FROM worklog
           WHERE task_id = %s ORDER BY worklog_id DESC LIMIT 100""",
        (task_id,),
    )

    cards: list[str] = []
    dialogs: list[str] = []
    for index, entry in enumerate(entries):
        phase = str(entry.get("phase") or "")
        if index < current:
            state, mark = "done", "completed"
        elif index == current:
            state, mark = "current", "current"
        else:
            state, mark = "upcoming", "upcoming"
        required = [str(a) for a in (entry.get("artifacts") or [])]
        slot_states = [_artifact_slot_state(index, current, phase, name, artifacts)[0]
                       for name in required]
        done_count = sum(1 for st in slot_states if st != ART_TO_FILL)
        to_fill = sum(1 for st in slot_states if st == ART_TO_FILL) \
            if index <= current else 0
        gate = entry.get("gate")
        holding = next(
            (c for c in reversed(claims)
             if c["phase"] == phase and c["status"] in ("DECLARED", "EXECUTING")),
            None,
        )
        check = "✓ " if state == "done" else ""
        meta = [f"{_escape(entry.get('status') or '')} · {mark}"]
        if required:
            meta.append(f"artifacts {done_count}/{len(required)}"
                        + (f" · {to_fill} to fill" if to_fill else ""))
        if holding is not None:
            meta.append(
                f"claim #{holding['claim_id']} {_escape(holding['worker_id'] or '')}"
                f" ({_escape(holding['status'])})"
            )
        if state == "current" and task["status"] == "ON_STALE":
            meta.append(f"parked ON_STALE · {_idle_text(task.get('last_action_at'))}")
        gate_html = (
            f'<div><span class="gate-badge">gate: {_escape(gate)}</span></div>'
            if gate else ""
        )
        cards.append(
            f'<button type="button" class="phase-card phase-{state} phase-open" '
            f'data-dialog="phase-modal-{index}">'
            f'<div class="phase-name">{check}{_escape(phase)}</div>'
            f"{_status_pill(entry.get('status'))}{gate_html}"
            f'<div class="phase-meta">{"<br>".join(meta)}</div></button>'
        )
        if index < len(entries) - 1:
            cards.append('<div class="phase-arrow">→</div>')

        # --- modal body for this phase ---
        body = [
            f'<p class="supporting">{_escape(entry.get("status") or "")} · {mark}'
            + (f" · gate {_escape(gate)}" if gate else "")
            + (f" · task parked ON_STALE ({_idle_text(task.get('last_action_at'))})"
               if state == "current" and task["status"] == "ON_STALE" else "")
            + "</p>",
            "<h3>Required artifacts</h3>",
        ]
        if required:
            rows_html = [_artifact_slot_html(task_id, index, current, phase,
                                             name, artifacts)
                         for name in required]
            order = {ART_TO_FILL: 0, ART_FRESH: 1, ART_FILLED: 2, ART_CONSUMED: 3}
            rows_html.sort(key=lambda item: order[item[0]])
            body.append('<ul class="art-list">'
                        + "".join(html for _st, html in rows_html) + "</ul>")
        else:
            body.append("<p>None required by the form.</p>")
        extra = [row for row in artifacts
                 if row["phase"] == phase and row["name"] not in required]
        if extra:
            body.append("<h3>Other artifacts in this phase</h3><ul>" + "".join(
                f'<li><button type="button" class="artifact-open" '
                f'data-url="/tasks/{_escape(task_id)}/artifacts/{row["artifact_id"]}">'
                f"{_escape(row['name'])}</button> ({_escape(row['kind'] or '')})</li>"
                for row in extra
            ) + "</ul>")
        phase_slots = [html for slot_phase, _upd, html in slot_fields
                       if slot_phase == phase]
        body.append("<h3>Human slots</h3>")
        if phase_slots:
            body.append(
                f'<form method="post" action="/tasks/{_escape(task_id)}/slots">'
                + "".join(phase_slots)
                + '<input type="submit" value="Submit slots"></form>')
        else:
            body.append("<p>No human slots in this phase.</p>")
        gate_decisions = [d for d in decisions if gate and d["gate"] == gate]
        body.append("<h3>Gate decisions</h3>")
        if gate_decisions:
            body.append("<ul>" + "".join(
                f"<li>#{d['decision_id']} {_escape(d['gate'])} = "
                f"<strong>{_escape(d['verdict'])}</strong> ({_escape(d['status'])})"
                + (f" by {_escape(d['decided_by'])}" if d.get("decided_by") else "")
                + "</li>"
                for d in gate_decisions
            ) + "</ul>")
        elif gate:
            body.append(f"<p>No decision recorded for gate {_escape(gate)} yet.</p>")
        else:
            body.append("<p>This phase has no gate.</p>")
        phase_reviews = [r for r in reviews if r["phase"] == phase]
        body.append("<h3>Reviews</h3>")
        if phase_reviews:
            body.append("<ul>" + "".join(
                f"<li>review #{r['review_id']}: {_escape(r['verdict'] or 'pending')}"
                + (f" by {_escape(r['reviewer'])}" if r.get("reviewer") else "")
                + "</li>"
                for r in phase_reviews
            ) + "</ul>")
        else:
            body.append("<p>No reviews in this phase.</p>")
        phase_claims = [c for c in claims if c["phase"] == phase]
        body.append("<h3>Claim history</h3>")
        if phase_claims:
            body.append("<ul>" + "".join(
                f"<li>claim #{c['claim_id']} {_escape(c['worker_id'] or '')} — "
                f"{_escape(c['status'])}"
                + (f" · {_escape(epoch_to_iso(c['created_at']))}"
                   if c.get("created_at") is not None else "")
                + (f" · {_escape(c['reason'])}" if c.get("reason") else "")
                + "</li>"
                for c in phase_claims
            ) + "</ul>")
        else:
            body.append("<p>No claims on this phase yet.</p>")
        # worklog has no phase column: show entries from this phase's
        # claimants plus entries that name the phase, labelled as such.
        claimants = {c["worker_id"] for c in phase_claims if c.get("worker_id")}
        phase_log = [
            w for w in worklog
            if w.get("agent_id") in claimants or phase in str(w.get("entry") or "")
        ][:20]
        body.append("<h3>Worklog</h3>")
        if phase_log:
            body.append(
                '<p class="supporting">Entries from this phase\'s claimants '
                "or naming the phase (worklog rows carry no phase).</p><ul>"
                + "".join(
                    f"<li>{_escape(w['agent_id'] or '')}: {_escape(w['entry'])}</li>"
                    for w in phase_log
                ) + "</ul>"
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
        f"<p><strong>Status:</strong> {_status_pill(task['status'])}"
        + (f" — parked, {_idle_text(task.get('last_action_at'))}"
           if task["status"] == "ON_STALE" else "")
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
    row = engine.fetchone(
        """SELECT a.name, a.phase, a.kind, a.content_ref, t.project_id
           FROM artifacts a JOIN tasks t ON t.task_id = a.task_id
           WHERE a.artifact_id = %s AND a.task_id = %s""",
        (artifact_id, task_id),
    )
    if row is None:
        return 404, "<p>No such artifact.</p>"
    ref = (row.get("content_ref") or "").strip()
    # Header ref display: an inline document must not dump itself here.
    if "\n" in ref or len(ref) > 120:
        first = ref.splitlines()[0][:80] if ref else ""
        ref_display = f"{first}… (inline document, {len(ref)} chars)"
    else:
        ref_display = ref
    head = (f"<h2>{_escape(row['name'])}</h2>"
            f"<p class=\"supporting\">phase {_escape(row['phase'] or '')} · "
            f"{_escape(row['kind'] or '')} · ref <code>{_escape(ref_display)}</code></p>")
    # Commit-list artifacts store a JSON list of SHAs.
    try:
        parsed = json.loads(ref)
    except ValueError:
        parsed = None
    if isinstance(parsed, list):
        items = "".join(f"<li><code>{_escape(item)}</code></li>" for item in parsed)
        return 200, head + f"<ul>{items}</ul>"
    # Inline document: workers who cannot write .history submit the full
    # markdown as content_ref. A newline can never be a repo-relative
    # path, and treating it as one raises ENAMETOOLONG on Linux.
    if "\n" in ref:
        if len(ref) > 200_000:
            return 200, head + (f"<p>Inline document is {len(ref)} chars, "
                                "over the 200 KB render cap — not rendered.</p>")
        return 200, head + _render_markdown(ref)
    location = engine.fetchone(
        """SELECT repo FROM project_locations
           WHERE project_id = %s AND node_id = %s""",
        (row["project_id"], node_id),
    ) if node_id else None
    if location and location.get("repo") and ref:
        try:
            repo = Path(location["repo"]).resolve()
            candidate = (repo / ref).resolve() if not Path(ref).is_absolute() else Path(ref).resolve()
            if candidate.is_file() and repo in candidate.parents:
                text = candidate.read_text(encoding="utf-8", errors="replace")[:200_000]
                return 200, head + _render_markdown(text)
        except OSError:
            pass  # pathological ref (ENAMETOOLONG etc.) — fall through
    return 200, head + ("<p>The artifact content is not a readable file in "
                        "this node's repo — the recorded reference above is "
                        "what the app holds.</p>")


def _slot_fields(engine: Engine, task: dict[str, Any]) -> list[tuple[str | None, int, str]]:
    """Human slot editors as (phase, updated_at, html), last-updated
    first. Labels (Qn/Dn) are stable by row order, not display order.
    Qn/Dn phase comes from migration 0025 (NULL = unphased, task
    detail only); Fn phase is reviews.phase. Pre-0025 DBs degrade to
    unphased Qn/Dn."""
    task_id = task["task_id"]
    fields: list[tuple[str | None, int, str]] = []

    def _rows(table: str, columns: str) -> list[dict[str, Any]]:
        try:
            return engine.fetchall(
                f"SELECT {columns} FROM {table} WHERE task_id = %s "
                f"ORDER BY {table[:-1]}_id" if table != "qa" else
                f"SELECT {columns} FROM qa WHERE task_id = %s ORDER BY qa_id",
                (task_id,))
        except Exception:  # noqa: BLE001 — pre-0025: no phase column
            return []

    questions = _rows("qa", "qa_id, question, answer, status, phase, updated_at")
    if not questions:
        questions = engine.fetchall(
            "SELECT qa_id, question, answer, status, updated_at FROM qa "
            "WHERE task_id = %s ORDER BY qa_id", (task_id,))
    for index, row in enumerate(questions, 1):
        fields.append((row.get("phase"), int(row.get("updated_at") or 0),
            f'<div class="slot-row"><label>Q{index} ({_escape(row["status"])}) '
            f'<span class="slot-meta">updated {_age_text(row.get("updated_at"))}</span><br>'
            f'{_trunc(row["question"])}<br>'
            f'<input type="text" name="qa_{row["qa_id"]}" '
            f'value="{_escape(row.get("answer") or "")}" size="80"></label></div>'))
    reviews = engine.fetchall(
        "SELECT review_id, phase, findings, updated_at FROM reviews "
        "WHERE task_id = %s ORDER BY review_id", (task_id,))
    for row in reviews:
        findings = parse_json_fields(row, "findings").get("findings") or []
        for index, finding in enumerate(findings):
            if not isinstance(finding, dict):
                continue
            ref = str(finding.get("finding") or index)
            label = ref if ref.startswith("F") else f"F{ref}"
            fields.append((row.get("phase"), int(row.get("updated_at") or 0),
                f'<div class="slot-row"><label>{_escape(label)} '
                f'(review #{row["review_id"]}, phase {_escape(row["phase"] or "")}) '
                f'<span class="slot-meta">updated {_age_text(row.get("updated_at"))}</span><br>'
                f'{_trunc(finding.get("text") or "")}<br>'
                f'Verdict <input type="text" name="fn_{row["review_id"]}_{index}" '
                f'value="{_escape(finding.get("verdict") or "")}"></label></div>'))
    decisions = _rows("decisions",
                      "decision_id, gate, verdict, status, phase, updated_at")
    if not decisions:
        decisions = engine.fetchall(
            "SELECT decision_id, gate, verdict, status, updated_at "
            "FROM decisions WHERE task_id = %s ORDER BY decision_id", (task_id,))
    for index, row in enumerate(decisions, 1):
        fields.append((row.get("phase"), int(row.get("updated_at") or 0),
            f'<div class="slot-row"><label>D{index} — gate {_escape(row["gate"])} '
            f'({_escape(row["status"])}) '
            f'<span class="slot-meta">updated {_age_text(row.get("updated_at"))}</span>: '
            f'verdict <input type="text" name="dn_{row["decision_id"]}" '
            f'value="{_escape(row["verdict"])}"></label></div>'))
    fields.sort(key=lambda item: item[1], reverse=True)
    return fields


def _slots_html(engine: Engine, task: dict[str, Any]) -> str:
    """Human slots (Qn / Fn / Dn) in task detail: the complete list,
    last-updated first, one Submit writes the batch and releases it.
    No autosave. Submitting on a parked task resumes it. Phase modals
    show their subset of the same editors."""
    task_id = task["task_id"]
    fields = [html for _phase, _upd, html in _slot_fields(engine, task)]
    if not fields:
        return ""
    return (
        "<h2>Human slots (Qn / Fn / Dn)</h2>"
        "<p>Edit and Submit once — the batch is written and released "
        "together. No autosave."
        + (" Submitting resumes this parked task." if task["status"] == "ON_STALE" else "")
        + "</p>"
        f"<form method=\"post\" action=\"/tasks/{_escape(task_id)}/slots\">"
        + "".join(fields)
        + "<input type=\"submit\" value=\"Submit slots\"></form>"
    )

def _submit_slots(engine: Engine, task_id: str, form: dict[str, str]) -> None:
    """Write the slot batch and release it (one transaction).

    Qn: answer stored, status ANSWERED, worker notified by a RELEASED
    inbox entry (answers by notice). Fn: finding verdict updated; a
    DEFER verdict goes through the release machine as a waiver decision
    (fill + release). Dn: a changed verdict is a new decision through
    the release machine (fill + release, superseding the old). The
    submit is a human touch: a parked task resumes.
    """
    use_actor("human")
    task = engine.fetchone(
        "SELECT task_id, status FROM tasks WHERE task_id = %s", (task_id,)
    )
    if task is None:
        raise ValueError(f"no such task: {task_id!r}")
    with engine.transaction():
        for key, value in form.items():
            value = value.strip()
            if key.startswith("qa_") and value:
                qa_id = int(key[3:])
                row = engine.fetchone(
                    "SELECT question, answer FROM qa WHERE qa_id = %s AND task_id = %s",
                    (qa_id, task_id),
                )
                if row is None or (row.get("answer") or "") == value:
                    continue
                engine.execute(
                    """UPDATE qa SET answer = %s, status = 'ANSWERED',
                           filled_by = 'human' WHERE qa_id = %s""",
                    (value, qa_id),
                )
                engine.execute(
                    """INSERT INTO inbox (task_id, sender, recipient_role,
                                          message_type, body, status, created_at)
                       VALUES (%s, 'human', 'worker', 'qa_answer', %s,
                               'RELEASED', %s)""",
                    (task_id, json.dumps({"qa_id": qa_id, "question": row["question"],
                                          "answer": value}), now_epoch()),
                )
            elif key.startswith("fn_") and value:
                _, review_id, index = key.split("_", 2)
                review = engine.fetchone(
                    "SELECT findings FROM reviews WHERE review_id = %s AND task_id = %s",
                    (int(review_id), task_id),
                )
                if review is None:
                    continue
                findings = parse_json_fields(review, "findings").get("findings") or []
                idx = int(index)
                if idx >= len(findings) or not isinstance(findings[idx], dict):
                    continue
                if (findings[idx].get("verdict") or "") == value:
                    continue
                findings[idx]["verdict"] = value
                findings[idx]["filled_by"] = "human"
                engine.execute(
                    "UPDATE reviews SET findings = %s WHERE review_id = %s",
                    (json.dumps(findings), int(review_id)),
                )
                if value == "DEFER":
                    ref = str(findings[idx].get("finding") or idx)
                    fill_decision(engine, task_id, f"waive:{review_id}:{ref}",
                                  "WAIVE", decided_by="human", release=True)
            elif key.startswith("dn_") and value:
                decision_id = int(key[3:])
                row = engine.fetchone(
                    "SELECT gate, verdict FROM decisions WHERE decision_id = %s AND task_id = %s",
                    (decision_id, task_id),
                )
                if row is None or row["verdict"] == value:
                    continue
                fill_decision(engine, task_id, row["gate"], value,
                              decided_by="human", release=True)
        touch_task(engine, task_id, "human")
        # Human fill is never refused (decisiveness): record it in the
        # ledger as a human resolution. Pre-0022 DBs have no ledger.
        try:
            from workflow_app.decisiveness import record_resolution, slot_author

            for key, value in form.items():
                if not value.strip():
                    continue
                slot_type = {"qa_": "Q", "dn_": "D", "fn_": "F"}.get(key[:3])
                if slot_type is None:
                    continue
                # Human override: fills any slot anytime, even its own
                # authoring — stamped filled_by='human', audited below.
                record_resolution(
                    engine, task_id, slot_type, key[3:],
                    "human slot fill", value.strip(), "human", None, None,
                    "adopted",
                    author=slot_author(engine, task_id, slot_type, key[3:]),
                    filled_by="human")
                record_audit(engine, "task", task_id,
                             f"slot:{slot_type}{key[3:]}:human-fill", "human")
        except Exception:  # noqa: BLE001 — ledger is a record, not a gate
            pass
        record_audit(engine, "task", task_id, "slots:submit", "human")



def _task_detail_html(engine: Engine, task_id: str,
                      node_id: str | None = None) -> tuple[int, str]:
    """The task detail screen (design §5.5): phase sequence chart,
    artifacts collapsed opening in a modal (lazy-loaded), human slots
    editable with one Submit. Viewing a parked task is not a touch."""
    task = engine.fetchone(
        """SELECT task_id, project_id, form_id, form_version, status, phase, goal,
                  created_at, updated_at, last_action_at FROM tasks WHERE task_id = %s""",
        (task_id,),
    )
    if task is None:
        return 404, f"<p>No such task: {_escape(task_id)}</p>"
    parts = [
        f"<p><strong>Status:</strong> {_escape(task['status'])} — "
        f"<strong>Phase:</strong> {_escape(task['phase'])} — "
        f"<strong>Form:</strong> {_escape(task['form_id'])} v{task['form_version']} — "
        f"<strong>Project:</strong> {_escape(task['project_id'])} — "
        f"<strong>Last action:</strong> "
        f"{_escape(epoch_to_iso(task['last_action_at']) or '—')} "
        f"({_idle_text(task.get('last_action_at'))})</p>",
        _goal_summary_html(task.get('goal') or ''),
        _park_resume_form(task),
        "<h2>Phases</h2>", _phase_cards(engine, task),
    ]
    claim = engine.fetchone(
        """SELECT claim_id, worker_id, phase, status FROM claims WHERE task_id = %s
           AND status IN ('DECLARED', 'EXECUTING') ORDER BY claim_id DESC LIMIT 1""",
        (task_id,),
    )
    if claim is not None:
        parts.append(
            f"<p><strong>Holding claim:</strong> #{claim['claim_id']} by "
            f"{_escape(claim['worker_id'] or '')} on phase "
            f"{_escape(claim['phase'] or '')} ({_escape(claim['status'])})</p>"
        )
    decisions = engine.fetchall(
        """SELECT decision_id, gate, verdict, decided_by, status, expires_at
           FROM decisions WHERE task_id = %s ORDER BY decision_id""",
        (task_id,),
    )
    parts.append("<h2>Gate verdicts</h2>")
    if decisions:
        parts.append("<ul>" + "".join(
            f"<li>decision #{row['decision_id']}: gate {_escape(row['gate'])} = "
            f"{_escape(row['verdict'])} ({_escape(row['status'])})"
            + (f", expires {_escape(epoch_to_iso(row['expires_at']))}" if row.get("expires_at") else "")
            + "</li>"
            for row in decisions
        ) + "</ul>")
    else:
        parts.append("<p>No decisions recorded.</p>")
    reviews = engine.fetchall(
        """SELECT review_id, phase, reviewer, verdict FROM reviews
           WHERE task_id = %s ORDER BY review_id""",
        (task_id,),
    )
    if reviews:
        parts.append("<ul>" + "".join(
            f"<li>review #{row['review_id']}: phase {_escape(row['phase'] or '')} = "
            f"{_escape(row['verdict'] or 'pending')}</li>"
            for row in reviews
        ) + "</ul>")
    # Human slots (Qn / Fn / Dn), one Submit for the batch.
    slots = _slots_html(engine, task)
    if slots:
        parts.append(slots)
    # The gate form for the current phase's human-decision gate (if any).
    form = engine.fetchone(
        "SELECT gates, phases FROM forms WHERE form_id = %s AND form_version = %s",
        (task["form_id"], task["form_version"]),
    )
    if form is not None:
        form = parse_json_fields(form, "gates", "phases")
    gate_name = None
    gate_verdicts: list[str] = []
    if form is not None:
        entry = next(
            (item for item in form.get("phases") or []
             if item.get("phase") == task["phase"]),
            None,
        )
        if entry is not None:
            gate_name = entry.get("gate")
            gate = next(
                (item for item in form.get("gates") or []
                 if item.get("gate") == gate_name),
                None,
            )
            if gate is not None and gate.get("type") == "human decision":
                gate_verdicts = list(gate.get("verdicts") or [])
    if gate_name is not None and gate_verdicts:
        options = "".join(
            f"<option value=\"{_escape(v)}\">{_escape(v)}</option>" for v in gate_verdicts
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
    elif gate_name is not None:
        parts.append(
            f"<p>Current phase's gate {_escape(gate_name)} is not a human "
            "decision — no gate form here.</p>"
        )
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
    # Artifacts grouped by slot state (TO FILL first): per phase-slot,
    # click opens rendered markdown in the pinned modal (lazy-loaded).
    artifacts = engine.fetchall(
        """SELECT artifact_id, name, phase, kind, content_ref,
                  created_at, updated_at
           FROM artifacts WHERE task_id = %s ORDER BY artifact_id""",
        (task_id,),
    )
    parts.append("<h2>Artifacts</h2>")
    entries = []
    if form is not None:
        entries = form.get("phases") or []
    names = [str(e.get("phase") or "") for e in entries]
    current = names.index(task["phase"]) if task["phase"] in names else -1
    slot_rows: list[tuple[int, str]] = []
    required_pairs = set()
    order = {ART_TO_FILL: 0, ART_FRESH: 1, ART_FILLED: 2, ART_CONSUMED: 3}
    for index, entry in enumerate(entries):
        phase = names[index]
        for name in [str(a) for a in (entry.get("artifacts") or [])]:
            required_pairs.add((phase, name))
            state, row_html = _artifact_slot_html(
                task_id, index, current, phase, name, artifacts,
                show_phase=True)
            slot_rows.append((order[state], row_html))
    for row in artifacts:
        if (row.get("phase"), row.get("name")) not in required_pairs:
            slot_rows.append((order[ART_FILLED],
                f'<li>{_artifact_chip(ART_FILLED, current, current)} '
                f'<button type="button" class="artifact-open" '
                f'data-url="/tasks/{_escape(task_id)}/artifacts/{row["artifact_id"]}">'
                f'{_escape(row["name"])}</button> '
                f'<span class="art-age">phase {_escape(row.get("phase") or "")} '
                f'({_escape(row.get("kind") or "")})</span></li>'))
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
    worklog = engine.fetchall(
        """SELECT agent_id, entry, created_at FROM worklog WHERE task_id = %s
           ORDER BY worklog_id DESC LIMIT 20""",
        (task_id,),
    )
    parts.append("<details><summary>Worklog</summary>")
    if worklog:
        parts.append("<ul>" + "".join(
            f"<li>{_escape(row['agent_id'] or '')}: {_escape(row['entry'])}</li>"
            for row in worklog
        ) + "</ul>")
    else:
        parts.append("<p>No worklog entries.</p>")
    parts.append("</details>")
    questions = engine.fetchall(
        """SELECT question, answer, status FROM qa WHERE task_id = %s ORDER BY qa_id""",
        (task_id,),
    )
    parts.append("<details><summary>Questions (qa)</summary>")
    if questions:
        parts.append("<ul>" + "".join(
            f"<li>{_escape(row['question'])} — {html.escape(row['status'])}"
            + (f": {_escape(row['answer'])}" if row.get("answer") else "")
            + "</li>"
            for row in questions
        ) + "</ul>")
    else:
        parts.append("<p>No questions.</p>")
    parts.append("</details>")
    audit = engine.fetchall(
        """SELECT action, actor, created_at FROM audit_trail
           WHERE entity = 'task' AND entity_id = %s
           ORDER BY audit_id DESC LIMIT 20""",
        (task_id,),
    )
    parts.append("<details><summary>Audit trail</summary>")
    if audit:
        parts.append("<ul>" + "".join(
            f"<li>{_escape(epoch_to_iso(row['created_at'])) if row.get('created_at') is not None else ''} — {_escape(row['action'])} "
            f"by {_escape(row['actor'] or '')}</li>"
            for row in audit
        ) + "</ul>")
    else:
        parts.append("<p>No audit entries.</p>")
    parts.append("</details>")
    return 200, "\n".join(parts)



# FAIL/backward edges are hard-coded in plane.transition, not form data —
# mirrored here for the preview and annotated as such on the page.
_FAIL_EDGES = {
    "plan-review": ["plan"], "human-approval": ["plan", "fix"],
    "code-review": ["fix"], "impl": ["fix"], "section-3-1": ["fix"],
    "fix": ["code-review"],
    "unit-test": ["fix"], "test-result-review": ["fix"],
    "smoke-test": ["fix"], "manual-test": ["fix"], "final-review": ["fix"],
    "re-scope": ["plan", "impl"], "fix-handling": ["adjudication"],
}


def _src(kind: str) -> str:
    label = "assembled" if kind == "assembled" else "hard-coded"
    return f'<span class="src-badge src-{kind}">{label}</span>'


def _goal_summary_html(goal: str) -> str:
    """Human-readable goal: plain summary + key points first, the full
    agent-written charter collapsed below (rendered markdown)."""
    text = (goal or "").strip()
    if not text:
        return '<section class="goal-card"><h2>Goal</h2><p class="supporting">No goal recorded.</p></section>'
    lines = [ln.rstrip() for ln in text.splitlines()]
    points = []
    for ln in lines:
        stripped = ln.strip()
        if stripped.startswith(("- ", "* ")):
            points.append(stripped[2:].strip())
        if len(points) >= 6:
            break
    prose = []
    for ln in lines:
        stripped = ln.strip()
        if not stripped or stripped.startswith(("#", "- ", "* ", "|", "```")):
            if prose:
                break
            continue
        prose.append(stripped)
    summary = " ".join(prose).strip()
    if len(summary) > 320:
        summary = summary[:317].rstrip() + "…"
    parts = ['<section class="goal-card"><h2>Goal</h2>']
    if summary:
        parts.append(f'<p class="goal-summary">{_escape(summary)}</p>')
    if points:
        parts.append('<ul class="goal-points">' + "".join(
            f"<li>{_escape(point)}</li>" for point in points) + "</ul>")
    parts.append(
        '<details class="goal-full"><summary>Full charter</summary>'
        f'<div class="goal-body">{_render_markdown(text)}</div></details>'
        "</section>")
    return "".join(parts)


_ACTOR_ORDER = ("human", "plane", "plane+human", "worker",
                "review-subagent", "scoper", "helper")
_KNOWN_ACTORS = frozenset(_ACTOR_ORDER)


def _fetch_form(engine: Engine, form_id: str, form_version: int) -> dict | None:
    form = engine.fetchone(
        """SELECT form_id, form_version, schema_version, phases, gates,
                  artifacts, charter_requirements, done_criteria, carve_outs,
                  slot_policy
           FROM forms WHERE form_id = %s AND form_version = %s""",
        (form_id, form_version))
    if form is None:
        return None
    return parse_json_fields(
        form, "phases", "gates", "artifacts", "charter_requirements",
        "done_criteria", "carve_outs", "slot_policy")


def _form_fail_edges(form: dict) -> list[tuple[str, str]]:
    """FAIL/backward edges: form data when the row carries it, else the
    hard-coded plane.transition mirror above."""
    raw = form.get("fail_edges")
    if isinstance(raw, list) and raw:
        return [(str(pair[0]), str(pair[1])) for pair in raw
                if isinstance(pair, (list, tuple)) and len(pair) == 2]
    names = {str(e.get("phase") or "") for e in (form.get("phases") or [])}
    return [(src, dst) for src, dsts in _FAIL_EDGES.items() if src in names
            for dst in dsts if dst in names]


def _sequence_diagram_svg(form: dict) -> str:
    """Swimlane sequence diagram from the form: one lane per actor,
    phases top-to-bottom in form order, solid next edges, dashed red
    FAIL/backward edges. Pure rendering of form data + edge mirror."""
    phases = form.get("phases") or []
    actors = [a for a in _ACTOR_ORDER
              if any((e.get("actor") or "") == a for e in phases)]
    actors += sorted({str(e.get("actor")) for e in phases
                      if e.get("actor") and e.get("actor") not in actors})
    if not phases or not actors:
        return "<p>No phases to diagram.</p>"
    lane_w, row_h, head_h = 198, 58, 38
    width = lane_w * len(actors) + 64
    height = head_h + row_h * len(phases) + 16
    centers = []
    parts = [
        f'<svg class="seq-diagram" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img" '
        f'aria-label="Sequence diagram for {_escape(form.get("form_id"))} '
        f'v{_escape(form.get("form_version"))}">',
        "<defs>"
        '<marker id="seq-arrow" viewBox="0 0 10 10" refX="9" refY="5" '
        'markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
        '<path d="M0,0 L10,5 L0,10 z" fill="#64748B"/></marker>'
        '<marker id="seq-arrow-fail" viewBox="0 0 10 10" refX="9" refY="5" '
        'markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
        '<path d="M0,0 L10,5 L0,10 z" fill="#DC2626"/></marker></defs>',
    ]
    for lane, actor in enumerate(actors):
        x = lane * lane_w
        parts.append(
            f'<rect x="{x}" y="0" width="{lane_w}" height="{height}" '
            f'fill="{"#F8FAFC" if lane % 2 == 0 else "#FFFFFF"}" '
            'stroke="#E2E8F0"/>'
            f'<text x="{x + lane_w / 2}" y="24" text-anchor="middle" '
            f'font-size="14" font-weight="700" fill="#1E293B">'
            f'{_escape(actor)}</text>')
    for index, entry in enumerate(phases):
        lane = actors.index(entry.get("actor")) if entry.get("actor") in actors else 0
        x = lane * lane_w + 15
        y = head_h + index * row_h + 8
        centers.append((x + (lane_w - 30) / 2, y, y + 42))
        gate = entry.get("gate") or ""
        sub = f"{entry.get('actor') or '—'}" + (f" · ⚑ {gate}" if gate else "")
        parts.append(
            f'<rect x="{x}" y="{y}" width="{lane_w - 30}" height="42" rx="8" '
            'fill="#FFFFFF" stroke="#3B82F6" stroke-width="1.5"/>'
            f'<text x="{x + 10}" y="{y + 18}" font-size="13" '
            f'font-weight="700" fill="#1E293B">{index + 1}. '
            f'{_escape(entry.get("phase"))}</text>'
            f'<text x="{x + 10}" y="{y + 34}" font-size="11" '
            f'fill="#64748B">{_escape(sub)}</text>')
    for index in range(len(phases) - 1):
        x1, _, y1 = centers[index]
        x2, y2, _ = centers[index + 1]
        mid = (y1 + y2) / 2
        parts.append(
            f'<path d="M{x1},{y1} L{x1},{mid} L{x2},{mid} L{x2},{y2 - 2}" '
            'fill="none" stroke="#64748B" stroke-width="1.5" '
            'marker-end="url(#seq-arrow)"/>')
    names = [str(e.get("phase") or "") for e in phases]
    for edge_no, (src, dst) in enumerate(_form_fail_edges(form)):
        if src not in names or dst not in names:
            continue
        si, di = names.index(src), names.index(dst)
        x1, y1_top, y1 = centers[si]
        x2, y2, _ = centers[di]
        rail = width - 18 - (edge_no % 4) * 14
        sy, dy = (y1_top + y1) / 2, y2 + 21
        parts.append(
            f'<path d="M{x1 + 100},{sy} L{rail},{sy} L{rail},{dy} '
            f'L{x2 + 102},{dy}" fill="none" stroke="#DC2626" '
            'stroke-width="1.3" stroke-dasharray="5,4" '
            'marker-end="url(#seq-arrow-fail)"/>'
            f'<text x="{rail - 4}" y="{(sy + dy) / 2}" font-size="10" '
            f'fill="#DC2626" text-anchor="end">FAIL</text>')
    parts.append("</svg>")
    legend = ", ".join(f"{src} → {dst}" for src, dst in _form_fail_edges(form))
    return ('<div class="seq-wrap">' + "".join(parts) + "</div>"
            + (f'<p class="supporting">FAIL/backward edges: {_escape(legend)}</p>'
               if legend else ""))


def _instruction_sections(engine: Engine, form: dict, role: str) -> list[tuple[str, str, str]]:
    """The full assembled instruction for this form + role, sectioned and
    annotated. Task state is a placeholder: no task is bound in preview
    (task-form binding is v7.1); at boot the live rows fill it."""
    from workflow_app.assembly import (
        MUST_NOT, READ_TOOLS, ROLE_TOOLS, _effective_config, _format_config,
        _format_form, _format_transition_order, _template, _transition_order,
    )
    try:
        template = _template(engine, role)
    except Exception:  # noqa: BLE001 — preview must render without the row
        template = f"(no agent_roles template row for {role!r} in this DB)"
    try:
        order = [r for r in _transition_order(engine)
                 if isinstance(r, dict) and "from_status" in r]
    except Exception:  # noqa: BLE001
        order = []
    try:
        config = _effective_config(engine, None)
    except Exception:  # noqa: BLE001
        config = []
    return [
        (f"1. Your role — {role} (agent_roles template)", "hardcoded", template),
        (f"2. Task form — {form['form_id']} v{form['form_version']}",
         "assembled", _format_form(form)),
        ("3. Where the task is right now", "assembled",
         "(preview placeholder — no task bound; at boot this section is "
         "filled from the task's live status/phase/claim/verdicts/qa rows)"),
        ("4. Transition table (the pipeline order)", "hardcoded",
         _format_transition_order(order) or "(no transition rows)"),
        ("5. Config (global, then project-level overrides)", "assembled",
         _format_config(config)),
        ("6. What you may call", "hardcoded",
         "\n".join([f"- `{t}`" for t in ROLE_TOOLS.get(role, [])]
                   + ["", "Read tools (every agent):"]
                   + [f"- `{t}`" for t in READ_TOOLS])),
        ("7. What you must not do", "hardcoded",
         "\n".join(f"- {line}" for line in MUST_NOT)),
    ]


def _assembled_instruction_html(engine: Engine, form: dict, role: str) -> str:
    role = role if role in ("plane", "worker", "helper", "scoper") else "plane"
    base = f"/forms?form={_escape(form['form_id'])}&version={form['form_version']}"
    chips = " ".join(
        f'<a class="chip{" chip-on" if r == role else ""}" '
        f'href="{base}&role={r}">{r}</a>'
        for r in ("plane", "worker", "helper", "scoper"))
    sections = _instruction_sections(engine, form, role)
    total = sum(len(body) for _, _, body in sections)
    rendered = "".join(
        f'<div class="instr-section"><h3>{_escape(title)} {_src(kind)} '
        f'<span class="supporting">{len(body):,} chars</span></h3>'
        f"<pre>{_escape(body)}</pre></div>"
        for title, kind, body in sections)
    return (
        f'<section class="panel" id="instruction"><h2>Full assembled instruction — '
        f'{_escape(role)} on {_escape(form["form_id"])} '
        f'v{form["form_version"]} <span class="supporting">{total:,} chars '
        f'total</span></h2><div class="toolbar">'
        f'<span class="toolbar-label">Role</span>{chips}</div>'
        '<p class="supporting">Exactly what assembly composes at boot for '
        'this form version, section by section. Task state is a '
        'placeholder — preview binds no task.</p>'
        f"{rendered}</section>")


def _validate_edited_form(original: dict, edited: Any) -> list[str]:
    errors: list[str] = []
    if not isinstance(edited, dict):
        return ["edited form must be a JSON object"]
    if edited.get("form_id") != original.get("form_id"):
        errors.append(
            f"form_id must stay {original.get('form_id')!r} "
            "(a new form id is a new form, not a version)")
    version = edited.get("form_version")
    if not isinstance(version, int) or version <= int(original["form_version"]):
        errors.append(
            f"form_version must be an integer > {original['form_version']} "
            "(versions are immutable; edits publish a new version)")
    if not isinstance(edited.get("schema_version", 1), int):
        errors.append("schema_version must be an integer")
    phases = edited.get("phases")
    if not isinstance(phases, list) or not phases:
        errors.append("phases must be a non-empty list")
        phases = []
    step_ids, phase_names = [], []
    for i, entry in enumerate(phases):
        if not isinstance(entry, dict):
            errors.append(f"phases[{i}] must be an object")
            continue
        for key in ("phase", "actor", "step_id"):
            if not entry.get(key):
                errors.append(f"phases[{i}] missing {key}")
        if entry.get("actor") and not all(
                part in _KNOWN_ACTORS
                for part in str(entry["actor"]).split("+")):
            errors.append(
                f"phases[{i}] actor {entry['actor']!r} not in "
                f"{sorted(_KNOWN_ACTORS)} (composites join with '+')")
        step_ids.append(entry.get("step_id"))
        phase_names.append(entry.get("phase"))
    if len(set(step_ids)) != len(step_ids):
        errors.append("step_id values must be unique")
    gates = edited.get("gates") or []
    gate_names = [g.get("gate") for g in gates if isinstance(g, dict)]
    if len(set(gate_names)) != len(gate_names):
        errors.append("gate names must be unique")
    for i, entry in enumerate(phases):
        if isinstance(entry, dict) and entry.get("gate") \
                and entry["gate"] not in gate_names:
            errors.append(
                f"phases[{i}] gate {entry['gate']!r} not declared in gates")
    for art in edited.get("artifacts") or []:
        if isinstance(art, dict) and art.get("phase") \
                and art["phase"] not in phase_names:
            errors.append(
                f"artifact {art.get('name')!r} phase {art['phase']!r} "
                "not in phases")
    for key, kind in (("charter_requirements", list), ("carve_outs", list),
                      ("done_criteria", dict), ("slot_policy", dict)):
        if key in edited and not isinstance(edited[key], kind):
            errors.append(f"{key} must be a {kind.__name__}")
    return errors


def _form_diff_lines(original: dict, edited: dict) -> list[tuple[str, str]]:
    lines: list[tuple[str, str]] = [
        ("chg", f"version {original['form_version']} → {edited.get('form_version')}")]
    old = {e.get("step_id"): e for e in (original.get("phases") or [])}
    new = {e.get("step_id"): e for e in (edited.get("phases") or [])
           if isinstance(e, dict)}
    for step_id in new:
        if step_id not in old:
            lines.append(("add", f"+ phase {new[step_id].get('phase')} ({step_id})"))
    for step_id in old:
        if step_id not in new:
            lines.append(("del", f"− phase {old[step_id].get('phase')} ({step_id})"))
    for step_id in old.keys() & new.keys():
        changed = [k for k in set(old[step_id]) | set(new[step_id])
                   if old[step_id].get(k) != new[step_id].get(k)]
        if changed:
            lines.append(("chg", f"~ {new[step_id].get('phase')} ({step_id}): "
                                 + ", ".join(sorted(changed))))
    old_order = [e.get("step_id") for e in (original.get("phases") or [])]
    new_order = [e.get("step_id") for e in (edited.get("phases") or [])
                 if isinstance(e, dict)]
    if [s for s in old_order if s in new] != [s for s in new_order if s in old]:
        lines.append(("chg", "~ phase order changed"))
    for key in ("gates", "artifacts", "charter_requirements",
                "done_criteria", "carve_outs", "slot_policy", "fail_edges"):
        if original.get(key) != edited.get(key):
            lines.append(("chg", f"~ {key} changed"))
    return lines


def _sql_literal(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return "'" + text.replace("'", "''") + "'"


def _migration_export_sql(original: dict, edited: dict, direction: str = "up") -> str:
    """Migration-file text for the edited form. Export only — applying it
    is a separate, human-reviewed step; nothing here writes the DB, binds
    a task, or remaps running tasks (that is v7.1)."""
    fid, version = edited["form_id"], edited["form_version"]
    if direction == "down":
        return (
            f"-- Down: remove {fid} v{version} (exported from board form preview).\n"
            "-- Refuse-by-hand if any task already records this version.\n"
            f"DELETE FROM forms WHERE form_id = {_sql_literal(fid)} "
            f"AND form_version = {int(version)};\n")
    cols = ("phases", "gates", "artifacts", "charter_requirements",
            "done_criteria", "carve_outs", "slot_policy")
    values = ",\n       ".join(_sql_literal(edited.get(c)) for c in cols)
    return (
        f"-- XXXX_{fid}_v{version}.up.sql — assign the next migration number.\n"
        f"-- {fid} v{original['form_version']} -> v{version}, exported from the\n"
        "-- board form preview (editing preview, migration export only).\n"
        "-- Existing tasks keep their recorded form version; no task binding\n"
        "-- or remap here (v7.1). Review before applying.\n"
        "INSERT INTO forms (form_id, form_version, schema_version, phases, gates,\n"
        "                   artifacts, charter_requirements, done_criteria,\n"
        "                   carve_outs, slot_policy,\n"
        "                   created_at, created_by, updated_at, updated_by)\n"
        f"VALUES ({_sql_literal(fid)}, {int(version)}, "
        f"{int(edited.get('schema_version', 1))},\n"
        f"       {values},\n"
        "       extract(epoch FROM now())::bigint, 'system',\n"
        "       extract(epoch FROM now())::bigint, 'system')\n"
        "ON CONFLICT (form_id, form_version) DO NOTHING;\n")


def _editing_preview_html(form: dict) -> str:
    editable = {k: form.get(k) for k in (
        "form_id", "form_version", "schema_version", "phases", "gates",
        "artifacts", "charter_requirements", "done_criteria", "carve_outs",
        "slot_policy")}
    editable["form_version"] = int(form["form_version"]) + 1
    if form.get("fail_edges"):
        editable["fail_edges"] = form["fail_edges"]
    text = json.dumps(editable, indent=1, ensure_ascii=False)
    return (
        '<section class="panel" id="editing"><h2>Editing preview — migration export only</h2>'
        '<p class="supporting">Edit the JSON, preview the diff and diagram, '
        'then export a migration file. Nothing is created at runtime and '
        'no task is bound or switched — applying the migration is a '
        'separate reviewed step, and task-form binding/revert is v7.1. '
        'Seeded forms are the quick-start templates: clone a shape by '
        'editing from the closest seed.</p>'
        '<form method="post" action="/forms/preview">'
        f'<input type="hidden" name="form_id" value="{_escape(form["form_id"])}">'
        f'<input type="hidden" name="version" value="{form["form_version"]}">'
        f'<textarea class="form-json" name="edited" spellcheck="false">'
        f'{_escape(text)}</textarea>'
        '<p><input type="submit" value="Preview edit"></p></form></section>')


def _form_edit_preview_html(engine: Engine, form_id: str, version: str,
                            edited_text: str) -> tuple[int, str]:
    try:
        original = _fetch_form(engine, form_id, int(version))
    except (TypeError, ValueError):
        original = None
    if original is None:
        return 404, "<p>No such form version.</p>"
    try:
        edited = json.loads(edited_text)
    except json.JSONDecodeError as exc:
        return 400, (f"<p>Edited form is not valid JSON: {_escape(exc)}</p>"
                     f'<p><a href="/forms?form={_escape(form_id)}'
                     f'&version={_escape(version)}">Back to form</a></p>')
    errors = _validate_edited_form(original, edited)
    diff = "".join(
        f'<li class="diff-{kind}">{_escape(line)}</li>'
        for kind, line in _form_diff_lines(original, edited))
    parts = [
        f'<p class="supporting">Editing preview only — nothing was written. '
        f'Export produces a migration file for human review.</p>',
        f'<section class="panel"><h2>{_escape(form_id)} '
        f'v{original["form_version"]} → v{_escape(edited.get("form_version"))} '
        f'diff</h2><ul>{diff}</ul>']
    if errors:
        parts.append('<div class="warning"><strong>Not exportable:</strong><ul>'
                     + "".join(f"<li>{_escape(e)}</li>" for e in errors)
                     + "</ul></div>")
    parts.append("</section>")
    if isinstance(edited, dict) and edited.get("phases"):
        parts.append(
            '<section class="panel"><h2>Edited sequence diagram</h2>'
            + _sequence_diagram_svg(edited) + "</section>")
    if not errors:
        parts.append(
            '<section class="panel"><h2>Migration export</h2>'
            '<form method="post" action="/forms/export">'
            f'<input type="hidden" name="form_id" value="{_escape(form_id)}">'
            f'<input type="hidden" name="version" value="{_escape(version)}">'
            '<textarea class="form-json" name="edited" spellcheck="false">'
            f'{_escape(edited_text)}</textarea>'
            '<p><button type="submit" name="direction" value="up">'
            'Export up migration (.sql)</button> '
            '<button type="submit" name="direction" value="down">'
            'Export down migration (.sql)</button></p></form></section>')
    parts.append(f'<p><a href="/forms?form={_escape(form_id)}'
                 f'&version={_escape(version)}">Back to form</a></p>')
    return (400 if errors else 200), "".join(parts)


def _forms_html(engine: Engine, query: dict[str, list[str]]) -> str:
    """Form management preview (read-only): the form's shape from the DB
    row, with every block annotated assembled (form/DB data filled into
    the instruction at boot) vs hard-coded (template/code discipline).
    Forms change by migration only — there is no edit form here."""
    rows = engine.fetchall(
        "SELECT form_id, form_version FROM forms ORDER BY form_id, form_version")
    if not rows:
        return "<p>No forms registered.</p>"
    wanted_id = (query.get("form") or ["feature"])[0]
    versions = [r for r in rows if r["form_id"] == wanted_id] or rows
    wanted_version = (query.get("version") or [""])[0]
    chosen = next(
        (r for r in versions if str(r["form_version"]) == wanted_version),
        versions[-1])
    form = engine.fetchone(
        """SELECT form_id, form_version, schema_version, phases, gates,
                  artifacts, charter_requirements, done_criteria, carve_outs,
                  slot_policy
           FROM forms WHERE form_id = %s AND form_version = %s""",
        (chosen["form_id"], chosen["form_version"]))
    form = parse_json_fields(
        form, "phases", "gates", "artifacts", "charter_requirements",
        "done_criteria", "carve_outs", "slot_policy")
    chips = "".join(
        f'<a class="chip{" chip-on" if r is chosen or (r["form_id"] == chosen["form_id"] and r["form_version"] == chosen["form_version"]) else ""}" '
        f'href="/forms?form={_escape(r["form_id"])}&version={r["form_version"]}">'
        f'{_escape(r["form_id"])} v{r["form_version"]}</a> '
        for r in rows)
    phases = form.get("phases") or []
    names = [str(e.get("phase") or "") for e in phases]
    shape_rows = []
    for index, entry in enumerate(phases):
        phase = names[index]
        nxt = names[index + 1] if index + 1 < len(names) else "—"
        fails = ", ".join(
            f"{phase} → {target}" for target in _FAIL_EDGES.get(phase, [])
            if target in names) or "—"
        shape_rows.append(
            "<tr>"
            f"<td>{_escape(entry.get('step_id') or index + 1)}</td>"
            f"<td><strong>{_escape(phase)}</strong></td>"
            f"<td>{_escape(entry.get('actor') or '—')}</td>"
            f"<td>{_status_pill(entry.get('status'))}</td>"
            f"<td>{_escape(entry.get('gate') or '—')}</td>"
            f"<td>{_escape(', '.join(entry.get('artifacts') or []) or '—')}</td>"
            f"<td>{_escape(phase)} → {_escape(nxt)}</td>"
            f"<td>{_escape(fails)}</td>"
            f"<td>{_escape(entry.get('task') or '')}</td></tr>")
    gate_rows = "".join(
        "<tr>"
        f"<td><strong>{_escape(g.get('gate'))}</strong></td>"
        f"<td>{_escape(g.get('type') or '—')}</td>"
        f"<td>{_escape(', '.join(g.get('verdicts') or []) or '—')}</td>"
        f"<td>{_escape(g.get('condition') or '')}</td></tr>"
        for g in (form.get("gates") or []))
    artifact_rows = "".join(
        "<tr>"
        f"<td><strong>{_escape(a.get('name'))}</strong></td>"
        f"<td>{_escape(a.get('phase') or '—')}</td>"
        f"<td>{_escape(a.get('kind') or '—')}</td>"
        f"<td>{'required' if a.get('required') else 'optional'}</td></tr>"
        for a in (form.get("artifacts") or []))
    charter = "".join(
        f"<li>{_escape(item)}</li>"
        for item in (form.get("charter_requirements") or []))
    done = form.get("done_criteria") or {}
    done_html = "".join(
        f"<li><strong>{_escape(key)}:</strong> {_escape(value)}</li>"
        for key, value in done.items()) if isinstance(done, dict) else ""
    carve = "".join(
        f"<li>{_escape(item)}</li>" for item in (form.get("carve_outs") or []))
    return f"""
<p class="supporting">Read-only preview. Forms change by migration only;
a granted task keeps its recorded form version. {_src('assembled')} =
filled from form/DB data when the instruction is assembled at boot.
{_src('hardcoded')} = fixed template or code discipline, same for every form.</p>
<div class="toolbar"><span class="toolbar-label">Form</span>{chips}</div>
<section class="panel"><h2>{_escape(form['form_id'])} v{form['form_version']}
<span class="supporting">schema v{_escape(form.get('schema_version'))}</span> {_src('assembled')}</h2>
<table class="grid"><thead><tr><th>Step</th><th>Phase</th><th>Actor</th>
<th>Status</th><th>Gate</th><th>Artifacts</th><th>Next edge</th>
<th>FAIL / backward edges {_src('hardcoded')}</th><th>Task</th></tr></thead>
<tbody>{''.join(shape_rows)}</tbody></table>
<p class="supporting">Phase order, actor, status, gate and artifacts come
from this form row {_src('assembled')}. The next edge is the following
phase in the row; FAIL/backward edges are hard-coded in
<code>plane.transition</code> {_src('hardcoded')}, evidence-mandatory —
they are not form data yet.</p></section>
<section class="panel"><h2>Gates {_src('assembled')}</h2>
<table class="grid"><thead><tr><th>Gate</th><th>Type</th><th>Verdicts</th>
<th>Condition</th></tr></thead><tbody>{gate_rows}</tbody></table></section>
<section class="panel"><h2>Artifacts {_src('assembled')}</h2>
<table class="grid"><thead><tr><th>Name</th><th>Phase</th><th>Kind</th>
<th>Required</th></tr></thead><tbody>{artifact_rows}</tbody></table></section>
<section class="panel"><h2>Charter requirements {_src('assembled')}</h2>
<ul>{charter or '<li>—</li>'}</ul>
<h2>Done criteria {_src('assembled')}</h2><ul>{done_html or '<li>—</li>'}</ul>
<h2>Carve-outs {_src('assembled')}</h2><ul>{carve or '<li>—</li>'}</ul></section>
<section class="panel"><h2>Instruction assembly — where each part comes from</h2>
<table class="grid"><thead><tr><th>Part</th><th>Source</th><th>Origin</th></tr></thead>
<tbody>
<tr><td>Role discipline (wake/tick, guard, blocked-surface, shutdown)</td>
<td>{_src('hardcoded')}</td><td>agent_roles template, same every boot</td></tr>
<tr><td>Phase table: actor / gate / artifacts / task text above</td>
<td>{_src('assembled')}</td><td>this form row, recorded version per task</td></tr>
<tr><td>Tool list per role</td><td>{_src('hardcoded')}</td>
<td>assembly.ROLE_TOOLS / READ_TOOLS in code</td></tr>
<tr><td>Transition order + FAIL edges</td><td>{_src('hardcoded')}</td>
<td>transitions table + plane.transition edge set</td></tr>
<tr><td>Config values</td><td>{_src('assembled')}</td>
<td>config table, global then project override</td></tr>
<tr><td>Task state (status, phase, claim, verdicts, slots)</td>
<td>{_src('assembled')}</td><td>live DB rows at boot / via tools after</td></tr>
<tr><td>Cancel override, severity auto-verdict, inline artifacts</td>
<td>{_src('hardcoded')}</td><td>code + template discipline, all forms</td></tr>
</tbody></table></section>
""" + (
        '<section class="panel" id="sequence"><h2>Sequence diagram '
        + _src('assembled') + '</h2>'
        '<p class="supporting">Actor swimlanes, phases in form order, '
        'solid = next edge, dashed red = FAIL/backward edge '
        '(evidence-mandatory).</p>'
        + _sequence_diagram_svg(form) + "</section>"
        + _assembled_instruction_html(
            engine, form, (query.get("role") or ["plane"])[0])
        + _editing_preview_html(form))


def _pending_gates_html(engine: Engine) -> str:
    """The gates inbox: HELD decisions with their context, and a release action."""
    gates = pending_gates(engine)
    if not gates:
        return "<p>No gates waiting for a human decision.</p>"
    parts = ["<table><tr><th>Decision</th><th>Task</th><th>Gate</th>"
             "<th>Verdict</th><th>By</th><th>Expires</th><th>Action</th></tr>"]
    for row in gates:
        parts.append(
            f"<tr><td>#{row['decision_id']}</td>"
            f"<td><a href=\"/tasks/{_escape(row['task_id'])}\">{_escape(row['task_id'])}</a></td>"
            f"<td>{_escape(row['gate'])}</td><td>{_escape(row['verdict'])}</td>"
            f"<td>{_escape(row['decided_by'] or '')}</td>"
            f"<td>{_escape(row['expires_at'] or '')}</td>"
            f"<td><form method=\"post\" action=\"/decisions/{row['decision_id']}/release\">"
            "<input type=\"submit\" value=\"Release\"></form></td></tr>"
        )
    parts.append("</table>")
    return "\n".join(parts)


def _status_strip_html(engine: Engine) -> str:
    """Top status strip (Stitch baseline): the five-second check —
    plane online, living workers, pending gates, needs review."""
    workers = len(_living_workers(engine))
    row = engine.fetchone(
        "SELECT config_value FROM config WHERE scope = 'global' "
        "AND config_key = 'ladder.stale_after'")
    try:
        stale_after = int(row["config_value"]) if row is not None else 30
    except (TypeError, ValueError):
        stale_after = 30
    plane_rows = engine.fetchall(
        """SELECT a.agent_id, a.pid, a.harness, a.node_id,
                  a.last_heartbeat,
                  (SELECT MAX(w.created_at) FROM worklog w
                   WHERE w.agent_id = a.agent_id) AS last_worklog
           FROM agents a WHERE a.role = 'plane'""",
    )
    now = now_epoch()
    plane_online = any(
        agent_live(
            row, now=now, stale_after=stale_after,
            worklog_at=row.get("last_worklog"),
        )
        for row in plane_rows
    )
    gates = engine.fetchone(
        "SELECT COUNT(*) AS n FROM decisions WHERE status = 'HELD'")
    review = engine.fetchone(
        "SELECT COUNT(*) AS n FROM tasks WHERE status IN "
        "('IN_REVIEW', 'WAITING_FOR_REVIEW')")
    gate_n = gates["n"] if gates else 0
    review_n = review["n"] if review else 0
    return (
        '<div class="status-strip">'
        f'<span class="strip-item"><span class="dot '
        f'{"dot-online" if plane_online else "dot-offline"}"></span>'
        f'Plane {"online" if plane_online else "offline"}</span>'
        f'<span class="strip-item">Living workers: '
        f'<span class="strip-value">{workers}</span></span>'
        f'<span class="strip-item">Pending gates: '
        f'<span class="strip-value{" strip-warn" if gate_n else ""}">'
        f'{gate_n}</span></span>'
        f'<span class="strip-item">Needs review: '
        f'<span class="strip-value{" strip-warn" if review_n else ""}">'
        f'{review_n}</span></span>'
        "</div>"
    )


def _ledger_html(engine: Engine, query: dict[str, list[str]]) -> str:
    """Decisiveness ledger (v7.0.5): self-resolved + escalated slots,
    filterable by task and resolver. Review by exception."""
    from workflow_app.decisiveness import ledger_rows

    task_filter = (query.get("ledger_task") or [""])[0] or None
    resolver_filter = (query.get("ledger_resolver") or [""])[0] or None
    try:
        rows = ledger_rows(engine, task_filter, resolver_filter, limit=50)
    except Exception:  # noqa: BLE001 — pre-0022 DB: no ledger yet
        rows = []
    counts = {"adopted": 0, "escalated": 0, "overridden": 0}
    for row in rows:
        if row.get("status") in counts:
            counts[row["status"]] += 1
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
    if not rows:
        parts.append("<p>No slot resolutions recorded yet.</p>")
        return "\n".join(parts)
    parts.append(
        '<table class="grid"><tr><th>Slot</th><th>Task</th><th>Summary</th>'
        "<th>Resolution</th><th>Resolved by</th><th>Evidence</th>"
        "<th>Confidence</th><th>Status</th></tr>")
    for row in rows:
        parts.append(
            f"<tr><td><code>{_escape(row['slot_type'])}{_escape(row['slot_ref'])}</code></td>"
            f'<td><a href="/tasks/{_escape(row["task_id"])}">'
            f"{_escape(row['task_id'])}</a></td>"
            f"<td>{_trunc(row.get('summary') or '')}</td>"
            f"<td>{_trunc(row.get('resolution') or '')}</td>"
            f"<td>{_escape(row.get('resolved_by') or '')}</td>"
            f"<td>{_trunc(row.get('evidence') or '')}</td>"
            f"<td>{_escape(row.get('confidence') or '')}</td>"
            f"<td>{_escape(row.get('status') or '')}</td></tr>")
    parts.append("</table>")
    return "\n".join(parts)


def _control_summary_html(engine: Engine) -> str:
    """Control-plane summary as structured definition lists (Stitch
    baseline; compose_summary data, the app does not judge)."""
    from workflow_app.summary import compose_summary

    entries = [e for e in compose_summary(engine)
               if e["status"] not in ("DELIVERED", "CANCEL")][:10]
    if not entries:
        return "<p>No open tasks.</p>"
    parts = ['<p class="supporting">The app composes this from the DB; '
             "it does not judge. Judge from the summary; if you cannot, "
             "tell the plane to do it.</p>"]
    for entry in entries:
        blocker = entry.get("blocker")
        blocker_text = (f"{blocker['text']} ({blocker['ref']})"
                        if blocker else "none recorded")
        parts.append(
            '<div class="summary-entry">'
            f'<a href="{_escape(entry["report_link"])}">'
            f"<code>{_escape(entry['task_id'])}</code></a> "
            + _status_pill(entry["status"])
            + f' <span class="supporting">/ {_escape(entry["phase"])}</span>'
            '<dl class="summary-dl">'
            f"<div><dt>Purpose</dt><dd>{_trunc(entry.get('purpose') or '')}</dd></div>"
            f"<div><dt>Blocker / risk</dt><dd>{_trunc(blocker_text)}</dd></div>"
            f"<div><dt>Next action</dt><dd>{_trunc(entry.get('next_action') or '')}</dd></div>"
            f"<div><dt>Acceptance</dt><dd>{_trunc(entry.get('acceptance_outcome') or '')}</dd></div>"
            "</dl></div>")
    return "\n".join(parts)


def _node_pause_html(engine: Engine, node_id: str | None) -> str:
    """Node pause (v7.0.5 fix): pause everything on this node cleanly —
    prepare for update / machine shutdown. Per-agent working / held /
    stale; clean = paused with nobody still working."""
    from workflow_app.pause import pause_status

    if not node_id:
        return ("<p>No node_id on this node — run "
                "<code>workflow-app install</code> first.</p>")
    try:
        status = pause_status(engine, node_id)
    except Exception as exc:  # noqa: BLE001 — pre-0024 DB: no pause yet
        return f"<p>Node pause unavailable: {_escape(exc)}</p>"
    counts = status["counts"]
    if status["paused"]:
        head = (f'<p><strong>Node paused</strong> since '
                f'{_escape(status["paused_at"])} by '
                f'{_escape(status["paused_by"])}. '
                f'{counts["working"]} working · {counts["held"]} held · '
                f'{counts["stale"]} stale'
                + (" — <strong>clean: safe to update / shut down</strong>."
                   if status["clean"] else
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
    if not status["agents"]:
        return head + "<p>No agents registered on this node.</p>"
    rows = "".join(
        f"<tr><td>{_escape(agent['state'])}</td>"
        f"<td>{_escape(agent['role'] or '')}</td>"
        f"<td><code>{_escape(agent['agent_id'])}</code></td>"
        f"<td>{_escape(agent['task_id'] or '')}</td>"
        f"<td>{_escape(agent['last_heartbeat'] or '')}</td>"
        f"<td>{_escape(agent['held_at'] or '')}</td></tr>"
        for agent in status["agents"])
    return (head + '<table class="grid"><tr><th>State</th><th>Role</th>'
            "<th>Agent</th><th>Task</th><th>Last heartbeat</th>"
            f"<th>Held at</th></tr>{rows}</table>")


def _pending_inbox_html(engine: Engine) -> str:
    """Pending inbox (migration 0039): pre-task items awaiting one
    decision — promote (creates the intake task), hold, dismiss, or
    duplicate of another item. Minimal: add form + one decide form
    per open item; the decision logic is pending.decide_pending."""
    from workflow_app.pending import list_pending

    add_form = (
        '<form method="post" action="/pending">'
        '<label>New item <input type="text" name="body" size="60"></label> '
        '<label>Project <input type="text" name="project_id" size="16"></label> '
        '<input type="submit" value="Add to pending"></form>'
    )
    try:
        items = list_pending(engine)
    except Exception as exc:  # noqa: BLE001 — pre-0039 DB: no pending area yet
        return add_form + f"<p>Pending inbox unavailable: {_escape(exc)}</p>"
    if not items:
        return add_form + "<p>No pending items.</p>"
    parts = [add_form,
             '<table class="grid"><tr><th>#</th><th>State</th><th>Source</th>'
             "<th>Author</th><th>Project</th><th>Item</th><th>Added</th>"
             "<th>Decide</th></tr>"]
    for item in items:
        pid = item["pending_id"]
        parts.append(
            f"<tr><td>#{pid}</td><td>{_escape(item['state'])}</td>"
            f"<td>{_escape(item.get('source') or '')}</td>"
            f"<td>{_escape(item.get('author') or '')}</td>"
            f"<td>{_escape(item.get('project_id') or '')}</td>"
            f"<td>{_trunc(item.get('body') or '')}</td>"
            f"<td>{_escape(item.get('created_at') or '')}</td>"
            f'<td><form method="post" action="/pending/{pid}/decide">'
            '<select name="decision">'
            '<option value="promote">promote</option>'
            '<option value="hold">hold</option>'
            '<option value="dismiss">dismiss</option>'
            '<option value="duplicate">duplicate of</option></select> '
            f'<input type="text" name="project_id" size="12" '
            f'value="{_escape(item.get("project_id") or "")}" '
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
    return "\n".join([
        _status_strip_html(engine),
        '<h2 id="node-pause">Node pause</h2>',
        _node_pause_html(engine, node_id),
        '<h2 id="tasks">Tasks</h2>',
        _task_list_html(engine, query),
        '<h2 id="gates">Pending gates</h2>',
        _pending_gates_html(engine),
        '<h2 id="pending">Pending inbox</h2>',
        _pending_inbox_html(engine),
        '<div id="summary">',
        _summary_html(engine, query),
        "</div>",
        '<h2 id="ledger">Decisiveness ledger</h2>',
        _ledger_html(engine, query),
        '<h2 id="control-summary">Control-plane summary</h2>',
        _control_summary_html(engine),
        '<h2 id="status">Status</h2>',
        _status_html(engine),
    ])


def _projects_list_html(engine: Engine, node_id: str | None = None) -> str:
    """Registered projects with per-project metrics (design §5.5): task
    counts by status, pending gates, last task activity, repo path +
    harness on this node, workflow version, guard/hook install status.
    No location on this node = not-on-this-node; metrics still show."""
    from workflow_app.bootstrap import guard_hook_installed

    projects = engine.fetchall(
        """SELECT p.project_id, p.name, p.workflow_version,
                  pl.repo, pl.harness
           FROM projects p
           LEFT JOIN project_locations pl
             ON pl.project_id = p.project_id AND pl.node_id = %s
           ORDER BY p.project_id""",
        (node_id,),
    )
    if not projects:
        return ("<h2>Registered projects</h2>"
                "<p>No projects registered yet.</p>")
    rows = []
    for project in projects:
        pid = project["project_id"]
        counts = {
            row["status"]: row["n"]
            for row in engine.fetchall(
                "SELECT status, COUNT(*) AS n FROM tasks WHERE project_id = %s "
                "GROUP BY status", (pid,))
        }
        counts_text = ", ".join(
            f"{status}: {counts[status]}" for status in ALL_STATUSES if status in counts
        ) or "no tasks"
        pending = engine.fetchone(
            """SELECT COUNT(*) AS n FROM decisions d
               JOIN tasks t ON t.task_id = d.task_id
               WHERE t.project_id = %s AND d.status = 'HELD'""", (pid,))
        last = engine.fetchone(
            "SELECT MAX(last_action_at) AS last_action FROM tasks WHERE project_id = %s",
            (pid,))
        repo, harness = project.get("repo"), project.get("harness")
        if not repo:
            location_text = "not on this node"
            guard_text = "not on this node"
        else:
            location_text = f"<code>{_trunc(repo)}</code> ({_escape(harness or '')})"
            guard_text = ("installed" if harness and guard_hook_installed(harness, repo)
                          else "not installed")
        rows.append(
            f"<tr><td>{_escape(pid)}</td><td>{_escape(project.get('name') or '')}</td>"
            f"<td>{_trunc(counts_text)}</td><td>{pending['n'] if pending else 0}</td>"
            f"<td>{_escape(epoch_to_iso(last['last_action']) or '—') if last else '—'}</td>"
            f"<td>{location_text}</td>"
            f"<td>{_escape(project.get('workflow_version') or '—')}</td>"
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
    from workflow_app.bootstrap import harness_detected, mcp_registration_entry

    labels = {"claude": "Claude Code", "codex": "Codex"}
    config_ref = {"claude": "~/.claude.json mcpServers.workflow",
                  "codex": "~/.codex/config.toml mcp_servers.workflow"}
    rows = []
    for harness in ("claude", "codex"):
        detected = harness_detected(harness)
        entry = mcp_registration_entry(harness)
        entry_html = (
            f"<pre>{_escape(json.dumps(entry, indent=2))}</pre>"
            if entry is not None else "—"
        )
        rows.append(
            f"<tr><td>{labels[harness]}</td>"
            f"<td>{'detected' if detected else 'not detected'}</td>"
            f"<td>{'registered' if entry is not None else 'not registered'}</td>"
            f"<td><code>{config_ref[harness]}</code>{entry_html}</td></tr>"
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
    projects = engine.fetchall(
        """SELECT p.project_id, p.name, pl.repo FROM projects p
           LEFT JOIN project_locations pl
             ON pl.project_id = p.project_id AND pl.node_id = %s
           ORDER BY p.project_id""",
        (node_id,),
    )
    if not projects:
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
        f"<option value=\"{_escape(row['project_id'])}\">{_escape(row['project_id'])} — "
        f"{_escape(row.get('name') or '')} ({_escape(row.get('repo') or 'no repo dir')})</option>"
        for row in projects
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
    from workflow_app.roles import list_helper_bindings

    bindings = list_helper_bindings(engine)
    if bindings:
        rows = []
        for row in bindings:
            rows.append(
                f"<tr><td>{_escape(row.get('pid'))}</td>"
                f"<td>{_escape(row.get('harness') or '')}</td>"
                f"<td>{_escape(row.get('project_id') or '')}</td>"
                f"<td>{_escape(row.get('bound_by') or '—')}</td>"
                f"<td>{'live' if row.get('live') else 'dead'}</td>"
                "<td><form method=\"post\" action=\"/helper/unbind\">"
                f"<input type=\"hidden\" name=\"pid\" value=\"{_escape(row.get('pid'))}\">"
                f"<input type=\"hidden\" name=\"harness\" value=\"{_escape(row.get('harness') or '')}\">"
                "<input type=\"submit\" value=\"Unbind\"></form></td></tr>"
            )
        table = (
            "<table><tr><th>Pid</th><th>Harness</th><th>Project</th>"
            "<th>Bound by</th><th>Process</th><th></th></tr>"
            + "".join(rows) + "</table>"
        )
    else:
        table = "<p>No helper bindings.</p>"
    projects = engine.fetchall(
        "SELECT project_id, name FROM projects ORDER BY project_id", ()
    )
    options = "".join(
        f"<option value=\"{_escape(row['project_id'])}\">{_escape(row['project_id'])} — "
        f"{_escape(row.get('name') or '')}</option>"
        for row in projects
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
    from workflow_app.mcp_server import _parse_version

    node_id = _this_node_id(config)
    row = engine.fetchone(
        "SELECT meta_value FROM app_meta WHERE meta_key = 'app_version'"
    )
    db_version = row["meta_value"] if row is not None else None
    node_row = (
        engine.fetchone(
            "SELECT app_version FROM nodes WHERE node_id = %s", (node_id,)
        ) if node_id is not None else None
    )
    node_version = config.app_version
    if db_version is None:
        banner = (
            "<p>The DB records no app_version yet — no update has run, "
            "so there is nothing to be behind.</p>"
        )
    elif _parse_version(node_version) < _parse_version(db_version):
        banner = (
            "<p class=\"version-bad\"><strong>Version mismatch:</strong> this node "
            f"runs {_escape(node_version)} but the DB records "
            f"{_escape(db_version)}. The MCP server refuses to serve until "
            "the app is updated to the DB version.</p>"
        )
    elif _parse_version(node_version) > _parse_version(db_version):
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
        ("Harness", _escape(config.harness)),
        ("This node's app version", f"<code>{_escape(node_version)}</code>"),
        ("DB app_version (app_meta)", f"<code>{_escape(db_version)}</code>" if db_version else "not recorded"),
        ("Version recorded for this node (nodes)",
         f"<code>{_escape(node_row['app_version'])}</code>" if node_row is not None and node_row.get("app_version") else "—"),
        ("Board", f"<code>{_escape(config.board_host)}:{config.board_port}</code> (127.0.0.1 only)"),
        ("Run dir", f"<code>{_escape(config.run_dir)}</code>"),
    ]
    rows = "".join(
        f"<tr><th>{label}</th><td>{value}</td></tr>" for label, value in facts
    )
    return banner + f"<table>{rows}</table>"


def _setting_html(engine: Engine, config: Config, tab: str = "general") -> str:
    """The Setting menu, two tabs: General info (this node, versions)
    and Register MCP server (the global MCP registration form)."""
    def _tab(href: str, label: str, key: str) -> str:
        cls = ' class="active"' if key == tab else ""
        return f'<a href="{href}"{cls}>{label}</a>'
    tabs = (
        '<nav class="tabs">'
        + _tab("/settings?tab=general", "General info", "general")
        + _tab("/settings?tab=mcp", "Register MCP server", "mcp")
        + "</nav>"
    )
    if tab == "mcp":
        return tabs + _mcp_panel()
    return tabs + _general_info_html(engine, config)


SUMMARY_RANGES = (("all", None), ("7", 7), ("14", 14), ("30", 30))


def _summary_range(query: dict[str, list[str]]) -> tuple[str, int | None]:
    raw = (query.get("range") or ["all"])[0]
    for label, days in SUMMARY_RANGES:
        if raw == label:
            return label, days
    return "all", None


def _fmt_tokens(value: int) -> str:
    if value >= 1_000_000:
        return f"{value / 1_000_000:.1f}M"
    if value >= 1_000:
        return f"{value / 1_000:.1f}k"
    return str(value)


def _token_rows(engine: Engine, since_epoch: int | None) -> list[dict[str, Any]]:
    """Per-day token aggregates; empty when token_usage is not migrated yet."""
    exists = engine.fetchone(
        "SELECT 1 AS ok FROM information_schema.tables "
        "WHERE table_name = 'token_usage'")
    if exists is None:
        return []
    where = "WHERE day_epoch >= %s" if since_epoch is not None else ""
    params = [since_epoch] if since_epoch is not None else []
    return engine.fetchall(
        f"""SELECT day_epoch, SUM(calls) AS calls, SUM(fresh) AS fresh,
                   SUM(cache_read) AS cache_read,
                   SUM(cache_creation) AS cache_creation,
                   SUM(output_tokens) AS output_tokens
            FROM token_usage {where}
            GROUP BY day_epoch ORDER BY day_epoch""", params)


def _token_category_rows(engine: Engine, since_epoch: int | None) -> list[dict[str, Any]]:
    """Per-category (workflow/classifier) token aggregates."""
    exists = engine.fetchone(
        "SELECT 1 AS ok FROM information_schema.columns "
        "WHERE table_name = 'token_usage' AND column_name = 'category'")
    if exists is None:
        return []
    where = "WHERE day_epoch >= %s" if since_epoch is not None else ""
    params = [since_epoch] if since_epoch is not None else []
    return engine.fetchall(
        f"""SELECT category, SUM(calls) AS calls, SUM(fresh) AS fresh,
                   SUM(cache_read) AS cache_read,
                   SUM(cache_creation) AS cache_creation,
                   SUM(output_tokens) AS output_tokens,
                   SUM(cold_miss_calls) AS cold_miss_calls
            FROM token_usage {where}
            GROUP BY category ORDER BY category""", params)


def _summary_data(engine: Engine, days: int | None) -> dict[str, Any]:
    now = now_epoch()
    since = now - days * 86400 if days else None
    task_where = "WHERE created_at >= %s" if since else ""
    task_params = [since] if since else []
    by_status = {row["status"]: row["n"] for row in engine.fetchall(
        f"SELECT status, COUNT(*) AS n FROM tasks {task_where} GROUP BY status",
        task_params)}
    total = sum(by_status.values())
    delivered = by_status.get("DELIVERED", 0)
    gates = engine.fetchone(
        """SELECT COUNT(*) AS n, MIN(created_at) AS oldest FROM decisions
           WHERE status = 'HELD'""")
    workers = len(_living_workers(engine))
    today = now - (now % 86400)
    token_days = _token_rows(engine, since)
    fresh_today = sum(int(r["fresh"] or 0) for r in _token_rows(engine, today))
    # Weekly trend: last 6 weeks (or range weeks), created vs delivered.
    weeks = max(1, min(6, (days + 6) // 7)) if days else 6
    trend = []
    for back in range(weeks - 1, -1, -1):
        start = today - ((today // 86400 + 3) % 7) * 86400 - back * 7 * 86400
        end = start + 7 * 86400
        created = engine.fetchone(
            "SELECT COUNT(*) AS n FROM tasks WHERE created_at >= %s AND created_at < %s",
            (start, end))["n"]
        done = engine.fetchone(
            """SELECT COUNT(*) AS n FROM tasks WHERE status = 'DELIVERED'
               AND updated_at >= %s AND updated_at < %s""", (start, end))["n"]
        trend.append({"week_start": start, "created": created, "delivered": done})
    projects = engine.fetchall(
        """SELECT p.project_id,
                  COUNT(t.task_id) AS total,
                  SUM(CASE WHEN t.status = 'DELIVERED' THEN 1 ELSE 0 END) AS delivered,
                  SUM(CASE WHEN t.status = 'ON_STALE' THEN 1 ELSE 0 END) AS stale,
                  (SELECT COUNT(*) FROM decisions d JOIN tasks dt
                     ON dt.task_id = d.task_id
                    WHERE dt.project_id = p.project_id AND d.status = 'HELD') AS gates
           FROM projects p LEFT JOIN tasks t ON t.project_id = p.project_id
           GROUP BY p.project_id ORDER BY p.project_id""")
    return {
        "by_status": by_status, "total": total, "delivered": delivered,
        "delivered_pct": round(100 * delivered / total) if total else 0,
        "on_stale": by_status.get("ON_STALE", 0),
        "gates": gates["n"] if gates else 0,
        "gate_oldest_age_days": (
            max(0, (now - gates["oldest"]) // 86400)
            if gates and gates.get("oldest") else None),
        "workers": workers, "fresh_today": fresh_today,
        "token_days": token_days, "trend": trend, "projects": projects,
        "token_categories": _token_category_rows(engine, since),
    }


def _token_category_line(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return ""
    from workflow_app.tokens import summarize_categories
    summary = summarize_categories(rows)
    parts = []
    for cat in ("workflow", "classifier"):
        agg = summary[cat]
        if not agg["calls"]:
            continue
        parts.append(
            f"{cat}: {_fmt_tokens(agg['input_all'])} input-all, "
            f"{agg['cache_ratio']:.1%} cache-read, "
            f"{agg['cold_miss_calls']} cold misses, "
            f"{agg['cost_share']:.1%} cost-weighted share")
    if not parts:
        return ""
    return f'<p class="supporting">{" · ".join(parts)}</p>'


def _summary_html(engine: Engine, query: dict[str, list[str]]) -> str:
    """Summary redesign: KPI strip, status distribution, weekly trend,
    token panel, project health — aggregates only, server-rendered."""
    label, days = _summary_range(query)
    data = _summary_data(engine, days)
    segmented = '<span class="segmented">' + "".join(
        f'<a href="/?range={name}#summary"'
        f'{" class=\"seg-on\"" if name == label else ""}>'
        f'{"All" if name == "all" else name + " days"}</a>'
        for name, _days in SUMMARY_RANGES) + "</span>"
    gate_sub = (f"oldest {data['gate_oldest_age_days']}d"
                if data["gate_oldest_age_days"] is not None else "none waiting")
    kpis = [
        ("Total tasks", data["total"], f"{data['delivered']} delivered"),
        ("Delivered", f"{data['delivered_pct']}%",
         f"{data['delivered']} / {data['total']}"),
        ("ON_STALE", data["on_stale"], "parked, idle"),
        ("Pending gates", data["gates"], gate_sub),
        ("Living workers", data["workers"], "heartbeat fresh"),
        ("Fresh tokens today", _fmt_tokens(data["fresh_today"]),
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
    max_status = max(data["by_status"].values(), default=0) or 1
    status_bars = "".join(
        f'<div class="bar-row"><span class="bar-label">{_escape(status)}</span>'
        f'<span class="bar-track"><span class="bar-fill" '
        f'style="width:{round(100 * count / max_status)}%"></span></span>'
        f'<span class="bar-value">{count}</span></div>'
        for status, count in sorted(data["by_status"].items()))
    # Weekly trend
    max_trend = max([max(t["created"], t["delivered"]) for t in data["trend"]],
                    default=0) or 1
    trend_bars = "".join(
        f'<div class="bar-row"><span class="bar-label">'
        f'{_escape((epoch_to_iso(t["week_start"]) or "")[:10])}</span>'
        f'<span class="bar-track">'
        f'<span class="bar-fill" style="width:{round(50 * t["created"] / max_trend)}%"></span>'
        f'<span class="bar-fill-done" style="width:{round(50 * t["delivered"] / max_trend)}%"></span>'
        f'</span><span class="bar-value">{t["created"]} created · '
        f'{t["delivered"]} delivered</span></div>'
        for t in data["trend"])
    # Token panel
    token_days = data["token_days"]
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
            + _token_category_line(data.get("token_categories") or [])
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
    for project in data["projects"]:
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
    _label, days = _summary_range(query)
    data = _summary_data(engine, days)
    lines = ["section,key,value"]
    lines.append(f"kpi,total_tasks,{data['total']}")
    lines.append(f"kpi,delivered_pct,{data['delivered_pct']}")
    lines.append(f"kpi,on_stale,{data['on_stale']}")
    lines.append(f"kpi,pending_gates,{data['gates']}")
    lines.append(f"kpi,living_workers,{data['workers']}")
    lines.append(f"kpi,fresh_tokens_today,{data['fresh_today']}")
    for status, count in sorted(data["by_status"].items()):
        lines.append(f"status,{status},{count}")
    for row in data["token_days"]:
        day = (epoch_to_iso(row["day_epoch"]) or "")[:10]
        lines.append(f"tokens,{day},{int(row['fresh'] or 0)}")
    for project in data["projects"]:
        lines.append(
            f"project,{project['project_id']},"
            f"{project['delivered'] or 0}/{project['total'] or 0}")
    return "\n".join(lines) + "\n"


def _status_html(engine: Engine) -> str:
    """Live counts: tasks by status, running agents, pending notices, HELD decisions."""
    by_status = engine.fetchall(
        "SELECT status, COUNT(*) AS n FROM tasks GROUP BY status ORDER BY status"
    )
    agents = engine.fetchall(
        "SELECT role, COUNT(*) AS n FROM agents GROUP BY role ORDER BY role"
    )
    pending = engine.fetchone(
        "SELECT COUNT(*) AS n FROM notices WHERE is_pending"
    )
    held = engine.fetchone(
        "SELECT COUNT(*) AS n FROM decisions WHERE status = 'HELD'"
    )
    held_inbox = engine.fetchone(
        "SELECT COUNT(*) AS n FROM inbox WHERE status = 'HELD'"
    )
    parts = ["<h2>Tasks by status</h2><ul>" + "".join(
        f"<li>{_escape(row['status'])}: {row['n']}</li>" for row in by_status
    ) + "</ul>" if by_status else "<p>No tasks.</p>"]
    parts.append("<h2>Agents by role</h2><ul>" + "".join(
        f"<li>{_escape(row['role'])}: {row['n']}</li>" for row in agents
    ) + "</ul>" if agents else "<p>No agents registered.</p>")
    parts.append(
        f"<p>Pending notices: {pending['n']}. HELD decisions: {held['n']}. "
        f"HELD inbox entries: {held_inbox['n']}.</p>"
    )
    spawn_alerts = engine.fetchall(
        """SELECT notice_id, task_id, notice_type, body FROM notices
           WHERE is_pending AND notice_type IN
                 ('spawn_unavailable', 'spawn_dead_letter')
           ORDER BY notice_id"""
    )
    if spawn_alerts:
        items = []
        for row in spawn_alerts:
            body = parse_json(row.get("body")) or {}
            message = body.get("message") or body.get("error") or row["notice_type"]
            items.append(
                f"<li>{_escape(row['notice_type'])}"
                + (f" task {_escape(row['task_id'])}" if row.get("task_id") else "")
                + f": {_escape(message)}</li>")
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
            elif parsed.path == "/forms":
                self._send(200, _page("Forms", _forms_html(engine, query), active="forms"))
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
            if parsed.path == "/decisions":
                # The gate form Submit: fill + release in one step.
                task_id = form.get("task_id", "")
                gate = form.get("gate", "")
                verdict = form.get("verdict", "")
                decided_by = form.get("decided_by") or None
                expires_at = form.get("expires_at") or None
                fill_decision(engine, task_id, gate, verdict,
                              decided_by=decided_by, expires_at=expires_at,
                              release=True)
                self._redirect(f"/tasks/{task_id}")
            elif parsed.path.startswith("/decisions/") and parsed.path.endswith("/release"):
                decision_id = int(parsed.path.split("/")[2])
                release_decision(engine, decision_id)
                self._redirect("/decisions")
            elif parsed.path.startswith("/tasks/") and parsed.path.endswith("/park"):
                task_id = parsed.path.split("/")[2]
                park_task(engine, task_id, actor="human")
                self._redirect(f"/tasks/{task_id}")
            elif parsed.path.startswith("/tasks/") and parsed.path.endswith("/cancel"):
                from workflow_app.plane import transition as _transition
                task_id = parsed.path.split("/")[2]
                _transition(engine, task_id, to_status="CANCEL", evidence=form.get("evidence","human board cancel"), agent_id="human", human_order=True)
                self._redirect(f"/tasks/{task_id}")
            elif parsed.path.startswith("/tasks/") and parsed.path.endswith("/resume"):
                task_id = parsed.path.split("/")[2]
                resume_task(engine, task_id, actor="human")
                self._redirect(f"/tasks/{task_id}")
            elif parsed.path.startswith("/tasks/") and parsed.path.endswith("/slots"):
                task_id = parsed.path.split("/")[2]
                _submit_slots(engine, task_id, form)
                self._redirect(f"/tasks/{task_id}")
            elif parsed.path.startswith("/tasks/") and parsed.path.endswith("/spawn"):
                task_id = parsed.path.split("/")[2]
                phase = form.get("phase", "")
                role = form.get("role", "worker")
                if role not in ("worker",):
                    raise ValueError(f"board spawn role must be worker (review = review-subagent), got {role!r}")
                spawn_tool(engine, role, task_id, phase,
                           node_id=_this_node_id(self.config),
                           human_spawn=True)
                self._redirect(f"/tasks/{task_id}")
            elif parsed.path.startswith("/agents/") and parsed.path.endswith("/deregister"):
                from workflow_app.roles import force_deregister
                force_deregister(engine, parsed.path.split("/")[2], actor="human")
                self._redirect("/")
            elif parsed.path == "/forms/preview":
                # Editing preview only: diff + diagram, no DB write,
                # no runtime form creation, no task binding (v7.1).
                status, body = _form_edit_preview_html(
                    engine, form.get("form_id", ""), form.get("version", ""),
                    form.get("edited", ""))
                self._send(status, _page("Form edit preview", body,
                                         active="forms"))
            elif parsed.path == "/forms/export":
                # Migration export only: returns .sql text for human
                # review; applying it is a separate step.
                original = _fetch_form(
                    engine, form.get("form_id", ""),
                    int(form.get("version") or 0))
                if original is None:
                    raise ValueError("no such form version")
                edited = json.loads(form.get("edited", ""))
                errors = _validate_edited_form(original, edited)
                if errors:
                    raise ValueError("; ".join(errors))
                direction = form.get("direction") or "up"
                if direction not in ("up", "down"):
                    raise ValueError(f"unknown export direction {direction!r}")
                self._send(
                    200,
                    _migration_export_sql(original, edited, direction)
                    .encode("utf-8"),
                    content_type="text/plain; charset=utf-8")
            elif parsed.path == "/pending":
                # Pending inbox add (human action).
                from workflow_app.pending import add_pending

                add_pending(engine, form.get("body", ""), source="board",
                            author="human",
                            project_id=form.get("project_id") or None,
                            actor="human")
                self._redirect("/#pending")
            elif parsed.path.startswith("/pending/") and parsed.path.endswith("/decide"):
                # Pending inbox decide: promote / hold / dismiss /
                # duplicate (human action; promote creates the task).
                from workflow_app.pending import decide_pending

                pending_id = int(parsed.path.split("/")[2])
                duplicate_of = form.get("duplicate_of") or None
                decide_pending(
                    engine, pending_id, form.get("decision", ""),
                    actor="human",
                    duplicate_of=int(duplicate_of) if duplicate_of else None,
                    project_id=form.get("project_id") or None)
                self._redirect("/#pending")
            elif parsed.path in ("/node/pause", "/node/resume"):
                # Node pause (human action): wind this node down cleanly
                # or release it. Human board actions are never refused
                # by the pause itself.
                from workflow_app.pause import set_node_paused

                node_id = _this_node_id(self.config)
                if not node_id:
                    raise ValueError(
                        "no node_id on this node — run "
                        "`workflow-app install` first")
                set_node_paused(engine, node_id,
                                parsed.path == "/node/pause", "human")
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
                from workflow_app.roles import bind_helper

                pid = int(form.get("pid", ""))
                row = bind_helper(
                    engine, pid, form.get("harness", ""),
                    form.get("project_id", ""),
                    node_id=_this_node_id(self.config),
                )
                body = (
                    f"<p>Bound pid <strong>{pid}</strong> "
                    f"({_escape(row['agent_id'])}) as helper for project "
                    f"<strong>{_escape(row.get('project_id') or '')}</strong>.</p>"
                    "<p><a href=\"/projects?tab=helper\">Back to Helper binding</a></p>"
                )
                self._send(200, _page("Helper bound", body, active="projects"))
            elif parsed.path == "/helper/unbind":
                from workflow_app.roles import unbind_helper

                pid = int(form.get("pid", ""))
                result = unbind_helper(engine, pid, form.get("harness") or None)
                body = (
                    f"<p>Unbound pid <strong>{pid}</strong> "
                    f"({len(result['unbound'])} binding(s) revoked). The "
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


class _BoardServer(ThreadingHTTPServer):
    # On Windows SO_REUSEADDR lets a second process bind a port that is
    # already listening (two servers silently share it), so the board must
    # not set it there; on POSIX it only allows rebinding a TIME_WAIT
    # socket, which is what we want.
    allow_reuse_address = os.name != "nt"


def serve_board(config: Config | None = None, port: int | None = None) -> None:
    """Serve the board on 127.0.0.1 (the daemon's shape). Blocks."""
    cfg = config or load_env_config()
    BoardHandler.config = cfg
    server = _BoardServer((cfg.board_host, port or cfg.board_port), BoardHandler)
    server.serve_forever()
