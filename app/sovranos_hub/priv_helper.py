"""Audited Unix-socket privilege helper daemon and client for SovranOS Hub.

Issue #441: De-privilege the SovranOS Hub FastAPI web process so it can run
under an unprivileged ``sovran-hub`` user with strict systemd sandboxing,
delegating only narrowly allowlisted root operations over a local Unix domain
stream socket verified with Linux ``SO_PEERCRED``.

Design invariants
-----------------
* **Standard library only** — no third-party dependencies so the privileged
  daemon has a minimal, easily auditable attack surface.
* **No shell execution** — ``subprocess.run(..., shell=False)`` exclusively
  with fixed argv lists.
* **Strict allowlists** — every systemd unit, secret path, domain key, log
  key, and username is validated against a closed allowlist before touching
  the OS.  Symlinks are resolved with ``os.path.realpath`` so path escapes
  are rejected even if an allowlisted directory contains a rogue symlink.
* **Kernel peer credentials** — every accepted connection is checked via
  ``SO_PEERCRED`` against ``allowed_uids`` before reading any request bytes.
* **Bounded framing** — length-prefixed JSON messages capped at
  ``MAX_MESSAGE_BYTES`` with strict socket timeouts.
"""

from __future__ import annotations

import argparse
import asyncio
import grp
import ipaddress
import json
import logging
import os
import pwd
import re
import select
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import zoneinfo
from pathlib import Path
from typing import Any, Callable

from .security_helpers import _validate_ddns_url, _validate_ssh_pubkey

logger = logging.getLogger(__name__)

# ── Constants & Allowlists ────────────────────────────────────────────────────

DEFAULT_SOCKET_PATH = "/run/sovran-hub-helper/helper.sock"
SOCKET_ENV_VAR = "SOVRAN_HUB_HELPER_SOCKET"

MAX_MESSAGE_BYTES = 128 * 1024  # 128 KiB hard cap per RPC frame
MAX_CUSTOM_NIX_BYTES = 64 * 1024
DEFAULT_TIMEOUT = 30.0
_HEADER_STRUCT = struct.Struct("!I")

# Linux x86_64/aarch64 SO_PEERCRED = 17 (ucred: pid_t, uid_t, gid_t -> 3 x int32)
_SO_PEERCRED = getattr(socket, "SO_PEERCRED", 17)
_UCRED_STRUCT = struct.Struct("3i")

ALLOWED_SYSTEMCTL_ACTIONS: frozenset[str] = frozenset({
    "start",
    "stop",
    "restart",
    "reload",
    "reset-failed",
})

ALLOWED_SYSTEMD_UNITS: frozenset[str] = frozenset({
    # Hub oneshot helpers
    "sovran-hub-update.service",
    "sovran-hub-rebuild.service",
    "sovran-hub-backup.service",
    "sovran-hub-reboot.service",
    # Core infrastructure
    "root-password-setup.service",
    "caddy.service",
    "caddy-generate-config.service",
    "sovran-ddns-update.service",
    "sovran-hosts-update.service",
    "tor.service",
    "sshd.service",
    "gnome-remote-desktop.service",
    # Bitcoin & Lightning stack
    "bitcoind.service",
    "electrs.service",
    "lnd.service",
    "rtl.service",
    "btcpayserver.service",
    "zeus-connect-setup.service",
    "sparrow-autoconnect.service",
    "albyhub.service",
    "mempool.service",
    # Communication, apps & Nostr
    "matrix-synapse.service",
    "livekit.service",
    "vaultwarden.service",
    "phpfpm-nextcloud.service",
    "phpfpm-wordpress.service",
    "nostr-rs-relay.service",
})

ALLOWED_DOMAIN_KEYS: frozenset[str] = frozenset({
    "matrix",
    "wordpress",
    "nextcloud",
    "btcpayserver",
    "vaultwarden",
    "nostr-rs-relay",
    "element-calling",
    "lightning",
    "sslemail",
})

# Exact allowlist of credential/status files the Hub is permitted to read.
# NEVER include /etc/shadow, SSH private keys, or wallet seed/DB files here.
ALLOWED_SECRET_PATHS: frozenset[str] = frozenset({
    "/var/lib/secrets/free-password",
    "/var/lib/secrets/root-password",
    "/var/lib/secrets/ssh-passphrase",
    "/var/lib/secrets/internal-ip",
    "/var/lib/secrets/external-ip",
    "/var/lib/secrets/zeus-connect-url",
    "/var/lib/secrets/matrix-homeserver-url",
    "/var/lib/secrets/matrix-admin-username",
    "/var/lib/secrets/matrix-admin-password",
    "/var/lib/secrets/matrix-test-username",
    "/var/lib/secrets/matrix-test-password",
    "/var/lib/secrets/matrix-hub-admin",
    "/var/lib/secrets/nostr_pubkey",
    "/var/lib/secrets/nostr_npub",
    "/var/lib/secrets/nextcloud-admin",
    "/var/lib/secrets/wordpress-admin",
    "/var/lib/secrets/vaultwarden/vaultwarden.env",
    "/var/lib/albyhub/unlock-password",
    "/etc/nix-bitcoin-secrets/rtl-password",
    "/var/lib/gnome-remote-desktop/rdp-username",
    "/var/lib/gnome-remote-desktop/rdp-password",
    "/var/lib/tor/onion/bitcoind/hostname",
    "/var/lib/tor/onion/electrs/hostname",
    "/var/lib/tor/onion/rtl/hostname",
    "/var/lib/tor/onion/mempool-frontend/hostname",
    "/var/lib/domains/btcpayserver",
    "/var/lib/domains/lightning",
    "/var/lib/domains/vaultwarden",
    "/var/lib/domains/matrix",
    "/var/lib/domains/nextcloud",
    "/var/lib/domains/wordpress",
    "/var/lib/domains/nostr-rs-relay",
    "/var/lib/domains/element-calling",
    "/var/lib/domains/sslemail",
    "/etc/nixos/custom.nix",
    "/etc/nixos/flake.lock",
    "/var/lib/njalla/ddns_urls.json",
})

# Nextcloud and WordPress are downloaded into /var/lib/www at install time, so
# their PHP-FPM units say nothing about the release. Read each application's own
# version file.
WEB_APP_VERSION_FILES: dict[str, tuple[str, re.Pattern[str]]] = {
    "phpfpm-nextcloud.service": (
        "/var/lib/www/nextcloud/version.php",
        re.compile(r"^\s*\$OC_VersionString\s*=\s*['\"]([^'\"]+)['\"]\s*;", re.MULTILINE),
    ),
    "phpfpm-wordpress.service": (
        "/var/lib/www/wordpress/wp-includes/version.php",
        re.compile(r"^\s*\$wp_version\s*=\s*['\"]([^'\"]+)['\"]\s*;", re.MULTILINE),
    ),
}
_WEB_APP_VERSION_RE = re.compile(r"[0-9A-Za-z][0-9A-Za-z.+ _-]{0,63}")

ALLOWED_LOG_PATHS: dict[str, str] = {
    "update": "/var/log/sovran-hub-update.log",
    "rebuild": "/var/log/sovran-hub-rebuild.log",
    "backup": "/var/log/sovran-hub-backup.log",
}

ALLOWED_PASSWORD_USERS: frozenset[str] = frozenset({"free"})
# Accounts whose saved password the Hub may show (never verify or set for root).
ALLOWED_DISPLAY_PASSWORD_USERS: frozenset[str] = frozenset({"free", "root"})

ALLOWED_SUPPORT_SUBACTIONS: frozenset[str] = frozenset({
    "enable",
    "disable",
    "status",
    "lock_wallets",
    "unlock_wallets",
})

LONG_RUNNING_OP_TIMEOUTS: dict[str, float] = {
    "verify_integrity": 960.0,
    "security_reset": 180.0,
}

SECURITY_RESET_WIPE_PATHS: tuple[str, ...] = (
    "/var/lib/secrets",
    "/var/lib/sovran",
    "/var/lib/sovran-hub",
    "/root/.ssh",
    "/home/free/.ssh",
    "/var/lib/lnd",
    "/var/lib/vaultwarden",
    "/etc/nix-bitcoin-secrets",
    "/home/free/.local/share/Bisq",
    "/home/free/.bisq",
)

ALLOWED_MIGRATION_ACTIONS: frozenset[str] = frozenset({"status", "acknowledge"})
ALLOWED_WALLET_ACL_ACTIONS: frozenset[str] = frozenset({"apply", "revoke"})

WALLET_PROTECTED_PATHS: tuple[str, ...] = (
    "/var/lib/lnd",
    "/var/lib/clightning",
    "/var/lib/btcpayserver",
    "/var/lib/albyhub",
    "/var/lib/bitcoind/wallets",
    "/etc/nix-bitcoin-secrets",
    "/run/media/Second_Drive/BTCEcoandBackup",
    "/home/free/.sparrow",
    "/home/free/.electrum",
    "/home/free/.bisq",
    "/home/free/.local/share/Bisq",
)

ROLE_STATE_SERVER_NIX = """\
# THIS FILE IS AUTO-GENERATED. DO NOT EDIT.
{ config, lib, ... }:
{
  sovran_systemsOS.roles.server_plus_desktop = lib.mkDefault true;
  sovran_systemsOS.roles.desktop = lib.mkDefault false;
  sovran_systemsOS.roles.node = lib.mkDefault false;
}
"""

_NOSTR_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_SAFE_DB_NAME_RE = re.compile(r"^[A-Za-z0-9_$-]+$")
_BACKUP_MOUNT_PREFIXES: tuple[str, ...] = ("/run/media/", "/mnt/")

HUB_CUSTOM_NIX_BEGIN = "  # ── Hub Managed (do not edit) ──────────────"
HUB_CUSTOM_NIX_END = "  # ── End Hub Managed ────────────────────────"

ALLOWED_HUB_FEATURE_IDS: frozenset[str] = frozenset({
    "rdp",
    "nostr-rs-relay",
    "element-calling",
    "nwc-wallets",
    "mempool",
    "bitcoin-tor-gossip",
    "sshd",
    "btcpay-web",
})

ALLOWED_HUB_LOCALES: frozenset[str] = frozenset({
    "en_US.UTF-8",
    "en_GB.UTF-8",
    "es_ES.UTF-8",
    "fr_FR.UTF-8",
    "de_DE.UTF-8",
    "pt_BR.UTF-8",
    "ja_JP.UTF-8",
    "zh_CN.UTF-8",
    "ko_KR.UTF-8",
    "ru_RU.UTF-8",
    "ar_SA.UTF-8",
    "hi_IN.UTF-8",
})

_HUB_TIMEZONE_RE = re.compile(r"^[A-Za-z0-9_+-]+(?:/[A-Za-z0-9_+-]+){0,2}$")
_MINIMAL_CUSTOM_NIX_TEMPLATE = "{ config, pkgs, lib, ... }:\n{\n}\n"


def _validate_hub_timezone(tz: str) -> str:
    if not isinstance(tz, str) or not tz or len(tz) > 64 or ".." in tz:
        raise PrivHelperValidationError(f"Invalid timezone: {tz!r}")
    if not _HUB_TIMEZONE_RE.fullmatch(tz):
        raise PrivHelperValidationError(f"Invalid timezone syntax: {tz!r}")
    available = zoneinfo.available_timezones()
    if available and tz not in available:
        raise PrivHelperValidationError(f"Unknown IANA timezone: {tz!r}")
    return tz


def _render_hub_overrides_block(
    *,
    features: Any,
    nostr_pubkey: Any = None,
    timezone: Any = None,
    locale: Any = None,
) -> str:
    if not isinstance(features, dict):
        raise PrivHelperValidationError("features must be a JSON object")
    if len(features) > len(ALLOWED_HUB_FEATURE_IDS):
        raise PrivHelperValidationError("features contains too many entries")

    validated_features: dict[str, bool] = {}
    for feat_id, enabled in features.items():
        if not isinstance(feat_id, str) or feat_id not in ALLOWED_HUB_FEATURE_IDS:
            raise PrivHelperValidationError(f"Disallowed feature id: {feat_id!r}")
        if type(enabled) is not bool:
            raise PrivHelperValidationError(
                f"Feature value for {feat_id!r} must be a boolean"
            )
        validated_features[feat_id] = enabled

    validated_pubkey: str | None = None
    if nostr_pubkey is not None:
        if not isinstance(nostr_pubkey, str):
            raise PrivHelperValidationError("nostr_pubkey must be a string or null")
        cleaned_pk = nostr_pubkey.strip().lower()
        if cleaned_pk:
            if not _NOSTR_HEX_RE.fullmatch(cleaned_pk):
                raise PrivHelperValidationError(
                    "nostr_pubkey must be a 64-character lowercase hex string"
                )
            validated_pubkey = cleaned_pk

    validated_tz: str | None = None
    if timezone is not None:
        if not isinstance(timezone, str):
            raise PrivHelperValidationError("timezone must be a string or null")
        cleaned_tz = timezone.strip()
        if cleaned_tz:
            validated_tz = _validate_hub_timezone(cleaned_tz)

    validated_locale: str | None = None
    if locale is not None:
        if not isinstance(locale, str):
            raise PrivHelperValidationError("locale must be a string or null")
        cleaned_loc = locale.strip()
        if cleaned_loc:
            if cleaned_loc not in ALLOWED_HUB_LOCALES:
                raise PrivHelperValidationError(
                    f"Disallowed locale: {cleaned_loc!r}"
                )
            validated_locale = cleaned_loc

    lines: list[str] = [HUB_CUSTOM_NIX_BEGIN]
    for feat_id in sorted(validated_features):
        val = "true" if validated_features[feat_id] else "false"
        if feat_id == "btcpay-web":
            lines.append(f"  sovran_systemsOS.web.btcpayserver = lib.mkForce {val};")
        else:
            lines.append(f"  sovran_systemsOS.features.{feat_id} = lib.mkForce {val};")
    if validated_pubkey:
        lines.append(f'  sovran_systemsOS.nostr_pubkey = lib.mkForce "{validated_pubkey}";')
    if validated_tz:
        lines.append(f'  time.timeZone = lib.mkForce "{validated_tz}";')
    if validated_locale:
        lines.append(f'  i18n.defaultLocale = lib.mkForce "{validated_locale}";')
    lines.append(HUB_CUSTOM_NIX_END)
    return "\n".join(lines) + "\n"


def _merge_hub_overrides_nix(existing: str, hub_block: str) -> str:
    if "\x00" in existing:
        raise PrivHelperValidationError("Existing custom.nix contains NUL bytes")
    if not existing.strip():
        existing = _MINIMAL_CUSTOM_NIX_TEMPLATE

    begin = existing.find(HUB_CUSTOM_NIX_BEGIN)
    end = existing.find(HUB_CUSTOM_NIX_END)
    if begin != -1 and end != -1 and end > begin:
        newline_after_end = existing.find("\n", end)
        end_of_marker = len(existing) if newline_after_end == -1 else newline_after_end + 1
        return existing[:begin] + hub_block + existing[end_of_marker:]

    last_brace = existing.rfind("}")
    if last_brace == -1:
        raise PrivHelperValidationError(
            "Existing custom.nix is malformed (missing closing brace)"
        )
    return existing[:last_brace] + "\n" + hub_block + existing[last_brace:]

_HOSTNAME_RE = re.compile(
    r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*$"
)
_EMAIL_RE = re.compile(r"^[^@\s\x00-\x1f]+@[^@\s\x00-\x1f]+\.[^@\s\x00-\x1f]+$")


# ── Exceptions ────────────────────────────────────────────────────────────────

class PrivHelperError(RuntimeError):
    """Base error raised by the privilege helper client or dispatcher."""


class PrivHelperValidationError(PrivHelperError):
    """Raised when a request fails strict allowlist or input validation."""


class PrivHelperPermissionError(PrivHelperError):
    """Raised when a peer fails SO_PEERCRED authorization."""


# ── Framing Helpers ───────────────────────────────────────────────────────────

def _recv_exact(conn: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = conn.recv(n - len(buf))
        if not chunk:
            raise EOFError("Connection closed before full frame received")
        buf.extend(chunk)
    return bytes(buf)


def send_frame(conn: socket.socket, payload: dict[str, Any]) -> None:
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    if len(raw) > MAX_MESSAGE_BYTES:
        raise PrivHelperValidationError(
            f"Frame size {len(raw)} exceeds limit {MAX_MESSAGE_BYTES}"
        )
    conn.sendall(_HEADER_STRUCT.pack(len(raw)) + raw)


def recv_frame(conn: socket.socket) -> dict[str, Any]:
    header = _recv_exact(conn, _HEADER_STRUCT.size)
    (length,) = _HEADER_STRUCT.unpack(header)
    if length == 0 or length > MAX_MESSAGE_BYTES:
        raise PrivHelperValidationError(
            f"Invalid frame length {length} (max {MAX_MESSAGE_BYTES})"
        )
    raw = _recv_exact(conn, length)
    try:
        obj = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PrivHelperValidationError(f"Malformed JSON payload: {exc}") from exc
    if not isinstance(obj, dict):
        raise PrivHelperValidationError("RPC payload must be a JSON object")
    return obj


def get_peer_credentials(conn: socket.socket) -> tuple[int, int, int]:
    """Return ``(pid, uid, gid)`` of the connected Unix-socket peer via SO_PEERCRED."""
    raw = conn.getsockopt(socket.SOL_SOCKET, _SO_PEERCRED, _UCRED_STRUCT.size)
    pid, uid, gid = _UCRED_STRUCT.unpack(raw)
    return pid, uid, gid


# ── Path & Input Validation ──────────────────────────────────────────────────

def read_web_app_version(unit: str, root_prefix: str = "") -> str | None:
    """Return only the version number from a web application's version file.

    The web server can write to these folders, so nothing in them is trusted:
    links are refused at every step, only a regular file is read, and nothing
    but a plain version number is returned.
    """
    path, pattern = WEB_APP_VERSION_FILES[unit]
    fd = os.open(root_prefix or "/", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        parts = path.strip("/").split("/")
        for index, part in enumerate(parts):
            # O_NONBLOCK: a named pipe must not be able to hang the helper.
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
            if index < len(parts) - 1:
                flags |= os.O_DIRECTORY
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        contents = os.read(fd, 64 * 1024).decode("utf-8", errors="replace")
    except OSError:
        return None
    finally:
        os.close(fd)
    match = pattern.search(contents)
    version = match.group(1).strip() if match else ""
    return version if _WEB_APP_VERSION_RE.fullmatch(version) else None


def _resolve_allowed_secret_path(
    requested_path: str,
    *,
    allowed_paths: frozenset[str],
    root_prefix: str = "",
) -> str:
    """Validate *requested_path* against *allowed_paths* and reject symlink escapes.

    *root_prefix* is strictly for unit tests (to sandbox paths under ``tmp_path``);
    in production it is always ``""``.
    """
    if not isinstance(requested_path, str) or not requested_path or "\x00" in requested_path:
        raise PrivHelperValidationError("Invalid secret path")

    normalized = os.path.normpath(requested_path)
    if normalized != requested_path or not os.path.isabs(normalized):
        raise PrivHelperValidationError("Secret path must be a normalized absolute path")

    if normalized not in allowed_paths:
        raise PrivHelperValidationError(f"Secret path not in allowlist: {requested_path}")

    full_path = (
        os.path.join(root_prefix, normalized.lstrip("/")) if root_prefix else normalized
    )
    expected_real_parent = os.path.realpath(os.path.dirname(full_path))
    expected_real = os.path.join(expected_real_parent, os.path.basename(full_path))
    actual_real = os.path.realpath(full_path)

    # Reject symlinks that resolve outside the allowlisted target itself.
    if os.path.islink(full_path) and actual_real != expected_real:
        raise PrivHelperValidationError("Symlink escape rejected for secret path")

    # Also ensure canonical path matches one of the allowed paths under root_prefix.
    canonical_allowed = {
        os.path.realpath(
            os.path.join(root_prefix, p.lstrip("/")) if root_prefix else p
        )
        for p in allowed_paths
    }
    if actual_real not in canonical_allowed:
        raise PrivHelperValidationError("Resolved secret path is outside allowlist")

    return actual_real


def _user_processes(uid: int, proc_root: str = "/proc") -> list[int]:
    """Return the processes that run, even partly, as *uid*.

    Raises ``OSError`` if the process list cannot be read.
    """
    pids: list[int] = []
    for name in os.listdir(proc_root):
        if not name.isdigit():
            continue
        try:
            with open(f"{proc_root}/{name}/status", encoding="utf-8", errors="replace") as fh:
                fields = dict(line.split(":", 1) for line in fh if ":" in line)
        except (FileNotFoundError, ProcessLookupError):
            continue  # Ended while we were looking.
        # The owner of /proc/<pid> is no use here: it is root for sshd.
        if str(uid) in fields.get("Uid", "").split() and fields.get("State", "").strip()[:1] != "Z":
            pids.append(int(name))
    return pids


def _disconnect_user(
    user: str,
    *,
    run_cmd: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    proc_root: str = "/proc",
    kill: Callable[[int, int], None] = os.kill,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """End every login and process of *user*. Returns True once none are left."""
    try:
        uid = pwd.getpwnam(user).pw_uid
    except KeyError:
        return True
    if uid == 0:
        return False
    try:
        # Ends whole logins, including commands started through sudo.
        run_cmd(["loginctl", "terminate-user", user],
                capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        pass  # The processes are ended below in any case.
    quiet = 0
    try:
        for _ in range(20):
            pids = _user_processes(uid, proc_root)
            # Look twice: a login may have been accepted just before the key
            # was removed.
            quiet = 0 if pids else quiet + 1
            if quiet == 2:
                return True
            for pid in pids:
                try:
                    kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            sleep(0.25)
    except OSError:
        logger.warning("Could not end all processes of the support user")
    return False


def _atomic_write_text(
    target_path: str,
    content: str,
    *,
    mode: int = 0o644,
    owner_user: str | None = None,
) -> None:
    parent = os.path.dirname(target_path)
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=parent, prefix=".sovran-helper-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_path, mode)
        if owner_user:
            try:
                pw = pwd.getpwnam(owner_user)
                os.chown(tmp_path, pw.pw_uid, pw.pw_gid)
            except (KeyError, PermissionError, OSError):
                pass
        os.replace(tmp_path, target_path)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _validate_domain_value(domain_name: str, value: str) -> str:
    if not isinstance(value, str) or "\x00" in value or "\n" in value or "\r" in value:
        raise PrivHelperValidationError("Invalid characters in domain value")
    cleaned = value.strip()
    if not cleaned:
        raise PrivHelperValidationError("Domain value must not be empty")
    if len(cleaned) > 253:
        raise PrivHelperValidationError("Domain value exceeds maximum length")
    if domain_name == "sslemail":
        if not _EMAIL_RE.fullmatch(cleaned):
            raise PrivHelperValidationError("Invalid SSL email address")
        return cleaned
    lowered = cleaned.lower().rstrip(".")
    if not _HOSTNAME_RE.fullmatch(lowered):
        raise PrivHelperValidationError(f"Invalid hostname: {cleaned}")
    return lowered


# ── Dispatcher (Privileged Core) ──────────────────────────────────────────────

class PrivHelperDispatcher:
    """Executes strictly allowlisted privileged operations on behalf of the Hub."""

    def __init__(
        self,
        *,
        allowed_units: frozenset[str] = ALLOWED_SYSTEMD_UNITS,
        allowed_secret_paths: frozenset[str] = ALLOWED_SECRET_PATHS,
        allowed_log_paths: dict[str, str] | None = None,
        custom_nix_path: str = "/etc/nixos/custom.nix",
        role_state_path: str = "/etc/nixos/role-state.nix",
        internal_ip_path: str = "/var/lib/secrets/internal-ip",
        nostr_pubkey_path: str = "/var/lib/secrets/nostr_pubkey",
        domains_dir: str = "/var/lib/domains",
        ddns_urls_path: str = "/var/lib/njalla/ddns_urls.json",
        secret_root_prefix: str = "",
        run_cmd: Callable[..., subprocess.CompletedProcess] = subprocess.run,
        password_verifier: Callable[[str, str], bool] | None = None,
        password_setter: Callable[[str, str], None] | None = None,
        support_handler: Callable[[str, str | None], dict[str, Any]] | None = None,
    ) -> None:
        self.allowed_units = frozenset(allowed_units)
        self.allowed_secret_paths = frozenset(allowed_secret_paths)
        self.allowed_log_paths = dict(allowed_log_paths or ALLOWED_LOG_PATHS)
        self.custom_nix_path = custom_nix_path
        self.role_state_path = role_state_path
        self.internal_ip_path = internal_ip_path
        self.nostr_pubkey_path = nostr_pubkey_path
        self.domains_dir = domains_dir
        self.ddns_urls_path = ddns_urls_path
        self.secret_root_prefix = secret_root_prefix
        self._run_cmd = run_cmd
        self._password_verifier = password_verifier
        self._password_setter = password_setter
        self._support_handler = support_handler

        self._handlers: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
            "ping": self._op_ping,
            "systemctl_action": self._op_systemctl_action,
            "read_secret": self._op_read_secret,
            "web_app_version": self._op_web_app_version,
            "write_hub_overrides": self._op_write_hub_overrides,
            "write_domain_file": self._op_write_domain_file,
            "write_ddns_urls": self._op_write_ddns_urls,
            "verify_system_password": self._op_verify_system_password,
            "set_system_password": self._op_set_system_password,
            "read_display_password": self._op_read_display_password,
            "truncate_log": self._op_truncate_log,
            "support_session": self._op_support_session,
            "write_internal_ip": self._op_write_internal_ip,
            "write_nostr_pubkey": self._op_write_nostr_pubkey,
            "write_role_state": self._op_write_role_state,
            "password_migration": self._op_password_migration,
            "wallet_acl": self._op_wallet_acl,
            "detect_backup_drives": self._op_detect_backup_drives,
            "eject_backup_drive": self._op_eject_backup_drive,
            "get_firewall_ports": self._op_get_firewall_ports,
            "get_bitcoin_sync": self._op_get_bitcoin_sync,
            "verify_integrity": self._op_verify_integrity,
            "security_reset": self._op_security_reset,
        }

    def dispatch(self, request: dict[str, Any]) -> dict[str, Any]:
        op = request.get("op")
        if not isinstance(op, str) or op not in self._handlers:
            raise PrivHelperValidationError(f"Unknown or disallowed operation: {op!r}")
        params = request.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            raise PrivHelperValidationError("RPC params must be a JSON object")
        return self._handlers[op](params)

    # ── Operations ────────────────────────────────────────────────────────────

    def _op_ping(self, _params: dict[str, Any]) -> dict[str, Any]:
        return {"pong": True, "pid": os.getpid(), "uid": os.geteuid()}

    def _op_systemctl_action(self, params: dict[str, Any]) -> dict[str, Any]:
        action = params.get("action")
        unit = params.get("unit")
        no_block = bool(params.get("no_block", False))

        if not isinstance(action, str) or action not in ALLOWED_SYSTEMCTL_ACTIONS:
            raise PrivHelperValidationError(f"Disallowed systemctl action: {action!r}")
        if not isinstance(unit, str) or unit not in self.allowed_units:
            raise PrivHelperValidationError(f"Disallowed systemd unit: {unit!r}")

        cmd = ["systemctl", "--system", action]
        if no_block and action in {"start", "stop", "restart", "reload"}:
            cmd.append("--no-block")
        cmd.extend(["--", unit])

        result = self._run_cmd(
            cmd,
            capture_output=True,
            text=True,
            timeout=30,
            shell=False,
        )
        return {
            "returncode": result.returncode,
            "success": result.returncode == 0,
            "stderr": (result.stderr or "").strip()[:500],
        }

    def _op_read_secret(self, params: dict[str, Any]) -> dict[str, Any]:
        path = params.get("path")
        resolved = _resolve_allowed_secret_path(
            path,
            allowed_paths=self.allowed_secret_paths,
            root_prefix=self.secret_root_prefix,
        )
        if not os.path.isfile(resolved):
            return {"exists": False, "content": ""}
        with open(resolved, "r", encoding="utf-8", errors="replace") as fh:
            data = fh.read(32 * 1024)
        return {"exists": True, "content": data}

    def _op_web_app_version(self, params: dict[str, Any]) -> dict[str, Any]:
        unit = params.get("unit")
        if not isinstance(unit, str) or unit not in WEB_APP_VERSION_FILES:
            raise PrivHelperValidationError(f"Unknown web application: {unit!r}")
        return {"version": read_web_app_version(unit, self.secret_root_prefix)}

    def _op_write_hub_overrides(self, params: dict[str, Any]) -> dict[str, Any]:
        hub_block = _render_hub_overrides_block(
            features=params.get("features", {}),
            nostr_pubkey=params.get("nostr_pubkey"),
            timezone=params.get("timezone"),
            locale=params.get("locale"),
        )
        existing = ""
        if os.path.isfile(self.custom_nix_path):
            with open(self.custom_nix_path, "r", encoding="utf-8") as fh:
                existing = fh.read(MAX_CUSTOM_NIX_BYTES + 1)
            if len(existing.encode("utf-8")) > MAX_CUSTOM_NIX_BYTES:
                raise PrivHelperValidationError(
                    f"Existing custom.nix exceeds {MAX_CUSTOM_NIX_BYTES} bytes"
                )
        merged = _merge_hub_overrides_nix(existing, hub_block)
        encoded = merged.encode("utf-8")
        if len(encoded) > MAX_CUSTOM_NIX_BYTES:
            raise PrivHelperValidationError(
                f"custom.nix content exceeds {MAX_CUSTOM_NIX_BYTES} bytes"
            )
        _atomic_write_text(self.custom_nix_path, merged, mode=0o600)
        return {"written": True, "bytes": len(encoded)}

    def _op_write_domain_file(self, params: dict[str, Any]) -> dict[str, Any]:
        domain_name = params.get("domain_name")
        value = params.get("value")
        if not isinstance(domain_name, str) or domain_name not in ALLOWED_DOMAIN_KEYS:
            raise PrivHelperValidationError(f"Disallowed domain key: {domain_name!r}")
        validated = _validate_domain_value(domain_name, value)
        target = os.path.join(self.domains_dir, domain_name)
        _atomic_write_text(target, validated + "\n", mode=0o644, owner_user="caddy")
        return {"written": True, "domain_name": domain_name, "value": validated}

    def _op_write_ddns_urls(self, params: dict[str, Any]) -> dict[str, Any]:
        urls = params.get("urls")
        if not isinstance(urls, list) or len(urls) > 32:
            raise PrivHelperValidationError("urls must be a list of at most 32 strings")
        validated: list[str] = []
        for raw in urls:
            if not isinstance(raw, str):
                raise PrivHelperValidationError("Each DDNS URL must be a string")
            try:
                normalised = _validate_ddns_url(raw)
            except ValueError as exc:
                raise PrivHelperValidationError(f"Invalid DDNS URL: {exc}") from exc
            validated.append(normalised)
        _atomic_write_text(
            self.ddns_urls_path,
            json.dumps(validated),
            mode=0o600,
        )
        return {"written": True, "count": len(validated)}

    def _op_verify_system_password(self, params: dict[str, Any]) -> dict[str, Any]:
        username = params.get("username", "free")
        password = params.get("password")
        heal_display = bool(params.get("heal_display", False))
        if not isinstance(username, str) or username not in ALLOWED_PASSWORD_USERS:
            raise PrivHelperValidationError(f"Disallowed username: {username!r}")
        if not isinstance(password, str) or not password or "\x00" in password:
            return {"valid": False}
        if self._password_verifier is not None:
            valid = bool(self._password_verifier(username, password))
        else:
            from . import system_password as _syspw

            valid = bool(_syspw.verify_system_password(password, user=username))
            if valid and heal_display and username == "free":
                try:
                    _syspw.record_known_password(password, only_if_stale=True)
                except Exception as exc:
                    logger.warning("Could not heal stale password display copy: %s", exc)
        return {"valid": valid}

    def _op_set_system_password(self, params: dict[str, Any]) -> dict[str, Any]:
        username = params.get("username", "free")
        new_password = params.get("new_password")
        if not isinstance(username, str) or username not in ALLOWED_PASSWORD_USERS:
            raise PrivHelperValidationError(f"Disallowed username: {username!r}")
        if (
            not isinstance(new_password, str)
            or len(new_password) < 8
            or len(new_password) > 256
            or "\x00" in new_password
            or "\n" in new_password
            or "\r" in new_password
        ):
            raise PrivHelperValidationError("Invalid new password")
        if self._password_setter is not None:
            self._password_setter(username, new_password)
        else:
            from . import system_password as _syspw

            _syspw.set_free_password(new_password)
        return {"updated": True}

    def _op_read_display_password(self, params: dict[str, Any]) -> dict[str, Any]:
        """Return the saved login password, only if it is still the current one."""
        username = params.get("username")
        if not isinstance(username, str) or username not in ALLOWED_DISPLAY_PASSWORD_USERS:
            raise PrivHelperValidationError(f"Disallowed username: {username!r}")
        from . import system_password as _syspw

        if username == "free":
            pw = _syspw.read_display_password()
        else:
            pw = _syspw.read_root_display_password()
        return {
            "password": pw,
            "migration_pending": pw is None and bool(_syspw.migration_pending()),
        }

    def _op_truncate_log(self, params: dict[str, Any]) -> dict[str, Any]:
        log_key = params.get("log_key")
        if not isinstance(log_key, str) or log_key not in self.allowed_log_paths:
            raise PrivHelperValidationError(f"Disallowed log key: {log_key!r}")
        target = self.allowed_log_paths[log_key]
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "w", encoding="utf-8"):
            pass
        return {"truncated": True, "log_key": log_key}

    def _op_support_session(self, params: dict[str, Any]) -> dict[str, Any]:
        subaction = params.get("subaction")
        if not isinstance(subaction, str) or subaction not in ALLOWED_SUPPORT_SUBACTIONS:
            raise PrivHelperValidationError(f"Disallowed support subaction: {subaction!r}")

        ssh_key: str | None = None
        if subaction == "enable":
            raw_key = params.get("ssh_public_key")
            if not isinstance(raw_key, str):
                raise PrivHelperValidationError("ssh_public_key is required for enable")
            try:
                ssh_key = _validate_ssh_pubkey(raw_key)
            except ValueError as exc:
                raise PrivHelperValidationError(f"Invalid SSH public key: {exc}") from exc

        if self._support_handler is not None:
            return self._support_handler(subaction, ssh_key)

        support_user = "sovran-support"
        support_home = "/var/lib/sovran-support"
        support_ssh_dir = "/var/lib/sovran-support/.ssh"
        support_auth_keys = "/var/lib/sovran-support/.ssh/authorized_keys"
        legacy_key_file = "/var/lib/secrets/support-ssh-key"

        if subaction == "status":
            try:
                with open(support_auth_keys, "r", encoding="utf-8") as fh:
                    active = bool(fh.read().strip())
            except FileNotFoundError:
                active = False
            try:
                connected = bool(_user_processes(pwd.getpwnam(support_user).pw_uid))
            except KeyError:
                connected = False
            return {"active": active, "connected": connected}

        if subaction == "enable":
            assert ssh_key is not None
            try:
                pw = pwd.getpwnam(support_user)
            except KeyError:
                return {"ok": False, "error": "sovran-support user does not exist"}
            os.makedirs(support_home, mode=0o700, exist_ok=True)
            os.makedirs(support_ssh_dir, mode=0o700, exist_ok=True)
            os.chown(support_home, pw.pw_uid, pw.pw_gid)
            os.chown(support_ssh_dir, pw.pw_uid, pw.pw_gid)
            fd, tmp_keys = tempfile.mkstemp(dir=support_ssh_dir, prefix=".authorized_keys_tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(ssh_key.strip() + "\n")
                os.chmod(tmp_keys, 0o600)
                os.chown(tmp_keys, pw.pw_uid, pw.pw_gid)
                os.replace(tmp_keys, support_auth_keys)
            except BaseException:
                try:
                    os.unlink(tmp_keys)
                except OSError:
                    pass
                raise
            os.chown(support_ssh_dir, pw.pw_uid, pw.pw_gid)
            return {"ok": True}

        if subaction == "disable":
            for path in (support_auth_keys, legacy_key_file):
                try:
                    os.remove(path)
                except FileNotFoundError:
                    pass
            # Removing the key only stops new logins.
            return {
                "ok": True,
                "disconnected": _disconnect_user(support_user, run_cmd=self._run_cmd),
            }

        if subaction == "lock_wallets":
            return self._op_wallet_acl({"action": "apply"})
        if subaction == "unlock_wallets":
            return self._op_wallet_acl({"action": "revoke"})
        raise PrivHelperValidationError(f"Unsupported support subaction: {subaction!r}")

    def _op_write_internal_ip(self, params: dict[str, Any]) -> dict[str, Any]:
        raw_ip = params.get("ip")
        if not isinstance(raw_ip, str) or len(raw_ip) > 64:
            raise PrivHelperValidationError("Invalid IP address")
        try:
            normalized = str(ipaddress.ip_address(raw_ip.strip()))
        except ValueError as exc:
            raise PrivHelperValidationError(f"Invalid IP address: {raw_ip!r}") from exc
        _atomic_write_text(self.internal_ip_path, normalized, mode=0o644)
        return {"written": True, "ip": normalized}

    def _op_write_nostr_pubkey(self, params: dict[str, Any]) -> dict[str, Any]:
        raw_key = params.get("pubkey")
        if not isinstance(raw_key, str):
            raise PrivHelperValidationError("pubkey must be a string")
        cleaned = raw_key.strip().lower()
        if not _NOSTR_HEX_RE.fullmatch(cleaned):
            raise PrivHelperValidationError("pubkey must be a 64-character lowercase hex string")
        _atomic_write_text(self.nostr_pubkey_path, cleaned, mode=0o644)
        return {"written": True, "pubkey": cleaned}

    def _op_write_role_state(self, params: dict[str, Any]) -> dict[str, Any]:
        role = params.get("role", "server_plus_desktop")
        if role != "server_plus_desktop":
            raise PrivHelperValidationError(f"Disallowed target role: {role!r}")
        _atomic_write_text(self.role_state_path, ROLE_STATE_SERVER_NIX, mode=0o644)
        return {"written": True, "role": role}

    def _op_password_migration(self, params: dict[str, Any]) -> dict[str, Any]:
        action = params.get("action")
        if not isinstance(action, str) or action not in ALLOWED_MIGRATION_ACTIONS:
            raise PrivHelperValidationError(f"Disallowed migration action: {action!r}")
        from . import system_password as _syspw

        if action == "status":
            pw = _syspw.migration_pending()
            return {"pending": bool(pw), "password": pw}
        ok = bool(_syspw.acknowledge_migration())
        return {"acknowledged": ok}

    def _op_wallet_acl(self, params: dict[str, Any]) -> dict[str, Any]:
        action = params.get("action")
        if not isinstance(action, str) or action not in ALLOWED_WALLET_ACL_ACTIONS:
            raise PrivHelperValidationError(f"Disallowed wallet ACL action: {action!r}")
        existing = [p for p in WALLET_PROTECTED_PATHS if os.path.exists(p)]
        ok = True
        for path in existing:
            if action == "apply":
                cmd = ["setfacl", "-RP", "-m", "u:sovran-support:---", path]
            else:
                cmd = ["setfacl", "-RP", "-x", "u:sovran-support", path]
            proc = self._run_cmd(cmd, capture_output=True, text=True, timeout=15, check=False)
            if proc.returncode != 0:
                ok = False
        return {"ok": ok, "paths": existing}

    def _op_detect_backup_drives(self, _params: dict[str, Any]) -> dict[str, Any]:
        from . import backup_ops

        media_root = os.path.join(
            self.secret_root_prefix or "/", backup_ops.MEDIA_ROOT.lstrip("/")
        )
        return {"drives": backup_ops.detect_external_drives(media_root)}

    def _op_eject_backup_drive(self, params: dict[str, Any]) -> dict[str, Any]:
        target = params.get("target")
        if (
            not isinstance(target, str)
            or not target.strip()
            or "\x00" in target
            or "\n" in target
            or "\r" in target
            or ".." in Path(target).parts
        ):
            raise PrivHelperValidationError("Invalid backup drive mount path")
        norm = os.path.normpath(target.strip())
        if not any(norm.startswith(prefix) and len(norm) > len(prefix) for prefix in _BACKUP_MOUNT_PREFIXES):
            raise PrivHelperValidationError(f"Disallowed eject mount path: {target!r}")
        from . import backup_ops

        return backup_ops.eject_external_drive(norm, run_cmd=self._run_cmd, which_fn=shutil.which)

    def _op_get_firewall_ports(self, _params: dict[str, Any]) -> dict[str, Any]:
        tcp: set[int] = set()
        udp: set[int] = set()
        try:
            proc = self._run_cmd(
                ["nft", "list", "ruleset"],
                capture_output=True, text=True, timeout=5, check=False,
            )
            if proc.returncode == 0:
                text = proc.stdout
                for proto, bucket in (("tcp", tcp), ("udp", udp)):
                    for m in re.finditer(rf"{proto}\s+dport\s+\{{\s*([^}}]+?)\s*\}}", text):
                        for token in re.split(r"[\s,]+", m.group(1)):
                            token = token.strip()
                            if re.match(r"^\d+$", token):
                                bucket.add(int(token))
                            elif re.match(r"^(\d+)-(\d+)$", token):
                                lo, hi = token.split("-")
                                bucket.update(range(int(lo), int(hi) + 1))
                    for m in re.finditer(rf"{proto}\s+dport\s+(\d+(?:-\d+)?)\b", text):
                        token = m.group(1)
                        if re.match(r"^\d+$", token):
                            bucket.add(int(token))
                        else:
                            lo, hi = token.split("-")
                            bucket.update(range(int(lo), int(hi) + 1))
                return {"tcp": sorted(tcp), "udp": sorted(udp)}
        except Exception:
            pass
        try:
            proc = self._run_cmd(
                ["iptables", "-L", "-n"],
                capture_output=True, text=True, timeout=5, check=False,
            )
            if proc.returncode == 0:
                for line in proc.stdout.splitlines():
                    m = re.search(r"(tcp|udp).*dpts?:(\d+)(?::(\d+))?", line)
                    if m:
                        bucket = tcp if m.group(1) == "tcp" else udp
                        lo = int(m.group(2))
                        hi = int(m.group(3)) if m.group(3) else lo
                        bucket.update(range(lo, hi + 1))
        except Exception:
            pass
        return {"tcp": sorted(tcp), "udp": sorted(udp)}

    def _op_get_bitcoin_sync(self, _params: dict[str, Any]) -> dict[str, Any]:
        datadir = os.environ.get(
            "SOVRAN_BITCOIN_DATADIR",
            "/run/media/Second_Drive/BTCEcoandBackup/Bitcoin_Node",
        )
        try:
            proc = self._run_cmd(
                ["bitcoin-cli", f"-datadir={datadir}", "getblockchaininfo"],
                capture_output=True, text=True, timeout=3, check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                return {"info": json.loads(proc.stdout)}
        except Exception:
            pass
        return {"info": None}

    def _op_verify_integrity(self, _params: dict[str, Any]) -> dict[str, Any]:
        flake_commit = ""
        repo_url = ""
        try:
            with open("/etc/nixos/flake.lock", "r", encoding="utf-8") as fh:
                lock_data = json.load(fh)
            nodes = lock_data.get("nodes", {})
            root_inputs = nodes.get("root", {}).get("inputs", {})
            for input_name in root_inputs.values():
                node_name = (
                    input_name
                    if isinstance(input_name, str)
                    else (input_name[0] if input_name else "")
                )
                node = nodes.get(node_name, {})
                locked = node.get("locked", {})
                if locked.get("rev"):
                    flake_commit = locked["rev"]
                    owner = locked.get("owner", "")
                    repo = locked.get("repo", "")
                    if owner and repo:
                        repo_url = f"https://github.com/{owner}/{repo}/commit/{flake_commit}"
                    break
        except Exception:
            pass

        store_verified = False
        store_errors: list[str] = []
        nix_bin = "/run/current-system/sw/bin/nix"
        if not os.path.exists(nix_bin):
            nix_bin = shutil.which("nix") or nix_bin
        try:
            result = self._run_cmd(
                [nix_bin, "store", "verify", "--all", "--no-trust"],
                capture_output=True, text=True, timeout=300, check=False,
            )
            combined = ((result.stdout or "") + (result.stderr or "")).strip()
            if result.returncode == 0:
                store_verified = True
            else:
                store_errors = [line for line in combined.splitlines() if line.strip()]
        except subprocess.TimeoutExpired:
            store_errors = ["Verification timed out after 5 minutes."]
        except Exception as exc:
            logger.warning("Nix store verification failed: %s", exc)
            store_errors = ["Verification failed unexpectedly."]

        system_matches = False
        current_system_path = ""
        expected_system_path = ""
        try:
            current_system_path = os.path.realpath("/run/current-system")
            tmpdir = tempfile.mkdtemp(prefix="sovran-verify-")
            try:
                result_link = os.path.join(tmpdir, "result")
                result = self._run_cmd(
                    [
                        nix_bin, "build",
                        "/etc/nixos#nixosConfigurations.nixos.config.system.build.toplevel",
                        "--out-link", result_link,
                    ],
                    capture_output=True, text=True, timeout=600,
                    cwd=tmpdir, check=False,
                )
                if result.returncode == 0:
                    if os.path.islink(result_link):
                        expected_system_path = os.path.realpath(result_link)
                        system_matches = (current_system_path == expected_system_path)
                    else:
                        expected_system_path = "Build succeeded but no result symlink found"
                else:
                    logger.warning(
                        "System verification build failed: %s",
                        ((result.stderr or result.stdout or "").strip())[:500],
                    )
                    expected_system_path = "Build failed"
            finally:
                shutil.rmtree(tmpdir, ignore_errors=True)
        except subprocess.TimeoutExpired:
            expected_system_path = "Build timed out"
        except Exception as exc:
            logger.warning("System verification failed: %s", exc)
            expected_system_path = "Verification failed"

        return {
            "flake_commit": flake_commit,
            "repo_url": repo_url,
            "store_verified": store_verified,
            "store_errors": store_errors,
            "system_matches": system_matches,
            "current_system_path": current_system_path,
            "expected_system_path": expected_system_path,
        }

    def _op_security_reset(self, params: dict[str, Any]) -> dict[str, Any]:
        new_free = params.get("new_free_password")
        new_root = params.get("new_root_password")
        for label, pw in (("new_free_password", new_free), ("new_root_password", new_root)):
            if (
                not isinstance(pw, str)
                or len(pw) < 8
                or len(pw) > 256
                or "\x00" in pw
                or "\n" in pw
                or "\r" in pw
            ):
                raise PrivHelperValidationError(f"Invalid {label}")

        errors: list[str] = []
        for path in SECURITY_RESET_WIPE_PATHS:
            if os.path.exists(path):
                try:
                    shutil.rmtree(path, ignore_errors=True)
                except Exception as exc:
                    logger.warning("Failed to wipe path %s: %s", path, exc)
                    errors.append("wipe_path_failed")

        # Recreate /var/lib/sovran & /var/lib/sovran-hub with sovran-hub ownership
        try:
            pw_hub = pwd.getpwnam("sovran-hub")
            for d, mode in (("/var/lib/sovran", 0o755), ("/var/lib/sovran-hub", 0o700)):
                os.makedirs(d, mode=mode, exist_ok=True)
                os.chown(d, pw_hub.pw_uid, pw_hub.pw_gid)
        except (KeyError, OSError):
            pass

        try:
            result = self._run_cmd(
                [
                    "sudo", "-u", "postgres", "psql", "-At", "-c",
                    "SELECT datname FROM pg_database WHERE datistemplate = false AND datname NOT IN ('postgres')",
                ],
                capture_output=True, text=True, timeout=30, check=False,
            )
            if result.returncode == 0:
                for line in result.stdout.splitlines():
                    dbname = line.strip()
                    if dbname and _SAFE_DB_NAME_RE.fullmatch(dbname):
                        self._run_cmd(
                            ["sudo", "-u", "postgres", "dropdb", "--if-exists", dbname],
                            capture_output=True, text=True, timeout=30, check=False,
                        )
        except Exception as exc:
            logger.warning("Postgres wipe failed: %s", exc)
            errors.append("postgres_wipe_failed")

        try:
            result = self._run_cmd(
                ["mysql", "-u", "root", "-NBe", "SHOW DATABASES"],
                capture_output=True, text=True, timeout=30, check=False,
            )
            if result.returncode == 0:
                skip = {"Database", "information_schema", "performance_schema", "mysql", "sys"}
                for line in result.stdout.splitlines():
                    dbname = line.strip()
                    if dbname and dbname not in skip and _SAFE_DB_NAME_RE.fullmatch(dbname):
                        self._run_cmd(
                            ["mysql", "-u", "root", "-e", f"DROP DATABASE IF EXISTS `{dbname}`"],
                            capture_output=True, text=True, timeout=30, check=False,
                        )
        except Exception as exc:
            logger.warning("MariaDB wipe failed: %s", exc)
            errors.append("mariadb_wipe_failed")

        from . import system_password as _syspw

        for setter, pw, tag in (
            (_syspw.set_free_password, new_free, "free"),
            (_syspw.set_root_password, new_root, "root"),
        ):
            try:
                setter(pw)
            except Exception as exc:
                logger.warning("security reset: set %s password failed: %s", tag, exc)
                errors.append(f"set_{tag}_password_failed")

        return {"ok": True, "errors": errors}


# ── Unix-Socket Server ────────────────────────────────────────────────────────

def resolve_default_allowed_uids(extra_users: tuple[str, ...] = ("sovran-hub",)) -> frozenset[int]:
    """Return UIDs permitted to talk to the helper (root + sovran-hub if present)."""
    uids = {0}
    for name in extra_users:
        try:
            uids.add(pwd.getpwnam(name).pw_uid)
        except KeyError:
            pass
    return frozenset(uids)


class PrivHelperServer:
    """Threaded Unix-domain stream socket server enforcing SO_PEERCRED."""

    def __init__(
        self,
        socket_path: str = DEFAULT_SOCKET_PATH,
        *,
        dispatcher: PrivHelperDispatcher | None = None,
        allowed_uids: frozenset[int] | None = None,
        socket_group: str | None = "sovran-hub",
        socket_mode: int = 0o660,
        client_timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        self.socket_path = socket_path
        self.dispatcher = dispatcher or PrivHelperDispatcher()
        self.allowed_uids = (
            frozenset(allowed_uids)
            if allowed_uids is not None
            else resolve_default_allowed_uids()
        )
        self.socket_group = socket_group
        self.socket_mode = socket_mode
        self.client_timeout = client_timeout
        self._sock: socket.socket | None = None
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def bind(self) -> None:
        parent = os.path.dirname(self.socket_path)
        if parent:
            os.makedirs(parent, mode=0o750, exist_ok=True)
        try:
            os.unlink(self.socket_path)
        except FileNotFoundError:
            pass

        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old_umask = os.umask(0o177)
        try:
            sock.bind(self.socket_path)
        finally:
            os.umask(old_umask)

        if self.socket_group:
            try:
                gid = grp.getgrnam(self.socket_group).gr_gid
                os.chown(self.socket_path, -1, gid)
                if parent:
                    os.chown(parent, -1, gid)
            except (KeyError, PermissionError, OSError):
                pass
        os.chmod(self.socket_path, self.socket_mode)
        sock.listen(32)
        sock.settimeout(0.05)
        self._sock = sock

    def _handle_client(self, conn: socket.socket) -> None:
        with conn:
            conn.settimeout(self.client_timeout)
            try:
                pid, uid, _gid = get_peer_credentials(conn)
                if uid not in self.allowed_uids:
                    logger.warning(
                        "Rejected unauthorized helper connection from uid=%d pid=%d",
                        uid,
                        pid,
                    )
                    send_frame(
                        conn,
                        {
                            "ok": False,
                            "error_type": "permission",
                            "error": f"UID {uid} is not authorized",
                        },
                    )
                    return

                request = recv_frame(conn)
                op_name = request.get("op") if isinstance(request, dict) else None
                if isinstance(op_name, str) and op_name in LONG_RUNNING_OP_TIMEOUTS:
                    conn.settimeout(LONG_RUNNING_OP_TIMEOUTS[op_name])
                result = self.dispatcher.dispatch(request)
                send_frame(conn, {"ok": True, "result": result})
            except PrivHelperValidationError as exc:
                try:
                    send_frame(
                        conn,
                        {"ok": False, "error_type": "validation", "error": str(exc)},
                    )
                except OSError:
                    pass
            except PrivHelperPermissionError as exc:
                try:
                    send_frame(
                        conn,
                        {"ok": False, "error_type": "permission", "error": str(exc)},
                    )
                except OSError:
                    pass
            except Exception as exc:
                logger.exception("Unhandled error in priv_helper request")
                try:
                    send_frame(
                        conn,
                        {"ok": False, "error_type": "internal", "error": str(exc)},
                    )
                except OSError:
                    pass

    def serve_forever(self) -> None:
        if self._sock is None:
            self.bind()
        assert self._sock is not None
        while not self._stop_event.is_set():
            sock = self._sock
            if sock is None:
                break
            try:
                readable, _, _ = select.select([sock], [], [], 0.05)
                if not readable:
                    continue
                conn, _ = sock.accept()
            except (socket.timeout, InterruptedError):
                continue
            except (OSError, ValueError):
                break
            t = threading.Thread(target=self._handle_client, args=(conn,), daemon=True)
            t.start()

    def start_background(self) -> None:
        if self._sock is None:
            self.bind()
        self._thread = threading.Thread(target=self.serve_forever, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None
        try:
            os.unlink(self.socket_path)
        except OSError:
            pass


# ── Client ────────────────────────────────────────────────────────────────────

class PrivHelperClient:
    """Synchronous client used by the unprivileged SovranOS Hub web process."""

    def __init__(
        self,
        socket_path: str = DEFAULT_SOCKET_PATH,
        *,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        self.socket_path = socket_path
        self.timeout = timeout

    def call(
        self,
        op: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(self.timeout if timeout is None else timeout)
            sock.connect(self.socket_path)
            send_frame(sock, {"op": op, "params": params or {}})
            reply = recv_frame(sock)

        if not reply.get("ok"):
            err_type = reply.get("error_type", "internal")
            err_msg = str(reply.get("error", "Helper operation failed"))
            if err_type == "validation":
                raise PrivHelperValidationError(err_msg)
            if err_type == "permission":
                raise PrivHelperPermissionError(err_msg)
            raise PrivHelperError(err_msg)

        result = reply.get("result")
        return result if isinstance(result, dict) else {}

    def ping(self) -> dict[str, Any]:
        return self.call("ping")

    def systemctl_action(self, action: str, unit: str, *, no_block: bool = False) -> bool:
        res = self.call(
            "systemctl_action",
            {"action": action, "unit": unit, "no_block": no_block},
        )
        return bool(res.get("success"))

    def read_secret(self, path: str) -> str | None:
        res = self.call("read_secret", {"path": path})
        return str(res["content"]) if res.get("exists") else None

    def web_app_version(self, unit: str) -> str | None:
        return self.call("web_app_version", {"unit": unit}).get("version")

    def write_hub_overrides(
        self,
        *,
        features: dict[str, bool],
        nostr_pubkey: str | None = None,
        timezone: str | None = None,
        locale: str | None = None,
    ) -> None:
        self.call(
            "write_hub_overrides",
            {
                "features": features,
                "nostr_pubkey": nostr_pubkey,
                "timezone": timezone,
                "locale": locale,
            },
        )

    def write_domain_file(self, domain_name: str, value: str) -> str:
        res = self.call("write_domain_file", {"domain_name": domain_name, "value": value})
        return str(res["value"])

    def write_ddns_urls(self, urls: list[str]) -> int:
        res = self.call("write_ddns_urls", {"urls": urls})
        return int(res.get("count", 0))

    def verify_system_password(
        self,
        password: str,
        *,
        username: str = "free",
        heal_display: bool = False,
    ) -> bool:
        res = self.call(
            "verify_system_password",
            {
                "username": username,
                "password": password,
                "heal_display": heal_display,
            },
        )
        return bool(res.get("valid"))

    def set_system_password(self, new_password: str, *, username: str = "free") -> None:
        self.call(
            "set_system_password",
            {"username": username, "new_password": new_password},
        )

    def read_display_password(self, username: str) -> tuple[str | None, bool]:
        """(password or None, migration pending); None means it cannot be shown."""
        res = self.call("read_display_password", {"username": username})
        return res.get("password") or None, bool(res.get("migration_pending"))

    def truncate_log(self, log_key: str) -> None:
        self.call("truncate_log", {"log_key": log_key})

    def support_session(self, subaction: str, *, ssh_public_key: str | None = None) -> dict[str, Any]:
        params: dict[str, Any] = {"subaction": subaction}
        if ssh_public_key is not None:
            params["ssh_public_key"] = ssh_public_key
        return self.call("support_session", params)

    def write_internal_ip(self, ip: str) -> str:
        res = self.call("write_internal_ip", {"ip": ip})
        return str(res.get("ip", ip))

    def write_nostr_pubkey(self, pubkey: str) -> str:
        res = self.call("write_nostr_pubkey", {"pubkey": pubkey})
        return str(res.get("pubkey", pubkey))

    def write_role_state(self, role: str = "server_plus_desktop") -> None:
        self.call("write_role_state", {"role": role})

    def password_migration(self, action: str) -> dict[str, Any]:
        return self.call("password_migration", {"action": action})

    def wallet_acl(self, action: str) -> bool:
        res = self.call("wallet_acl", {"action": action})
        return bool(res.get("ok"))

    def detect_backup_drives(self) -> list[dict[str, Any]]:
        return list(self.call("detect_backup_drives").get("drives") or [])

    def eject_backup_drive(self, target: str) -> dict[str, Any]:
        return self.call("eject_backup_drive", {"target": target})

    def get_firewall_ports(self) -> dict[str, set[int]]:
        res = self.call("get_firewall_ports")
        return {
            "tcp": {int(p) for p in res.get("tcp", [])},
            "udp": {int(p) for p in res.get("udp", [])},
        }

    def get_bitcoin_sync(self) -> dict[str, Any] | None:
        res = self.call("get_bitcoin_sync")
        info = res.get("info")
        return info if isinstance(info, dict) else None

    def verify_integrity(self) -> dict[str, Any]:
        return self.call(
            "verify_integrity",
            timeout=LONG_RUNNING_OP_TIMEOUTS["verify_integrity"],
        )

    def security_reset(self, new_free_password: str, new_root_password: str) -> dict[str, Any]:
        return self.call(
            "security_reset",
            {
                "new_free_password": new_free_password,
                "new_root_password": new_root_password,
            },
            timeout=LONG_RUNNING_OP_TIMEOUTS["security_reset"],
        )


def get_client() -> PrivHelperClient | None:
    """Return a configured client when ``SOVRAN_HUB_HELPER_SOCKET`` is active."""
    sock_path = os.environ.get(SOCKET_ENV_VAR, "").strip()
    if not sock_path:
        return None
    if not os.path.exists(sock_path):
        return None
    return PrivHelperClient(sock_path)


def read_domain_file(path: str) -> str:
    """Return the domain saved in *path*, asking the helper if the Hub may not open it.

    Computers set up by the old installer have domain files (mode 0770) that
    only Caddy can open. Raises ``FileNotFoundError`` only if there is no file,
    and another ``OSError`` if it cannot be read, so the two stay distinct.
    """
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read(512).strip()
    except PermissionError:
        client = get_client()
        if client is None or path not in ALLOWED_SECRET_PATHS:
            raise
        try:
            content = client.read_secret(path)
        except PrivHelperError as exc:
            raise PermissionError(f"Cannot read {path}: {exc}") from exc
    if content is None:
        raise FileNotFoundError(path)
    return content[:512].strip()


def truncate_log_or_direct(log_key: str, fallback_path: str) -> None:
    """Truncate a Hub log via the privilege helper when active, else directly."""
    client = get_client()
    if client is not None and log_key in ALLOWED_LOG_PATHS:
        client.truncate_log(log_key)
        return
    with open(fallback_path, "w", encoding="utf-8"):
        pass


async def trigger_unit_async(
    unit: str,
    *,
    reset_failed: bool = False,
    systemctl_bin: str = "systemctl",
) -> bool:
    """Trigger a detached systemd unit via the privilege helper when active."""
    client = get_client()
    if client is not None and unit in ALLOWED_SYSTEMD_UNITS:
        loop = asyncio.get_running_loop()
        if reset_failed:
            await loop.run_in_executor(
                None, lambda: client.systemctl_action("reset-failed", unit)
            )
        return await loop.run_in_executor(
            None, lambda: client.systemctl_action("start", unit, no_block=True)
        )

    if reset_failed:
        rf_proc = await asyncio.create_subprocess_exec(
            systemctl_bin, "reset-failed", unit,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await rf_proc.wait()

    proc = await asyncio.create_subprocess_exec(
        systemctl_bin, "start", "--no-block", unit,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    await proc.wait()
    return proc.returncode == 0


# ── CLI Entrypoint (for systemd service in PR 3) ─────────────────────────────

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="sovran-hub-helper",
        description="Privileged Unix-socket helper for the unprivileged SovranOS Hub web process.",
    )
    parser.add_argument(
        "--socket",
        default=os.environ.get(SOCKET_ENV_VAR, DEFAULT_SOCKET_PATH),
        help="Path to the Unix domain socket to listen on.",
    )
    parser.add_argument(
        "--allowed-user",
        action="append",
        dest="allowed_users",
        default=None,
        help="System username allowed to connect via SO_PEERCRED (root is always allowed).",
    )
    parser.add_argument(
        "--socket-group",
        default="sovran-hub",
        help="Group ownership applied to the socket (mode 0660).",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [sovran-hub-helper] %(levelname)s %(message)s",
    )
    extra_users = tuple(args.allowed_users) if args.allowed_users else ("sovran-hub",)
    allowed_uids = resolve_default_allowed_uids(extra_users=extra_users)
    server = PrivHelperServer(
        socket_path=args.socket,
        allowed_uids=allowed_uids,
        socket_group=args.socket_group or None,
    )

    def _handle_sig(_signum: int, _frame: Any) -> None:
        server.stop()

    signal.signal(signal.SIGTERM, _handle_sig)
    signal.signal(signal.SIGINT, _handle_sig)

    server.bind()
    logger.info("Listening on %s (allowed_uids=%s)", args.socket, sorted(server.allowed_uids))
    try:
        server.serve_forever()
    finally:
        server.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
