"""The dashboard must stay light on old hardware: regression tests."""

from __future__ import annotations

import asyncio
import re
import sys
import threading
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "app"))

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from sovranos_hub import server  # noqa: E402
from sovranos_hub.routers import services  # noqa: E402

HUB = REPO / "app/sovranos_hub"
CSS = "/static/css/base.css"


# ── Browser caching ───────────────────────────────────────────────────────────

def _cache_control(path: str) -> str:
    client = TestClient(server.app, client=("127.0.0.1", 50000))
    return client.get(path, follow_redirects=False).headers["cache-control"]


def test_files_of_this_build_are_kept_by_the_browser():
    assert "immutable" in _cache_control(f"{CSS}?v={server.ASSET_VERSION}")


@pytest.mark.parametrize("path", [
    CSS,                                                   # no version
    f"{CSS}?v=older-build",                                # other version
    f"/static/css/missing.css?v={server.ASSET_VERSION}",   # 404
    f"/static/js/tiles.js?v={server.ASSET_VERSION}",       # signed out: 401
    f"/api/ping?v={server.ASSET_VERSION}",                 # live data
])
def test_everything_else_is_never_kept(path):
    assert "no-store" in _cache_control(path)


def test_dashboard_asks_for_versioned_files_only():
    html = (HUB / "templates/index.html").read_text()
    for url in re.findall(r'(?:src|href)="(/static/[^"]+)"', html):
        assert url.endswith("?v={{ asset_version }}"), url
    for js in (HUB / "static/js").glob("*.js"):
        for line in js.read_text().splitlines():
            assert "/static/icons/" not in line or "?v=" in line, (js.name, line.strip())


# ── Slow lookups ──────────────────────────────────────────────────────────────

def test_slow_lookup_does_not_hold_up_the_dashboard(monkeypatch):
    monkeypatch.setattr(services, "_SLOW_PROBE_WAIT", 0.05)
    release, calls = threading.Event(), []

    def slow():
        calls.append(1)
        release.wait(10)
        return "new"

    async def scenario():
        first = await services._quick_answer("slow-test", "last known", slow)
        second = await services._quick_answer("slow-test", "last known", slow)
        release.set()
        monkeypatch.setattr(services, "_SLOW_PROBE_WAIT", 10)
        return first, second, await services._quick_answer("slow-test", "last known", slow)

    first, second, third = asyncio.run(scenario())
    # "last known" proves it did not wait: the lookup could not finish before
    # release was set.
    assert (first, second, third) == ("last known", "last known", "new")
    assert len(calls) == 1  # later requests joined the running lookup


def test_failed_lookup_falls_back_to_the_last_known_answer():
    def broken():
        raise OSError("no network")
    assert asyncio.run(services._quick_answer("broken-test", ["1.2.3.4"], broken)) == ["1.2.3.4"]


# ── Idle CPU ──────────────────────────────────────────────────────────────────

def test_background_glow_stays_still():
    # The Hub's browser has no GPU: endless motion here costs CPU all day.
    css = (HUB / "static/css/layout.css").read_text()
    for rule in re.findall(r"\.orb[^{]*\{[^}]*\}", css):
        assert "animation" not in rule, rule
