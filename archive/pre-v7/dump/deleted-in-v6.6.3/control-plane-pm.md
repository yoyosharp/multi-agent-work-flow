# Removed from `docs/workflow/control-plane-pm.md` in v6.6.3

Reason: development-phase markers (ruling dates, version tags, "human rule NN-NN"
citations) and residual v6.5 runner-centric framing, moved out of the boot path.
Preserved here for history; the file keeps its procedure text.

Removed fragments:

- "Plan mode + approval gate" header: `(human-held, 2026-11-16 ruling)` → `(human-held)`.
- "Awareness is free; release rides the conversation": dropped the parenthetical
  `(human rule 09-11; the abolished ritual was demanding a release <slug> … formula after the human had already said the decision)`.
- "PreToolUse hook — domain guard" header: dropped `(v5.4)`.
- "Shutdown" bullet: dropped `(v6.3.1)`; `stops the runner via .history/._watcher_stop (the runner stop marker — the filename is kept) and removes its scheduled job` → `stops the poll/runner via .history/._watcher_stop (the stop marker — the filename is kept) and removes its scheduled jobs` (poll is now general, runner situational).
- "Polling, not chatty probes" bullet: `the periodic runner (runner.sh, one cycle every 3 min)` → `the general polling (plane-poll.sh, one cycle every 30 min)`; `Phase 2 (v6): the runner may also wake …` → `The poll may also wake …`.
- "Sub-agent retry" bullet: `via the runner's overdue check` → `via the poll's overdue check` (twice).
- "History notes rule": dropped `(v6)` from "API contract index (v6)".
