"""The Hub must open quickly, also on old hardware: regression tests."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "app"))

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from sovranos_hub import server  # noqa: E402


@pytest.mark.parametrize("path", ["/api/ping", "/login", "/static/sovran-hub-icon.svg"])
def test_responses_never_ask_the_browser_to_wipe_its_cache(path):
    # Chromium stalls every response that carries Clear-Site-Data.
    client = TestClient(server.app, client=("127.0.0.1", 50000))
    res = client.get(path)
    assert res.status_code == 200
    assert "clear-site-data" not in res.headers
    assert "no-store" in res.headers["cache-control"]


def test_launcher_waits_for_the_hub_before_opening_the_browser():
    nix = (REPO / "modules/core/sovran-hub.nix").read_text()
    start = nix.index("hub-brave-wrapper = pkgs.writeShellScript")
    wrapper = nix[start:nix.index("hub-autolaunch-script =", start)]
    assert wrapper.index("until hub_ready") < wrapper.index("brave-origin --app=")
    assert "/api/ping" in wrapper
