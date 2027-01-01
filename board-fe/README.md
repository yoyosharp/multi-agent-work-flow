# board-fe — Board read-only UI (Phase 3)

React 19 + TypeScript + Vite front end for the Board BFF. It is built to static
files and served by the BFF same-origin (`app/src/workflow_app/bff/static/`), so
Node/npm are **build-time only** — no Node runtime is needed to run the board.

## Recorded toolchain (this node)

| Tool | Version |
| --- | --- |
| Node | v24.12.0 |
| npm | 11.6.2 |
| Python (BFF side) | 3.15.2 |

Resolved dependency versions (from `package-lock.json`):

- runtime: `react` 19.3.1, `react-dom` 19.3.1, `react-router-dom` 7.18.8,
  `react-markdown` 10.1.0, `remark-gfm` 4.0.1
- build/test: `typescript` 5.9.3, `vite` 6.4.6, `@vitejs/plugin-react` 4.7.0,
  `vitest` 3.2.7, `jsdom` 25.0.1, `@testing-library/react` 16.3.3,
  `@testing-library/jest-dom` 6.9.1, `@testing-library/user-event` 14.6.15,
  `@playwright/test` 1.66.1, `@types/react` 19.3.4, `@types/react-dom` 19.3.0

`engines` in `package.json` pins node 24.12.0 / npm 11.6.2 for this node. The
work-PC install shape (different Node/npm/Python 3.12) is **not verified here**
(Fn carried) — record only what was observed on this node.

## Scripts

```
npm ci          # reproducible install from the committed lockfile
npm run typecheck
npm run build   # tsc -b && vite build -> ../app/src/workflow_app/bff/static
npm test        # vitest run (jsdom + React Testing Library)
npm run dev     # vite dev server (proxy/API not wired; use the BFF for same-origin)
```

`npm run build` writes `index.html` + hashed `assets/*` into
`../app/src/workflow_app/bff/static/` (`emptyOutDir: true`). That directory is
committed (decision Dn3): the install path is a tree/editable distribution that
does not run npm, and `pyproject.toml` ships `bff/static/**` as package data.

## Layout

- `src/api/board-v1-client.ts` — **generated** client (do not hand-edit; regenerate
  with `python -m workflow_app.bff.client_gen --write` from the repo root with
  `PYTHONPATH=app/src`). It is the only API surface: no hand-rolled fetch shapes.
- `src/api/useApi.ts`, `src/api/client.ts` — thin React hook + singleton client.
- `src/sse.ts` — same-origin `EventSource` on `boardV1EventsUrl()`; `board.invalidate`
  bumps `revision` for matching scopes, `error` -> `reconnecting` + 15 s polling.
- `src/App.tsx` — shell: sticky sidebar, theme toggle (`localStorage board.theme`,
  `data-theme`), bootstrap, DB-down fail-closed banner.
- `src/screens/` — Dashboard, Task list, Task detail, Projects, Settings, Helpers,
  Pending, Forms (reserved placeholder, no fake data).
- `src/components/` — Pill, Modal, MarkdownView (react-markdown + remark-gfm, no
  rehype-raw, raw HTML disabled), DbDownBanner.
- `src/test/` — Vitest + RTL tests (colocated FE tests ride impl commits).

## Read-only guarantee

The UI wires no command buttons: no POST/PUT/PATCH/DELETE is sent, and the
generated client exposes GET methods only. Slot submit, park/cancel, register and
helper save belong to Phase 4/5.

## Playwright smoke

`@playwright/test` 1.66.1 with Chromium is used by the Phase 3 smoke campaign
(`0.scratch/2027-01-01-board-bff-phase3-smoke/smoke_ui.mjs`). `npx playwright install
chromium` downloads the browser (needs network; run with escalation on this node).
