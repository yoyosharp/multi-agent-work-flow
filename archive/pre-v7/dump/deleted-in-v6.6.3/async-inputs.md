# Removed from `docs/workflow/async-inputs.md` in v6.6.3

Reason: development-phase markers (version-history tags, ruling dates, drift
notes) and residual v6.5 runner-centric framing, moved out of the boot path.
Preserved here for history; the file keeps its procedure text.

Removed fragments:

- §1 header: `(v6.6: the general polling + the durable notice file; the runner is situational)` → shortened to `(general polling + durable notice file; runner situational)`.
- §1 body: `refreshes plane.lock only while a live plane session holds it (v6.6.2 — a scheduled cycle never refreshes)` → dropped the `(v6.6.2 — …)` parenthetical.
- §2 inbox bullet: `**Timestamps are clock-read, never inferred** (2026-11-12 drift: labels said minutes, real gaps 33m/3h41m)` → dropped the drift note, kept the rule.
- §2 QA bullet: `A board Submit (v6.4) is fill+release` → dropped the `(v6.4)` version tag.
- §3: `The runner runs relays.sh / relays.ps1 when due` → `The poll runs relays.sh / relays.ps1 when due` (poll is the general clock).
- §4: `The runner runs stale.sh / stale.ps1 when due` → `The poll runs …`; `runner.sh --stale-now` → `plane-poll.sh --stale-now`; `within one runner cycle (B-5)` → `within one poll cycle (B-5)`.
