"""System Passwords tile: regression tests."""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "app"))

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from sovranos_hub import priv_helper, server  # noqa: E402
from sovranos_hub import system_password as sp  # noqa: E402

FREE = {"label": "Free", "file": sp.DISPLAY_FILE}
ROOT = {"label": "Root", "file": sp.ROOT_DISPLAY_FILE}
COMMANDS = re.compile(r"sudo|passwd|terminal|ssh |journalctl|security reset", re.I)


@pytest.fixture
def helper(tmp_path, monkeypatch):
    """A real helper on a real socket, with fake password files and shadow."""
    shadow = {"free": "free-secret-1", "root": "root-secret-1"}
    files = {"DISPLAY_FILE": "free", "ROOT_DISPLAY_FILE": "root"}
    saved = {}
    for attr, user in files.items():
        path = tmp_path / f"{user}-password"
        path.write_text(shadow[user] + "\n")
        saved[user] = path
    monkeypatch.setattr(sp, "_read_secret", lambda p: (
        saved["free"].read_text().strip() if p == sp.DISPLAY_FILE
        else saved["root"].read_text().strip() if p == sp.ROOT_DISPLAY_FILE else None))
    monkeypatch.setattr(sp, "verify_system_password",
                        lambda pw, user="free": shadow[user] == pw)
    ops = []
    real = priv_helper.PrivHelperClient.call
    monkeypatch.setattr(priv_helper.PrivHelperClient, "call",
                        lambda self, op, *a, **k: (ops.append(op), real(self, op, *a, **k))[1])
    from test_priv_helper import _start_test_server
    srv, _, sock = _start_test_server(tmp_path)
    monkeypatch.setenv(priv_helper.SOCKET_ENV_VAR, sock)
    yield shadow, ops
    srv.stop()


def test_passwords_are_shown_through_the_helper(helper):
    _, ops = helper
    assert server._resolve_credential(FREE)["value"] == "free-secret-1"
    assert server._resolve_credential(ROOT)["value"] == "root-secret-1"
    assert ops == ["read_display_password"] * 2


def test_outdated_copy_is_hidden_with_a_plain_explanation(helper):
    shadow, _ = helper
    shadow.update(free="changed-elsewhere", root="changed-elsewhere")
    for cred in (FREE, ROOT):
        res = server._resolve_credential(cred)
        assert res["unknown"] is True and res["value"] == ""
        assert not COMMANDS.search(res["hint"]), res["hint"]


def test_helper_failure_is_not_reported_as_a_missing_password(helper, monkeypatch):
    def boom(*_a, **_k):
        raise priv_helper.PrivHelperError("down")
    monkeypatch.setattr(priv_helper.PrivHelperClient, "call", boom)
    res = server._resolve_credential(FREE)
    assert res["unknown"] is True
    assert "try again" in res["hint"]


def test_helper_only_shows_the_two_login_accounts(helper):
    with pytest.raises(priv_helper.PrivHelperValidationError):
        priv_helper.get_client().read_display_password("caddy")


def test_labels_and_browser_fallback_hold_no_commands():
    nix = (REPO / "modules/core/sovran-hub.nix").read_text()
    tile = nix[nix.index('name = "System Passwords"'):nix.index("# ── Infrastructure — Caddy")]
    for label in re.findall(r'label = "([^"]+)"', tile):
        assert not re.search(r"sudo|passwd|root@", label), label
    js = (REPO / "app/sovranos_hub/static/js/service-detail.js").read_text()
    fallback = re.search(r'cred\.hint \|\| "([^"]+)"', js).group(1)
    assert not COMMANDS.search(fallback)


def test_log_never_names_secret_files(helper, monkeypatch, caplog):
    """The log says which login or credential failed, without the file path."""
    def boom(*_a, **_k):
        raise priv_helper.PrivHelperError("down")
    monkeypatch.setattr(priv_helper.PrivHelperClient, "call", boom)
    for cred, name in ((FREE, "free"), (ROOT, "root"),
                       ({"label": "Admin Token", "file": "/var/lib/secrets/vaultwarden/vaultwarden.env"},
                        "Admin Token")):
        caplog.clear()
        server._resolve_credential(cred)
        assert name in caplog.text and "down" in caplog.text
        assert cred["file"] not in caplog.text
