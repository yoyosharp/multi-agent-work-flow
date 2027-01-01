"""V-02: BFF contract reads on isolated stack (Phase 2/3 surface)."""
import pytest

pytestmark = [pytest.mark.p0, pytest.mark.preview]
BASE = "/api/board/v1"
READS = ["bootstrap", "dashboard", "tasks", "gates/pending", "summary",
         "ledger", "control-summary", "status", "projects",
         "projects/registration-options", "settings", "helpers",
         "pending-area"]


@pytest.mark.parametrize("path", READS)
def test_read_ok(bff, path):
    status, headers, body = bff("GET", f"{BASE}/{path}")
    assert status == 200, (path, body)
    assert isinstance(body, dict), path


def test_task_detail_and_trace(bff):
    tid = bff.seed["task_id"]
    status, _, body = bff("GET", f"{BASE}/tasks/{tid}")
    assert status == 200 and tid in str(body)
    status, _, body = bff("GET", f"{BASE}/tasks/{tid}/trace?limit=2")
    assert status == 200


def test_task_list_contains_fixture_only(bff):
    status, _, body = bff("GET", f"{BASE}/tasks?project_id={bff.seed['project']}")
    assert status == 200 and bff.seed["task_id"] in str(body)


def test_not_found_error_shape(bff):
    status, _, body = bff("GET", f"{BASE}/tasks/no-such-task-xyz")
    assert status == 404
    assert isinstance(body, dict) and ("error" in body or "code" in body
                                       or "detail" in body), body


@pytest.mark.xfail(strict=True, reason="BH-TS-1 bad limit silently ignored, 200 with default page")
def test_bad_query_is_422_not_500(bff):
    status, _, body = bff("GET", f"{BASE}/tasks?limit=not-a-number")
    assert status in (400, 422), (status, body)


def test_summary_csv(bff):
    status, headers, body = bff("GET", f"{BASE}/summary.csv")
    assert status == 200 and isinstance(body, str)


def test_static_index_and_assets(bff):
    status, _, body = bff("GET", "/")
    assert status == 200 and "<" in str(body)
    assert "/assets/" in str(body) or "assets/" in str(body)


def test_openapi_lists_contract_paths(bff):
    import json, os
    from pathlib import Path
    target = Path(os.environ.get("WF_TARGET",
                    Path(__file__).resolve().parents[2]))
    candidates = [c for c in target.glob("**/*.openapi.json") if ".venv" not in str(c)]
    assert candidates, "no committed openapi json in target"
    body = json.loads(candidates[0].read_text())
    paths = body.get("paths", {})
    for p in READS:
        assert f"{BASE}/{p}" in paths, p
