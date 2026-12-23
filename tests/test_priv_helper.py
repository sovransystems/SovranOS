"""Security & integration tests for the SovranOS Hub privilege helper (#441 PR 1)."""

from __future__ import annotations

import json
import os
import socket
import struct
import subprocess
import sys
from pathlib import Path

import pytest

_APP_DIR = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "app"))
if _APP_DIR not in sys.path:
    sys.path.insert(0, _APP_DIR)

from sovranos_hub.priv_helper import (
    ALLOWED_DOMAIN_KEYS,
    ALLOWED_SECRET_PATHS,
    ALLOWED_SYSTEMD_UNITS,
    MAX_CUSTOM_NIX_BYTES,
    MAX_MESSAGE_BYTES,
    PrivHelperClient,
    PrivHelperDispatcher,
    PrivHelperPermissionError,
    PrivHelperServer,
    PrivHelperValidationError,
    SOCKET_ENV_VAR,
    get_client,
)


def _start_test_server(tmp_path: Path, **dispatcher_kwargs):
    sock_path = str(tmp_path / "helper.sock")
    dispatcher = PrivHelperDispatcher(
        custom_nix_path=str(tmp_path / "etc/nixos/custom.nix"),
        domains_dir=str(tmp_path / "var/lib/domains"),
        ddns_urls_path=str(tmp_path / "var/lib/njalla/ddns_urls.json"),
        allowed_log_paths={
            "update": str(tmp_path / "var/log/sovran-hub-update.log"),
            "rebuild": str(tmp_path / "var/log/sovran-hub-rebuild.log"),
            "backup": str(tmp_path / "var/log/sovran-hub-backup.log"),
        },
        secret_root_prefix=str(tmp_path),
        **dispatcher_kwargs,
    )
    server = PrivHelperServer(
        socket_path=sock_path,
        dispatcher=dispatcher,
        allowed_uids=frozenset({os.geteuid()}),
        socket_group=None,
    )
    server.start_background()
    client = PrivHelperClient(sock_path)
    return server, client, sock_path


# ── Peer authentication & framing guards ─────────────────────────────────────

def test_ping_roundtrip(tmp_path: Path):
    server, client, _ = _start_test_server(tmp_path)
    try:
        res = client.ping()
        assert res["pong"] is True
        assert res["uid"] == os.geteuid()
    finally:
        server.stop()


def test_so_peercred_rejects_unauthorized_uid(tmp_path: Path):
    sock_path = str(tmp_path / "helper.sock")
    # Allow only a different UID than our current process UID.
    other_uid = 65534 if os.geteuid() != 65534 else 1
    server = PrivHelperServer(
        socket_path=sock_path,
        allowed_uids=frozenset({other_uid}),
        socket_group=None,
    )
    server.start_background()
    try:
        client = PrivHelperClient(sock_path)
        with pytest.raises(PrivHelperPermissionError, match="not authorized"):
            client.ping()
    finally:
        server.stop()


def test_rejects_unknown_operation(tmp_path: Path):
    server, client, _ = _start_test_server(tmp_path)
    try:
        with pytest.raises(PrivHelperValidationError, match="Unknown or disallowed"):
            client.call("run_shell", {"cmd": "id"})
    finally:
        server.stop()


def test_rejects_oversize_frame(tmp_path: Path):
    server, _, sock_path = _start_test_server(tmp_path)
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(5)
            s.connect(sock_path)
            s.sendall(struct.pack("!I", MAX_MESSAGE_BYTES + 1))
            header = s.recv(4)
            assert len(header) == 4
            (length,) = struct.unpack("!I", header)
            body = json.loads(s.recv(length).decode("utf-8"))
            assert body["ok"] is False
            assert body["error_type"] == "validation"
    finally:
        server.stop()


def test_rejects_malformed_json(tmp_path: Path):
    server, _, sock_path = _start_test_server(tmp_path)
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(5)
            s.connect(sock_path)
            bad = b"{not valid json"
            s.sendall(struct.pack("!I", len(bad)) + bad)
            (length,) = struct.unpack("!I", s.recv(4))
            body = json.loads(s.recv(length).decode("utf-8"))
            assert body["ok"] is False
            assert body["error_type"] == "validation"
    finally:
        server.stop()


# ── Systemctl allowlist enforcement ──────────────────────────────────────────

def test_systemctl_allows_known_unit_and_action(tmp_path: Path):
    seen_cmds: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        assert kwargs.get("shell") is False
        seen_cmds.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    server, client, _ = _start_test_server(tmp_path, run_cmd=fake_run)
    try:
        assert client.systemctl_action("restart", "bitcoind.service") is True
        assert seen_cmds[-1] == ["systemctl", "--system", "restart", "--", "bitcoind.service"]

        assert client.systemctl_action("start", "sovran-hub-rebuild.service", no_block=True) is True
        assert seen_cmds[-1] == [
            "systemctl", "--system", "start", "--no-block", "--", "sovran-hub-rebuild.service"
        ]
    finally:
        server.stop()


@pytest.mark.parametrize(
    "action,unit",
    [
        ("restart", "systemd-journald.service"),
        ("restart", "arbitrary.service"),
        ("start", "--force"),
        ("start", "bitcoind.service; id"),
        ("enable", "bitcoind.service"),
        ("mask", "bitcoind.service"),
        ("daemon-reload", "bitcoind.service"),
        ("stop", "../bitcoind.service"),
    ],
)
def test_systemctl_rejects_disallowed_action_or_unit(tmp_path: Path, action: str, unit: str):
    called = False

    def fail_run(*_args, **_kwargs):
        nonlocal called
        called = True
        raise AssertionError("subprocess must not be called for disallowed inputs")

    server, client, _ = _start_test_server(tmp_path, run_cmd=fail_run)
    try:
        with pytest.raises(PrivHelperValidationError):
            client.systemctl_action(action, unit)
        assert not called
    finally:
        server.stop()


# ── Secret reading & path traversal / symlink escape guards ──────────────────

def test_read_secret_allows_allowlisted_file(tmp_path: Path):
    secret_file = tmp_path / "var/lib/secrets/free-password"
    secret_file.parent.mkdir(parents=True)
    secret_file.write_text("correct-horse-battery-staple\n", encoding="utf-8")

    server, client, _ = _start_test_server(tmp_path)
    try:
        assert client.read_secret("/var/lib/secrets/free-password") == "correct-horse-battery-staple\n"
        # Missing allowlisted file returns None cleanly
        assert client.read_secret("/var/lib/secrets/zeus-connect-url") is None
    finally:
        server.stop()


@pytest.mark.parametrize(
    "bad_path",
    [
        "/etc/shadow",
        "/root/.ssh/id_ed25519",
        "/var/lib/lnd/data/chain/bitcoin/mainnet/wallet.db",
        "/var/lib/secrets/../shadow",
        "/var/lib/secrets/../../etc/shadow",
        "var/lib/secrets/free-password",
        "/var/lib/secrets/free-password\x00.txt",
        "/var/lib/secrets/unlisted-secret",
    ],
)
def test_read_secret_rejects_disallowed_or_traversal_paths(tmp_path: Path, bad_path: str):
    server, client, _ = _start_test_server(tmp_path)
    try:
        with pytest.raises(PrivHelperValidationError):
            client.read_secret(bad_path)
    finally:
        server.stop()


def test_read_secret_rejects_symlink_escape(tmp_path: Path):
    outside = tmp_path / "etc/shadow"
    outside.parent.mkdir(parents=True)
    outside.write_text("root:$y$fakehash:19000:0:99999:7:::\n", encoding="utf-8")

    link = tmp_path / "var/lib/secrets/free-password"
    link.parent.mkdir(parents=True)
    link.symlink_to(outside)

    server, client, _ = _start_test_server(tmp_path)
    try:
        with pytest.raises(PrivHelperValidationError, match="Symlink escape"):
            client.read_secret("/var/lib/secrets/free-password")
    finally:
        server.stop()


def test_sensitive_files_never_in_secret_allowlist():
    forbidden = {
        "/etc/shadow",
        "/etc/passwd",
        "/root/.ssh/authorized_keys",
        "/var/lib/lnd/data/chain/bitcoin/mainnet/wallet.db",
    }
    assert ALLOWED_SECRET_PATHS.isdisjoint(forbidden)


# ── custom.nix, domains, DDNS, passwords, logs, support ──────────────────────

def test_write_custom_nix_atomic_and_validated(tmp_path: Path):
    server, client, _ = _start_test_server(tmp_path)
    try:
        client.write_hub_overrides(
            features={"mempool": True, "btcpay-web": False},
            nostr_pubkey="a" * 64,
            timezone="UTC",
            locale="en_US.UTF-8",
        )
        custom_nix = tmp_path / "etc/nixos/custom.nix"
        text = custom_nix.read_text(encoding="utf-8")
        assert "sovran_systemsOS.features.mempool = lib.mkForce true;" in text
        assert "sovran_systemsOS.web.btcpayserver = lib.mkForce false;" in text
        assert f'sovran_systemsOS.nostr_pubkey = lib.mkForce "{"a" * 64}";' in text
        assert 'time.timeZone = lib.mkForce "UTC";' in text
        assert 'i18n.defaultLocale = lib.mkForce "en_US.UTF-8";' in text
        assert (os.stat(custom_nix).st_mode & 0o777) == 0o600

        with pytest.raises(PrivHelperValidationError):
            client.call("write_custom_nix", {"content": "{ pwn = true; }\n"})

        with pytest.raises(PrivHelperValidationError):
            client.write_hub_overrides(features={"not-allowed": True})

        custom_nix.write_text("{" + "x" * (MAX_CUSTOM_NIX_BYTES + 10) + "}\n", encoding="utf-8")
        with pytest.raises(PrivHelperValidationError):
            client.write_hub_overrides(features={"mempool": False})
    finally:
        server.stop()


def test_write_domain_file_validates_key_and_value(tmp_path: Path):
    server, client, _ = _start_test_server(tmp_path)
    try:
        val = client.write_domain_file("btcpayserver", "Pay.Example.COM.")
        assert val == "pay.example.com"
        assert (tmp_path / "var/lib/domains/btcpayserver").read_text() == "pay.example.com\n"

        email = client.write_domain_file("sslemail", "admin@example.com")
        assert email == "admin@example.com"

        for bad_key in ("../etc/passwd", "unknown", ""):
            with pytest.raises(PrivHelperValidationError):
                client.write_domain_file(bad_key, "example.com")

        for bad_val in ("bad host", "a.com\nimport", "-bad.com", "https://a.com"):
            with pytest.raises(PrivHelperValidationError):
                client.write_domain_file("btcpayserver", bad_val)

        with pytest.raises(PrivHelperValidationError):
            client.write_domain_file("sslemail", "not-an-email")
    finally:
        server.stop()


def test_write_ddns_urls_validates_njalla_only(tmp_path: Path):
    server, client, _ = _start_test_server(tmp_path)
    try:
        valid_url = "https://njal.la/update/?h=pay&k=secretkey123&auto"
        assert client.write_ddns_urls([valid_url]) == 1
        saved = json.loads((tmp_path / "var/lib/njalla/ddns_urls.json").read_text())
        assert saved == [valid_url]

        for bad_url in (
            "https://evil.example/update/?h=a&k=b",
            "http://njal.la/update/?h=a&k=b",
            "https://user:pass@njal.la/update/?h=a&k=b",
            "https://njal.la/update/?h=a&k=b#frag",
            "https://njal.la/update/?h=a\nb",
        ):
            with pytest.raises(PrivHelperValidationError):
                client.write_ddns_urls([bad_url])
    finally:
        server.stop()


def test_password_ops_restrict_username_to_free(tmp_path: Path):
    stored = {"free": "initial-pass"}

    def fake_verify(user: str, pw: str) -> bool:
        return stored.get(user) == pw

    def fake_set(user: str, pw: str) -> None:
        stored[user] = pw

    server, client, _ = _start_test_server(
        tmp_path,
        password_verifier=fake_verify,
        password_setter=fake_set,
    )
    try:
        assert client.verify_system_password("initial-pass") is True
        assert client.verify_system_password("wrong") is False

        client.set_system_password("new-strong-passphrase")
        assert client.verify_system_password("new-strong-passphrase") is True

        # Never allow touching root or arbitrary accounts
        with pytest.raises(PrivHelperValidationError):
            client.verify_system_password("anything", username="root")
        with pytest.raises(PrivHelperValidationError):
            client.set_system_password("new-strong-passphrase", username="root")
        with pytest.raises(PrivHelperValidationError):
            client.set_system_password("short")
    finally:
        server.stop()


def test_truncate_log_allowlist(tmp_path: Path):
    log = tmp_path / "var/log/sovran-hub-update.log"
    log.parent.mkdir(parents=True)
    log.write_text("old log contents\n")

    server, client, _ = _start_test_server(tmp_path)
    try:
        client.truncate_log("update")
        assert log.read_text() == ""

        with pytest.raises(PrivHelperValidationError):
            client.truncate_log("/etc/passwd")
    finally:
        server.stop()


def test_support_session_validates_ssh_key(tmp_path: Path):
    events: list[tuple[str, str | None]] = []

    def fake_support(subaction: str, key: str | None) -> dict:
        events.append((subaction, key))
        return {"ok": True, "subaction": subaction}

    server, client, _ = _start_test_server(tmp_path, support_handler=fake_support)
    try:
        good_key = (
            "ssh-ed25519 "
            "AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl "
            "support@sovransystems.com"
        )
        res = client.support_session("enable", ssh_public_key=good_key)
        assert res["ok"] is True
        assert events[-1][0] == "enable"

        with pytest.raises(PrivHelperValidationError):
            client.support_session("enable", ssh_public_key='command="/bin/sh" ' + good_key)
        with pytest.raises(PrivHelperValidationError):
            client.support_session("exec_root")
    finally:
        server.stop()


def test_get_client_returns_none_when_unconfigured(monkeypatch, tmp_path: Path):
    monkeypatch.delenv(SOCKET_ENV_VAR, raising=False)
    assert get_client() is None

    monkeypatch.setenv(SOCKET_ENV_VAR, str(tmp_path / "missing.sock"))
    assert get_client() is None

    server, _, sock_path = _start_test_server(tmp_path)
    try:
        monkeypatch.setenv(SOCKET_ENV_VAR, sock_path)
        client = get_client()
        assert client is not None
        assert client.ping()["pong"] is True
    finally:
        server.stop()


def test_allowlist_sanity():
    assert "bitcoind.service" in ALLOWED_SYSTEMD_UNITS
    assert "sovran-hub-rebuild.service" in ALLOWED_SYSTEMD_UNITS
    assert "btcpayserver" in ALLOWED_DOMAIN_KEYS
    assert "sslemail" in ALLOWED_DOMAIN_KEYS


# ── PR 2 End-to-End Hub Wiring Tests ─────────────────────────────────────────

def test_systemctl_run_action_delegates_to_helper(monkeypatch, tmp_path: Path):
    from sovranos_hub import systemctl

    seen_cmds: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        seen_cmds.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    server, _, sock_path = _start_test_server(tmp_path, run_cmd=fake_run)
    try:
        monkeypatch.setenv(SOCKET_ENV_VAR, sock_path)
        # Ensure local systemctl.subprocess.run is NOT called when helper is active
        monkeypatch.setattr(
            systemctl.subprocess,
            "run",
            lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("should use helper")),
        )
        assert systemctl.run_action("restart", "bitcoind.service") is True
        assert seen_cmds == [["systemctl", "--system", "restart", "--", "bitcoind.service"]]
    finally:
        server.stop()


def test_trigger_unit_async_and_truncate_log_delegate_to_helper(monkeypatch, tmp_path: Path):
    import asyncio
    from sovranos_hub import priv_helper

    seen_cmds: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        seen_cmds.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    log_file = tmp_path / "var/log/sovran-hub-rebuild.log"
    log_file.parent.mkdir(parents=True)
    log_file.write_text("stale build output\n")

    server, _, sock_path = _start_test_server(tmp_path, run_cmd=fake_run)
    try:
        monkeypatch.setenv(SOCKET_ENV_VAR, sock_path)
        priv_helper.truncate_log_or_direct("rebuild", "/nonexistent/path/unused.log")
        assert log_file.read_text() == ""

        ok = asyncio.run(
            priv_helper.trigger_unit_async("sovran-hub-rebuild.service", reset_failed=True)
        )
        assert ok is True
        assert seen_cmds == [
            ["systemctl", "--system", "reset-failed", "--", "sovran-hub-rebuild.service"],
            ["systemctl", "--system", "start", "--no-block", "--", "sovran-hub-rebuild.service"],
        ]
    finally:
        server.stop()


def test_server_check_password_and_read_credential_delegate_to_helper(monkeypatch, tmp_path: Path):
    from sovranos_hub import server as hub_server

    zeus_file = tmp_path / "var/lib/secrets/zeus-connect-url"
    zeus_file.parent.mkdir(parents=True)
    zeus_file.write_text("lndconnect://127.0.0.1:10009?cert=abc\n")

    server, _, sock_path = _start_test_server(
        tmp_path,
        password_verifier=lambda user, pw: user == "free" and pw == "sovereign-pass",
    )
    try:
        monkeypatch.setenv(SOCKET_ENV_VAR, sock_path)
        assert hub_server._check_password("sovereign-pass") is True
        assert hub_server._check_password("wrong-pass") is False

        cred = hub_server._resolve_credential(
            {"label": "Zeus URI", "file": "/var/lib/secrets/zeus-connect-url"}
        )
        assert cred is not None
        assert cred["value"] == "lndconnect://127.0.0.1:10009?cert=abc"
    finally:
        server.stop()


def test_domains_save_ddns_urls_delegates_to_helper(monkeypatch, tmp_path: Path):
    from sovranos_hub.routers import domains as domains_router

    server, _, sock_path = _start_test_server(tmp_path)
    try:
        monkeypatch.setenv(SOCKET_ENV_VAR, sock_path)
        url = "https://njal.la/update/?h=cloud&k=abc123&auto"
        domains_router._save_ddns_urls([url])
        saved = json.loads((tmp_path / "var/lib/njalla/ddns_urls.json").read_text())
        assert saved == [url]
    finally:
        server.stop()


# ── PR 3 Additional Helper Ops & NixOS Hardening Regression Tests ────────────

def test_pr3_write_internal_ip_nostr_pubkey_and_role_state(tmp_path: Path):
    dispatcher = PrivHelperDispatcher(
        internal_ip_path=str(tmp_path / "internal-ip"),
        nostr_pubkey_path=str(tmp_path / "nostr_pubkey"),
        role_state_path=str(tmp_path / "role-state.nix"),
        secret_root_prefix=str(tmp_path),
    )
    sock_path = str(tmp_path / "helper.sock")
    server = PrivHelperServer(
        socket_path=sock_path,
        dispatcher=dispatcher,
        allowed_uids=frozenset({os.getuid()}),
        socket_group=None,
    )
    server.start_background()
    try:
        client = PrivHelperClient(sock_path)
        assert client.write_internal_ip("192.168.1.42") == "192.168.1.42"
        assert (tmp_path / "internal-ip").read_text() == "192.168.1.42"
        with pytest.raises(PrivHelperValidationError):
            client.write_internal_ip("192.168.1.42; rm -rf /")

        valid_hex = "a" * 64
        assert client.write_nostr_pubkey(valid_hex.upper()) == valid_hex
        assert (tmp_path / "nostr_pubkey").read_text() == valid_hex
        with pytest.raises(PrivHelperValidationError):
            client.write_nostr_pubkey("not-a-hex-pubkey")

        client.write_role_state()
        role_nix = (tmp_path / "role-state.nix").read_text()
        assert "server_plus_desktop = lib.mkDefault true;" in role_nix
        with pytest.raises(PrivHelperValidationError):
            client.write_role_state("arbitrary")
    finally:
        server.stop()


def test_pr3_eject_backup_drive_rejects_disallowed_paths(tmp_path: Path):
    server, _, sock_path = _start_test_server(tmp_path)
    try:
        client = PrivHelperClient(sock_path)
        for bad in ("/", "/etc", "/var/lib/lnd", "/run/media/../../etc", "/mnt/"):
            with pytest.raises(PrivHelperValidationError):
                client.eject_backup_drive(bad)
    finally:
        server.stop()


def test_pr3_server_hosts_update_delegates_to_helper(monkeypatch, tmp_path: Path):
    from sovranos_hub import server as hub_server

    seen_cmds: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        seen_cmds.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    server, _, sock_path = _start_test_server(tmp_path, run_cmd=fake_run)
    try:
        monkeypatch.setenv(SOCKET_ENV_VAR, sock_path)
        hub_server._trigger_hosts_update()
        assert seen_cmds == [["systemctl", "--system", "start", "--", "sovran-hosts-update.service"]]
    finally:
        server.stop()


def test_nixos_module_deprivileges_sovran_hub_web():
    repo_root = Path(__file__).resolve().parent.parent
    hub_nix = (repo_root / "modules/core/sovran-hub.nix").read_text()

    # Dedicated unprivileged system user
    assert "users.users.sovran-hub = {" in hub_nix
    assert "isSystemUser = true;" in hub_nix

    # Privileged helper service wired with tight socket directory + peercred flags
    assert "systemd.services.sovran-hub-helper = {" in hub_nix
    assert 'RuntimeDirectoryMode = "0750";' in hub_nix
    assert "--allowed-user sovran-hub --socket-group sovran-hub" in hub_nix

    # Extract the sovran-hub-web systemd service block and verify it never runs as root
    start = hub_nix.index("systemd.services.sovran-hub-web = {")
    end = hub_nix.index("systemd.services.sovran-hub-backup = {", start)
    web_block = hub_nix[start:end]

    assert 'User           = "sovran-hub";' in web_block
    assert 'User           = "root";' not in web_block
    assert 'SOVRAN_HUB_HELPER_SOCKET = "/run/sovran-hub-helper/helper.sock";' in web_block
    for hardening in (
        "NoNewPrivileges         = true;",
        'CapabilityBoundingSet   = "";',
        'AmbientCapabilities     = "";',
        'ProtectSystem           = "strict";',
        "ProtectHome             = true;",
        "PrivateTmp              = true;",
        "RestrictSUIDSGID        = true;",
        "LockPersonality         = true;",
    ):
        assert hardening in web_block, f"Missing systemd hardening directive: {hardening}"

    security_md = (repo_root / "SECURITY.md").read_text()
    assert "sovran-hub-helper.service" in security_md
    assert "SO_PEERCRED" in security_md


def test_non_root_startup_handles_unreadable_secrets(monkeypatch, tmp_path: Path):
    """Regression: sovran-hub-web startup must never crash with PermissionError
    when root-only /var/lib/secrets paths are unreadable by the unprivileged user."""
    from fastapi.testclient import TestClient
    from sovranos_hub import server as hub_server, support_ops

    # Simulate an unreadable root-only support-session-status path
    blocked_dir = tmp_path / "blocked-secrets"
    blocked_dir.mkdir(mode=0o700)
    blocked_status = blocked_dir / "support-session-status"
    blocked_status.write_text("{}")

    real_open = open

    def raising_open(path, *args, **kwargs):
        if str(path) == str(blocked_status):
            raise PermissionError(13, "Permission denied", str(path))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr("builtins.open", raising_open)
    assert support_ops.expire_if_stale(str(blocked_status)) is False

    # Full FastAPI startup + health check under helper socket with unreadable support status
    srv, _, sock_path = _start_test_server(tmp_path)
    try:
        monkeypatch.setenv(SOCKET_ENV_VAR, sock_path)
        monkeypatch.setattr(hub_server, "SUPPORT_STATUS_FILE", str(blocked_status))
        monkeypatch.setattr(hub_server, "HUB_SESSION_SECRET_FILE", str(tmp_path / "hub-session-secret"))
        monkeypatch.setattr(hub_server, "SESSIONS_FILE", str(tmp_path / "hub-sessions.json"))
        with TestClient(hub_server.app, client=("192.168.1.10", 51234)) as client:
            resp = client.get("/login")
            assert resp.status_code == 200
    finally:
        srv.stop()


def test_custom_nix_read_and_firewall_and_bitcoin_sync_via_helper(monkeypatch, tmp_path: Path):
    """Regression: /api/services must read 0600 custom.nix, firewall ports,
    and bitcoin sync via priv_helper without direct root file access."""
    from sovranos_hub import server as hub_server

    custom_file = tmp_path / "etc/nixos/custom.nix"
    custom_file.parent.mkdir(parents=True)
    custom_file.write_text(
        "{ lib, ... }: {\n"
        f"{hub_server.HUB_BEGIN}\n"
        "  sovran_systemsOS.features.mempool = lib.mkForce true;\n"
        f"{hub_server.HUB_END}\n"
        "}\n"
    )

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["nft", "list"]:
            return subprocess.CompletedProcess(
                cmd, 0, stdout="tcp dport { 80, 443, 8937 } accept\nudp dport 5353 accept\n", stderr=""
            )
        if cmd[0] == "bitcoin-cli":
            return subprocess.CompletedProcess(
                cmd, 0, stdout=json.dumps({"blocks": 880000, "headers": 880000, "initialblockdownload": False}), stderr=""
            )
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    srv, _, sock_path = _start_test_server(tmp_path, run_cmd=fake_run)
    try:
        monkeypatch.setenv(SOCKET_ENV_VAR, sock_path)
        features, *_ = hub_server._read_hub_overrides()
        assert features == {"mempool": True}

        fw = hub_server._get_firewall_allowed_ports()
        assert {80, 443, 8937}.issubset(fw["tcp"])
        assert 5353 in fw["udp"]

        monkeypatch.setattr(hub_server, "_btc_sync_cache", (0.0, None))
        sync = hub_server._get_bitcoin_sync_info()
        assert sync is not None and sync["blocks"] == 880000
    finally:
        srv.stop()


def test_verify_integrity_and_security_reset_validation_via_helper(tmp_path: Path):
    fake_store_target = tmp_path / "fake-nixos-system"
    fake_store_target.mkdir()

    def fake_run(cmd, **kwargs):
        if "verify" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        if "build" in cmd:
            out_idx = cmd.index("--out-link") + 1
            os.symlink(str(fake_store_target), cmd[out_idx])
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    srv, _, sock_path = _start_test_server(tmp_path, run_cmd=fake_run)
    try:
        client = PrivHelperClient(sock_path)
        res = client.verify_integrity()
        assert res["store_verified"] is True
        assert res["expected_system_path"] == str(fake_store_target.resolve())

        with pytest.raises(PrivHelperValidationError):
            client.security_reset("short", "valid-password-123")
        with pytest.raises(PrivHelperValidationError):
            client.security_reset("valid-password-123", "bad\npass")
    finally:
        srv.stop()





