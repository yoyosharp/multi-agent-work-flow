# Test suite — multi-agent workflow (branch: `test-suite`)

Black-box suite owned by the test chat. It tests a **target checkout**
(default: this repo) the way a runner on a live node would, without
touching real tasks: separate scratch database, separate daemon/BFF
ports, separate run-dir, fixture project only. See `ISOLATION.md`.

Branch model: `application-driven` + `windows` = parity pair (same
version, two builders); `board/fastapi-react-bff` = v7.1 preview
(richer features, failures never block parity); `test-suite` = this
suite, branched from the preview so v7.1 code is present, merged
forward as preview phases land.

## Run

```bash
cd app && python3.12 -m venv .venv && .venv/bin/pip install -e ".[dev,board]" pgserver
cd ../test-suite && ../app/.venv/bin/python -m pytest -q
```

- No Postgres handy: `pgserver` (embedded) is used automatically.
- Real Postgres: `WF_TEST_DSN=postgresql://user@localhost:5432/workflow_test_suite`
  — database name **must** contain `test`/`scratch`/`selftest`; the
  harness refuses anything else, and refuses if db_* parts / a real
  `.env` would override it. Never `WORKFLOW_ALLOW_REAL_DB_TESTS=1`.
- Target another checkout: `WF_TARGET=/path/to/clone` (its `app/`
  venv/binary is used; suite code stays here).
- Markers: `p0` every version, `p1` release candidate, `preview`
  v7.1-only, `phase4` auto-skips until command routes exist.

## Layout

- `tests/conftest.py` — isolation harness: scratch DB, install,
  seed fixture, BFF + legacy board subprocesses on ephemeral ports.
- `tests/test_bff_read.py` — contract reads, error shape, SSE, static.
- `tests/test_bff_security.py` — Host/Origin/body-cap/no-CORS.
- `tests/test_parity_legacy.py` — BFF vs legacy board, same seed.
- `tests/test_phase4_commands.py` — command surface; skips with
  PROPOSED reason until Phase 4 routes merge, then asserts for real.
- `tests/test_static_profile.py` — no-DB checks: routes vs contract,
  FE assets, stale entry points (known bugs = strict xfail with BH id).
- `MATRIX.md` — case map to the 2026-12-25 test plan (L0–L7, X-rows).
