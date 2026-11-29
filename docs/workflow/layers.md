# Layers — where each rule lives

The workflow splits into seven layers. Each layer names its primary
artifacts; artifacts that sit in two layers name their primary layer and
note the secondary. This is a map of *where* rules live, not a restatement
of them — every layer cites its files, the files hold the rules.

## 1. Core

The task workflow, business-only. The phase sequence and its gates (plan → plan-review → human approval → impl → §3.1 → fix → unit-test → test-result-review → manual-test → test-result-review), the status machine, the CLOSE criteria (anchors B1–B6, evidence tokens with confidence labels, hash chain), the DONE requirement (manual-test verdict or human-signed WAIVE), the delivery rule (cherry-pick non-TEST_ commits individually, never ff-merge), the token lifecycle (DECLARE → GRANTED/DENIED → EXECUTING → RELEASED/STALE/CHALLENGED/REVOKED). The test: an external auditor knowing nothing about execution must be able to confirm a task can be delivered.

## 2. Implementation

The execution units. The role procedures (plane/worker/helper/scoper boot, claim, resume, execute, release), the poll/wake cadence and its constants (HOT 3 / WATCH 10 / IDLE_CAP 30, LOCK_STALE 3600s), the toolkit scripts (tick, plane-poll, boot, shutdown, server, api, relays, status), the commands as role entry points, the skills' procedures, and the per-segment permission-shape rules in permissions-manifest.md. This is how the work actually runs.

## 3. Memory

The records. The record schemas and their write-ownership rules: TASK_LIST (plane-only), workers.md claim ledger, worklog (append-only, state: lines as the machine-read state), inbox (append-only, ack-on-consume), qa.md (A-slots), review.md (F-slots, Pass complete marker), brief/intake, the API index, the defect ledger, the init receipt. This is what happened and what we know — the raw material everything else reads.

## 4. Enforcement

The rules that keep everything on track. The domain-guard hook (role derivation, rule 1 secrets + self-protection, rule 2 destructive shell, rule 2b kill-gate with live-pid verification, rules 3/4 write domains), the gates as executable checklists (verify-duties.md), the anchors B1–B6, ratify/deny + conflict ladder, the lock (^host:pid only), the hash chain, the selftest suite as the proof-it-fails discipline, the 100-line instruction cap, the forbid rule (workers never dispatch plane-owned reviews). This is the layer that matters most for your local PC — it's the containment. Largest layer (~42%, ~7,182 lines) because selftest lives here.

## 5. I/O

Presentation and adapters. The board (status collection, 14-phase stepper, gates inbox, per-task pages, serve-mode /fill with hash guard), status.sh, the relay vocabulary, the API index as an adapter to the codebase, the report-first rule for plane summaries. Presentation of a binding gate is not decoration — the board's gate forms are where held/release decisions get acted on.

## 6. Bootstrap

Adoption, migration, init. ADOPT.md's template model (pristine nested clone under .workflow/, never committed, /.workflow/ ignored, update = cd .workflow && git pull), init (floor check with no writes before it passes, idempotent, never-overwrite-adapted/api-config, receipt), the workflow-init skill (script-does-deterministic / agent-does-judgement split), scaffold. Pre-task and cross-cutting — the step that enables execution, delivery, improvement, portability, security.

## 7. Auditability

Measurement, estimation, governance. tokens.sh (session token-usage from harness transcripts, dedup by message id), metrics.md (the measurement registry — a number cited without its row here is an opinion, not a measurement), the eval suite (44 scenarios proving a v6 install behaves identically on a second project/machine), reporting-instructions §4 (the token/phase reporting discipline). Governance inputs: the audit trail (worklog + claim rows + hash chain), the claims-checked counter, the defect ledger. Known gap: estimation has no artifact — nothing predicts a task's cost/time before it runs; the tree measures retrospectively only.

## How the layers relate

Auditability CONSUMES Memory (the records are its raw material), SERVES Core (the core is defined as auditable — its evidence is the audit trail), USES Enforcement (the gates are the control points it checks), and PRESENTS through I/O (the reports). It's cross-cutting like Bootstrap, but it has its own layer so the audit doesn't scatter its artifacts.

Bootstrap is cross-cutting too (pre-task), for the same reason.

Artifacts that sit in two layers name their primary layer and note the secondary (e.g. the defect ledger is Memory as a record, Auditability as a governance input; the hash chain is Enforcement as a tamper check, Auditability as the trust anchor).
