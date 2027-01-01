"""Phase 4 commands: PROPOSED until routes merge, then real assertions.

Guide v5: slot one-Submit + stale rollback (base_updated_at required,
422 on omission), gates, park/resume/cancel, spawn intent, pending
decide, node pause; CSRF X-Board-CSRF; 10-min idempotency.
"""
import pytest

pytestmark = [pytest.mark.p1, pytest.mark.preview, pytest.mark.phase4]
BASE = "/api/board/v1"


@pytest.fixture(scope="module")
def command_paths(bff):
    import json, os
    from pathlib import Path
    target = Path(os.environ.get("WF_TARGET",
                    Path(__file__).resolve().parents[2]))
    candidates = [c for c in target.glob("**/*.openapi.json") if ".venv" not in str(c)]
    paths = json.loads(candidates[0].read_text()).get("paths", {}) \
        if candidates else {}
    posts = {p for p, ops in paths.items()
             if any(m in ops for m in ("post", "put", "patch"))}
    if not posts:
        pytest.skip("PROPOSED: Phase 4 command routes not merged yet")
    return posts


def test_command_surface_exists(command_paths):
    assert command_paths, "no command routes in OpenAPI"


def test_commands_require_csrf(bff, command_paths):
    tid = bff.seed["task_id"]
    for path in sorted(command_paths):
        concrete = path.replace("{task_id}", tid)
        if "{" in concrete:
            continue
        status, _, _ = bff("POST", concrete, body={})
        assert status in (400, 403, 409, 422), (concrete, status)
