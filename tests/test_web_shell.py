"""The page's shell as the browser gets it: the service worker, the map library
loaded on demand, and the installed-app manifest."""

from __future__ import annotations

import json
import re

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def _client(tmp_path):
    s = Settings(api_token=None, config_dir=tmp_path, static_url="", published_url="", realtime_base="",
                 realtime_interval=30, static_check_interval=300, port=8080, map_download=False,
                 cta_enabled=False, allowed_hosts=("*",))
    return TestClient(create_app(s))


def test_service_worker_is_served_at_the_root_and_never_kept_stale(tmp_path):
    r = _client(tmp_path).get("/sw.js?shell=abc123")
    assert r.status_code == 200
    assert "javascript" in r.headers["content-type"]
    # Browsers check for a new worker on every visit: it must never be "immutable".
    assert r.headers["cache-control"] == "no-cache"
    # Served from / so its scope is the whole app (no Service-Worker-Allowed needed).
    assert "connect-src 'self'" in r.headers["content-security-policy"]


def test_map_library_is_named_but_not_loaded_by_the_page(tmp_path):
    page = _client(tmp_path).get("/").text
    # Not a runnable script or stylesheet: map.js loads them when the map is needed...
    assert not re.search(r'<script[^>]+type="module"[^>]*maplibre', page)
    assert not re.search(r'<link[^>]+rel="stylesheet"[^>]*maplibre', page)
    # ...from versioned addresses the server still stamps.
    assert re.search(r'id="maplibre-js" type="x-lazy" src="vendor/maplibre@[0-9a-f]{10}/global\.mjs"', page)
    assert re.search(r'id="maplibre-css" rel="x-lazy-stylesheet" href="vendor/maplibre@[0-9a-f]{10}/maplibre-gl\.css"', page)
    assert re.search(r'id="basemaps-js" type="x-lazy" src="vendor/protomaps@[0-9a-f]{10}/basemaps\.js"', page)


def test_manifest_has_an_id_and_a_real_maskable_icon(tmp_path):
    c = _client(tmp_path)
    m = json.loads(c.get("/manifest.webmanifest").text)
    assert m["id"] == "/" and m["description"]
    maskable = [i for i in m["icons"] if "maskable" in i.get("purpose", "")]
    assert maskable and all(i["src"] != "icon-512.png" for i in maskable)
    for icon in m["icons"]:
        assert c.get("/" + icon["src"]).status_code == 200
