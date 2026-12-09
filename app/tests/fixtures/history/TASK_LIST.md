# TASK_LIST (synthetic fixture — NOT a live history)

### 2026-12-01-synth-feature-1 — DELIVERED
Goal: add a synthetic feature end to end for the import fixture
Gate: charter-gate proceed
Gate: plan-approval APPROVE
Gate: delivery-approval APPROVE
Scope: the fixture only; no real code.

### 2026-12-02-synth-bugfix-1 — IN_PROGRESS
Goal: fix the synthetic login bug the review found
Task type: fix
Parent task: 2026-12-01-synth-feature-1
Finding: F1
Gate: charter-gate proceed

### 2026-12-03-synth-review-1 — IN_REVIEW
Goal: review the synthetic snippet the human ordered
Review order: review the synthetic snippet at commit abc, audit-style, surface issues, never patch
Gate: adjudication-gate FIX

### 2026-12-04-synth-unknown-1 — PLANNED
Goal: a task with both fix and review signals, which the importer must skip
Task type: fix
Parent task: 2026-12-01-synth-feature-1
Review order: review this too, audit-style
