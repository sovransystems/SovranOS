"""SovranOS Hub — FastAPI web server."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import ipaddress
import json
import logging
import os
import pwd
import re
import secrets
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Lock

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi.requests import Request
from html import escape as _html_escape
from pydantic import BaseModel
from starlette.middleware.base import BaseHTTPMiddleware

from .config import load_config, load_versions
from . import systemctl as sysctl
from . import system_password as sp
from .priv_helper import read_domain_file
from .qr_utils import (
    _generate_qr_base64,
    _generate_qr_png_bytes,
    _generate_qr_svg,
    _nwc_lnurl_bech32,
)
import sys as _sys
from .routers import auth as _auth_router
from .routers import backups as _backups_router
from .routers import domains as _domains_router
from .routers import features as _features_router
from .routers import matrix as _matrix_router
from .routers import network as _network_router
from .routers import nwc as _nwc_router
from .routers import onboarding as _onboarding_router
from .routers import security as _security_router
from .routers import services as _services_router
from .routers import support as _support_router
from .routers import system_locale as _system_locale_router
from .routers import updates as _updates_router
from .routers.auth import _get_sovran_version
from .routers.features import FeatureToggleRequest, api_features_toggle
from .routers.support import api_support_status
from .routers.domains import (
    _run_njalla_ddns,
    migrate_legacy_njalla_script as _domains_migrate_legacy_njalla,
)
from .routers.onboarding import ROLE_STATE_NIX
from .routers.system_locale import SUPPORTED_LOCALES
from . import support_ops as _support_ops
from . import backup_ops as _backup_ops
from .ddns_update import normalise_url as _normalise_ddns_url
from .security_helpers import (
    _nix_escape,
    _nostr_key_to_hex,
    _hex_to_npub,
    _validate_ddns_url,
    _validate_ssh_pubkey,
    _DDNS_URL_MAX_LEN,
    _DDNS_CONTROL_RE,
    _DDNS_ALLOWED_HOSTNAMES,
    _SSH_PUBKEY_ALGORITHMS,
    load_session_store,
    save_session_store,
    LoginThrottle,
    LanPolicy,
    HostPolicy,
    is_loopback_host,
    check_csrf_request,
    check_auto_login_request,
    LOGIN_FAIL_DELAY,
    LOGIN_FAIL_MAX_DELAY,
    LOGIN_FAIL_WINDOW,
    LOGIN_FAIL_MAX,
    LOGIN_LOCKOUT_SECONDS,
)
from .update_state import effective_update_status
from .update_scope import change_affects_system

logger = logging.getLogger(__name__)

# ── Constants ──────────────────────────────────────────────────────

FLAKE_LOCK_PATH = "/etc/nixos/flake.lock"
FLAKE_INPUT_NAME = "Sovran_Systems"
GITEA_API_BASE = "https://git.sovransystems.com/api/v1/repos/Sovran_Systems/Sovran_SystemsOS/commits"
GITEA_TREES_API_BASE = "https://git.sovransystems.com/api/v1/repos/Sovran_Systems/Sovran_SystemsOS/git/trees"

UPDATE_LOG        = "/var/log/sovran-hub-update.log"
UPDATE_STATUS     = "/var/log/sovran-hub-update.status"
UPDATE_UNIT       = "sovran-hub-update.service"

REBUILD_LOG    = "/var/log/sovran-hub-rebuild.log"
REBUILD_STATUS = "/var/log/sovran-hub-rebuild.status"
REBUILD_UNIT   = "sovran-hub-rebuild.service"
REBOOT_UNIT    = "sovran-hub-reboot.service"

# Set to True by _startup_recover_stale_status() when it corrects a stale
# RUNNING → SUCCESS/FAILED for the update unit.  Consumed by the first call
# to api_updates_status() so that the full log is returned to the frontend
# even when the frontend's offset is pointing past the pre-restart content.
_update_recovery_happened: bool = False
_cached_external_ip: str = "unavailable"
_domain_reachability_cache: dict[str, dict] = {}
_domain_reachability_cache_lock = Lock()
_DOMAIN_REACHABILITY_TTL = 60
_DOMAIN_REACHABILITY_STARTUP_DELAY = 5
_domain_reachability_task: asyncio.Task | None = None
_domain_reachability_task_lock = asyncio.Lock()

# Short-lived local diagnostics caches.  These values are only used for the
# dashboard's health hints, so a few seconds of staleness is preferable to
# launching several subprocesses and DNS lookups on every five-second poll.
_PORT_CACHE_TTL = 5
_port_cache_lock = Lock()
_listening_ports_cache: tuple[float, dict[str, set[int]]] = (0.0, {"tcp": set(), "udp": set()})
_firewall_ports_cache: tuple[float, dict[str, set[int]]] = (0.0, {"tcp": set(), "udp": set()})
_DOMAIN_DNS_CACHE_TTL = 60
_domain_dns_cache_lock = Lock()
_domain_dns_cache: dict[str, tuple[float, list[str]]] = {}

# Units to start after the next successful rebuild (feature enable flow)
_pending_service_starts: set[str] = set()
_pending_service_starts_lock = Lock()

BACKUP_LOG         = "/var/log/sovran-hub-backup.log"
BACKUP_STATUS      = "/var/log/sovran-hub-backup.status"
BACKUP_LOCK        = "/var/lock/sovran-hub-backup.lock"
BACKUP_TARGET_FILE = os.environ.get("BACKUP_TARGET_FILE", "/run/sovran-hub-backup.target")
BACKUP_UNIT        = "sovran-hub-backup.service"
BACKUP_SCRIPT      = os.path.join(os.path.dirname(os.path.abspath(__file__)), "scripts", "sovran-hub-backup.sh")
_backup_launch_monotonic: float = 0.0
_BACKUP_LAUNCH_GRACE_SECONDS = 5.0

CUSTOM_NIX  = "/etc/nixos/custom.nix"
HUB_BEGIN   = "  # ── Hub Managed (do not edit) ──────────────"
HUB_END     = "  # ── End Hub Managed ────────────────────────"
DOMAINS_DIR = "/var/lib/domains"
NOSTR_PUBKEY_FILE = "/var/lib/secrets/nostr_pubkey"
# Retired relay wrote the npub here; read-only fallback so the key survives the upgrade.
NOSTR_NPUB_LEGACY_FILE = "/var/lib/secrets/nostr_npub"
NJALLA_SCRIPT     = "/var/lib/njalla/njalla.sh"
NJALLA_DDNS_URLS_FILE = "/var/lib/njalla/ddns_urls.json"

# Nostr npub validation, SSH pubkey validation, DDNS URL validation, and
# Nix escaping are imported from security_helpers (single source of truth).

# Systemd service that rewrites the Sovran-managed /etc/hosts loopback block
SOVRAN_HOSTS_SERVICE = "sovran-hosts-update.service"

# Caddy and its runtime Caddyfile generator (see modules/core/caddy.nix).
# caddy-generate-config.service rewrites /run/caddy/Caddyfile from
# /var/lib/domains/*; caddy.service serves that generated config.
CADDY_GENERATE_UNIT = "caddy-generate-config.service"
CADDY_UNIT          = "caddy.service"

# Domain keys that produce a public HTTPS virtual host via Caddy
_SERVICE_DOMAIN_KEYS = frozenset([
    "matrix", "wordpress", "nextcloud", "btcpayserver",
    "vaultwarden", "nostr-rs-relay", "element-calling", "lightning",
])

INTERNAL_IP_FILE = "/var/lib/secrets/internal-ip"
EXTERNAL_IP_FILE = "/var/lib/secrets/external-ip"
ZEUS_CONNECT_FILE = "/var/lib/secrets/zeus-connect-url"

ONBOARDING_FLAG = "/var/lib/sovran/onboarding-complete"
AUTOLAUNCH_DISABLE_FLAG = "/var/lib/sovran/hub-autolaunch-disabled"

# ── Hub web authentication ────────────────────────────────────────

# free/root password verify/set/display lives in system_password.py.
# Under the unprivileged sovran-hub service (Issue #441), SOVRAN_HUB_STATE_DIR
# points to /var/lib/sovran-hub (owned 0700 sovran-hub:sovran-hub); it defaults
# to /var/lib/secrets for backwards compatibility when running directly.
_HUB_STATE_DIR           = os.environ.get("SOVRAN_HUB_STATE_DIR", "/var/lib/secrets")
HUB_SESSION_SECRET_FILE  = os.path.join(_HUB_STATE_DIR, "hub-session-secret")
SESSION_COOKIE_NAME      = "hub_session"
SESSION_MAX_AGE          = 86400  # 24 hours
# Exists while the user of this computer is signed out of the Hub. The desktop
# icon then asks for the password. Removed by the next sign-in on this computer.
DESKTOP_SIGNED_OUT_FILE  = os.path.join(_HUB_STATE_DIR, "desktop-signed-out")

# Sessions are persisted here so logins survive a restart of the Hub service.
# nixos-rebuild switch restarts sovran-hub-web.service during activation (its
# unit definition changes with every feature toggle — e.g. the Bitcoin
# PATH).  Without persistence the browser session dies mid-rebuild, the
# /api/rebuild/status polling starts receiving 401s and the rebuild modal
# hangs forever showing "Applying changes…".
SESSIONS_FILE = os.path.join(_HUB_STATE_DIR, "hub-sessions.json")

# Session store: token → expiry timestamp (float).  Loaded lazily from
# SESSIONS_FILE on first use and written back on every meaningful change.
_sessions: dict[str, float] = {}
_sessions_loaded = False
_sessions_lock = Lock()

# Sliding the expiry on every authenticated request would rewrite the store on
# every poll, so persist slide-only updates at most this often.
_SESSION_PERSIST_MIN_INTERVAL = 30.0  # seconds
_sessions_last_persist = 0.0

# Failed login tracking.
#
# LOGIN_FAIL_MAX used to be declared here and never read anywhere: the only
# thing a failed attempt cost an attacker was a flat 2 second delay, and there
# was no lockout, no escalation and no ban. The throttling now lives in
# security_helpers.LoginThrottle, which ramps the delay and refuses an address
# outright once it has tripped LOGIN_FAIL_MAX inside the window.
#
# The window moved from 60s to 900s. With the ramping delay, reaching
# LOGIN_FAIL_MAX takes about 80 seconds, so a 60 second window expired the
# earliest failures before the limit could ever be reached — the old constant
# could not have worked even if it had been wired up.
_login_throttle = LoginThrottle()

# Public paths that are accessible without a valid session
_AUTH_EXEMPT_PATHS = {"/login", "/api/login", "/auto-login", "/api/ping"}
# Prefixes for static assets required by the login page
_AUTH_EXEMPT_PREFIXES = (
    "/static/css/",
    "/static/sovran-hub-icon.svg",
)

# ── Security constants ────────────────────────────────────────────

SECURITY_BANNER_DISMISSED_FLAG = "/var/lib/sovran/security-banner-dismissed"

# ── Tech Support constants ────────────────────────────────────────

SUPPORT_KEY_FILE = "/root/.ssh/sovran_support_authorized"
AUTHORIZED_KEYS  = "/root/.ssh/authorized_keys"
SUPPORT_STATUS_FILE = os.path.join(_HUB_STATE_DIR, "support-session-status")

SUPPORT_KEY_COMMENT = "sovransystemsos-support"

# Maximum duration for a support session in seconds (24 hours).
# After this time the session is automatically expired on startup and on any
# support status/wallet operation.
SUPPORT_SESSION_MAX_SECONDS = 86400  # 24 hours

# Dedicated restricted support user (non-root) for wallet privacy
SUPPORT_USER              = "sovran-support"
SUPPORT_USER_HOME         = "/var/lib/sovran-support"
SUPPORT_USER_SSH_DIR      = "/var/lib/sovran-support/.ssh"
SUPPORT_USER_AUTH_KEYS    = "/var/lib/sovran-support/.ssh/authorized_keys"

# Audit log for all support session events
SUPPORT_AUDIT_LOG = "/var/log/sovran-support-audit.log"

# Time-limited wallet unlock state
WALLET_UNLOCK_FILE             = os.path.join(_HUB_STATE_DIR, "support-wallet-unlock")
WALLET_UNLOCK_DURATION_DEFAULT = 3600  # seconds (1 hour)
# v1.3.0 recorded grants here but looked for them above, so they never ended.
OLD_WALLET_UNLOCK_FILE         = "/var/lib/sovran/support-wallet-unlock.json"
_WALLET_LOCK_CHECK_SECONDS     = 60.0
_wallet_unlock_lock = threading.RLock()
_wallet_lock_timer: threading.Timer | None = None

# Wallet paths protected by default from the support user
PROTECTED_WALLET_PATHS: list[str] = [
    "/etc/nix-bitcoin-secrets",
    "/var/lib/bitcoind",
    "/var/lib/lnd",
    "/run/media/Second_Drive/BTCEcoandBackup",
    "/home",
]

# Server-side independent expiry timer for the active support session.
# Scheduled when a session is enabled; cancelled when disabled.
_support_expiry_timer: threading.Timer | None = None
_support_expiry_timer_lock = Lock()

CATEGORY_ORDER = [
    ("infrastructure", "Infrastructure"),
    ("bitcoin",        "Bitcoin"),
    ("communication",  "Communication"),
    ("apps",           "Personal Apps"),
    ("nostr",          "Nostr"),
    ("support",        "Support"),
    ("feature-manager", "Feature Manager"),
]

FEATURE_REGISTRY = [
    {
        "id": "rdp",
        "name": "Remote Desktop",
        "description": "Access your desktop from a device on your home network — no router setup needed",
        "category": "infrastructure",
        "needs_domain": False,
        "domain_name": None,
        "needs_ddns": False,
        "extra_fields": [],
        "conflicts_with": [],
        "port_requirements": [],
    },
    {
        "id": "nostr-rs-relay",
        "name": "Nostr Relay",
        "description": "Run your own Nostr relay",
        "category": "nostr",
        "needs_domain": True,
        "domain_name": "nostr-rs-relay",
        "needs_ddns": True,
        "extra_fields": [
            {
                "id": "nostr_pubkey",
                "label": "Nostr Public Key (npub1...)",
                "type": "text",
                "required": True,
                "current_value": "",
            },
        ],
        "conflicts_with": [],
        # Relay uses only 80/443, already covered by the main install alert
        "port_requirements": [],
    },
    {
        "id": "element-calling",
        "name": "Element Video & Audio Calling",
        "description": "Add video/audio calling to Matrix via LiveKit",
        "category": "communication",
        "needs_domain": True,
        "domain_name": "element-calling",
        "needs_ddns": True,
        "extra_fields": [],
        "conflicts_with": [],
        "requires": ["matrix_domain"],
        "port_requirements": [
            {"port": "80",          "protocol": "TCP",     "description": "HTTP (redirect to HTTPS)"},
            {"port": "443",         "protocol": "TCP",     "description": "HTTPS (domain)"},
            {"port": "7881",        "protocol": "TCP",     "description": "WebRTC media (TCP fallback)"},
            {"port": "7882",        "protocol": "UDP",     "description": "WebRTC media (UDP)"},
            {"port": "3478",        "protocol": "UDP",     "description": "TURN relay + STUN"},
            {"port": "40000-40099", "protocol": "UDP",     "description": "TURN relay (WebRTC media)"},
        ],
    },
    {
        "id": "nwc-wallets",
        "name": "Lightning Wallet Connections",
        "description": "Connect apps to isolated wallets on your Lightning node and create reusable Lightning Addresses.",
        "category": "bitcoin",
        "needs_domain": True,
        "domain_name": "lightning",
        "needs_ddns": True,
        "extra_fields": [],
        "conflicts_with": [],
        "port_requirements": [
            {"port": "80", "protocol": "TCP", "description": "HTTP (redirect to HTTPS)"},
            {"port": "443", "protocol": "TCP", "description": "HTTPS"},
        ],
    },
    {
        "id": "mempool",
        "name": "Mempool Explorer",
        "description": "Bitcoin mempool visualization and explorer",
        "category": "bitcoin",
        "needs_domain": False,
        "domain_name": None,
        "needs_ddns": False,
        "extra_fields": [],
        "conflicts_with": [],
        "port_requirements": [],
    },
    {
        "id": "bitcoin-tor-gossip",
        "name": "Advertise Tor IBD Node",
        "description": "Advertise this Bitcoin Core node's onion address through Bitcoin peer gossip so more Tor-capable nodes can discover it and request blocks.",
        "details": [
            "Your Tor IBD listener remains available whether or not advertising is enabled.",
            "Enabling this announces only the node's .onion P2P address; it does not publish your home IP address.",
            "Other Tor nodes can discover your node and request historical blocks while performing Initial Block Download (IBD).",
            "No clearnet port or router port forwarding is opened.",
            "Serving additional IBD peers can use significant upload bandwidth.",
        ],
        "category": "bitcoin",
        "modal_only": True,
        "needs_domain": False,
        "domain_name": None,
        "needs_ddns": False,
        "extra_fields": [],
        "conflicts_with": [],
        "requires": ["bitcoin-service"],
        "port_requirements": [],
    },
    {
        "id": "sshd",
        "name": "SSH Remote Access",
        "description": "Enable SSH for remote terminal access. Required for Tech Support. Disabled by default for security — enable only when needed.",
        "category": "support",
        "needs_domain": False,
        "domain_name": None,
        "needs_ddns": False,
        "extra_fields": [],
        "conflicts_with": [],
        "port_requirements": [
            {"port": "22", "protocol": "TCP", "description": "SSH"},
        ],
    },
    {
        "id": "btcpay-web",
        "name": "Put BTCPay Server Online",
        "description": "Let people donate Bitcoin, pay you, or visit your online store. BTCPay Server stays private when this is turned off.",
        "category": "bitcoin",
        "needs_domain": True,
        "domain_name": "btcpayserver",
        "needs_ddns": True,
        "extra_fields": [],
        "conflicts_with": [],
        "port_requirements": [
            {"port": "80",  "protocol": "TCP", "description": "HTTP (redirect to HTTPS)"},
            {"port": "443", "protocol": "TCP", "description": "HTTPS"},
        ],
    },
]

# Feature ids that have been removed/deprecated. The Hub must never write these
# back into custom.nix, and should strip any it finds (see startup migration).
DEPRECATED_FEATURE_IDS: set[str] = {"bitcoin-core", "haven"}

# Map feature IDs to their systemd units in config.json
FEATURE_SERVICE_MAP = {
    "rdp": "gnome-remote-desktop.service",
    "nostr-rs-relay": "nostr-rs-relay.service",
    "element-calling": "livekit.service",
    "mempool": "mempool.service",
    "bitcoin-tor-gossip": None,
    "btcpay-web": "btcpayserver.service",
    "nwc-wallets": "albyhub.service",
    "sshd": "sshd.service",
}

# Port requirements for service tiles (keyed by unit name or icon)
_PORTS_ELEMENT_CALLING = [
    {"port": "7881",        "protocol": "TCP",     "description": "WebRTC media (TCP fallback)"},
    {"port": "7882",        "protocol": "UDP",     "description": "WebRTC media (UDP)"},
    {"port": "3478",        "protocol": "UDP",     "description": "TURN relay + STUN"},
    {"port": "40000-40099", "protocol": "UDP",     "description": "TURN relay (WebRTC media)"},
]

# Units whose port requirements exist purely so the user can forward them in
# their router.  Whether those ports actually work can only be judged from
# OUTSIDE the network, so we never show a local "ready/not ready" verdict for
# them and they never affect tile health — we just tell the user what to
# forward.  (E.g. the LiveKit TURN relay range is bound on demand, so a local
# `ss` check reports "closed" even on a perfectly working system.)
ROUTER_FORWARD_ONLY_UNITS: set[str] = {"livekit.service"}

SERVICE_PORT_REQUIREMENTS: dict[str, list[dict]] = {
    # Infrastructure
    "caddy.service":                    [],
    # Communication
    "matrix-synapse.service":           [],
    "livekit.service":                  _PORTS_ELEMENT_CALLING,
    # Domain-based apps (80/443 handled by end-to-end domain reachability checks)
    "btcpayserver.service":             [],
    "vaultwarden.service":              [],
    "phpfpm-nextcloud.service":         [],
    "phpfpm-wordpress.service":         [],
    "nostr-rs-relay.service":           [],
    "albyhub.service":                  [],
    "nwc-lnurl.service":                [],
    # SSH (only open when feature is enabled)
    "sshd.service":                     [{"port": "22", "protocol": "TCP", "description": "SSH"}],
}

# Maps service unit names to their domain file name in DOMAINS_DIR.
# Only services that require a domain are listed here.
SERVICE_DOMAIN_MAP: dict[str, str] = {
    "matrix-synapse.service":      "matrix",
    "btcpayserver.service":        "btcpayserver",
    "vaultwarden.service":         "vaultwarden",
    "phpfpm-nextcloud.service":    "nextcloud",
    "phpfpm-wordpress.service":    "wordpress",
    "nostr-rs-relay.service":      "nostr-rs-relay",
    "livekit.service":             "element-calling",
    "albyhub.service":             "lightning",
}

# For features that share a unit, disambiguate by icon field
FEATURE_ICON_MAP: dict[str, str] = {}

ROLE_LABELS = {
    "server_plus_desktop": "Server + Desktop",
    "desktop":             "Desktop Only",
    "node":                "Bitcoin Node",
}

# Categories shown per role (None = show all). Desktop Only has no "support"
# category: the Tech Support tile/window is not part of that role.
ROLE_CATEGORIES: dict[str, set[str] | None] = {
    "server_plus_desktop": None,
    "desktop":             {"infrastructure", "feature-manager"},
    "node":                {"infrastructure", "bitcoin", "support", "feature-manager"},
}

# Features shown per role (None = show all). SSH Remote Access is absent on
# Desktop Only; Tech Support is only reachable through it on the other roles.
ROLE_FEATURES: dict[str, set[str] | None] = {
    "server_plus_desktop": None,
    "desktop":             {"rdp"},
    "node":                {"rdp", "bitcoin-tor-gossip", "mempool", "btcpay-web", "nwc-wallets", "sshd"},
}

# Roles on which Tech Support exists at all. Desktop Only is deliberately
# excluded: no tile, no window, no API, no support account, no remote SSH.
def _support_role_available() -> bool:
    """Return False on Desktop Only, where Tech Support does not exist."""
    return load_config().get("role", "server_plus_desktop") != "desktop"


def _require_support_role() -> None:
    """Reject Tech Support API calls on roles where the feature is absent."""
    if not _support_role_available():
        raise HTTPException(
            status_code=404,
            detail="Tech Support is not available on the Desktop Only role.",
        )

SERVICE_DESCRIPTIONS: dict[str, str] = {
    "bitcoind.service": (
        "The foundation of your financial sovereignty. Your node independently verifies "
        "every transaction and block — no banks, no intermediaries, no trust required. "
        "Powered by SovranOS, your node is always on and fully synced."
    ),
    "electrs.service": (
        "Your own Electrum indexing server. Connect any Electrum-compatible wallet "
        "directly to your node for maximum privacy — your transactions never touch "
        "a third-party server. SovranOS keeps it running and indexed automatically."
    ),
    "lnd.service": (
        "Your Lightning Network node for instant, low-fee Bitcoin payments. "
        "LND powers your Zeus wallet (via direct LND REST or Tor), Ride The Lightning dashboard, and BTCPayServer's "
        "Lightning capabilities. For mobile spending with sandboxed wallets, use Lightning Wallet Connections (NWC) instead."
    ),
    "rtl.service": (
        "Your personal Lightning Network command center. Open channels, manage liquidity, "
        "send payments, and monitor your node — all from a clean browser interface. "
        "SovranOS gives you full visibility into your Lightning operations."
    ),
    "btcpayserver.service": (
        "Your own payment processor — accept Bitcoin and Lightning payments directly, "
        "with zero fees to any third party. No Stripe, no Square, no middleman. "
        "SovranOS makes running a production-grade payment gateway as simple as flipping a switch."
    ),
    "zeus-connect-setup.service": (
        "Connect the Zeus mobile wallet to your Lightning node via LND REST over Tor. Send and receive "
        "Lightning payments from your phone using a direct node connection. "
        "Scan the QR code to add your node to Zeus, then enable Use Tor — this gives full node admin access."
    ),
    "mempool.service": (
        "Your own blockchain explorer and mempool visualizer. Monitor transactions, "
        "fee estimates, and blocks in real time — verified by your node, not someone else's. "
        "SovranOS runs it locally so your queries stay private."
    ),
    "matrix-synapse.service": (
        "Your own encrypted messaging server. Chat, call, and collaborate using Element "
        "or any Matrix client — every message is end-to-end encrypted and stored on hardware you control. "
        "No corporate surveillance, no data harvesting. SovranOS makes private communication effortless."
    ),
    "livekit.service": (
        "Encrypted voice and video calling, integrated directly with your Matrix server. "
        "Private video conferences without Zoom, Google Meet, or any third-party cloud. "
        "SovranOS handles the infrastructure — you just make the call."
    ),
    "vaultwarden.service": (
        "Your own password manager, compatible with all Bitwarden apps. Store passwords, "
        "credit cards, and secure notes across every device — synced through your server, "
        "never a third-party cloud. SovranOS keeps your vault always accessible and always private."
    ),
    "phpfpm-nextcloud.service": (
        "Your private cloud — file storage, calendar, contacts, and collaboration tools "
        "all running on your own hardware. Think Google Drive and Google Docs, but without Google. "
        "SovranOS delivers a full productivity suite that you actually own."
    ),
    "phpfpm-wordpress.service": (
        "Your own publishing platform, powered by the world's most popular CMS. "
        "Build websites, blogs, or online stores with full creative control and zero monthly hosting fees. "
        "SovranOS hosts it on your infrastructure — your content, your rules."
    ),
    "nostr-rs-relay.service": (
        "Your own Nostr relay for censorship-resistant social networking. Publish and receive notes "
        "on the Nostr protocol from infrastructure you control — no platform can silence you. "
        "SovranOS keeps your relay online and connected to the network."
    ),
    "caddy.service": (
        "The automatic HTTPS web server and reverse proxy powering all your services. "
        "Caddy handles SSL certificates, domain routing, and secure connections behind the scenes. "
        "SovranOS configures it automatically — you never have to touch a config file."
    ),
    "tor.service": (
        "The onion router, providing .onion addresses for your services. Access your node, "
        "wallet, and apps from anywhere in the world — privately and without port forwarding. "
        "SovranOS integrates Tor natively across your entire stack."
    ),
    "albyhub.service": (
        "Create isolated Lightning wallets for your apps and attach reusable Lightning "
        "Addresses on your SovranOS node."
    ),
    "gnome-remote-desktop.service": (
        "Access your desktop from a device on your home network — no router setup needed. "
        "SovranOS creates the address, username, and password for you: "
        "just open an RDP app and connect."
    ),
    "sshd.service": (
        "Secure Shell (SSH) remote access. When enabled, authorized users can connect "
        "to your machine over the network via encrypted terminal sessions. "
        "SovranOS keeps SSH disabled by default for maximum security — "
        "enable it only when you need remote access or Tech Support."
    ),
    "root-password-setup.service": (
        "Your system account credentials. These are the keys to your SovranOS machine — "
        "root access, user accounts, and SSH passphrases. Keep them safe."
    ),
    "sparrow-autoconnect.service": (
        "Sparrow Wallet is a privacy-focused Bitcoin desktop wallet for sending, receiving, "
        "and managing your Bitcoin. SovranOS automatically connects it to your local "
        "Electrs server on first boot — your address lookups, balances, and transactions "
        "never touch a third-party server. Full privacy, zero configuration.\n\n"
        "To use Sparrow Wallet, open it directly from your desktop — it's already installed and "
        "auto-configured to connect to your local Electrs server."
    ),
}

# ── Diceware password generation ─────────────────────────────────

_DICEWARE_WORDS = [
    "apple", "barn", "brook", "cabin", "cedar", "cloud", "coral", "crane",
    "delta", "eagle", "ember", "fern", "field", "flame", "flora", "flint",
    "frost", "grove", "haven", "hedge", "holly", "heron", "jade", "juniper",
    "kelp", "larch", "lemon", "lilac", "linden", "loch", "lotus", "maple",
    "marsh", "meadow", "mist", "mossy", "mount", "oak", "ocean", "olive",
    "petal", "pine", "pixel", "plum", "pond", "prism", "quartz", "raven",
    "ridge", "river", "robin", "rocky", "rose", "rowan", "sage", "sand",
    "sierra", "silver", "slate", "snow", "solar", "spark", "spruce", "stone",
    "storm", "summit", "swift", "thorn", "tide", "timber", "torch", "trout",
    "vale", "vault", "vine", "walnut", "wave", "willow", "wren", "amber",
    "aspen", "birch", "blaze", "bloom", "bluff", "coast", "copper", "crest",
    "dune", "elder", "fjord", "forge", "glade", "glen", "glow", "gulf",
]


def _generate_diceware_password() -> str:
    """Generate a human-readable diceware-style passphrase: word-word-word-N."""
    import secrets as _secrets
    words = [_secrets.choice(_DICEWARE_WORDS) for _ in range(3)]
    digit = _secrets.randbelow(10)
    return "-".join(words) + f"-{digit}"


# ── App setup ────────────────────────────────────────────────────

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))

app = FastAPI(title="SovranOS Hub")


class NoCacheMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        response = await call_next(request)
        # Scripts, styles and icons carry ?v=<build>, and a new build gets a new
        # address, so the browser can keep them and never show an outdated copy.
        if (
            response.status_code == 200
            and request.url.path.startswith("/static/")
            and request.query_params.get("v") == ASSET_VERSION
        ):
            response.headers["Cache-Control"] = "private, max-age=31536000, immutable"
            return response
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
        # Do not add Clear-Site-Data here. Chromium/Brave wipes the browser cache
        # for every response that carries it and holds the response until that
        # is done, so each script, icon and API call stalls. The delay grows
        # with the cache and the slowness of the disk. "no-store" is enough.
        return response


# ── Session / authentication helpers ─────────────────────────────

def _get_or_create_session_secret() -> bytes:
    """Return the Hub session secret, generating it on first boot.

    The file is stored in /var/lib/secrets/ (mode 0600) so it is wiped
    automatically during a security reset, which forces re-login after reset.
    """
    try:
        with open(HUB_SESSION_SECRET_FILE, "rb") as f:
            data = f.read().strip()
            if len(data) >= 32:
                return data
    except FileNotFoundError:
        pass
    # Generate 32 random bytes and hex-encode for human readability
    token_bytes = secrets.token_bytes(32)
    token_hex = token_bytes.hex().encode()
    try:
        os.makedirs(os.path.dirname(HUB_SESSION_SECRET_FILE), exist_ok=True)
        with open(HUB_SESSION_SECRET_FILE, "wb") as f:
            f.write(token_hex)
        os.chmod(HUB_SESSION_SECRET_FILE, 0o600)
    except OSError:
        pass
    return token_hex


def _load_sessions_once() -> None:
    """Lazily load the persisted session store on first use (idempotent)."""
    global _sessions_loaded
    with _sessions_lock:
        if _sessions_loaded:
            return
        _sessions.update(load_session_store(SESSIONS_FILE))
        _sessions_loaded = True


def _persist_sessions(force: bool = False) -> None:
    """Write the session store to SESSIONS_FILE (best-effort).

    Expiry slides happen on every authenticated request, so non-forced
    persists are throttled; create/destroy/purge pass ``force=True``.
    """
    global _sessions_last_persist
    now = time.time()
    with _sessions_lock:
        if not force and (now - _sessions_last_persist) < _SESSION_PERSIST_MIN_INTERVAL:
            return
        snapshot = dict(_sessions)
        _sessions_last_persist = now
    save_session_store(SESSIONS_FILE, snapshot)


def _create_session() -> str:
    """Create a new opaque session token and register it in the store."""
    _load_sessions_once()
    _purge_expired_sessions()
    token = secrets.token_hex(32)
    _sessions[token] = time.time() + SESSION_MAX_AGE
    _persist_sessions(force=True)
    return token


def _destroy_session(token: str) -> None:
    """Remove a session token from the store."""
    _load_sessions_once()
    if _sessions.pop(token, None) is not None:
        _persist_sessions(force=True)


def _purge_expired_sessions() -> None:
    """Remove all expired sessions from the store."""
    _load_sessions_once()
    now = time.time()
    expired = [tok for tok, exp in _sessions.items() if exp <= now]
    for tok in expired:
        del _sessions[tok]
    if expired:
        _persist_sessions(force=True)


def _is_authenticated(request: Request) -> bool:
    """Return True if the request carries a valid, unexpired session cookie."""
    _load_sessions_once()
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        return False
    expiry = _sessions.get(token)
    if expiry is None or time.time() >= expiry:
        if _sessions.pop(token, None) is not None:
            _persist_sessions(force=True)
        return False
    # Slide the expiry window on activity
    _sessions[token] = time.time() + SESSION_MAX_AGE
    _persist_sessions()  # throttled — don't rewrite the store on every poll
    return True


def _check_password(submitted: str) -> bool:
    """Verify against /etc/shadow -- the same password GDM accepts.

    On success, heal a stale display copy with the password the user just
    proved (e.g. changed in GNOME Settings or the pre-upgrade Hub)."""
    from . import priv_helper

    client = priv_helper.get_client()
    if client is not None:
        return client.verify_system_password(submitted, heal_display=True)

    if not sp.verify_system_password(submitted):
        return False
    try:
        sp.record_known_password(submitted, only_if_stale=True)
    except Exception as exc:  # healing the display copy is best-effort
        logger.warning("Could not heal stale password display copy: %s", exc)
    return True


def _ensure_onboarding_reopened_for_migration() -> None:
    """Re-open onboarding when a migration password disclosure is pending."""
    from . import priv_helper

    client = priv_helper.get_client()
    if client is not None:
        try:
            res = client.password_migration("status")
            pending = bool(res.get("pending"))
        except priv_helper.PrivHelperError:
            return
    else:
        pending = bool(sp.ensure_migration_pending(_generate_diceware_password))
    if not pending:
        return
    try:
        os.remove(ONBOARDING_FLAG)
    except FileNotFoundError:
        pass
    except OSError as exc:
        logger.warning("Could not clear onboarding flag for migration flow: %s", exc)


def _record_failure(client_ip: str) -> float:
    """Record a failed login attempt and apply the throttling delay.

    Must always be called via loop.run_in_executor() so that the blocking
    time.sleep() does not stall the asyncio event loop.

    Returns the delay that was applied.
    """
    return _login_throttle.record_failure(client_ip)


def _is_locked_out(client_ip: str) -> bool:
    """Return True while *client_ip* is inside a lockout."""
    return _login_throttle.is_locked_out(client_ip)


# ── Authentication middleware ─────────────────────────────────────

class AuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        path = request.url.path

        # Allow public paths and static assets needed by the login page
        if path in _AUTH_EXEMPT_PATHS:
            return await call_next(request)
        if any(path.startswith(prefix) for prefix in _AUTH_EXEMPT_PREFIXES):
            return await call_next(request)

        if not _is_authenticated(request):
            accept = request.headers.get("accept", "")
            if "text/html" in accept:
                return RedirectResponse(url="/login", status_code=303)
            return JSONResponse({"detail": "Unauthenticated"}, status_code=401)

        return await call_next(request)


# ── Local-network middleware ───────────────────────────────────
#
# The Hub runs as root. Whether a packet may reach its port is up to the
# firewall and the router; this is the second lock, so a port forward or a
# firewall mistake does not put the login page in front of the internet. It
# runs before authentication: a client that is not on the local network never
# sees the login page at all.
#
# Built from the Nix-generated config. lan_only defaults to True, so a Hub built
# without the key still turns off-network clients away rather than failing open.
_hub_cfg = load_config()
_lan_policy = LanPolicy(
    enabled=bool(_hub_cfg.get("lan_only", True)),
    extra_networks=tuple(_hub_cfg.get("lan_extra_networks") or ()),
)


class LanOnlyMiddleware(BaseHTTPMiddleware):
    """Refuse clients that are not on this computer or the local network."""

    # Each refused address is logged once, and the list is capped: a scanner
    # must not be able to fill the journal or the process's memory.
    _MAX_LOGGED = 256

    def __init__(self, app, policy):
        super().__init__(app)
        self._policy = policy
        self._logged: set = set()

    async def dispatch(self, request: Request, call_next):
        client_ip = request.client.host if request.client else None
        if not self._policy.allows(client_ip):
            self._note_refusal(client_ip)
            return JSONResponse(
                {"detail": "Not available from this network"}, status_code=403,
            )
        return await call_next(request)

    def _note_refusal(self, client_ip):
        if client_ip in self._logged or len(self._logged) >= self._MAX_LOGGED:
            return
        self._logged.add(client_ip)
        logger.warning(
            "Refused a Hub request from %r: not this computer or a local "
            "network. If that address is yours, add its network to "
            "sovran_systemsOS.hub.extraLanNetworks.",
            client_ip,
        )


_host_policy = HostPolicy(_lan_policy)


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Attach baseline browser hardening headers to every Hub response."""

    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Content-Security-Policy"] = "frame-ancestors 'none'"
        return response


class HostHeaderMiddleware(BaseHTTPMiddleware):
    """Reject DNS-rebinding Host headers (external domains or public IPs)."""

    def __init__(self, app, policy):
        super().__init__(app)
        self._policy = policy

    async def dispatch(self, request: Request, call_next):
        host = request.headers.get("host")
        if not self._policy.allows(host):
            return JSONResponse({"detail": "Invalid Host header"}, status_code=403)
        return await call_next(request)


class CsrfProtectionMiddleware(BaseHTTPMiddleware):
    """Block cross-site/cross-origin state-changing browser requests."""

    async def dispatch(self, request: Request, call_next):
        ok, reason = check_csrf_request(
            method=request.method,
            host_header=request.headers.get("host"),
            origin_header=request.headers.get("origin"),
            referer_header=request.headers.get("referer"),
            sec_fetch_site=request.headers.get("sec-fetch-site"),
        )
        if not ok:
            return JSONResponse({"detail": reason}, status_code=403)
        return await call_next(request)


app.add_middleware(AuthMiddleware)
app.add_middleware(CsrfProtectionMiddleware)
app.add_middleware(NoCacheMiddleware)
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(HostHeaderMiddleware, policy=_host_policy)
# Registered last so it runs outermost: a client that is not on the local
# network is turned away before authentication is considered at all.
app.add_middleware(LanOnlyMiddleware, policy=_lan_policy)

_ICONS_DIR = os.environ.get(
    "SOVRAN_HUB_ICONS",
    os.path.join(os.path.dirname(_BASE_DIR), "icons"),
)
if os.path.isdir(_ICONS_DIR):
    app.mount(
        "/static/icons",
        StaticFiles(directory=_ICONS_DIR),
        name="icons",
    )

app.mount(
    "/static",
    StaticFiles(directory=os.path.join(_BASE_DIR, "static")),
    name="static",
)

templates = Jinja2Templates(directory=os.path.join(_BASE_DIR, "templates"))

# ── Static asset cache-busting ────────────────────────────────────

def _compute_asset_version() -> str:
    """Return a 16-char asset version from Nix store hash or static/template metadata."""
    nix_match = re.search(r"/nix/store/([a-z0-9]{32})-", os.path.realpath(_BASE_DIR))
    if nix_match:
        return nix_match.group(1)[:16]

    hasher = hashlib.sha256()
    for root in (
        os.path.join(_BASE_DIR, "static"),
        os.path.join(_BASE_DIR, "templates"),
    ):
        if not os.path.isdir(root):
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames.sort()
            for filename in sorted(filenames):
                path = os.path.join(dirpath, filename)
                try:
                    stat = os.stat(path)
                except OSError:
                    continue
                hasher.update(path.encode())
                hasher.update(b"\0")
                hasher.update(f"{stat.st_mtime_ns}:{stat.st_size}".encode())
                hasher.update(b"\0")
    return hasher.hexdigest()[:16]


ASSET_VERSION = _compute_asset_version()


def _file_hash(filename: str) -> str:
    """Return first 8 chars of the MD5 hex digest for a static file."""
    path = os.path.join(_BASE_DIR, "static", filename)
    try:
        with open(path, "rb") as f:
            return hashlib.md5(f.read()).hexdigest()[:8]
    except FileNotFoundError:
        return "0"

_ONBOARDING_JS_HASH = _file_hash("onboarding.js")

# ── Update check helpers ──────────────────────────────────────────

def _get_locked_info():
    try:
        from . import priv_helper

        client = priv_helper.get_client()
        if client is not None and FLAKE_LOCK_PATH in priv_helper.ALLOWED_SECRET_PATHS:
            raw = client.read_secret(FLAKE_LOCK_PATH)
            if raw is None:
                return None, None
            lock = json.loads(raw)
        else:
            with open(FLAKE_LOCK_PATH, "r") as f:
                lock = json.load(f)
        nodes = lock.get("nodes", {})
        node = nodes.get(FLAKE_INPUT_NAME, {})
        locked = node.get("locked", {})
        rev = locked.get("rev")
        branch = locked.get("ref")
        if not branch:
            branch = node.get("original", {}).get("ref")
        return rev, branch
    except Exception:
        pass
    return None, None


def _get_remote_rev(branch=None):
    try:
        url = GITEA_API_BASE + "?limit=1"
        if branch:
            url += "&sha=" + urllib.parse.quote(branch)
        req = urllib.request.Request(url, method="GET")
        req.add_header("Accept", "application/json")
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode())
            if isinstance(data, list) and len(data) > 0:
                return data[0].get("sha")
    except Exception:
        pass
    return None


_REVISION_RE = re.compile(r"[0-9a-f]{40,64}")

# Kept short so the whole update check stays inside the Hub UI's 40-second
# request budget: commits (15s) + both trees fetched together (8s) + VERSION (15s).
_REMOTE_TREE_TIMEOUT = 8

# A revision's tree never changes, so a definite answer for a pair of
# revisions is final.  Unknown answers are never cached — the next check retries.
_revision_scope_cache: dict[tuple[str, str], bool] = {}
_REVISION_SCOPE_CACHE_MAX = 32


def _get_remote_tree(rev):
    """Return ``{name: (type, sha)}`` for the top level of ``rev``, or None.

    Anything short of a complete, well-formed listing is None: the caller
    treats an unknown tree as "offer the update".
    """
    try:
        if not isinstance(rev, str) or not _REVISION_RE.fullmatch(rev):
            return None
        req = urllib.request.Request(GITEA_TREES_API_BASE + "/" + rev, method="GET")
        req.add_header("Accept", "application/json")
        with urllib.request.urlopen(req, timeout=_REMOTE_TREE_TIMEOUT) as resp:
            data = json.loads(resp.read().decode())
        entries = data.get("tree")
        if data.get("truncated") or not isinstance(entries, list) or not entries:
            return None
        total = data.get("total_count")
        if isinstance(total, int) and total != len(entries):
            return None  # paginated — this is not the whole top level
        tree = {}
        for entry in entries:
            name, kind, sha = entry.get("path"), entry.get("type"), entry.get("sha")
            if not name or not kind or not sha:
                return None
            tree[name] = (kind, sha)
        return tree
    except Exception:
        pass
    return None


def _revision_change_affects_system(locked_rev, remote_rev):
    """Whether ``locked_rev`` → ``remote_rev`` changes what the system is built from.

    True / False when both trees could be compared, None when they could not.
    See update_scope.py for the policy; documentation-only commits are the
    case this exists for.
    """
    key = (locked_rev, remote_rev)
    cached = _revision_scope_cache.get(key)
    if cached is not None:
        return cached
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            old_tree, new_tree = pool.map(_get_remote_tree, key)
        affects = change_affects_system(old_tree, new_tree)
    except Exception:
        return None
    if affects is not None:
        if len(_revision_scope_cache) >= _REVISION_SCOPE_CACHE_MAX:
            _revision_scope_cache.clear()
        _revision_scope_cache[key] = affects
    return affects


def _parse_version(text):
    """Return a (major, minor, patch) tuple from a VERSION string, or None."""
    try:
        match = re.search(r"(\d+)\.(\d+)\.(\d+)", str(text))
        if match:
            return tuple(int(g) for g in match.groups())
    except Exception:
        pass
    return None


def _get_remote_version(branch=None):
    """Read VERSION on the tracked branch, e.g. the stable release version."""
    try:
        ref = branch or "stable"
        url = (
            "https://git.sovransystems.com/api/v1/repos/"
            "Sovran_Systems/Sovran_SystemsOS/raw/VERSION?ref="
            + urllib.parse.quote(ref)
        )
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=15) as resp:
            return _parse_version(resp.read().decode())
    except Exception:
        pass
    return None


def get_update_comparison() -> dict:
    """Compare the running build with the same branch the updater tracks.

    A revision change may be an update even when VERSION did not change.
    Keep that signal separate from the human-readable release versions.

    A revision change is NOT an update when it only touched files the system
    is not built from (README, docs, tests): rebuilding would reproduce the
    running system exactly.  Only a positive "nothing relevant changed" hides
    the update; if that cannot be established the update is offered.
    """
    locked_rev, branch = _get_locked_info()
    installed = _get_sovran_version(fallback=False)
    remote_rev = _get_remote_rev(branch)
    remote_ver = _get_remote_version(branch)
    running_ver = _parse_version(installed)
    revision_changed = bool(locked_rev and remote_rev and locked_rev != remote_rev)
    if revision_changed and _revision_change_affects_system(locked_rev, remote_rev) is False:
        revision_changed = False
    if revision_changed:
        available = True
    elif running_ver and remote_ver:
        # Same revision (or one that changed nothing relevant) but an older
        # running version: a failed or rolled-back generation.
        available = remote_ver > running_ver
    else:
        available = None
    return {
        "available": available,
        "installed_version": installed,
        "latest_version": ".".join(map(str, remote_ver)) if remote_ver else None,
        "channel": branch or "stable",
    }


def check_for_updates() -> bool | None:
    return get_update_comparison()["available"]


# ── IP helpers ───────────────────────────────────────────────────

def _get_internal_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(2)
        s.connect(("1.1.1.1", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        pass
    try:
        result = subprocess.run(
            ["hostname", "-I"], capture_output=True, text=True, timeout=5,
        )
        if result.returncode == 0:
            parts = result.stdout.strip().split()
            if parts:
                return parts[0]
    except Exception:
        pass
    return "unavailable"


def _save_internal_ip(ip: str):
    """Write the internal IP to a file so credentials can reference it."""
    if ip and ip != "unavailable":
        from . import priv_helper

        client = priv_helper.get_client()
        if client is not None and INTERNAL_IP_FILE == "/var/lib/secrets/internal-ip":
            try:
                client.write_internal_ip(ip)
                return
            except priv_helper.PrivHelperError:
                return
        try:
            os.makedirs(os.path.dirname(INTERNAL_IP_FILE), exist_ok=True)
            with open(INTERNAL_IP_FILE, "w") as f:
                f.write(ip)
        except OSError:
            pass


def _get_external_ip() -> str:
    """Public IP as recorded by the Njal.la DDNS runner (ddns_update.py).

    Nothing here looks the address up or contacts anyone. The DDNS update asks
    Njal.la to use the address the request came from, Njal.la reports it back,
    and the runner saves it to EXTERNAL_IP_FILE. Returns "unavailable" until
    the first successful update (and on machines with no DDNS URL, e.g. Desktop).
    """
    from . import priv_helper

    client = priv_helper.get_client()
    if client is not None and EXTERNAL_IP_FILE in priv_helper.ALLOWED_SECRET_PATHS:
        try:
            raw = client.read_secret(EXTERNAL_IP_FILE)
            if raw is None:
                return "unavailable"
            ip = raw.strip()
            ipaddress.ip_address(ip)
            return ip
        except (priv_helper.PrivHelperError, ValueError):
            return "unavailable"
    try:
        with open(EXTERNAL_IP_FILE) as f:
            ip = f.read().strip()
        ipaddress.ip_address(ip)
        return ip
    except (OSError, ValueError):
        return "unavailable"


# ── Port status helpers (local-only, no external calls) ──────────

def _get_listening_ports() -> dict[str, set[int]]:
    """Return sets of TCP and UDP ports that have services actively listening.

    Uses ``ss -tln`` for TCP and ``ss -uln`` for UDP.  Returns a dict with
    keys ``"tcp"`` and ``"udp"`` whose values are sets of integer port numbers.

    The ``ss`` LISTEN/UNCONN output has a fixed column layout when split on
    whitespace: ``State Recv-Q Send-Q Local_Address:Port Peer_Address:Port ...``
    The local address is always at index 3, regardless of address format
    (``0.0.0.0:PORT``, ``*:PORT``, ``[::]:PORT``, ``127.0.0.1:PORT``).

    Header lines (``State``/``Netid``) and non-LISTEN/UNCONN rows are skipped
    so only truly active listeners are returned.
    """
    result: dict[str, set[int]] = {"tcp": set(), "udp": set()}

    def _extract_port(addr: str) -> int | None:
        m = re.search(r":(\d+)$", addr)
        if not m:
            return None
        return int(m.group(1))

    for proto, flag in (("tcp", "-tln"), ("udp", "-uln")):
        try:
            proc = subprocess.run(
                ["ss", flag],
                capture_output=True, text=True, timeout=5,
            )
            logger.debug("ss %s rc=%s stderr=%r", flag, proc.returncode, proc.stderr.strip())
            logger.debug("ss %s output sample: %r", flag, "\n".join(proc.stdout.splitlines()[:8]))
            if proc.returncode != 0:
                continue
            for line in proc.stdout.splitlines():
                parts = line.split()
                if len(parts) < 5:
                    continue
                # Skip header lines
                if parts[0] in ("State", "Netid"):
                    continue
                # Only process LISTEN (TCP) or UNCONN (UDP) state lines
                if parts[0] not in ("LISTEN", "UNCONN"):
                    continue
                # Typical layout:
                # State Recv-Q Send-Q Local_Address:Port Peer_Address:Port ...
                # Be defensive and fall back to scanning for the first token that
                # looks like an address with a numeric port.
                local_addr = parts[3]
                port = _extract_port(local_addr)
                if port is None:
                    for token in parts[3:]:
                        port = _extract_port(token)
                        if port is not None:
                            break
                if port is not None:
                    result[proto].add(port)
        except Exception:
            pass
    logger.debug(
        "parsed listening ports: tcp=%s udp=%s",
        sorted(result["tcp"]),
        sorted(result["udp"]),
    )
    return result


def _get_firewall_allowed_ports() -> dict[str, set[int]]:
    """Return sets of TCP and UDP ports that the firewall allows.

    Tries ``nft list ruleset`` first (NixOS default), then falls back to
    ``iptables -L -n``.  Returns a dict with keys ``"tcp"`` and ``"udp"``.
    """
    from . import priv_helper

    client = priv_helper.get_client()
    if client is not None:
        try:
            return client.get_firewall_ports()
        except priv_helper.PrivHelperError:
            pass

    result: dict[str, set[int]] = {"tcp": set(), "udp": set()}

    # ── nftables ─────────────────────────────────────────────────
    try:
        proc = subprocess.run(
            ["nft", "list", "ruleset"],
            capture_output=True, text=True, timeout=5,
        )
        logger.debug("nft list ruleset rc=%s stderr=%r", proc.returncode, proc.stderr.strip())
        logger.debug("nft output sample: %r", "\n".join(proc.stdout.splitlines()[:12]))
        if proc.returncode == 0:
            text = proc.stdout
            # Match patterns like: tcp dport 443 ... or tcp dport { 80, 443 } ...
            for proto in ("tcp", "udp"):
                for m in re.finditer(rf"{proto}\s+dport\s+\{{\s*([^}}]+?)\s*\}}", text):
                    raw = m.group(1)
                    for token in re.split(r'[\s,]+', raw):
                        token = token.strip()
                        if re.match(r'^\d+$', token):
                            result[proto].add(int(token))
                        elif re.match(r'^(\d+)-(\d+)$', token):
                            lo, hi = token.split("-")
                            result[proto].update(range(int(lo), int(hi) + 1))
                for m in re.finditer(rf"{proto}\s+dport\s+(\d+(?:-\d+)?)\b", text):
                    token = m.group(1)
                    if re.match(r'^\d+$', token):
                        result[proto].add(int(token))
                    else:
                        lo, hi = token.split("-")
                        result[proto].update(range(int(lo), int(hi) + 1))
            logger.debug(
                "parsed firewall ports from nft: tcp=%s udp=%s",
                sorted(result["tcp"]),
                sorted(result["udp"]),
            )
            return result
    except Exception:
        pass

    # ── iptables fallback ─────────────────────────────────────────
    try:
        proc = subprocess.run(
            ["iptables", "-L", "-n"],
            capture_output=True, text=True, timeout=5,
        )
        if proc.returncode == 0:
            for line in proc.stdout.splitlines():
                # e.g. ACCEPT tcp  -- ... dpt:443  or  dpts:40000:40099
                m = re.search(r'(tcp|udp).*dpts?:(\d+)(?::(\d+))?', line)
                if m:
                    proto_match = m.group(1)
                    lo = int(m.group(2))
                    hi = int(m.group(3)) if m.group(3) else lo
                    result[proto_match].update(range(lo, hi + 1))
    except Exception:
        pass

    return result


def _get_listening_ports_cached() -> dict[str, set[int]]:
    """Return listening ports from a short-lived cache."""
    global _listening_ports_cache
    now = time.monotonic()
    with _port_cache_lock:
        cached_at, cached_value = _listening_ports_cache
        if now - cached_at < _PORT_CACHE_TTL:
            return cached_value

    value = _get_listening_ports()
    with _port_cache_lock:
        _listening_ports_cache = (now, value)
    return value


def _get_firewall_allowed_ports_cached() -> dict[str, set[int]]:
    """Return firewall ports from a short-lived cache."""
    global _firewall_ports_cache
    now = time.monotonic()
    with _port_cache_lock:
        cached_at, cached_value = _firewall_ports_cache
        if now - cached_at < _PORT_CACHE_TTL:
            return cached_value

    value = _get_firewall_allowed_ports()
    with _port_cache_lock:
        _firewall_ports_cache = (now, value)
    return value


def _resolve_all_addresses_cached(domain: str) -> list[str]:
    """Resolve a domain once per cache window for dashboard health checks."""
    now = time.monotonic()
    with _domain_dns_cache_lock:
        cached = _domain_dns_cache.get(domain)
        if cached is not None and now - cached[0] < _DOMAIN_DNS_CACHE_TTL:
            return cached[1]

    addresses = _resolve_all_addresses(domain)
    with _domain_dns_cache_lock:
        _domain_dns_cache[domain] = (now, addresses)
    return addresses


def _port_range_to_ints(port_str: str) -> list[int]:
    """Convert a port string like ``"443"``, ``"40000-40099"`` to a list of ints."""
    port_str = port_str.strip()
    if re.match(r'^\d+$', port_str):
        return [int(port_str)]
    m = re.match(r'^(\d+)-(\d+)$', port_str)
    if m:
        return list(range(int(m.group(1)), int(m.group(2)) + 1))
    return []


def _check_port_status(
    port_str: str,
    protocol: str,
    listening: dict[str, set[int]],
    allowed: dict[str, set[int]],
) -> str:
    """Return ``"listening"``, ``"firewall_open"``, ``"closed"``, or ``"unknown"``."""
    protos = []
    p = protocol.upper()
    if "TCP" in p:
        protos.append("tcp")
    if "UDP" in p:
        protos.append("udp")
    if not protos:
        protos = ["tcp"]

    ports = _port_range_to_ints(port_str)
    if not ports:
        return "unknown"

    ports_set = set(ports)
    is_listening = any(
        pt in listening.get(proto_key, set())
        for proto_key in protos
        for pt in ports_set
    )
    is_allowed = any(
        pt in allowed.get(proto_key, set())
        for proto_key in protos
        for pt in ports_set
    )

    # A process bound to the port is the authoritative signal; firewall
    # detection (nft/iptables) is only used as a secondary hint when nothing
    # is listening yet.
    if is_listening:
        return "listening"
    if is_allowed:
        return "firewall_open"
    return "closed"



# Regex for validating domain values written into /etc/hosts.  Rejects anything
# containing whitespace, newlines, or characters that could escape a hosts entry.
# NOTE: The equivalent pattern in modules/core/local-domain-loopback.nix (shell
# grep -E) must be kept in sync with this Python regex.
_SAFE_DOMAIN_RE = re.compile(
    r'^(?:[a-zA-Z0-9](?:[a-zA-Z0-9\-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]{2,}$'
)


def _validate_domain_value(domain: str) -> bool:
    """Return True if *domain* is a valid hostname safe to write into /etc/hosts.

    Rejects values containing whitespace, newlines, or other characters that
    could inject additional entries or corrupt the hosts file.
    """
    if not domain or len(domain) > 253:
        return False
    # Guard against newline / whitespace injection before regex check.
    if any(c in domain for c in ('\n', '\r', ' ', '\t', '#')):
        return False
    return bool(_SAFE_DOMAIN_RE.match(domain))


def _is_loopback_address(ip: str) -> bool:
    """Return True if *ip* is a loopback address (127.0.0.0/8 or ::1)."""
    try:
        return ipaddress.ip_address(ip).is_loopback
    except ValueError:
        return False


def _resolve_all_addresses(domain: str) -> list[str]:
    """Return all unique IP addresses that *domain* resolves to, or an empty list.

    The first element is the address that the system resolver would normally
    use for a connection.  All elements are checked when determining whether
    any address matches the expected public IP or is a loopback address.
    """
    try:
        results = socket.getaddrinfo(domain, None)
        unique_addresses: list[str] = []
        for r in results:
            addr = r[4][0]
            if addr not in unique_addresses:
                unique_addresses.append(addr)
        return unique_addresses
    except Exception:
        return []


def _trigger_hosts_update() -> None:
    """Start the sovran-hosts-update systemd service (best-effort, no-op if unavailable)."""
    from . import priv_helper

    client = priv_helper.get_client()
    if client is not None and SOVRAN_HOSTS_SERVICE in priv_helper.ALLOWED_SYSTEMD_UNITS:
        try:
            client.systemctl_action("start", SOVRAN_HOSTS_SERVICE)
            return
        except priv_helper.PrivHelperError:
            return
    try:
        subprocess.run(
            ["systemctl", "start", SOVRAN_HOSTS_SERVICE],
            timeout=30,
            check=False,
            capture_output=True,
        )
    except Exception:
        pass


def _check_domain_reachable(domain: str) -> dict:
    """Check HTTPS reachability for *domain* via local Caddy (loopback).

    Using ``--resolve`` ensures the request reaches Caddy on this computer
    without depending on router NAT loopback or the public DNS result.
    A successful local check is sufficient to confirm that Caddy and the
    virtual-host configuration are working correctly.
    """
    try:
        result = subprocess.run(
            [
                "curl", "-sS", "-o", "/dev/null", "-w", "%{http_code}",
                "--max-time", "10",
                "--resolve", f"{domain}:443:127.0.0.1",
                "--resolve", f"{domain}:80:127.0.0.1",
                f"https://{domain}",
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        status_code = result.stdout.strip()
        if status_code and status_code.isdigit():
            code = int(status_code)
            if 200 <= code < 500:
                return {"reachable": True, "status_code": code, "via_loopback": True}
            if code >= 500:
                return {
                    "reachable": False,
                    "status_code": code,
                    "error": f"Server returned HTTP {code}",
                    "via_loopback": True,
                }
        return {"reachable": False, "error": result.stderr.strip() or "No response"}
    except subprocess.TimeoutExpired:
        return {"reachable": False, "error": "timeout"}
    except Exception as e:
        return {"reachable": False, "error": str(e)}


def _check_domain_health_fast(domain: str | None, external_ip: str) -> bool:
    """Fast domain issue check for tile health (no curl/subprocess calls).

    Returns ``True`` when a domain issue is detected that warrants
    ``needs_attention``, ``False`` otherwise.
    Loopback resolution is treated as an intentional server-local override,
    not a DNS mismatch.
    """
    if not domain:
        return True

    addrs = _resolve_all_addresses(domain)
    if not addrs:
        return True

    # If every resolved address is loopback the intentional /etc/hosts
    # override is in place — this is healthy, not a mismatch.
    if all(_is_loopback_address(a) for a in addrs):
        return False

    if external_ip == "unavailable":
        return False
    return not any(a == external_ip for a in addrs)


def _is_domain_reachable_cached(domain: str) -> bool | None:
    """Return cached reachability, or ``None`` if not yet checked."""
    with _domain_reachability_cache_lock:
        entry = _domain_reachability_cache.get(domain)
    if entry is None:
        return None
    return bool(entry.get("reachable", False))


def _get_domain_reachability_cached(domain: str) -> dict | None:
    """Return cached domain reachability result, or ``None`` if not yet checked."""
    with _domain_reachability_cache_lock:
        entry = _domain_reachability_cache.get(domain)
    return dict(entry) if entry is not None else None


def _evaluate_domain_checklist(
    domain: str | None,
    external_ip: str,
    internal_ip: str | None = None,
    cached_reachability: dict | None = None,
    use_cached_reachability: bool = False,
) -> dict:
    """Evaluate sequential domain diagnostics and return UI-ready checklist data."""
    steps: list[dict] = []
    domain_status: dict = {
        "status": "not_set",
        "resolved_ip": None,
        "expected_ip": external_ip,
    }
    domain_reachable: dict | None = None

    if not domain:
        steps.append({
            "step": 1,
            "label": "Domain Configured",
            "status": "error",
            "detail": "No domain configured",
        })
        steps.append({
            "step": 2,
            "label": "DNS Points to Your Server",
            "status": "skipped",
            "detail": "Skipped until a domain is configured",
        })
        steps.append({
            "step": 3,
            "label": "Ports 80 & 443 Open",
            "status": "skipped",
            "detail": "Skipped until domain and DNS are configured",
        })
        return {
            "domain_status": domain_status,
            "domain_reachable": domain_reachable,
            "domain_check_steps": steps,
            "has_issues": True,
        }

    steps.append({
        "step": 1,
        "label": "Domain Configured",
        "status": "ok",
        "detail": domain,
    })

    addrs = _resolve_all_addresses(domain)
    resolved_ip: str | None = addrs[0] if addrs else None

    if not resolved_ip:
        domain_status = {
            "status": "unresolvable",
            "resolved_ip": None,
            "expected_ip": external_ip,
        }
        steps.append({
            "step": 2,
            "label": "DNS Points to Your Server",
            "status": "error",
            "detail": "Domain does not resolve — check your DNS provider",
        })
        steps.append({
            "step": 3,
            "label": "Ports 80 & 443 Open",
            "status": "skipped",
            "detail": "Skipped until DNS resolves to your server",
        })
        return {
            "domain_status": domain_status,
            "domain_reachable": domain_reachable,
            "domain_check_steps": steps,
            "has_issues": True,
        }

    # Detect intentional server-local loopback override from /etc/hosts.
    # When all addresses are loopback the public DNS is not checked via the
    # system resolver (which would always return the override).  We proceed
    # to the reachability check so Caddy health can still be verified.
    loopback_override = all(_is_loopback_address(a) for a in addrs)

    if loopback_override:
        domain_status = {
            "status": "local_override",
            "resolved_ip": resolved_ip,
            "expected_ip": external_ip,
        }
        steps.append({
            "step": 2,
            "label": "DNS / Local Override",
            "status": "ok",
            "detail": (
                "Server-local loopback override is active — this computer routes the domain "
                "directly to Caddy without going through the router. "
                "Public DNS cannot be verified from this computer while the override is in place. "
                "To check your public DNS from outside, use a tool such as "
                "https://dnschecker.org or run: dig @1.1.1.1 " + domain
            ),
        })
    elif external_ip == "unavailable":
        domain_status = {
            "status": "error",
            "resolved_ip": resolved_ip,
            "expected_ip": external_ip,
        }
        steps.append({
            "step": 2,
            "label": "DNS Points to Your Server",
            "status": "warning",
            "detail": f"Resolves to {resolved_ip} (external IP unavailable for comparison)",
        })
    elif not any(a == external_ip for a in addrs):
        domain_status = {
            "status": "dns_mismatch",
            "resolved_ip": resolved_ip,
            "expected_ip": external_ip,
        }
        steps.append({
            "step": 2,
            "label": "DNS Points to Your Server",
            "status": "error",
            "detail": f"Resolves to {resolved_ip} but your external IP is {external_ip}",
        })
        steps.append({
            "step": 3,
            "label": "Ports 80 & 443 Open",
            "status": "skipped",
            "detail": "Skipped until DNS points to your external IP",
        })
        return {
            "domain_status": domain_status,
            "domain_reachable": domain_reachable,
            "domain_check_steps": steps,
            "has_issues": True,
        }
    else:
        domain_status = {
            "status": "connected",
            "resolved_ip": resolved_ip,
            "expected_ip": external_ip,
        }
        steps.append({
            "step": 2,
            "label": "DNS Points to Your Server",
            "status": "ok",
            "detail": f"Resolves to {resolved_ip} (matches your external IP)",
        })

    if use_cached_reachability:
        domain_reachable = cached_reachability
    else:
        domain_reachable = _check_domain_reachable(domain)

    if domain_reachable is None:
        steps.append({
            "step": 3,
            "label": "Ports 80 & 443 Open",
            "status": "warning",
            "detail": "Checking reachability…",
        })
    elif domain_reachable.get("reachable"):
        status_code = domain_reachable.get("status_code")
        steps.append({
            "step": 3,
            "label": "Ports 80 & 443 Open",
            "status": "ok",
            "detail": f"HTTPS reachable (HTTP {status_code})",
        })
    else:
        internal = internal_ip or "your server"
        error_text = domain_reachable.get("error") or "No response"
        steps.append({
            "step": 3,
            "label": "Ports 80 & 443 Open",
            "status": "error",
            "detail": (
                f"Could not reach https://{domain} ({error_text}).\n"
                f"→ Forward ports 80 & 443 on your router to {internal}\n"
                "→ This only needs to be done once — all domain services share these ports\n"
                "→ Test from your phone on mobile data (your home network may not support hairpin NAT / loopback)"
            ),
        })

    has_issues = any(step.get("status") == "error" for step in steps[:3])
    return {
        "domain_status": domain_status,
        "domain_reachable": domain_reachable,
        "domain_check_steps": steps,
        "has_issues": has_issues,
    }


# ── QR code helper ────────────────────────────────────────────────

# ── Long-running job state ───────────────────────────────────────

# The update, rebuild and backup jobs are Type=oneshot units without
# RemainAfterExit.  systemd reports such a unit as "activating" for as long as
# its script runs and never as "active" (systemd.service(5)), so a check for
# "active" alone can never see a job that is in progress.
_UNIT_RUNNING_STATES = ("active", "activating")


def _unit_is_running(unit: str) -> bool:
    """Return whether a detached Hub job (update, rebuild) is still executing."""
    try:
        return sysctl.is_active(unit, "system") in _UNIT_RUNNING_STATES
    except Exception:
        return False


# ── Update helpers (file-based, no systemctl) ────────────────────

def _write_update_status(status: str):
    """Write to the status file."""
    try:
        with open(UPDATE_STATUS, "w") as f:
            f.write(status)
    except OSError:
        pass


def _read_update_status() -> str:
    """Read and reconcile the persistent update status.

    ``REBOOT_REQUIRED`` survives Hub/browser restarts before the reboot, but
    it is a CLAIM about live NixOS state, not the source of truth: the boot
    default (``/nix/var/nix/profiles/system``) versus the running
    ``/run/current-system``.  Re-validating on every read keeps the Hub
    correct when the system was updated from a terminal or support session
    (which never writes Hub markers), and lets an old marker that predates
    the reconciliation feature self-heal instead of demanding reboots
    forever.
    """
    try:
        with open(UPDATE_STATUS, "r") as f:
            status = f.read().strip()
    except FileNotFoundError:
        return "IDLE"

    effective = effective_update_status(status)
    if effective != status:
        _write_update_status(effective)
        return effective

    return status


def _read_log(offset: int = 0) -> tuple[str, int]:
    """Read the update log file from the given byte offset.
    Returns (new_text, new_offset)."""
    try:
        with open(UPDATE_LOG, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            if offset > size:
                offset = 0
            f.seek(offset)
            chunk = f.read()
            return chunk.decode(errors="replace"), offset + len(chunk)
    except FileNotFoundError:
        return "", 0


# ── Credentials helpers ──────────────────────────────────────────

def _read_login_password_for_display(username: str) -> tuple[str | None, bool]:
    """(verified password or None, migration pending) for 'free' or 'root'.

    The saved copies and /etc/shadow are readable by root only, so the
    unprivileged web service has to ask the helper. Reading them here would
    always fail and make every password look as if it had been changed.
    """
    from . import priv_helper

    client = priv_helper.get_client()
    if client is not None:
        return client.read_display_password(username)
    pw = sp.read_display_password() if username == "free" else sp.read_root_display_password()
    return pw, pw is None and bool(sp.migration_pending())


def _resolve_credential(cred: dict) -> dict | None:
    """Resolve a single credential entry to {label, value, ...}."""
    label = cred.get("label", "")
    prefix = cred.get("prefix", "")
    suffix = cred.get("suffix", "")
    extract = cred.get("extract", "")
    multiline = cred.get("multiline", False)
    qrcode = cred.get("qrcode", False)
    qronly = cred.get("qronly", False)

    # Static value
    if "value" in cred:
        result = {"label": label, "value": prefix + cred["value"] + suffix, "multiline": multiline}
        if qrcode:
            qr_data = _generate_qr_base64(result["value"])
            if qr_data:
                result["qrcode"] = qr_data
            else:
                # Don't hide the URI if we could not render a scannable QR.
                qronly = False
        if qronly:
            result["qronly"] = True
        return result

    # File-based value
    filepath = cred.get("file", "")
    if not filepath:
        return None

    # free/root login passwords: shown only if the display copy really is the
    # current one (system_password verifies it against /etc/shadow).
    if filepath in (sp.DISPLAY_FILE, sp.ROOT_DISPLAY_FILE):
        account = "free" if filepath == sp.DISPLAY_FILE else "root"
        try:
            pw, migration = _read_login_password_for_display(account)
        except Exception as exc:
            # Never let one credential 500 the whole service-detail modal:
            # the System Passwords tile must still open and say the password
            # is unavailable instead of "Could not load service details."
            logger.warning("Could not read the saved login of %s for display: %s", account, exc)
            return {"label": label, "value": "", "unknown": True,
                    "hint": "The Hub couldn't read this password just now. Close this window and try again in a moment."}
        if pw is None:
            # Plain language only: no commands, and never suggest a Security
            # Reset here -- it erases wallets and other data.
            if filepath == sp.ROOT_DISPLAY_FILE:
                # Root is NOT the desktop/Hub sign-in, so never show the free text.
                hint = ("The Hub can't show this password because it doesn't have the current one saved. "
                        "You don't need it for everyday use: you sign in with your Free Account password.")
            elif migration:
                hint = "Finish the password step in the Hub's setup screens to see your password here."
            else:
                hint = ("The Hub can't show this password because it doesn't have the current one saved. "
                        "It is the password you use to sign in to this computer. If you change it with the "
                        "button below, the new one will show here.")
            return {"label": label, "value": "", "unknown": True, "hint": hint}
        return {"label": label, "value": prefix + pw + suffix, "multiline": multiline}

    from . import priv_helper

    client = priv_helper.get_client()
    if client is not None and filepath in priv_helper.ALLOWED_SECRET_PATHS:
        try:
            content = client.read_secret(filepath)
        except priv_helper.PrivHelperError as exc:
            # Log the label, not the path: code scanning flags secret file paths.
            logger.warning("Privilege helper failed to read credential %r: %s", label, exc)
            return None
        if content is None:
            return None
        raw = content.strip()
    else:
        try:
            with open(filepath, "r") as f:
                raw = f.read().strip()
        except (FileNotFoundError, PermissionError):
            return None

    if extract:
        # Extract a key=value from an env file (e.g., ADMIN_TOKEN=...)
        match = re.search(rf'{re.escape(extract)}=(.*)', raw)
        if match:
            raw = match.group(1).strip()
        else:
            return None

    # Detect scrypt hash (salt_hex:hash_hex) — passwords stored securely
    if re.match(r'^[0-9a-f]{32}:[0-9a-f]{64,}$', raw):
        value = "(stored securely — use Security Reset to set a new one)"
    else:
        value = prefix + raw + suffix
    result = {"label": label, "value": value, "multiline": multiline}

    if qrcode:
        qr_data = _generate_qr_base64(value)
        if qr_data:
            result["qrcode"] = qr_data
        else:
            # Don't hide the URI if we could not render a scannable QR.
            qronly = False

    if qronly:
        result["qronly"] = True

    return result


# ── Rebuild helpers (file-based, no systemctl) ───────────────────

def _read_rebuild_status() -> str:
    """Read the rebuild status file. Returns RUNNING, SUCCESS, FAILED, or IDLE."""
    try:
        with open(REBUILD_STATUS, "r") as f:
            return f.read().strip()
    except FileNotFoundError:
        return "IDLE"


def _read_rebuild_log(offset: int = 0) -> tuple[str, int]:
    """Read the rebuild log file from the given byte offset."""
    try:
        with open(REBUILD_LOG, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            if offset > size:
                offset = 0
            f.seek(offset)
            chunk = f.read()
            return chunk.decode(errors="replace"), offset + len(chunk)
    except FileNotFoundError:
        return "", 0


# ── Backup helpers ────────────────────────────────────────────────

def _read_backup_status() -> str:
    """Read the backup status file. Returns RUNNING, SUCCESS, FAILED, or IDLE."""
    try:
        with open(BACKUP_STATUS, "r") as f:
            return f.read().strip()
    except FileNotFoundError:
        return "IDLE"


def _write_backup_status(value: str) -> None:
    """Write backup status file."""
    with open(BACKUP_STATUS, "w") as f:
        f.write(value)


def _read_backup_log(offset: int = 0) -> tuple[str, int]:
    """Read the backup log file from the given byte offset.
    Returns (new_text, new_offset)."""
    try:
        with open(BACKUP_LOG, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            if offset > size:
                offset = 0
            f.seek(offset)
            chunk = f.read()
            return chunk.decode(errors="replace"), offset + len(chunk)
    except FileNotFoundError:
        return "", 0


def _append_backup_log(line: str) -> None:
    """Append one line to backup log."""
    with open(BACKUP_LOG, "a") as f:
        f.write(line.rstrip("\n") + "\n")


_INTERNAL_LABELS  = _backup_ops.INTERNAL_LABELS
_INTERNAL_MOUNTS  = _backup_ops.INTERNAL_MOUNTS
_INTERNAL_MOUNT_PREFIX = _backup_ops.INTERNAL_MOUNT_PREFIX


def _is_internal_mount(mnt: str) -> bool:
    """Return True if *mnt* is a known internal system path."""
    return _backup_ops.is_internal_mount(mnt)


def _is_supported_backup_fstype(path: str, fstype: str) -> bool:
    """Return whether the target filesystem type is supported for manual backup."""
    return _backup_ops.is_supported_backup_fstype(path, fstype)


def _detect_external_drives() -> list[dict]:
    """Scan for mounted external USB drives."""
    from . import priv_helper

    client = priv_helper.get_client()
    if client is None:
        return _backup_ops.detect_external_drives()
    # /run/media/<user> is open only to root and that desktop user.
    try:
        return client.detect_backup_drives()
    except (OSError, priv_helper.PrivHelperError):
        logger.warning("Could not look for external backup drives", exc_info=True)
        return []


def _read_backup_target() -> str:
    """Return the last selected backup target mount path, or '' if absent."""
    try:
        with open(BACKUP_TARGET_FILE, "r", encoding="utf-8") as f:
            return f.read().strip("\r\n")
    except OSError:
        return ""


def _write_backup_target(target: str) -> None:
    """Persist the selected backup target mount path for sovran-hub-backup.service."""
    parent = os.path.dirname(BACKUP_TARGET_FILE)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path = f"{BACKUP_TARGET_FILE}.tmp.{os.getpid()}"
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, (target + "\n").encode("utf-8"))
    finally:
        os.close(fd)
    os.replace(tmp_path, BACKUP_TARGET_FILE)


def _is_backup_unit_active() -> bool:
    """Return True if the detached backup systemd unit is active or activating."""
    try:
        return sysctl.is_active(BACKUP_UNIT, "system") in ("active", "activating")
    except Exception:
        return False


def _is_backup_genuinely_running() -> bool:
    """Return True if either the backup flock is held or the backup unit is active."""
    return _backup_ops.is_backup_lock_held(BACKUP_LOCK) or _is_backup_unit_active()


def _recover_stale_backup_status() -> bool:
    """Heal a stale RUNNING backup status left behind by a crash or reboot."""
    grace = (time.monotonic() - _backup_launch_monotonic) < _BACKUP_LAUNCH_GRACE_SECONDS
    return _backup_ops.recover_stale_backup_status(
        BACKUP_STATUS,
        BACKUP_LOG,
        BACKUP_LOCK,
        is_unit_active_fn=_is_backup_unit_active,
        launch_grace_active=grace,
    )


# ── custom.nix Hub Managed section helpers ────────────────────────

def _read_custom_nix_text() -> str | None:
    """Read custom.nix, delegating through priv_helper when active so 0600
    root-owned custom.nix files remain readable by the unprivileged Hub."""
    from . import priv_helper

    client = priv_helper.get_client()
    if client is not None and CUSTOM_NIX == "/etc/nixos/custom.nix":
        try:
            return client.read_secret(CUSTOM_NIX)
        except priv_helper.PrivHelperError:
            return None
    try:
        with open(CUSTOM_NIX, "r") as f:
            return f.read()
    except OSError:
        return None


def _read_hub_overrides() -> tuple[dict, str | None, str | None, str | None]:
    """Parse the Hub Managed section inside custom.nix.
    Returns (features_dict, nostr_pubkey_or_none, timezone_or_none, locale_or_none)."""
    features: dict[str, bool] = {}
    nostr_pubkey = None
    timezone = None
    locale = None
    content = _read_custom_nix_text()
    if content is not None:
        begin = content.find(HUB_BEGIN)
        end = content.find(HUB_END)
        if begin == -1 or end == -1:
            return features, nostr_pubkey, timezone, locale
        section = content[begin:end]
        for m in re.finditer(
            r'sovran_systemsOS\.features\.([a-zA-Z0-9_-]+)\s*=\s*(?:lib\.mkForce\s+)?(true|false)\s*;',
            section,
        ):
            feat_id = m.group(1)
            if feat_id not in DEPRECATED_FEATURE_IDS:
                features[feat_id] = m.group(2) == "true"
        for m in re.finditer(
            r'sovran_systemsOS\.web\.btcpayserver\s*=\s*(?:lib\.mkForce\s+)?(true|false)\s*;',
            section,
        ):
            features["btcpay-web"] = m.group(1) == "true"
        m2 = re.search(
            r'sovran_systemsOS\.nostr_pubkey\s*=\s*(?:lib\.mkForce\s+)?"([^"]*)"',
            section,
        )
        if m2:
            nostr_pubkey = m2.group(1)
        if not nostr_pubkey:
            # Migrate the retired npub-based setting: decode it to hex so the
            # next Hub write persists it as nostr_pubkey. The user's key is
            # carried over; nothing is lost.
            m2_legacy = re.search(
                r'sovran_systemsOS\.nostr_npub\s*=\s*(?:lib\.mkForce\s+)?"([^"]*)"',
                section,
            )
            if m2_legacy:
                nostr_pubkey = _nostr_key_to_hex(m2_legacy.group(1))
        m3 = re.search(
            r'time\.timeZone\s*=\s*(?:lib\.mkForce\s+)?"([^"]*)"',
            section,
        )
        if m3:
            timezone = m3.group(1)
        m4 = re.search(
            r'i18n\.defaultLocale\s*=\s*(?:lib\.mkForce\s+)?"([^"]*)"',
            section,
        )
        if m4:
            locale = m4.group(1)
    if not nostr_pubkey:
        # Fallback for installs that only have the legacy secrets file
        # (written by the retired relay feature): migrate it to hex too.
        from . import priv_helper

        client = priv_helper.get_client()
        if client is not None and NOSTR_NPUB_LEGACY_FILE in priv_helper.ALLOWED_SECRET_PATHS:
            try:
                raw_legacy = client.read_secret(NOSTR_NPUB_LEGACY_FILE)
                if raw_legacy:
                    nostr_pubkey = _nostr_key_to_hex(raw_legacy)
            except priv_helper.PrivHelperError:
                pass
        else:
            try:
                with open(NOSTR_NPUB_LEGACY_FILE, "r") as f:
                    nostr_pubkey = _nostr_key_to_hex(f.read())
            except OSError:
                pass
    return features, nostr_pubkey, timezone, locale


def _write_hub_overrides(features: dict, nostr_pubkey: str | None, timezone: str | None = None, locale: str | None = None) -> None:
    """Write the Hub Managed section inside custom.nix."""
    clean_features = {
        feat_id: bool(enabled)
        for feat_id, enabled in features.items()
        if feat_id not in DEPRECATED_FEATURE_IDS
    }

    # When the privilege helper is active and targeting the system custom.nix,
    # delegate structured, allowlist-validated rendering across the root
    # boundary so the web process can never supply arbitrary Nix code.
    from . import priv_helper

    client = priv_helper.get_client()
    if client is not None and CUSTOM_NIX == "/etc/nixos/custom.nix":
        client.write_hub_overrides(
            features=clean_features,
            nostr_pubkey=nostr_pubkey,
            timezone=timezone,
            locale=locale,
        )
        return

    lines = []
    for feat_id, enabled in clean_features.items():
        val = "true" if enabled else "false"
        if feat_id == "btcpay-web":
            lines.append(f"  sovran_systemsOS.web.btcpayserver = lib.mkForce {val};")
        else:
            lines.append(f"  sovran_systemsOS.features.{feat_id} = lib.mkForce {val};")
    if nostr_pubkey:
        lines.append(f'  sovran_systemsOS.nostr_pubkey = lib.mkForce "{_nix_escape(nostr_pubkey)}";')
    if timezone:
        lines.append(f'  time.timeZone = lib.mkForce "{_nix_escape(timezone)}";')
    if locale:
        lines.append(f'  i18n.defaultLocale = lib.mkForce "{_nix_escape(locale)}";')
    hub_block = (
        HUB_BEGIN + "\n"
        + "\n".join(lines) + ("\n" if lines else "")
        + HUB_END + "\n"
    )

    content = _read_custom_nix_text()
    if content is None:
        return

    begin = content.find(HUB_BEGIN)
    end = content.find(HUB_END)

    if begin != -1 and end != -1:
        # Replace existing hub section (include the HUB_END line itself)
        newline_after_end = content.find("\n", end)
        if newline_after_end == -1:
            end_of_marker = len(content)
        else:
            end_of_marker = newline_after_end + 1
        content = content[:begin] + hub_block + content[end_of_marker:]
    else:
        # Insert hub section just before the final closing }
        last_brace = content.rfind("}")
        if last_brace == -1:
            return
        content = content[:last_brace] + "\n" + hub_block + content[last_brace:]

    # Atomic write: write to a temp file next to custom.nix then rename so the
    # file is never left in a partially-written state if the process is killed.
    nix_dir = os.path.dirname(CUSTOM_NIX) or "."
    fd, tmp_path = tempfile.mkstemp(dir=nix_dir, prefix=".custom_nix_tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(content)
        os.replace(tmp_path, CUSTOM_NIX)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _migrate_strip_deprecated_features() -> None:
    """One-time migration: remove deprecated feature lines from the Hub Managed
    section of custom.nix.  Any feature id in DEPRECATED_FEATURE_IDS is dropped
    while all other Hub-managed settings (other features, nostr_pubkey, timezone,
    locale) are preserved byte-for-byte in meaning.

    This is a no-op (and never raises) if CUSTOM_NIX is missing, unreadable, or
    contains no deprecated lines.
    """
    content = _read_custom_nix_text()
    if content is None:
        return

    # Quick-exit: if none of the deprecated ids appear, nothing to do.
    hub_begin = content.find(HUB_BEGIN)
    hub_end = content.find(HUB_END)
    if hub_begin == -1 or hub_end == -1:
        return
    section = content[hub_begin:hub_end]
    if not any(f"features.{dep_id}" in section for dep_id in DEPRECATED_FEATURE_IDS):
        return

    try:
        features, nostr_pubkey, timezone, locale = _read_hub_overrides()
        # _read_hub_overrides already excludes DEPRECATED_FEATURE_IDS, so
        # calling _write_hub_overrides with its output drops the stale lines.
        _write_hub_overrides(features, nostr_pubkey, timezone, locale)
    except Exception:
        # Never let a migration failure break startup.
        logger.exception("_migrate_strip_deprecated_features: unexpected error (non-fatal)")


def _migrate_strip_desktop_sshd() -> None:
    """Drop a stale SSH override from custom.nix on Desktop Only systems.

    Machines upgraded from a build where Desktop Only offered SSH Remote
    Access can still have ``features.sshd = true`` in the Hub Managed section.
    role-logic.nix forces the option off on this role, but leaving the line in
    place would keep dead state around and could re-expose SSH if the role were
    ever changed without a rebuild. Best-effort: never fails startup.
    """
    if _support_role_available():
        return
    try:
        features, nostr_pubkey, timezone, locale = _read_hub_overrides()
        if "sshd" not in features:
            return
        features.pop("sshd", None)
        _write_hub_overrides(features, nostr_pubkey, timezone, locale)
    except Exception:
        logger.exception("_migrate_strip_desktop_sshd: cleanup failed (non-fatal)")


def _cleanup_desktop_support_state() -> None:
    """Remove leftover Tech Support session files on Desktop Only machines.

    A system upgraded from a build where Desktop Only offered Tech Support
    could still carry a live per-session SSH key. The endpoint is gone and the
    support account is no longer provisioned, but the files must not survive.
    Best-effort and silent: Desktop Only has no support audit log.
    """
    if _support_role_available():
        return
    try:
        _cancel_expiry_timer()
        # Each target is paired with a fixed, non-derived label. The paths
        # themselves must never be logged: SUPPORT_USER_AUTH_KEYS holds the
        # support session's SSH authorization key and WALLET_UNLOCK_FILE marks
        # an open wallet, and CodeQL (py/clear-text-logging-sensitive-data)
        # reports any join of those constants into a log record as a
        # clear-text secret leak. The label plus errno is enough to diagnose
        # a failed removal from the journal.
        stale_targets = (
            ("support user authorized_keys", SUPPORT_USER_AUTH_KEYS),
            ("legacy root support key", SUPPORT_KEY_FILE),
            ("wallet unlock marker", WALLET_UNLOCK_FILE),
            ("support session status", SUPPORT_STATUS_FILE),
        )
        for label, path in stale_targets:
            try:
                os.remove(path)
            except FileNotFoundError:
                pass
            except OSError as exc:
                logger.warning(
                    "_cleanup_desktop_support_state: could not remove %s "
                    "(non-fatal, %s)",
                    label,
                    exc.strerror or type(exc).__name__,
                )
        shutil.rmtree(SUPPORT_USER_HOME, ignore_errors=True)
    except Exception:
        logger.exception("_cleanup_desktop_support_state: cleanup failed (non-fatal)")


# ── Feature status helpers ─────────────────────────────────────────

def _is_feature_enabled_in_config(feature_id: str) -> bool | None:
    """Check whether a feature is enabled in the evaluated Hub configuration.

    Most features map directly to a systemd service. Modal-only settings are
    represented separately in ``config.json``. Returns ``None`` only when no
    evaluated state is available.
    """
    if feature_id == "btcpay-web":
        return False  # Default off in Node role; only on via explicit hub toggle

    cfg = load_config()

    if feature_id == "bitcoin-tor-gossip":
        state = cfg.get("feature_states", {}).get(feature_id)
        return bool(state) if state is not None else None

    unit = FEATURE_SERVICE_MAP.get(feature_id)
    if unit is None:
        return None
    for svc in cfg.get("services", []):
        if svc.get("unit") == unit:
            return svc.get("enabled", False)
    return None


def _is_sshd_feature_enabled() -> bool:
    """Check if the sshd feature is enabled via hub overrides or config.

    Desktop Only has no SSH Remote Access feature, so a stale override left in
    custom.nix by an older build must not make the Hub report SSH as on.
    """
    if not _support_role_available():
        return False
    overrides, *_ = _read_hub_overrides()
    if "sshd" in overrides:
        return bool(overrides["sshd"])
    config_state = _is_feature_enabled_in_config("sshd")
    return bool(config_state) if config_state is not None else False


# ── Tech Support helpers ──────────────────────────────────────────

def _is_support_active() -> bool:
    """Check if a per-session support key is currently installed."""
    _expire_support_if_stale()
    from . import priv_helper

    client = priv_helper.get_client()
    if client is not None:
        try:
            return bool(client.support_session("status").get("active"))
        except priv_helper.PrivHelperError:
            return False
    try:
        with open(SUPPORT_USER_AUTH_KEYS, "r") as f:
            return bool(f.read().strip())
    except OSError:
        return False


def _expire_support_if_stale() -> bool:
    """If an active support session has passed its expiry time, disable it.

    Returns ``True`` if a session was expired, ``False`` otherwise.
    This is called automatically from ``_is_support_active()`` and from
    startup, so expiry is enforced even if the user never calls
    ``/api/support/disable``.
    """
    return _support_ops.expire_if_stale(
        SUPPORT_STATUS_FILE,
        clock_fn=time.time,
        disable_fn=_disable_support,
        audit_fn=_log_support_audit,
        max_session_seconds=float(SUPPORT_SESSION_MAX_SECONDS),
    )


def _get_support_session_info() -> dict:
    """Read support session metadata."""
    try:
        with open(SUPPORT_STATUS_FILE, "r") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}


def _log_support_audit(event: str, details: str = "") -> None:
    """Append a timestamped event to the support audit log."""
    timestamp = time.strftime("%Y-%m-%d %H:%M:%S %Z")
    line = f"[{timestamp}] {event}"
    if details:
        line += f": {details}"
    line += "\n"
    try:
        os.makedirs(os.path.dirname(SUPPORT_AUDIT_LOG), exist_ok=True)
        with open(SUPPORT_AUDIT_LOG, "a") as f:
            f.write(line)
    except Exception:
        pass


def _get_support_audit_log(max_lines: int = 100) -> list:
    """Return the last N lines from the audit log."""
    try:
        with open(SUPPORT_AUDIT_LOG, "r") as f:
            lines = f.readlines()
        return [l.rstrip("\n") for l in lines[-max_lines:]]
    except FileNotFoundError:
        return []


def _get_existing_wallet_paths() -> list:
    """Return the subset of PROTECTED_WALLET_PATHS that actually exist on disk."""
    return [p for p in PROTECTED_WALLET_PATHS if os.path.exists(p)]


def _ensure_support_user() -> bool:
    """Ensure the sovran-support restricted user exists. Returns True on success."""
    try:
        result = subprocess.run(
            ["id", SUPPORT_USER], capture_output=True, timeout=5,
        )
        if result.returncode == 0:
            return True
    except Exception:
        return False

    try:
        subprocess.run(
            [
                "useradd",
                "--system",
                "--no-create-home",
                "--home-dir", SUPPORT_USER_HOME,
                "--shell", "/bin/bash",
                "--comment", "Sovran Systems Support (restricted)",
                SUPPORT_USER,
            ],
            check=True, capture_output=True, timeout=15,
        )
        os.makedirs(SUPPORT_USER_HOME, mode=0o700, exist_ok=True)
        os.makedirs(SUPPORT_USER_SSH_DIR, mode=0o700, exist_ok=True)
        pw = pwd.getpwnam(SUPPORT_USER)
        os.chown(SUPPORT_USER_HOME, pw.pw_uid, pw.pw_gid)
        os.chown(SUPPORT_USER_SSH_DIR, pw.pw_uid, pw.pw_gid)
        return True
    except Exception:
        return False


def _apply_wallet_acls() -> bool:
    """Apply POSIX ACLs to deny the support user access to wallet directories.

    Sets a deny-all ACL entry (u:sovran-support:---) on each existing protected
    path. Returns True if all existing paths were handled without error.
    setfacl is tried; if it is not available the function returns False without
    raising so callers can warn the user appropriately.
    """
    from . import priv_helper

    client = priv_helper.get_client()
    if client is not None:
        try:
            return client.wallet_acl("apply")
        except (OSError, priv_helper.PrivHelperError):
            return False

    existing = _get_existing_wallet_paths()
    if not existing:
        return True
    success = True
    for path in existing:
        try:
            result = subprocess.run(
                ["setfacl", "-RP", "-m", f"u:{SUPPORT_USER}:---", path],
                capture_output=True, timeout=15,
            )
            if result.returncode != 0:
                success = False
        except FileNotFoundError:
            # setfacl not installed
            return False
        except Exception:
            success = False
    return success


def _revoke_wallet_acls() -> bool:
    """Remove the support user's deny ACL from wallet directories."""
    from . import priv_helper

    client = priv_helper.get_client()
    if client is not None:
        try:
            return client.wallet_acl("revoke")
        except (OSError, priv_helper.PrivHelperError):
            return False

    existing = _get_existing_wallet_paths()
    if not existing:
        return True
    success = True
    for path in existing:
        try:
            result = subprocess.run(
                ["setfacl", "-RP", "-x", f"u:{SUPPORT_USER}", path],
                capture_output=True, timeout=15,
            )
            if result.returncode != 0:
                success = False
        except FileNotFoundError:
            return False
        except Exception:
            success = False
    return success


def _write_wallet_unlock(info: dict) -> None:
    from .priv_helper import _atomic_write_text

    _atomic_write_text(WALLET_UNLOCK_FILE, json.dumps(info), mode=0o600)


def _grant_wallet_access(duration: int) -> dict:
    """Give support access to the wallet files for *duration* seconds."""
    with _wallet_unlock_lock:
        now = time.time()
        info = {
            "unlocked_at": now,
            "expires_at": now + duration,
            "expires_at_human": time.strftime(
                "%Y-%m-%d %H:%M:%S %Z", time.localtime(now + duration)
            ),
            "duration": duration,
        }
        # Record the deadline first: access must never be open without one.
        _write_wallet_unlock(info)
        _schedule_wallet_lock_check(duration)
        _revoke_wallet_acls()
        _log_support_audit(
            "WALLET_UNLOCKED",
            f"duration={duration}s expires={info['expires_at_human']}",
        )
        return info


def _end_wallet_access(event: str, details: str) -> bool:
    """Lock the wallet files again. Returns False if that did not work.

    The record of a grant is only removed once the files are locked. Until then
    the lock is retried, and the Hub does not claim that they are protected.
    """
    with _wallet_unlock_lock:
        records = [
            path for path in (WALLET_UNLOCK_FILE, OLD_WALLET_UNLOCK_FILE)
            if os.path.exists(path)
        ]
        locked = _apply_wallet_acls()
        if not records:
            return locked
        if locked:
            for path in records:
                os.remove(path)
            _log_support_audit(event, details)
            return True

        try:
            with open(WALLET_UNLOCK_FILE, "r") as f:
                already_reported = json.load(f).get("relock_failed", False)
        except (OSError, ValueError, AttributeError):
            already_reported = False
        if not already_reported:
            _write_wallet_unlock({"expires_at": 0, "relock_failed": True})
            _log_support_audit("WALLET_RELOCK_FAILED", "will keep trying")
        _schedule_wallet_lock_check(_WALLET_LOCK_CHECK_SECONDS)
        return False


def _get_wallet_unlock_info() -> dict:
    """Return the current grant, or {} when the wallet files are locked.

    Locks the files first if the time has run out. If that fails, the returned
    record has ``relock_failed`` set.
    """
    with _wallet_unlock_lock:
        try:
            with open(WALLET_UNLOCK_FILE, "r") as f:
                data = json.load(f)
            if time.time() < data["expires_at"]:
                return data
        except FileNotFoundError:
            if not os.path.exists(OLD_WALLET_UNLOCK_FILE):
                return {}
        except (OSError, ValueError, KeyError, TypeError):
            pass  # A damaged record has no usable deadline: lock.
        if _end_wallet_access("WALLET_RELOCKED", "auto-expired"):
            return {}
        return {"expires_at": 0, "relock_failed": True}


def _check_wallet_lock() -> None:
    """Timer callback: lock when the time is up, otherwise look again later."""
    with _wallet_unlock_lock:
        info = _get_wallet_unlock_info()
        if info and not info.get("relock_failed"):
            _schedule_wallet_lock_check(info["expires_at"] - time.time())


def _schedule_wallet_lock_check(delay: float) -> None:
    """Check the wallet lock after *delay* seconds, and at least once a minute.

    Timers do not count time spent asleep, so one long timer would run late.
    """
    global _wallet_lock_timer
    with _wallet_unlock_lock:
        _cancel_wallet_lock_check()
        t = threading.Timer(
            min(max(0.0, delay), _WALLET_LOCK_CHECK_SECONDS), _check_wallet_lock
        )
        t.daemon = True
        t.start()
        _wallet_lock_timer = t


def _cancel_wallet_lock_check() -> None:
    # Takes no lock, so shutdown never waits for a lock in progress.
    timer = _wallet_lock_timer
    if timer is not None:
        timer.cancel()


# The exact base64 blob of the historical fleet-wide root support key is defined
# in support_ops.LEGACY_ROOT_KEY_BLOB and used by _remove_legacy_root_support_key().


def _remove_legacy_root_support_key() -> bool:
    """One-time upgrade migration: remove the exact historical fleet-wide support key.

    Identifies the key by its exact base64 blob, regardless of algorithm prefix
    or comment field.  All other keys, blank lines, and comment lines are
    preserved.  The file is written atomically.

    Returns ``True`` if the file was updated, ``False`` if unchanged or absent.
    """
    return _support_ops.remove_legacy_root_key(
        AUTHORIZED_KEYS,
        _support_ops.LEGACY_ROOT_KEY_BLOB,
        audit_fn=_log_support_audit,
    )


def _enable_support(pubkey: str) -> bool:
    """Install a per-session SSH public key for the restricted support user.

    The key is written only to the ``sovran-support`` account's
    ``authorized_keys`` (atomically); root's ``authorized_keys`` is never
    modified.  Applies POSIX ACLs to wallet directories to prevent access by
    the support user without explicit user consent.

    Args:
        pubkey: A validated Ed25519/ECDSA OpenSSH public key string (single line).
    """
    try:
        from . import priv_helper

        client = priv_helper.get_client()
        if client is not None:
            res = client.support_session("enable", ssh_public_key=pubkey)
            if not res.get("ok"):
                return False
            use_restricted_user = True
        else:
            use_restricted_user = _ensure_support_user()

            if use_restricted_user:
                os.makedirs(SUPPORT_USER_SSH_DIR, mode=0o700, exist_ok=True)
                # Atomic write: mkstemp + os.replace
                fd, tmp_keys = tempfile.mkstemp(
                    dir=SUPPORT_USER_SSH_DIR, prefix=".authorized_keys_tmp"
                )
                try:
                    with os.fdopen(fd, "w") as f:
                        f.write(pubkey.strip() + "\n")
                    os.chmod(tmp_keys, 0o600)
                    try:
                        pw = pwd.getpwnam(SUPPORT_USER)
                        os.chown(tmp_keys, pw.pw_uid, pw.pw_gid)
                    except Exception:
                        pass
                    os.replace(tmp_keys, SUPPORT_USER_AUTH_KEYS)
                except Exception:
                    try:
                        os.unlink(tmp_keys)
                    except OSError:
                        pass
                    raise
                try:
                    pw = pwd.getpwnam(SUPPORT_USER)
                    os.chown(SUPPORT_USER_SSH_DIR, pw.pw_uid, pw.pw_gid)
                except Exception:
                    pass
            else:
                # Support user could not be created; fail closed rather than
                # falling back to root's authorized_keys.
                return False

        acl_applied = _apply_wallet_acls() if use_restricted_user else False
        wallet_paths = _get_existing_wallet_paths()

        session_id = str(uuid.uuid4())
        expires_at = time.time() + SUPPORT_SESSION_MAX_SECONDS
        session_info = {
            "session_id": session_id,
            "enabled_at": time.time(),
            "enabled_at_human": time.strftime("%Y-%m-%d %H:%M:%S %Z"),
            "expires_at": expires_at,
            "use_restricted_user": use_restricted_user,
            "wallet_protected": use_restricted_user,
            "acl_applied": acl_applied,
            "protected_paths": wallet_paths,
        }
        # Atomic write of session metadata
        status_dir = os.path.dirname(SUPPORT_STATUS_FILE)
        os.makedirs(status_dir, exist_ok=True)
        fd2, tmp_status = tempfile.mkstemp(dir=status_dir, prefix=".support-session-tmp")
        try:
            with os.fdopen(fd2, "w") as f:
                json.dump(session_info, f)
            os.replace(tmp_status, SUPPORT_STATUS_FILE)
        except Exception:
            try:
                os.unlink(tmp_status)
            except OSError:
                pass
            raise

        # Schedule server-side independent expiry timer
        _schedule_expiry_timer(session_id, expires_at)

        _log_support_audit(
            "SUPPORT_ENABLED",
            f"restricted_user={use_restricted_user} acl_applied={acl_applied} "
            f"protected_paths={len(wallet_paths)}",
        )
        return True
    except Exception:
        return False


def _schedule_expiry_timer(session_id: str, expires_at: float) -> None:
    """Schedule a server-side timer to expire the support session at ``expires_at``.

    Cancels any previously scheduled timer first.  The timer callback compares
    the stored session_id and expires_at to prevent a stale timer (for an
    older session) from revoking a replacement session.
    """
    global _support_expiry_timer
    delay = max(0.0, expires_at - time.time())
    with _support_expiry_timer_lock:
        if _support_expiry_timer is not None:
            _support_expiry_timer.cancel()
        t = threading.Timer(delay, _auto_expire_support, args=[session_id, expires_at])
        t.daemon = True
        t.start()
        _support_expiry_timer = t


def _cancel_expiry_timer() -> None:
    """Cancel the active server-side support expiry timer if one is running."""
    global _support_expiry_timer
    with _support_expiry_timer_lock:
        if _support_expiry_timer is not None:
            _support_expiry_timer.cancel()
            _support_expiry_timer = None


def _auto_expire_support(session_id: str, expected_expiry: float) -> None:
    """Timer callback: expire the session only if it still matches session_id / expires_at.

    A stale timer for an older session must never revoke a replacement session.
    """
    _support_ops.expire_if_stale(
        SUPPORT_STATUS_FILE,
        clock_fn=time.time,
        disable_fn=_disable_support,
        audit_fn=_log_support_audit,
        session_id=session_id,
        expected_expiry=expected_expiry,
        max_session_seconds=float(SUPPORT_SESSION_MAX_SECONDS),
    )


def _disable_support() -> bool:
    """Remove the per-session support key and restore wallet protection."""
    try:
        # Cancel any pending expiry timer
        _cancel_expiry_timer()

        from . import priv_helper

        client = priv_helper.get_client()
        if client is not None:
            client.support_session("disable")
        else:
            # Remove from support user's authorized_keys
            try:
                os.remove(SUPPORT_USER_AUTH_KEYS)
            except FileNotFoundError:
                pass

            # Remove the dedicated key file (legacy path, best-effort)
            try:
                os.remove(SUPPORT_KEY_FILE)
            except FileNotFoundError:
                pass

        # Restore wallet protection; retried in the background if it fails
        _end_wallet_access("WALLET_LOCKED", "support session ended")

        # Remove session metadata
        try:
            os.remove(SUPPORT_STATUS_FILE)
        except FileNotFoundError:
            pass

        _log_support_audit("SUPPORT_DISABLED")
        return True
    except Exception:
        return False


def _verify_support_removed() -> bool:
    """Verify that the support key is gone and nobody is still logged in with it.

    Only the privilege helper may look there. "Could not check" is not "gone".
    """
    from . import priv_helper

    client = priv_helper.get_client()
    try:
        if client is not None:
            status = client.support_session("status")
            return status.get("active") is False and not status.get("connected")
        with open(SUPPORT_USER_AUTH_KEYS, "r") as f:
            return not f.read().strip()
    except FileNotFoundError:
        # With a helper this means its socket is gone, so nothing was checked.
        return client is None
    except (OSError, priv_helper.PrivHelperError):
        return False


def _revoke_support_for_sshd_disable() -> bool:
    """End any active support session before SSH is switched off.

    The per-session support key is only usable while sshd is running, so
    disabling SSH must also remove the key, re-lock wallet paths, and clear
    the session metadata.  This makes "disable SSH" a complete return to the
    secure default no matter which screen triggers it (Tech Support modal or
    Feature Manager).  Idempotent: a no-op when no session is active.

    Returns ``True`` if a session was active and its key is now verified gone,
    ``False`` if no session was active.  If a session was active but the key
    could not be removed, the attempt is still audited; the caller proceeds to
    disable SSH regardless, since stopping sshd is the stronger mitigation.
    """
    if not _is_support_active():
        return False
    _disable_support()
    verified = _verify_support_removed()
    _log_support_audit(
        "SUPPORT_REVOKED_SSHD_OFF",
        "active support session ended because SSH was disabled; "
        f"key_removed_verified={verified}",
    )
    return verified


# ── Routes ───────────────────────────────────────────────────────
app.include_router(_auth_router.bind(_sys.modules[__name__]))

app.include_router(
    _onboarding_router.create_router(
        onboarding_flag=ONBOARDING_FLAG,
        autolaunch_disable_flag=AUTOLAUNCH_DISABLE_FLAG,
        rebuild_log=REBUILD_LOG,
        rebuild_unit=REBUILD_UNIT,
        reboot_unit=REBOOT_UNIT,
        role_categories=ROLE_CATEGORIES,
        role_labels=ROLE_LABELS,
        category_order=CATEGORY_ORDER,
        ensure_onboarding_reopened_for_migration=_ensure_onboarding_reopened_for_migration,
    )
)


# ── Bitcoin IBD sync helper ───────────────────────────────────────

BITCOIN_DATADIR = os.environ.get(
    "SOVRAN_BITCOIN_DATADIR",
    "/run/media/Second_Drive/BTCEcoandBackup/Bitcoin_Node",
)

# Simple in-process cache: (timestamp, result)
_btc_sync_cache: tuple[float, dict | None] = (0.0, None)
_BTC_SYNC_CACHE_TTL = 5  # seconds

_BTC_VERSION_CACHE_TTL = 60  # seconds — version doesn't change at runtime

# Cache for ``bitcoind --version`` output (available even before RPC is ready)
_btcd_version_cache: tuple[float, str | None] = (0.0, None)



# ── Generic service version detection (NixOS store path) ─────────

# Regex to extract the version from a Nix store ExecStart path.
# Pattern:  /nix/store/<32-char-hash>-<name-segments>-<version>/...
# Name segments may begin with a letter or digit (e.g. 'python3', 'gtk3',
# 'lib32-foo') and consist of alphanumeric characters only (no underscores,
# since Nix store paths use hyphens as separators).
# The version is identified as the first token starting with digit.digit.
_NIX_STORE_VERSION_RE = re.compile(
    r"/nix/store/[a-z0-9]{32}-"                                         # hash prefix
    r"(?:[a-zA-Z0-9][a-zA-Z0-9]*(?:-[a-zA-Z0-9][a-zA-Z0-9]*)*)+"      # package name
    r"-(\d+\.\d+(?:\.\d+)*(?:[+-][a-zA-Z0-9]+(?:\.[a-zA-Z0-9]+)*)?)/"  # version (group 1)
)

# Nix path suffixes that indicate a wrapper environment, not a real package version.
_NIX_WRAPPER_SUFFIX_RE = re.compile(
    r"-(?:env|wrapper|wrapped|script|hook|setup|compat)$"
)

def _get_deployed_web_application_version(unit: str) -> str | None:
    """Return the version embedded in a PHP application deployed under /var/lib/www."""
    from . import priv_helper

    client = priv_helper.get_client()
    try:
        # Only Caddy, PHP and root may open the web folders.
        version = (
            client.web_app_version(unit) if client is not None
            else priv_helper.read_web_app_version(unit)
        )
    except (OSError, priv_helper.PrivHelperError):
        return None
    if not version:
        return None
    return version if version.startswith("v") else f"v{version}"


# Cache: unit → (monotonic_timestamp, version_str | None)
_svc_version_cache: dict[str, tuple[float, str | None]] = {}
_SVC_VERSION_CACHE_TTL = 300  # 5 minutes — versions only change on system update


def _get_service_version(unit: str) -> str | None:
    """Extract the version of a service.

    PHP applications deployed under /var/lib/www are read from their own version
    files. Other services first use the Nix-generated build-time version reference
    and then fall back to parsing a Nix store path in their systemd ExecStart.
    """
    from .priv_helper import WEB_APP_VERSION_FILES

    if unit in WEB_APP_VERSION_FILES:
        return _get_deployed_web_application_version(unit)

    try:
        versions_ref = load_versions()
        ver = versions_ref.get(unit)
        if ver and ver != "unknown":
            return ver if ver.startswith("v") else f"v{ver}"
    except Exception:
        pass

    now = time.monotonic()
    cached = _svc_version_cache.get(unit)
    if cached is not None:
        cached_at, cached_val = cached
        if now - cached_at < _SVC_VERSION_CACHE_TTL:
            return cached_val

    version: str | None = None
    try:
        result = subprocess.run(
            ["systemctl", "show", unit, "--property=ExecStart", "--value"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode == 0 and result.stdout.strip():
            m = _NIX_STORE_VERSION_RE.search(result.stdout)
            # Some wrapped systemd commands contain an escaped or nested
            # store path that the strict package-path expression misses. Fall
            # back to scanning each store path segment for the version token.
            if not m:
                for store_path in re.findall(r"/nix/store/[a-z0-9]{32}-[^\\s/\\\"]+", result.stdout):
                    candidates = re.findall(r"(?:^|-)(\\d+\\.\\d+(?:\\.\\d+)*(?:[+-][a-zA-Z0-9]+(?:\\.[a-zA-Z0-9]+)*)?)$", store_path)
                    if candidates:
                        m = type("_VersionMatch", (), {"group": lambda self, n: candidates[-1]})()
                        break
            if m:
                ver = m.group(1)
                # Strip a single trailing period (defensive; shouldn't appear in store paths)
                ver = ver[:-1] if ver.endswith(".") else ver
                # Skip Nix environment/wrapper suffixes that are not real versions
                if not _NIX_WRAPPER_SUFFIX_RE.search(ver):
                    version = ver if ver.startswith("v") else f"v{ver}"
    except Exception:
        pass

    _svc_version_cache[unit] = (now, version)
    return version




def _get_bitcoind_version() -> str | None:
    """Run ``bitcoind --version`` and return the raw version string, or None on error.

    Parses the first output line to extract the token after "version ".
    Works regardless of whether the RPC server is ready (IBD, warmup, etc.).
    Results are cached for 60 seconds (_BTC_VERSION_CACHE_TTL).
    """
    global _btcd_version_cache
    now = time.monotonic()
    cached_at, cached_val = _btcd_version_cache
    if now - cached_at < _BTC_VERSION_CACHE_TTL:
        return cached_val

    try:
        result = subprocess.run(
            ["bitcoind", "--version"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode == 0 and result.stdout.strip():
            first_line = result.stdout.splitlines()[0]
            m = re.search(r"version\s+(v?\S+)", first_line, re.IGNORECASE)
            if m:
                ver = m.group(1)
                _btcd_version_cache = (now, ver)
                return ver
    except Exception:
        pass

    _btcd_version_cache = (now, None)
    return None


def _format_bitcoin_version(raw_version: str) -> str:
    """Format a raw version string from ``bitcoind --version`` for display."""
    return raw_version


def _get_bitcoin_sync_info() -> dict | None:
    """Call bitcoin-cli getblockchaininfo and return parsed JSON, or None on error.

    Results are cached for _BTC_SYNC_CACHE_TTL seconds to avoid hammering
    bitcoin-cli on every /api/services poll cycle.
    """
    global _btc_sync_cache
    now = time.monotonic()
    cached_at, cached_val = _btc_sync_cache
    if now - cached_at < _BTC_SYNC_CACHE_TTL:
        return cached_val

    from . import priv_helper

    client = priv_helper.get_client()
    if client is not None:
        try:
            info = client.get_bitcoin_sync()
            _btc_sync_cache = (now, info)
            return info
        except priv_helper.PrivHelperError:
            _btc_sync_cache = (now, None)
            return None

    try:
        result = subprocess.run(
            ["bitcoin-cli", f"-datadir={BITCOIN_DATADIR}", "getblockchaininfo"],
            capture_output=True,
            text=True,
            # Sync progress is optional tile metadata.  Keep a cold/unavailable
            # node from delaying the initial dashboard response.
            timeout=3,
        )
        if result.returncode != 0:
            _btc_sync_cache = (now, None)
            return None
        info = json.loads(result.stdout)
        _btc_sync_cache = (now, info)
        return info
    except Exception:
        _btc_sync_cache = (now, None)
        return None


# ── Services, Credentials & Bitcoin Sync endpoints ───────────────
app.include_router(_services_router.bind(_sys.modules[__name__]))


def _set_cached_external_ip(value: str) -> None:
    global _cached_external_ip
    _cached_external_ip = value


app.include_router(
    _network_router.create_router(
        get_internal_ip=_get_internal_ip,
        get_external_ip=_get_external_ip,
        save_internal_ip=_save_internal_ip,
        set_cached_external_ip=_set_cached_external_ip,
        get_listening_ports=_get_listening_ports,
        get_firewall_allowed_ports=_get_firewall_allowed_ports,
        check_port_status=_check_port_status,
        read_hub_overrides=_read_hub_overrides,
        feature_service_map=FEATURE_SERVICE_MAP,
        feature_icon_map=FEATURE_ICON_MAP,
        router_forward_only_units=ROUTER_FORWARD_ONLY_UNITS,
        service_port_requirements=SERVICE_PORT_REQUIREMENTS,
    )
)


# ── Updates, Guarded Reboot & Tech Support endpoints ─────────────
app.include_router(_updates_router.bind(_sys.modules[__name__]))
app.include_router(_support_router.bind(_sys.modules[__name__]))


# ── Backup endpoints ──────────────────────────────────────────────

def _set_backup_launch_monotonic(value: float) -> None:
    global _backup_launch_monotonic
    _backup_launch_monotonic = value


app.include_router(
    _backups_router.create_router(
        backup_log=BACKUP_LOG,
        backup_unit=BACKUP_UNIT,
        backup_script=BACKUP_SCRIPT,
        recover_stale_backup_status=_recover_stale_backup_status,
        read_backup_status=_read_backup_status,
        write_backup_status=_write_backup_status,
        read_backup_log=_read_backup_log,
        append_backup_log=_append_backup_log,
        read_backup_target=_read_backup_target,
        write_backup_target=_write_backup_target,
        is_backup_genuinely_running=_is_backup_genuinely_running,
        detect_external_drives=_detect_external_drives,
        is_supported_backup_fstype=_is_supported_backup_fstype,
        set_backup_launch_monotonic=_set_backup_launch_monotonic,
    )
)


# ── Feature Manager & Rebuild endpoints ──────────────────────────
app.include_router(_features_router.bind(_sys.modules[__name__]))


# ── Domain endpoints ──────────────────────────────────────────────

def _migrate_legacy_njalla_script() -> None:
    """Delegate legacy njalla.sh DDNS migration to routers.domains."""
    _domains_migrate_legacy_njalla(audit_fn=_log_support_audit)


app.include_router(
    _domains_router.create_router(
        trigger_hosts_update=_trigger_hosts_update,
        get_cached_external_ip=lambda: _cached_external_ip,
        resolve_all_addresses=_resolve_all_addresses,
        is_loopback_address=_is_loopback_address,
    )
)


# ── Lightning Wallet Connections (NWC) endpoints ────────────────────────────
app.include_router(_nwc_router.create_router(validate_domain=_validate_domain_value))


# ── Security & System Password endpoints ──────────────────────────
app.include_router(
    _security_router.create_router(
        onboarding_flag=ONBOARDING_FLAG,
        security_banner_dismissed_flag=SECURITY_BANNER_DISMISSED_FLAG,
        generate_diceware_password=_generate_diceware_password,
    )
)


# ── Timezone / Locale & Matrix endpoints ──────────────────────────
app.include_router(
    _system_locale_router.create_router(
        read_hub_overrides=_read_hub_overrides,
        write_hub_overrides=_write_hub_overrides,
        rebuild_log=REBUILD_LOG,
        rebuild_unit=REBUILD_UNIT,
    )
)
app.include_router(_matrix_router.router)


# ── Startup: seed the internal IP file immediately ───────────────

@app.on_event("startup")
async def _startup_save_ip():
    """Write internal IP to file on server start so credentials work immediately."""
    loop = asyncio.get_event_loop()
    ip = await loop.run_in_executor(None, _get_internal_ip)
    await loop.run_in_executor(None, _save_internal_ip, ip)


@app.on_event("startup")
async def _startup_session_secret():
    """Ensure the session secret exists on disk at startup."""
    loop = asyncio.get_event_loop()
    await loop.run_in_executor(None, _get_or_create_session_secret)
    # Preload persisted sessions so browser logins survive this restart (the
    # Hub service is restarted by nixos-rebuild switch during every rebuild).
    await loop.run_in_executor(None, _load_sessions_once)


# ── Startup: recover stale RUNNING status files ──────────────────

_SAFE_UNIT_RE = re.compile(r'^[a-zA-Z0-9@._\-]+\.service$')


def _recover_stale_status(status_file: str, log_file: str, unit_name: str) -> bool:
    """If status_file says RUNNING but the systemd unit is not active, correct the status.

    Uses MainPID to confirm the process is truly gone before correcting, and
    checks ExecMainStatus (actual exit code) instead of Result (which may
    reflect a prior run) to determine SUCCESS vs FAILED.

    Returns True if a correction was made, False otherwise.
    """
    if not _SAFE_UNIT_RE.match(unit_name):
        return False

    try:
        with open(status_file, "r") as f:
            status = f.read().strip()
    except FileNotFoundError:
        return False

    if status != "RUNNING":
        return False

    # Check if the unit is actively running
    try:
        result = subprocess.run(
            ["systemctl", "is-active", unit_name],
            capture_output=True, text=True, timeout=10,
        )
        if result.stdout.strip() in _UNIT_RUNNING_STATES:
            return False  # Still genuinely running — nothing to recover
    except Exception:
        return False  # Can't determine state — don't touch anything

    # Double-check: if MainPID is still alive, the unit is still running
    # (systemctl is-active can transiently lie during daemon-reload)
    try:
        show = subprocess.run(
            ["systemctl", "show", unit_name, "--property=MainPID"],
            capture_output=True, text=True, timeout=10,
        )
        if show.returncode == 0:
            pid_line = show.stdout.strip()  # "MainPID=12345"
            pid_str = pid_line.split("=", 1)[-1] if "=" in pid_line else "0"
            pid = int(pid_str)
            if pid > 0:
                try:
                    os.kill(pid, 0)  # Signal 0 = check if process exists
                    return False  # PID is still alive — unit is still running
                except ProcessLookupError:
                    pass  # PID is gone — unit truly finished
                except PermissionError:
                    return False  # Process exists but we can't signal it — assume running
    except Exception:
        pass

    # Unit is truly not running. Determine outcome from ExecMainStatus
    # (the actual exit code), NOT Result (which may be stale from a prior run).
    unit_result = "failed"
    try:
        show = subprocess.run(
            ["systemctl", "show", unit_name, "--property=ExecMainStatus"],
            capture_output=True, text=True, timeout=10,
        )
        if show.returncode == 0:
            # Output is "ExecMainStatus=0" for success, non-zero for failure
            val = show.stdout.strip().split("=", 1)[-1] if "=" in show.stdout.strip() else ""
            if val == "0":
                unit_result = "success"
    except Exception:
        pass

    if unit_result == "success":
        new_status = "REBOOT_REQUIRED" if unit_name == UPDATE_UNIT else "SUCCESS"
    else:
        new_status = "FAILED"
    try:
        with open(status_file, "w") as f:
            f.write(new_status)
    except OSError:
        pass
    if new_status == "REBOOT_REQUIRED":
        msg = "\n[Update staged successfully while the server was restarting. Reboot required.]\n"
    elif new_status == "SUCCESS":
        msg = "\n[Update completed successfully while the server was restarting.]\n"
    else:
        msg = "\n[Update encountered an error. See log above for details.]\n"
    try:
        with open(log_file, "a") as f:
            f.write(msg)
    except OSError:
        pass
    return True


@app.on_event("startup")
async def _startup_recover_stale_status():
    """Reset stale RUNNING status files left by interrupted update/rebuild/backup jobs."""
    global _update_recovery_happened
    loop = asyncio.get_event_loop()
    corrected = await loop.run_in_executor(None, _recover_stale_status, UPDATE_STATUS, UPDATE_LOG, UPDATE_UNIT)
    if corrected:
        _update_recovery_happened = True
    await loop.run_in_executor(None, _recover_stale_status, REBUILD_STATUS, REBUILD_LOG, REBUILD_UNIT)
    await loop.run_in_executor(None, _recover_stale_backup_status)


@app.on_event("startup")
async def _startup_migrate_deprecated_features():
    """Strip deprecated feature lines from the Hub Managed section of custom.nix."""
    loop = asyncio.get_event_loop()
    await loop.run_in_executor(None, _migrate_strip_deprecated_features)


@app.on_event("startup")
async def _startup_desktop_role_cleanup():
    """Desktop Only: drop stale SSH overrides and Tech Support session files."""
    loop = asyncio.get_event_loop()
    await loop.run_in_executor(None, _migrate_strip_desktop_sshd)
    await loop.run_in_executor(None, _cleanup_desktop_support_state)


async def _background_domain_reachability_checker():
    """Periodically curl configured domains and cache reachability results."""
    global _cached_external_ip
    await asyncio.sleep(_DOMAIN_REACHABILITY_STARTUP_DELAY)
    consecutive_failures = 0
    while True:
        try:
            # Pick up the address the Njal.la DDNS runner last recorded (a plain
            # file read; nothing is looked up from here).
            loop = asyncio.get_event_loop()
            external = await loop.run_in_executor(None, _get_external_ip)
            if external != "unavailable":
                _cached_external_ip = external

            cfg = load_config()
            services = cfg.get("services", [])

            unit_to_feature = {
                unit: feat_id
                for feat_id, unit in FEATURE_SERVICE_MAP.items()
                if unit is not None
            }

            overrides, *_ = await loop.run_in_executor(None, _read_hub_overrides)

            domains_to_check: list[str] = []
            for entry in services:
                unit = entry.get("unit", "")
                icon = entry.get("icon", "")
                enabled = entry.get("enabled", True)

                feat_id = unit_to_feature.get(unit)
                if feat_id is None:
                    feat_id = FEATURE_ICON_MAP.get(icon)
                if feat_id is not None and feat_id in overrides:
                    enabled = overrides[feat_id]
                if not enabled:
                    continue

                domain_key = SERVICE_DOMAIN_MAP.get(unit)
                if not domain_key:
                    continue
                domain_path = os.path.join(DOMAINS_DIR, domain_key)
                try:
                    domain = read_domain_file(domain_path)
                    if domain:
                        domains_to_check.append(domain)
                except OSError:
                    continue

            if domains_to_check:
                # Preserve domain order while removing duplicates.
                unique_domains = list(dict.fromkeys(domains_to_check))
                results = await asyncio.gather(*[
                    loop.run_in_executor(None, _check_domain_reachable, domain)
                    for domain in unique_domains
                ])
                checked_at = time.time()
                with _domain_reachability_cache_lock:
                    for domain, result in zip(unique_domains, results):
                        result["checked_at"] = checked_at
                        _domain_reachability_cache[domain] = result
            consecutive_failures = 0
        except asyncio.CancelledError:
            raise
        except Exception:
            consecutive_failures += 1
            logger.exception("Background domain reachability checker error")
            if consecutive_failures >= 3:
                logger.warning(
                    "Background domain reachability checker has failed %d consecutive times",
                    consecutive_failures,
                )

        await asyncio.sleep(_DOMAIN_REACHABILITY_TTL)


@app.on_event("startup")
async def _startup_domain_reachability():
    """Start the background domain reachability checker."""
    global _domain_reachability_task
    async with _domain_reachability_task_lock:
        if _domain_reachability_task is None or _domain_reachability_task.done():
            _domain_reachability_task = asyncio.create_task(_background_domain_reachability_checker())


@app.on_event("startup")
async def _startup_security_migrations():
    """Run one-time security upgrade migrations on every server start."""
    loop = asyncio.get_event_loop()
    # Migrate legacy njalla.sh DDNS lines to JSON store and archive the script
    await loop.run_in_executor(None, _migrate_legacy_njalla_script)
    # Remove the legacy fleet-wide support key from /root/.ssh/authorized_keys
    # on every role: it is a fleet-wide credential, not a Tech Support session.
    await loop.run_in_executor(None, _remove_legacy_root_support_key)
    # Session expiry only applies to roles that actually have Tech Support.
    if _support_role_available():
        # Expire any support session that has passed its deadline
        await loop.run_in_executor(None, _expire_support_if_stale)
        # Reconcile the expiry timer: if a valid session survived startup expiry,
        # schedule the server-side timer so expiry occurs even without user activity.
        await loop.run_in_executor(None, _reconcile_expiry_timer)
        # A wallet grant must also end on time after a restart. In the
        # background, so that a slow drive does not delay the Hub.
        _schedule_wallet_lock_check(0)


def _reconcile_expiry_timer() -> None:
    """Reschedule the expiry timer from persisted session metadata on startup.

    Called after ``_expire_support_if_stale`` so only still-valid sessions are
    rescheduled.  Cancels any previously running timer first.
    """
    try:
        with open(SUPPORT_STATUS_FILE, "r") as f:
            info = json.load(f)
    except (OSError, json.JSONDecodeError):
        _cancel_expiry_timer()
        return
    session_id = info.get("session_id")
    expires_at = info.get("expires_at")
    if session_id and expires_at and time.time() < expires_at:
        _schedule_expiry_timer(session_id, expires_at)
    else:
        _cancel_expiry_timer()


@app.on_event("shutdown")
async def _shutdown_domain_reachability():
    """Stop the background domain reachability checker and cancel expiry timer."""
    global _domain_reachability_task
    async with _domain_reachability_task_lock:
        task = _domain_reachability_task
        _domain_reachability_task = None
    if task is not None and not task.done():
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    _cancel_expiry_timer()
    _cancel_wallet_lock_check()
