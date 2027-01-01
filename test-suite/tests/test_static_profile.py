"""No-DB profile checks on target tree. Known bugs: strict xfail + BH id."""
import os
import re
from pathlib import Path

import pytest

TARGET = Path(os.environ.get(
    "WF_TARGET", Path(__file__).resolve().parents[2])).resolve()
pytestmark = pytest.mark.p0


def _read(p):
    f = TARGET / p
    return f.read_text(encoding="utf-8", errors="replace") if f.exists() else ""


def test_bff_package_present():
    assert (TARGET / "app/src/workflow_app/bff/routes.py").exists()


def test_fe_static_assets_referenced():
    index = _read("app/src/workflow_app/bff/static/index.html")
    assert "assets/" in index
    assets = list((TARGET / "app/src/workflow_app/bff/static/assets").glob("*"))
    assert assets, "no built FE assets shipped"


@pytest.mark.xfail(strict=True, reason="BH-IB-1 reviewer entry points boot deleted role")
def test_no_reviewer_entry_points():
    hits = []
    for p in ("app/bootstrap/commands/reviewer.md",
              "app/bootstrap/codex/skills/reviewer/SKILL.md"):
        if (TARGET / p).exists():
            hits.append(p)
    assert not hits, hits


@pytest.mark.xfail(strict=True, reason="BH-IB-13 README/ADOPT stale version+tool count")
def test_readme_matches_package_version():
    version = re.search(r'^version = "([^"]+)"',
                        _read("app/pyproject.toml"), re.M).group(1)
    assert version in _read("README.md").splitlines()[0] or \
        f"v{version}" in _read("README.md")[:400]
