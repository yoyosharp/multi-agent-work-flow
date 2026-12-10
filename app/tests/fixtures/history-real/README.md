# Real-dialect .history/ fixture — carved from the dialect samples

This fixture is built for the Phase 9 import tests. It follows the real
history's formats as audited in
`workspace/user/files/v7-import-dialect-samples.md` — annotated headings
(S2/S3/S5), `- **Desc**:` goals, pipe-table workers/qa/review ledgers,
bold worklog entries with fuzzy times, verdict-table manual-testing, the
three inbox dialects plus SHUTDOWN, and chunked `_runner-notices.md`.
No live `.history/` was read to build it: every line is written from the
audit, and the importer must never be pointed at the live `.history/`
without the user's explicit go-ahead.

## Tasks

- `2026-12-05-real-feature-1` — feature, DELIVERED (S2 heading). Workers
  rows impl/fix/unit-test; 3 bold worklog entries; 2 qa rows; 1 review
  row PASS [F1]; verdict-table manual-testing all PASS → 1 decision.
  `brief-impl.md` + `plan.md` present; `notes.txt` is a stray file,
  listed as unmatched.
- `2026-12-06-real-bugfix-1` — bugfix, IN_PROGRESS at impl (S3 heading).
  Desc carries "Fix" and a `Related` line to the review task; 1 workers
  row impl → EXECUTING claim; 2 bold worklog entries; 1 qa row; 2 inbox
  rows (pipe-table + bracket-prose).
- `2026-12-07-real-review-1` — snippet-review, IN_REVIEW at adjudication
  (S5 heading). Workers Phase "review (process doc + code review)" →
  review-pass-1; 2 review findings + `### Pass complete`; 1 bold + 1
  dash worklog entry; 1 qa row (unanswered → OPEN); 2 inbox rows
  (SHUTDOWN + dash-list).
- `2026-12-08-real-unknown-1` — PLANNED, Desc with "fix" plus
  `brief-review.md` in its dir: ambiguous, the importer must skip it and
  list the reason.

Top level: `_runner-notices.md` with 2 chunked notice heads, `inbox.md`
with 1 old-format row.

## Expected import counts

tasks 3, claims 5, decisions 1, reviews 2, qa 4, worklog 7,
artifacts 4, inbox 5, notices 2. Skipped: 1 task (ambiguous).
Missing: impl-commits (feature task, impl), TEST_-commits (feature task,
unit-test), impl-commits (bugfix task, impl). Unmatched: notes.txt.
Notes: 7 fuzzy-time notes (one per bold worklog entry).
