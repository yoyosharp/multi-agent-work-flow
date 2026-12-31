# Board BFF builder guide v3 — 2026-12-31

From: Muse, v7.1 design chat. Supersedes v2 for next work; v1/v2
immutable. Phase 1 delivered+pushed 7fa012c (382/5, eval 13/13,
smoke 21/24 byte-identical). Base still frozen c7d0a7b/0048 —
no v7.0.x pulls until BFF finished; blocking bug => rearrange, human call.

## Next task: Phase 2 — FastAPI BFF, read-only

Per docs/board-bff/separation-plan.md Phase 2 + frozen contract v1
(docs/board-bff/endpoint-contract.md). Read-only: no command endpoints,
no React, no SSE yet (Phase 3+). Legacy board untouched and authoritative.

- Package: add pinned fastapi==0.168.5 uvicorn==0.58.0 pydantic==2.14.4
  (Phase 0 spike pins) as optional/board extra if packaging allows;
  core/MCP/CLI/daemon must import and run without them. Import guard
  test proves it.
- bff/ app factory under app/src/workflow_app/bff/: thin routes only —
  parse, call board_views builders with human_caller, map DTO/refusal.
  FastAPI/Pydantic confined to bff/; board_views stays framework-free.
- Endpoints (base /api/board/v1): GET bootstrap, dashboard, tasks,
  tasks/{id}, tasks/{id}/artifacts/{aid}/content, tasks/{id}/trace,
  gates/pending, summary, summary.csv, ledger, control-summary,
  status, projects, projects/registration-options, settings, helpers,
  pending-area. Exactly contract shapes; deviation = Fn + human ruling,
  then contract v2 — never silent drift.
- Security middleware: Host allowlist, origin check, body cap, one
  error shape/codes from contract (bad_request, not_found, refused,
  host_refused/origin_refused, db_unavailable fail-closed 503).
  CSRF token issued by bootstrap for Phase 3 commands; no CORS.
- Sync def endpoints over existing psycopg services. Uvicorn single
  worker, 127.0.0.1, scratch port in dev/smoke (never 8791 live board).
  CLI entry to run BFF standalone; daemon does not spawn it yet.
- OpenAPI generated from app; TypeScript client generated + committed;
  drift check test (regenerate == committed). Node build-time only.
- Settings redaction, artifact caps/containment, pagination
  page/per_page default 25 max 100, epoch-second timestamps,
  unknown enums render as-is — inherit Phase 1 builders, do not re-derive.

## Verification

- Contract tests per endpoint: success, refusal/not-found, DB-down
  fail-closed. Security tests: bad Host/Origin refused, body cap.
- Existing suite green, exact pytest/selftest/eval numbers.
- Smoke campaign (not waive): BFF scratch port beside legacy on same
  scratch DB; parity check read payloads vs legacy screens data;
  report in 0.scratch/, evidence artifacts as Phase 1.
- Import-without-fastapi test for core paths.

## Open gate carried

Work-PC Python 3.12 install shape unverified. Phase 2 adds real
dependencies, so record install result on this node exactly; work-PC
deploy still blocked on that spike. Never claim verified.

## Working agreement (unchanged)

Task branch/worktree off board/fastapi-react-bff, merge after
review-subagent verdict, delivery cherry-pick, push = human call.
Helper report per milestone to Muse via human; plan adjudication
available before plan-approval gate if human asks.
