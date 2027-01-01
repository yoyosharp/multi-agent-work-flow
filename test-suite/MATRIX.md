# Case map (2026-12-25 plan → executable suite)

| Plan row | Suite | Status |
|---|---|---|
| E-01/E-02 entry+scratch guard | conftest `_assert_scratch`, ISOLATION.md | executable |
| V-01 preview entry | phase4 auto-skip PROPOSED | executable |
| V-02 BFF parity/security | test_bff_read, test_bff_security, test_parity_legacy | executable |
| V-03 core no-regression | legacy parity subset | partial |
| BH-IB-1 reviewer entry | test_static_profile xfail strict | known bug |
| BH-IB-13 stale README | test_static_profile xfail strict | known bug |
| BH-TS-1 bad limit ignored | test_bff_read xfail strict | new finding 2027-01-01 |
| Phase 4 commands (guide v5) | test_phase4_commands | executable @51af53d |
| S/B/G/O/P core rows | not yet ported | next: grey-box MCP rows per profile |

Profiles: preview (this branch base, core frozen 0048) vs parity
(application-driven/windows). Suite must not assert parity-core
behavior newer than the preview base; tag such rows by profile.
