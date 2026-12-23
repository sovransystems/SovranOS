"""Ending a support session may only say "removed" after actually checking."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "app"))

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from sovranos_hub import priv_helper, server  # noqa: E402
from test_priv_helper import _start_test_server  # noqa: E402


@pytest.fixture
def support(tmp_path, monkeypatch):
    """A Hub whose helper alone knows whether the support key is installed."""
    state = {"active": True, "removable": True, "broken": False}

    def handler(subaction, _key):
        if subaction == "status":
            if state["broken"]:
                raise OSError("disk error")
            return {"active": state["active"]}
        if subaction == "disable" and state["removable"]:
            state["active"] = False
        return {"ok": True}

    # The real folder is closed to the Hub; a plain open() must not decide.
    monkeypatch.setattr(server, "SUPPORT_USER_AUTH_KEYS", str(tmp_path / "missing"))
    for name in ("SUPPORT_STATUS_FILE", "WALLET_UNLOCK_FILE", "SUPPORT_AUDIT_LOG"):
        monkeypatch.setattr(server, name, str(tmp_path / name))
    monkeypatch.setattr(server, "_apply_wallet_acls", lambda: True)
    monkeypatch.setattr(server, "_require_support_role", lambda: None)
    monkeypatch.setattr(server, "_is_authenticated", lambda *a, **k: True)
    srv, _, sock = _start_test_server(tmp_path, support_handler=handler)
    monkeypatch.setenv(priv_helper.SOCKET_ENV_VAR, sock)
    yield state, srv
    srv.stop()


def _end_session():
    client = TestClient(server.app, client=("127.0.0.1", 50000))
    return client.post("/api/support/disable").json()


def test_removed_key_is_verified(support):
    answer = _end_session()
    assert answer["verified"] is True
    assert answer["message"] == "Support access removed and verified"


def test_key_that_is_still_there_is_reported(support):
    support[0]["removable"] = False
    answer = _end_session()
    assert answer["verified"] is False
    assert "could not be verified" in answer["message"]


def test_failed_check_is_not_a_success(support):
    state, _ = support
    state.update(active=False, broken=True)
    assert server._verify_support_removed() is False


def test_unreachable_helper_is_not_a_success(support, monkeypatch, tmp_path):
    monkeypatch.setattr(priv_helper, "get_client",
                        lambda: priv_helper.PrivHelperClient(str(tmp_path / "gone.sock")))
    assert server._verify_support_removed() is False


def test_without_helper_the_file_decides(tmp_path, monkeypatch):
    monkeypatch.delenv(priv_helper.SOCKET_ENV_VAR, raising=False)
    keys = tmp_path / "authorized_keys"
    monkeypatch.setattr(server, "SUPPORT_USER_AUTH_KEYS", str(keys))
    assert server._verify_support_removed() is True
    keys.write_text("ssh-ed25519 AAAA support\n")
    assert server._verify_support_removed() is False
