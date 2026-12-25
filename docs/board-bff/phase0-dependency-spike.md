# Phase 0 dependency install spike — 2026-12-25

Status: complete. Companion to endpoint-contract v1 and separation-plan v1.
Scope: clean-venv install spike of pinned `fastapi` / `uvicorn` / `pydantic`
on the Windows shape (this node) and the documented work-PC shape (Python
3.12). No runtime dependency is relied on unverified.

## Environment

- Node: Windows, Node `v24.12.0`, Python `3.15.2`.
- `py -0p` detected environments:
  - `C:\Program Files\Python315\python3.15t.exe`
  - `C:\Program Files\Python315\python.exe`
- No Python 3.12 runtime is installed on this node (see work-PC shape).

## Windows shape (verified)

Clean venv created under gitignored scratch:
`.worktree/2026-12-22-board-bff-phase0-install-spike-contract-freeze/0.scratch/phase0-install-spike/venv-py315`

Commands:

```powershell
python -m venv "D:\Project\board-bff\.worktree\2026-12-22-board-bff-phase0-install-spike-contract-freeze\0.scratch\phase0-install-spike\venv-py315"
& "...\venv-py315\Scripts\python.exe" --version
& "...\venv-py315\Scripts\python.exe" -m pip index versions fastapi
& "...\venv-py315\Scripts\python.exe" -m pip index versions uvicorn
& "...\venv-py315\Scripts\python.exe" -m pip index versions pydantic
& "...\venv-py315\Scripts\python.exe" -m pip install "fastapi==0.168.5" "uvicorn==0.58.0" "pydantic==2.14.4"
& "...\venv-py315\Scripts\python.exe" -m pip freeze
& "...\venv-py315\Scripts\python.exe" -c "import fastapi,uvicorn,pydantic;print('fastapi',fastapi.__version__);print('uvicorn',uvicorn.__version__);print('pydantic',pydantic.__version__);print('INSTALL OK')"
```

Notes:

- Venv Python: `3.15.2`; bundled pip `26.2.2`.
- The initial sandboxed `pip index versions` failed with `WinError 10013`
  (network restricted); the escalated rerun succeeded. Package versions were
  not guessed.

Install exit code: `0` — INSTALL OK.

Resolved versions (`pip freeze`):

```text
annotated-doc==0.0.7
annotated-types==0.8.0
anyio==4.16.0
click==8.5.1
fastapi==0.168.5
h11==0.16.0
idna==3.22
opentelemetry-api==1.46.2
pydantic==2.14.4
pydantic_core==2.50.5
starlette==1.11.2
typing-inspection==0.4.5
typing_extensions==4.16.0
uvicorn==0.58.0
```

Import smoke check output (exit `0`):

```text
fastapi 0.168.5
uvicorn 0.58.0
pydantic 2.14.4
INSTALL OK
```

Outcome: **PASS — INSTALL OK**. The BFF stack is verified on the Windows
shape with pinned `fastapi==0.168.5`, `uvicorn==0.58.0`, `pydantic==2.14.4`.

## work-PC shape (Python 3.12)

Target shape: Windows work PC with Python 3.12.

Blocker commands (reproduction):

```powershell
py -3.12 --version
where.exe python3.12
python3.12 --version
```

Observed output:

- `py -3.12 --version` → exit `103`:
  ```text
  No suitable Python runtime found
  Pass --list (-0) to see all detected environments on your machine
  ```
- `where.exe python3.12` → exit `1` (not found).
- `python3.12 --version` → command not found in PowerShell.

`py -0p` lists only Python 3.15t and 3.15 on this node, so the Python 3.12
shape cannot be exercised here.

Outcome: **stdlib fallback invoked** for the unverified work-PC shape, keeping
the same endpoint contract. If the Python 3.12 clean-venv install fails on the
work PC, the BFF uses the stdlib server path under the same contract
(`endpoint-contract.md` v1); no runtime dependency is relied on unverified.
Runtime dependency versions are not claimed verified for Python 3.12.

## Summary

| Shape | Runtime | Outcome |
|---|---|---|
| Windows shape (this node) | Python 3.15.2, Node v24.12.0 | PASS — `INSTALL OK`; `fastapi==0.168.5`, `uvicorn==0.58.0`, `pydantic==2.14.4` |
| work-PC shape | Python 3.12 (not installed here) | `stdlib fallback` invoked; same contract; runtime deps not verified on 3.12 |
