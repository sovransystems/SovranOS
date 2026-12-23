"""Lightning wallets must unlock although only root can read their password."""

from __future__ import annotations

import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "app"))

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from sovranos_hub import priv_helper  # noqa: E402
from sovranos_hub.routers import nwc  # noqa: E402
from test_priv_helper import _start_test_server  # noqa: E402


class AlbyHubError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class Manager:
    """Stands in for sovran_nwc's AlbyHubManager (same constructor argument)."""

    logins: list[str | None] = []

    def __init__(self, unlock_password=None):
        self.logins.append(unlock_password)

    def list_wallets(self, _domain):
        return [{"id": "1", "name": "Phone"}]


@pytest.fixture
def hub(tmp_path, monkeypatch):
    """The wallet API with a real helper; returns a client and the password file."""
    monkeypatch.setattr(Manager, "logins", [])
    backend = ModuleType("nwc_hub_manager")
    backend.AlbyHubError, backend.AlbyHubManager = AlbyHubError, Manager
    monkeypatch.setattr(nwc, "_nwc_mgr", backend)
    nwc._wallet_manager_for.cache_clear()
    password = tmp_path / nwc.NWC_UNLOCK_PASSWORD_FILE.lstrip("/")
    password.parent.mkdir(parents=True)
    password.write_text("unlock-me\n")
    srv, _, sock = _start_test_server(tmp_path)
    monkeypatch.setenv(priv_helper.SOCKET_ENV_VAR, sock)
    app = FastAPI()
    app.include_router(nwc.create_router(validate_domain=bool))
    yield TestClient(app), password
    srv.stop()


def test_wallets_are_unlocked_through_the_helper(hub):
    client, _ = hub
    for _ in range(2):
        answer = client.get("/api/nwc/wallets")
        assert answer.status_code == 200
        assert answer.json()["wallets"][0]["name"] == "Phone"
    assert Manager.logins == ["unlock-me"]  # one login, kept for later requests


def test_a_new_password_is_picked_up(hub):
    client, password = hub
    client.get("/api/nwc/wallets")
    password.write_text("changed\n")
    client.get("/api/nwc/wallets")
    assert Manager.logins == ["unlock-me", "changed"]


def test_a_missing_password_is_a_clear_error_and_recovers(hub):
    client, password = hub
    password.unlink()
    answer = client.get("/api/nwc/wallets")
    assert answer.status_code == 503
    assert answer.json()["error"] == "unlock_password_unavailable"
    assert "press Refresh" in answer.json()["message"]
    password.write_text("unlock-me\n")
    assert client.get("/api/nwc/wallets").status_code == 200


def test_every_wallet_action_uses_the_helper():
    source = (REPO / "app/sovranos_hub/routers/nwc.py").read_text()
    assert source.count("mgr.get_manager()") == 1  # only when there is no helper
