"""BH-IB-5 regression surface: Host/Origin/body-cap/no-CORS on BFF."""
import pytest

pytestmark = [pytest.mark.p0, pytest.mark.preview]
BASE = "/api/board/v1"


def test_foreign_host_refused(bff):
    status, _, body = bff("GET", f"{BASE}/bootstrap", raw_host="evil.example:80")
    assert status in (400, 403), (status, body)


def test_foreign_origin_refused(bff):
    status, _, body = bff("GET", f"{BASE}/bootstrap",
                          headers={"Origin": "http://evil.example"})
    assert status in (400, 403), (status, body)


def test_no_cors_allow_origin(bff):
    _, headers, _ = bff("GET", f"{BASE}/bootstrap",
                        headers={"Origin": f"http://127.0.0.1:{bff.port}"})
    assert headers.get("Access-Control-Allow-Origin") in (None, "")


def test_oversized_body_refused(bff):
    status, _, body = bff("POST", f"{BASE}/bootstrap",
                          body=b"x" * (300 * 1024),
                          headers={"Content-Type": "application/json"})
    assert status in (400, 403, 405, 413, 422), (status, str(body)[:200])
    assert status != 200


def test_write_without_csrf_never_succeeds(bff):
    """Phase 4 commands must require CSRF; pre-Phase4 POST must not mutate."""
    tid = bff.seed["task_id"]
    for path in (f"{BASE}/tasks/{tid}/slots", f"{BASE}/tasks/{tid}/cancel",
                 f"{BASE}/pending-area/decide"):
        status, _, _ = bff("POST", path, body={})
        assert status in (400, 403, 404, 405, 409, 422), (path, status)


def test_bootstrap_sets_csrf_cookie_strict(bff):
    status, headers, _ = bff("GET", f"{BASE}/bootstrap")
    assert status == 200
    cookie = headers.get("Set-Cookie", "")
    assert "SameSite=Strict" in cookie and "HttpOnly" in cookie, cookie


def test_method_hygiene_delete_put_patch(bff):
    for method in ("DELETE", "PUT", "PATCH"):
        status, _, _ = bff(method, f"{BASE}/tasks")
        assert status in (404, 405), (method, status)


def test_artifact_traversal_refused(bff):
    tid = bff.seed["task_id"]
    for aid in ("..%2f..%2fetc%2fpasswd", "999999"):
        status, _, body = bff(
            "GET", f"{BASE}/tasks/{tid}/artifacts/{aid}/content")
        assert status in (400, 404, 422), (aid, status)
        assert "root:" not in str(body)


def test_settings_no_secret_leak(bff):
    status, _, body = bff("GET", f"{BASE}/settings")
    assert status == 200
    text = str(body).lower()
    assert "db_password" not in text and "password=" not in text
