# Synthetic .history/ fixture — NOT a live history

This fixture is built for the Phase 9 import tests. It follows the import
contract in `workflow_app/history_import.py` exactly. It is synthetic data
only: no live `.history/` was read to build it, and the importer must
never be pointed at the live `.history/` without the user's explicit
go-ahead.

## Tasks

- `2026-12-01-synth-feature-1` — feature, DELIVERED. A completed task:
  all phases done, all gates decided. `brief-impl.md` is DELIBERATELY
  omitted (the charter's required document) so the receipt lists it as a
  missing artifact; `commits.md` is present but the import drops commit
  lists (approved decision 3), so the receipt also lists `impl-commits`
  and `TEST_-commits` as missing; `notes.txt` is a stray file, listed as
  unmatched.
- `2026-12-02-synth-bugfix-1` — bugfix, IN_PROGRESS at impl. The
  in-flight task: its claim is the live one (EXECUTING after import), and
  its next transition (impl → section-3-1) is refused until the
  `impl-commits` list is re-recorded through `submit_artifact` and the
  §3.1 review passes — that is the import's key verification.
- `2026-12-03-synth-review-1` — snippet-review, IN_REVIEW at adjudication.
  Its adjudication gate is already decided (TASK_LIST `Gate:
  adjudication-gate FIX`), so its next transition (adjudication →
  fix-handling) succeeds after import.
- `2026-12-04-synth-unknown-1` — PLANNED, both fix and review-order
  signals: ambiguous, the importer must skip it and list the reason.

## Expected import counts

tasks 3, claims 4, decisions 6, reviews 5, qa 4, worklog 20,
artifacts 3, inbox 2, notices 2. Skipped: 1 task (ambiguous).
Missing: brief-impl.md (feature task, charter), impl-commits (feature
task, impl), TEST_-commits (feature task, unit-test), impl-commits
(bugfix task, impl). Unmatched: notes.txt.
