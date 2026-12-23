"""Signing out on the computer holds until the next sign-in there.

The desktop icon opens /auto-login, which signs in without a password. The
desktop never locks itself, so the icon must not undo a sign-out.
"""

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


@pytest.fixture(autouse=True)
def hub(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "DESKTOP_SIGNED_OUT_FILE", str(tmp_path / "state/signed-out"))
    monkeypatch.setattr(server, "SESSIONS_FILE", str(tmp_path / "sessions.json"))
    monkeypatch.setattr(server, "_sessions", {})
    monkeypatch.setattr(server, "_sessions_loaded", True)
    monkeypatch.setattr(server, "_check_password", lambda pw: pw == "right")
    monkeypatch.setattr(server, "_record_failure", lambda ip: 0.0)


def _browser(host="127.0.0.1"):
    return TestClient(
        server.app,
        base_url="http://localhost:8937",
        client=(host, 50000),
        follow_redirects=False,
    )


def _open_icon(browser):
    """Where the desktop icon leads."""
    return browser.get("/auto-login").headers["location"]


def test_closing_the_window_without_signing_out_keeps_automatic_sign_in():
    browser = _browser()
    assert _open_icon(browser) == "/"
    assert _open_icon(browser) == "/"


def test_sign_out_holds_when_the_window_is_opened_again():
    browser = _browser()
    _open_icon(browser)
    assert browser.post("/api/logout").status_code == 200
    assert _open_icon(browser) == "/login"
    assert _open_icon(browser) == "/login"
    assert browser.get("/", headers={"accept": "text/html"}).headers["location"] == "/login"


def test_another_browser_on_the_computer_cannot_get_around_it():
    browser = _browser()
    _open_icon(browser)
    browser.post("/api/logout")
    assert _open_icon(_browser()) == "/login"


def test_signing_in_brings_automatic_sign_in_back():
    browser = _browser()
    _open_icon(browser)
    browser.post("/api/logout")
    assert browser.post("/api/login", json={"password": "wrong"}).status_code == 401
    assert _open_icon(browser) == "/login"
    assert browser.post("/api/login", json={"password": "right"}).status_code == 200
    assert _open_icon(browser) == "/"


def test_other_devices_do_not_change_the_computer():
    phone = _browser("192.168.1.20")
    assert phone.post("/api/login", json={"password": "right"}).status_code == 200
    phone.post("/api/logout")
    desktop = _browser()
    assert _open_icon(desktop) == "/"

    desktop.post("/api/logout")
    phone.post("/api/login", json={"password": "right"})
    assert _open_icon(desktop) == "/login"
    assert phone.get("/auto-login").status_code == 403


def test_request_without_a_session_cannot_sign_the_computer_out():
    assert _browser().post("/api/logout").status_code == 401
    assert _open_icon(_browser()) == "/"


def test_cookie_of_an_old_version_does_not_lock_the_icon():
    browser = _browser()
    browser.cookies.set("hub_manual_logout", "1")
    assert _open_icon(browser) == "/"
