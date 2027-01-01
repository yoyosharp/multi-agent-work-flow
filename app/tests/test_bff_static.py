"""Static FE serving: index, assets, SPA fallback, /api and /events never shadowed."""

from __future__ import annotations

import pytest

pytest.importorskip("fastapi")

from bff_test_support import (  # noqa: E402
    build_server,
    cleanup_test_data,
    error_payload,
    http_request,
    requires_db,
    seed_fixture,
)
from workflow_app.config import load_config  # noqa: E402
from workflow_app.db import connect  # noqa: E402

BASE = "/api/board/v1"


def test_static_dir_shipped_with_built_fe():
    from pathlib import Path

    from workflow_app.bff.static import DEFAULT_STATIC_DIR

    assert DEFAULT_STATIC_DIR.is_dir()
    index = DEFAULT_STATIC_DIR / "index.html"
    assert index.is_file()
    text = index.read_text(encoding="utf-8")
    assert '<div id="root"></div>' in text
    assets = list((DEFAULT_STATIC_DIR / "assets").glob("*"))
    assert assets, "built assets missing"
    assert any(p.suffix == ".js" for p in assets)
    assert any(p.suffix == ".css" for p in assets)


@pytest.fixture(scope="module")
def static_env(tmp_path_factory):
    eng = connect(load_config().db_dsn)
    tmp = tmp_path_factory.mktemp("bff-static")
    try:
        seed_fixture(eng, tmp)
        srv = build_server(tmp)
        try:
            yield srv
        finally:
            srv.close()
    finally:
        cleanup_test_data(eng)
        eng.close()


@requires_db
def test_index_and_spa_fallback_served(static_env):
    port = static_env.port
    for path in ("/", "/tasks", "/tasks/some-id", "/settings", "/forms"):
        result = http_request(port, path)
        assert result.status == 200, (path, result.status)
        assert (result.header("content-type") or "").startswith("text/html")
        assert '<div id="root"></div>' in result.text
        assert result.header("cache-control") == "no-cache"


@requires_db
def test_built_asset_served_with_immutable_cache(static_env):
    port = static_env.port
    from workflow_app.bff.static import DEFAULT_STATIC_DIR

    asset = next((DEFAULT_STATIC_DIR / "assets").glob("*.js"))
    result = http_request(port, f"/assets/{asset.name}")
    assert result.status == 200
    assert "javascript" in (result.header("content-type") or "")
    assert "immutable" in (result.header("cache-control") or "")
    assert len(result.body) == asset.stat().st_size


@requires_db
def test_api_and_events_never_shadowed(static_env):
    port = static_env.port
    ok = http_request(port, f"{BASE}/bootstrap")
    assert ok.status == 200
    assert ok.json()["capabilities"]["sse"] is True
    unknown = http_request(port, f"{BASE}/does-not-exist")
    assert unknown.status == 404
    assert error_payload(unknown)["code"] == "not_found"
    events = http_request(port, "/events")
    assert events.status == 404
    assert error_payload(events)["code"] == "not_found"


@requires_db
def test_static_traversal_is_refused(static_env):
    port = static_env.port
    result = http_request(port, "/..%2f..%2fapp.py")
    assert result.status == 200  # SPA fallback (file không tồn tại trong static)
    assert '<div id="root"></div>' in result.text
    direct = http_request(port, "/assets/../index.html")
    assert direct.status == 200
    assert '<div id="root"></div>' in direct.text


@requires_db
def test_asset_cache_is_immutable_only_under_assets_dir(static_env):
    """Cache immutable chỉ cho file con trực tiếp của assets/ (INFO review 528)."""
    port = static_env.port
    from workflow_app.bff.static import DEFAULT_STATIC_DIR

    index = http_request(port, "/")
    assert index.status == 200
    assert index.header("cache-control") == "no-cache"
    asset = next((DEFAULT_STATIC_DIR / "assets").glob("*.js"))
    ok = http_request(port, f"/assets/{asset.name}")
    assert ok.status == 200
    assert "immutable" in (ok.header("cache-control") or "")
