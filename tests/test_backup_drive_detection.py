"""External drives are found although only the desktop user may see them."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "app"))

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from sovranos_hub import backup_ops, priv_helper, server  # noqa: E402
from test_priv_helper import _start_test_server  # noqa: E402


@pytest.fixture
def media(tmp_path, monkeypatch):
    """/run/media as only the helper sees it."""
    root = tmp_path / "run/media"
    (root / "free/My Backup").mkdir(parents=True)
    (root / "free/BTCEcoandBackup").mkdir()
    srv, _, sock = _start_test_server(tmp_path)
    monkeypatch.setenv(priv_helper.SOCKET_ENV_VAR, sock)
    # What the Hub itself gets from a folder it may not list.
    direct = backup_ops.detect_external_drives
    monkeypatch.setattr(
        backup_ops, "detect_external_drives",
        lambda media_root=backup_ops.MEDIA_ROOT:
            [] if media_root == backup_ops.MEDIA_ROOT else direct(media_root),
    )
    monkeypatch.setattr(server, "_is_authenticated", lambda *a, **k: True)
    yield root
    srv.stop()


def _drives():
    client = TestClient(server.app, client=("127.0.0.1", 50000))
    return client.get("/api/backup/drives").json()["drives"]


def test_external_drive_is_found_and_internal_one_is_not(media):
    drives = _drives()
    assert [d["name"] for d in drives] == ["My Backup"]
    assert drives[0]["path"] == str(media / "free/My Backup")
    assert {"free_gb", "total_gb", "fstype"} <= drives[0].keys()


def test_no_drive(media):
    (media / "free/My Backup").rmdir()
    assert _drives() == []


def test_unreachable_helper_does_not_break_the_page(media, monkeypatch, tmp_path):
    monkeypatch.setenv(priv_helper.SOCKET_ENV_VAR, str(tmp_path / "gone.sock"))
    assert _drives() == []
