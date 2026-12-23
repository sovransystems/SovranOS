"""Ending a support session must also disconnect whoever is logged in."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import types
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "app"))

from sovranos_hub import priv_helper  # noqa: E402

SUPPORT_UID = 990


class Machine:
    """A stand-in for /proc, kill and loginctl."""

    def __init__(self, root: Path):
        self.root = root
        self.killed: list[int] = []
        self.commands: list[list[str]] = []
        self.sleeps = 0
        self.immortal = False
        self.late_login = False

    def start(self, pid: int, *uids: int, state: str = "S (sleeping)") -> None:
        (self.root / str(pid)).mkdir()
        (self.root / str(pid) / "status").write_text(
            f"Name:\tx\nState:\t{state}\nUid:\t" + "\t".join(map(str, uids)) + "\n")

    def kill(self, pid: int, sig: int) -> None:
        assert sig == signal.SIGKILL
        self.killed.append(pid)
        if not self.immortal:
            shutil.rmtree(self.root / str(pid))

    def run(self, cmd, **_kwargs):
        self.commands.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    def sleep(self, _seconds: float) -> None:
        self.sleeps += 1
        if self.late_login and self.sleeps == 1:
            self.start(77, *[SUPPORT_UID] * 4)

    def disconnect(self) -> bool:
        return priv_helper._disconnect_user(
            "sovran-support", run_cmd=self.run, proc_root=str(self.root),
            kill=self.kill, sleep=self.sleep)


@pytest.fixture
def machine(tmp_path, monkeypatch):
    monkeypatch.setattr(priv_helper.pwd, "getpwnam",
                        lambda _name: types.SimpleNamespace(pw_uid=SUPPORT_UID))
    m = Machine(tmp_path)
    m.start(1, 0, 0, 0, 0)
    m.start(50, 1000, 1000, 1000, 1000)
    m.start(51, 9900, 9900, 9900, 9900)
    (tmp_path / "meminfo").write_text("")
    return m


def test_only_support_is_disconnected(machine):
    machine.start(60, *[SUPPORT_UID] * 4)
    machine.start(61, SUPPORT_UID, 0, 0, 0)  # started by support through sudo
    assert machine.disconnect() is True
    assert sorted(machine.killed) == [60, 61]
    assert machine.commands == [["loginctl", "terminate-user", "sovran-support"]]


def test_nobody_logged_in(machine):
    assert machine.disconnect() is True
    assert machine.killed == []


def test_login_accepted_at_the_last_moment(machine):
    machine.late_login = True
    assert machine.disconnect() is True
    assert machine.killed == [77]


def test_finished_process_does_not_count(machine):
    machine.start(60, *[SUPPORT_UID] * 4, state="Z (zombie)")
    assert machine.disconnect() is True
    assert machine.killed == []


def test_process_that_stays_is_reported(machine):
    machine.start(60, *[SUPPORT_UID] * 4)
    machine.immortal = True
    assert machine.disconnect() is False


def test_works_without_loginctl(machine, monkeypatch):
    def missing(*_a, **_k):
        raise FileNotFoundError("loginctl")
    machine.run = missing
    machine.start(60, *[SUPPORT_UID] * 4)
    assert machine.disconnect() is True


def test_never_ends_root_processes(machine, monkeypatch):
    monkeypatch.setattr(priv_helper.pwd, "getpwnam",
                        lambda _name: types.SimpleNamespace(pw_uid=0))
    assert machine.disconnect() is False
    assert machine.killed == [] and machine.commands == []


def test_real_process_list():
    assert os.getpid() in priv_helper._user_processes(os.getuid())
    assert os.getpid() not in priv_helper._user_processes(4_000_000)


def test_helper_disconnects_after_removing_the_key(monkeypatch):
    steps = []
    monkeypatch.setattr(priv_helper.os, "remove", lambda path: steps.append("key"))
    monkeypatch.setattr(priv_helper, "_disconnect_user",
                        lambda user, **_k: steps.append(user) or True)
    answer = priv_helper.PrivHelperDispatcher()._op_support_session({"subaction": "disable"})
    assert answer == {"ok": True, "disconnected": True}
    assert steps == ["key", "key", "sovran-support"]


@pytest.mark.parametrize("status, gone", [
    ({"active": False, "connected": False}, True),
    ({"active": False, "connected": True}, False),
    ({"active": True, "connected": False}, False),
])
def test_hub_only_confirms_when_support_is_disconnected(monkeypatch, status, gone):
    pytest.importorskip("fastapi")
    from sovranos_hub import server
    monkeypatch.setattr(priv_helper, "get_client", lambda: types.SimpleNamespace(
        support_session=lambda _sub: status))
    assert server._verify_support_removed() is gone
