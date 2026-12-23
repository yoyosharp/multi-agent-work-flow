# ADOPT decisions history (moved out of ADOPT.md)

Dev history: which version resolved which adoption decision. Kept here so
ADOPT.md carries only what the adopting agent needs. Do not load this file
at adoption time.

Decisions resolved for v6.6: helper scope (domain-shaped allowlist,
§48; helper applies the guards at the end of adoption, §49); polling
is the general mechanism and the clock is situational (§41); init
(copy-first; template location is a user-declared input); delivery
(nested clone + gitignore); ADOPT.md gains harness-specific sections
(§51).

Decisions resolved for v6.6.1: Windows `boot.ps1` (one-command plane
boot, mirroring `linux/boot.sh`); the clock/poll installers use a
finite 3650-day repetition and run headless (`-WindowStyle Hidden`,
§53/2-3); `0.scratch/` is writable by every role for reports (§53/4);
declare-role blocks a role change once a role is registered (§53/5);
the scoper's queue list lives in `.history/_shared/` (§53/6); a
Windows manual-test driver (`api.ps1`/`evidence.ps1`) ports the
linux/mac engine, verified statically until loopback is granted
(§54/8-9); loopback is named as not-egress in the permissions
manifest. Deferred: the sandbox profile promotion (bundled or split),
Probe B gating, the loopback grant mechanism, the out-of-sandbox
broker, server reachability, the api-config.env off-host check.
Deferred: the init template-path variant (§7).

Decisions resolved for v6.6.2: every Windows `.ps1` carries a UTF-8
BOM (PowerShell 5.1 misreads BOM-less UTF-8 as ANSI — reproduced live
on the helper's machine, api.ps1 6 parse errors, boot.ps1 18); a BOM
gate in `init.ps1`/`selftest.ps1` proves it, with a proof-it-fails
fixture; a Windows `shutdown.ps1` mirrors `linux/shutdown.sh` (stop
marker, uninstalls the clock + poll scheduled tasks, releases
`plane.lock`); `tick -Plane` refreshes the lock only while a live
plane session is recorded (pid= in `.history/._plane_session`, process
alive and an agent CLI), so a dead plane's lock ages out instead of
blocking the next boot; the clock/poll scheduled tasks register with
an S4U principal, which is what stops the console flash
(`-WindowStyle Hidden` alone does not). Deferred: P2 (durable holder
pid, released-lock tick diagnostic, battery settings, pwsh docs) and
the v6.6.1-deferred profile items (sandbox profile promotion, Probe B,
loopback grant, broker, server reachability).

Decisions resolved for v6.6.9: the Clock is removed; the Watcher is
the only cycle script (the 3-min cycle: diff-gated plane wake, worker
wakes, overdue check, via `harness_wake`). The wake ladder: push wake
where the harness supports an outside enqueue (`codex queue`);
otherwise the plane registers the harness's own scheduler wake at
boot; if the harness supports neither, report to the human. The Clock
scripts move to `dump/deleted-in-v6.6.9/` (linux/mac `clock.sh`,
windows `clock.ps1`). The Claude session wake moves to 3 min (from
30 min), matching the watcher cadence, so the plane's response
latency on Claude is bounded by 3 min.
