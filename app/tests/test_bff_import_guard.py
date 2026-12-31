"""AC1 packaging pins and import-guard tests for the BFF board extra."""

from __future__ import annotations

import ast
import importlib.metadata
import json
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

APP_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = APP_ROOT / "src" / "workflow_app"

BOARD_PINS = {
    "fastapi": "0.168.5",
    "uvicorn": "0.58.0",
    "pydantic": "2.14.4",
}

_IMPORT_PROBE = r"""
import importlib
import json
import sys

blocked = set(json.loads(sys.argv[1]))

class _Blocker:
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".")[0] in blocked:
            raise ImportError("blocked " + fullname)
        return None

sys.meta_path.insert(0, _Blocker())
results = {}
for module in (
    "workflow_app.board_views",
    "workflow_app.board",
    "workflow_app.daemon",
    "workflow_app.bff",
    "workflow_app.cli",
    "workflow_app.mcp_server",
):
    try:
        importlib.import_module(module)
        results[module] = "ok"
    except Exception as exc:  # noqa: BLE001 - report the exact failure
        results[module] = f"{type(exc).__name__}: {exc}"
print(json.dumps(results))
"""


def _probe_imports(blocked: list[str]) -> dict[str, str]:
    env = dict(__import__("os").environ)
    env["PYTHONPATH"] = str(APP_ROOT / "src")
    completed = subprocess.run(
        [sys.executable, "-c", _IMPORT_PROBE, json.dumps(blocked)],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout.strip().splitlines()[-1])


def test_board_extra_pins_declared_in_pyproject():
    data = tomllib.loads((APP_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    board_extra = data["project"]["optional-dependencies"]["board"]
    assert set(board_extra) == {
        f"{name}=={version}" for name, version in BOARD_PINS.items()
    }
    assert "fastapi" not in " ".join(
        data["project"].get("dependencies", [])
    )


def test_board_extra_installed_versions_match_pins():
    installed: dict[str, str] = {}
    missing: list[str] = []
    for name in BOARD_PINS:
        try:
            installed[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            missing.append(name)
    if missing:
        pytest.skip(f"board extra not installed: {', '.join(missing)}")
    assert installed == BOARD_PINS


def test_guard_blocks_all_three_keeps_board_views_board_daemon_importable():
    results = _probe_imports(["fastapi", "uvicorn", "pydantic"])
    assert results["workflow_app.board_views"] == "ok"
    assert results["workflow_app.board"] == "ok"
    assert results["workflow_app.daemon"] == "ok"
    assert results["workflow_app.bff"].startswith("ImportError")
    # Core CLI/MCP currently depend on mcp -> pydantic (Fn-AC1 narrowed guard).
    assert results["workflow_app.cli"].startswith("ImportError")
    assert results["workflow_app.mcp_server"].startswith("ImportError")


def test_guard_blocks_fastapi_uvicorn_keeps_core_cli_mcp_daemon_importable():
    results = _probe_imports(["fastapi", "uvicorn"])
    for module in (
        "workflow_app.board_views",
        "workflow_app.board",
        "workflow_app.daemon",
        "workflow_app.cli",
        "workflow_app.mcp_server",
    ):
        assert results[module] == "ok", (module, results[module])
    assert results["workflow_app.bff"].startswith("ImportError")


def _imported_roots(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                roots.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            roots.add(node.module.split(".")[0])
    return roots


def test_no_web_framework_imports_in_board_views_board_mcp_daemon():
    paths = [
        SRC_ROOT / "board.py",
        SRC_ROOT / "mcp_server.py",
        SRC_ROOT / "daemon.py",
        *sorted((SRC_ROOT / "board_views").glob("*.py")),
    ]
    assert paths
    for path in paths:
        roots = _imported_roots(path)
        assert not roots & {"fastapi", "pydantic", "uvicorn", "starlette"}, (
            path,
            roots & {"fastapi", "pydantic", "uvicorn", "starlette"},
        )


def test_cli_imports_bff_lazily_only_inside_cmd_bff():
    path = SRC_ROOT / "cli.py"
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    parents: dict[ast.AST, ast.AST] = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[child] = parent
    bff_imports: list[tuple[str, str | None]] = []
    for node in ast.walk(tree):
        modules: list[str] = []
        if isinstance(node, ast.ImportFrom) and node.module:
            modules.append(node.module)
        elif isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
        for module in modules:
            if module == "workflow_app.bff" or module.startswith(
                "workflow_app.bff."
            ):
                owner = parents.get(node)
                owner_name = None
                while owner is not None:
                    if isinstance(owner, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        owner_name = owner.name
                        break
                    owner = parents.get(owner)
                bff_imports.append((module, owner_name))
    assert bff_imports == [("workflow_app.bff", "cmd_bff")]
