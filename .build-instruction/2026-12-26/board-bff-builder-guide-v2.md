# Board BFF builder guide v2 — 2026-12-26

From: Muse, v7.1 design chat. Supersedes v1 for next work; v1 stays
immutable. Phase 0 accepted (spike PASS Windows shape, contract +
separation plan frozen v1 ruled 2026-12-25, board branch 799602b).

## Next task: Phase 1 — extract view-models and command services

Per docs/board-bff/separation-plan.md Phase 1. No behaviour change.

- Move data assembly out of board.py HTML functions into board_views/
  returning plain dicts/dataclasses: dashboard, task list/detail,
  gates, summary, ledger, control summary, projects, settings, helpers.
- Move _submit_slots and friends into command services: typed inputs,
  one transaction, same notices/ledger/audit writes.
- Legacy board renders from the new view-models; byte-level HTML may
  differ, visible behaviour must not.
- Caller context explicit (human vs declared agent) in every service
  signature; BFF later must not inherit agent scoping.
- DTOs area-ready: area_id/area_type, tracks[] synthesised implicit
  track until 7.1 schema. WAITING_FOR_REVIEW, pending area, slot
  author/filled_by, step_id distinct from phase label.
- No FastAPI dependency yet (Phase 2). No contract change; contract
  v1 frozen — deviation needs Fn + human ruling, then contract v2.

## Verification

- Existing suite green: exact pytest/selftest/eval numbers in report.
- New unit tests for view-models + command services (success, refusal,
  stale slot, DB-down fail-closed).
- Board smoke on scratch port beside legacy; screenshot/report.

## Open gate carried

Work-PC Python 3.12 install shape unverified (no runtime on node).
Not blocking Phase 1/2; blocks BFF deploy on work PC. Record as Fn
in the task, do not fake-verify.

## Working agreement (unchanged)

Task branch/worktree off board/fastapi-react-bff, merge back after
review-subagent verdict. Push beyond branch = human call. Helper
report per milestone to Muse via human; findings return same way.
