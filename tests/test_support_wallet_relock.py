"""Wallet access given to support must end when its time runs out."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "app"))

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from sovranos_hub import priv_helper, server  # noqa: E402
from test_priv_helper import _start_test_server  # noqa: E402


class Wallets:
    """Stands in for setfacl: records whether support is locked out."""

    def __init__(self):
        self.locked = True
        self.broken = False
        self.record_seen_when_opened = None

    def setfacl(self, cmd, **_kwargs):
        if self.broken:
            return subprocess.CompletedProcess(cmd, 1, "", "failed")
        self.locked = "-m" in cmd
        if not self.locked:
            self.record_seen_when_opened = Path(server.WALLET_UNLOCK_FILE).exists()
        return subprocess.CompletedProcess(cmd, 0, "", "")


@pytest.fixture
def wallets(tmp_path, monkeypatch):
    state = Wallets()
    for name in ("SUPPORT_STATUS_FILE", "WALLET_UNLOCK_FILE",
                 "OLD_WALLET_UNLOCK_FILE", "SUPPORT_AUDIT_LOG"):
        monkeypatch.setattr(server, name, str(tmp_path / name))
    monkeypatch.setattr(server, "_require_support_role", lambda: None)
    monkeypatch.setattr(server, "_is_authenticated", lambda *a, **k: True)
    monkeypatch.setattr(server, "_is_sshd_feature_enabled", lambda: True)
    monkeypatch.setattr(priv_helper, "WALLET_PROTECTED_PATHS", (str(tmp_path),))
    srv, _, sock = _start_test_server(
        tmp_path, run_cmd=state.setfacl,
        support_handler=lambda *_: {"active": True, "ok": True},
    )
    monkeypatch.setenv(priv_helper.SOCKET_ENV_VAR, sock)
    # Record timers instead of running them.
    state.delays = []
    monkeypatch.setattr(server, "_schedule_wallet_lock_check", state.delays.append)
    yield state
    srv.stop()


def _client():
    return TestClient(server.app, client=("127.0.0.1", 50000))


def _grant():
    answer = _client().post("/api/support/wallet-unlock", json={"duration": 300})
    assert answer.status_code == 200, answer.text


def _status():
    return _client().get("/api/support/status").json()


def _time_runs_out(monkeypatch):
    now = time.time()
    monkeypatch.setattr(server.time, "time", lambda: now + 301)


def test_grant_is_shown_and_has_a_deadline_before_files_open(wallets):
    _grant()
    assert wallets.locked is False
    assert wallets.record_seen_when_opened is True
    assert wallets.delays == [300]
    status = _status()
    assert status["wallet_unlocked"] is True
    assert status["wallet_unlocked_until"] > time.time()


def test_timer_locks_without_the_support_window_open(wallets, monkeypatch):
    _grant()
    server._check_wallet_lock()
    assert wallets.locked is False
    _time_runs_out(monkeypatch)
    server._check_wallet_lock()
    assert wallets.locked is True
    assert _status()["wallet_unlocked"] is False


def test_real_timer_fires(wallets, monkeypatch):
    import threading
    monkeypatch.undo()
    fired = threading.Event()
    monkeypatch.setattr(server, "_check_wallet_lock", fired.set)
    server._schedule_wallet_lock_check(0)
    assert fired.wait(30)


def test_grant_left_open_by_the_old_version_is_locked(wallets):
    wallets.locked = False
    old = Path(server.OLD_WALLET_UNLOCK_FILE)
    old.write_text(json.dumps({"expires_at": time.time() + 9999}))
    server._check_wallet_lock()
    assert wallets.locked is True
    assert not old.exists()


def test_damaged_record_locks(wallets):
    _grant()
    Path(server.WALLET_UNLOCK_FILE).write_text("{")
    server._check_wallet_lock()
    assert wallets.locked is True


def test_failed_lock_is_reported_and_retried(wallets, monkeypatch):
    _grant()
    _time_runs_out(monkeypatch)
    wallets.broken = True
    wallets.delays.clear()
    server._check_wallet_lock()
    server._check_wallet_lock()
    assert wallets.delays == [server._WALLET_LOCK_CHECK_SECONDS] * 2
    status = _status()
    assert status["wallet_unlocked"] is True
    assert status["wallet_relock_failed"] is True
    log = Path(server.SUPPORT_AUDIT_LOG).read_text()
    assert log.count("WALLET_RELOCK_FAILED") == 1

    wallets.broken = False
    server._check_wallet_lock()
    assert wallets.locked is True
    assert _status()["wallet_unlocked"] is False


def test_lock_button(wallets):
    _grant()
    wallets.broken = True
    assert _client().post("/api/support/wallet-lock").status_code == 500
    wallets.broken = False
    assert _client().post("/api/support/wallet-lock").status_code == 200
    assert wallets.locked is True


def test_ending_the_session_locks(wallets):
    _grant()
    assert server._disable_support() is True
    assert wallets.locked is True
    assert not Path(server.WALLET_UNLOCK_FILE).exists()


def test_unreachable_helper_does_not_lose_the_record(wallets, monkeypatch, tmp_path):
    _grant()
    _time_runs_out(monkeypatch)
    monkeypatch.setenv(priv_helper.SOCKET_ENV_VAR, str(tmp_path / "gone.sock"))
    server._check_wallet_lock()
    assert Path(server.WALLET_UNLOCK_FILE).exists()


def test_startup_checks_the_lock(wallets, monkeypatch):
    monkeypatch.setattr(server, "_support_role_available", lambda: True)
    monkeypatch.setattr(server, "_migrate_legacy_njalla_script", lambda: None)
    monkeypatch.setattr(server, "_remove_legacy_root_support_key", lambda: False)
    import asyncio
    asyncio.run(server._startup_security_migrations())
    assert wallets.delays == [0]
