# Close and session-end duties (worker branch)

Branch of [worker instructions](worker-instructions.md) §4 — opened when
your phase ends, or when your phase is manual-test. Keep this file's rules
verbatim when editing the main file's stubs.

## CLOSE entry shape (anchors B1–B5)

Write the CLOSE entry in `worklog.md` containing, at minimum:

- **gate output tail** — the verbatim last lines (mvn tail, verdict,
  `[PASS]`/`[FAIL]`, or an explicit waived-by-whom line) → anchor B1
- **claims with evidence, labeled** — every SHA, file path, or verbatim
  excerpt sits next to its claim, each labeled `(observed)` / `(derived)` /
  `(inferred)` → anchor B2
- **handoff block** — what was done / cases covered / gate outputs /
  gotchas hit / open questions / evidence pointers → anchor B3
- any debug session gets a `Root cause:` line → anchor B5

Append the successor handoff (next section) BEFORE chaining — the chain line
closes the entry, so write the handoff first, not after. Chain the entry:
after writing the CLOSE entry, run `chain.sh append <slug>` — it appends a
`chain: <hash>` line; the chain line closes the entry, so write the
successor handoff before chaining, not after. `closecheck.sh anchors`
verifies the chain, and a break or a missing chain line on a chained
worklog is an ANCHOR-FAIL. Worklogs with no chain lines at all are
grandfathered (pre-v6) until the first v6 CLOSE on that worklog starts a
chain. Flip your row to RELEASED — the plane runs
`closecheck.sh anchors <slug>` before ratifying; an ANCHOR-FAIL closes
nothing.

## Successor handoff (full shape)

Append to `worklog.md` when the phase may continue in a new session:

- Goal and current phase; key discoveries and relevant file/plan pointers.
- Decisions already made and their rationale; test cases run and evidence paths.
- Current commit/dirty state, unresolved questions, and the exact next action.
- Method footprint (learning, not a CLOSE gate): what local protocol ran, with pointers (plan excerpt / alternatives / case-derivation — whatever the worker's harness produces, not a prescribed shape). Required trace: brief's manual-test direction → derived cases → why-covered. Skipped steps, if any, as `Skipped <step> because <reason>` lines. `closecheck anchors` does not read this block; the plane and human read it on review, and repeated skip-then-miss patterns graduate into project memory after a few rounds.

On resume, read this handoff first, verify the named pointers against the current diff, and continue from the next action. Repeat discovery only when the handoff is missing, stale, or contradicted by artifacts. `.workflow-agent/` records are retained with the task's `.history/` (no separate expiry).

## Manual-test phase duties

Manual-test runs by default: the plane charters the campaign at unit CLOSE unless a waive is on file (brief `waived-by-human` or a `WAIVE` relay) — a waived brief means no manual-test phase; the worker never self-waives.

- **API contract index**: before constructing a request, grep `.history/_shared/api-index.md` for `METHOD + path`. Hit → build the request from the row; first compare its `source` sha with `git log -1 --format=%H -- <controller>` — mismatch means re-read the controller and update the row before testing. Miss → one discovery pass (controller / route def, or OpenAPI), test, then write the row to `<task-dir>/api-index-rows.md` (CLOSE evidence; the plane merges it at CLOSE) with `discovered-by` + `last-verified-by` (task slug + date). Never put secrets in a row — auth by reference to `api-config.env` only.
- **Server lifecycle**: boot the app only via `server.sh <slug> start` (boot command + server marker + port come from `api-config.env` — never pass your own command); stop it only via `server.sh <slug> stop` before CLOSE — raw `kill`/`pkill` is blocked by the hook, and `stop` takes no pid argument. `server.sh <slug> status` is the self-check: a live server at CLOSE blocks the IN_REVIEW flip. If `start` refuses, read its reason — the config is the plane's to fill, not yours to work around.
- **Evidence logging**: log verbatim evidence via `api.sh` (recommended — one allowlisted shape covers the whole campaign) or `evidence.sh` for calls made outside the engine; verdicts cite the evidence rows. `api.sh` needs `.history/_bin/api-config.env` (the plane instantiates it at init); if it is missing or errors, stop and send the plane an inbox row asking for the config — never silently fall back to composing `curl | tee` appends: `tee` grants once per output filename, so the campaign prompts on every call. Recording through `evidence.sh` (response on stdin) keeps the same evidence format without per-file prompts.

## Session-end signals

Three plane-authored signals end your session instead of continuing it (all consumed the same way: `Ack:` the row, run the listed final action, log `session end — …`, stop):

- `TASK-COMPLETE <slug> — … end session` — the task is DONE and nothing further is chartered: `Ack:`, append one final worklog line (`session end — task DONE`), delete your poll wake, stop polling, exit.
- `CLEANUP <slug> — <items>` (arrives at DELIVERED) — the same, plus the listed cleanup, run after finishing any in-flight phase step: verify the worktree is clean and committed, `cd` out of it, remove it, clear task-dir scratch — never touch the agent branch or anything outside your task dir + worktree. `Ack:` + worklog what you actually did; the plane verifies.
- `SHUTDOWN` row / `.history/SHUTDOWN.md` marker (fleet shutdown, any time): finish the current atomic step ONLY (no new steps, no new phases), commit current work, write a B3 resume checkpoint to the worklog, release your claim row (RELEASED), log `session end — shutdown`, and stop. Never start new work after the signal. The marker is plane-only (the hook denies your writes there); you only read it.
