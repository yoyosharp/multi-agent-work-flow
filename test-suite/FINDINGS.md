# Findings from suite runs

## BH-TS-1 minor CONFIRMED — bad `limit` silently ignored
`GET /api/board/v1/tasks?limit=not-a-number` → 200 with default page
instead of 400/422. Query fuzz should refuse, not default.
Repro: test_bff_read.py::test_bad_query_is_422_not_500 (xfail strict).
Owner: bff builder. Found 2027-01-01 @ 6e984fa.

Known-bug xfails carried from 2026-12-25 bug hunt: BH-IB-1 (reviewer
entry points), BH-IB-13 (stale README/ADOPT). Strict xfail: a fix
turns XPASS red until the marker is removed — that is intentional.
