"""Domain, DDNS, SSL email, and DNS-check router for The Sovran Hub."""

from __future__ import annotations

import asyncio
import json
import os
import pwd
import re
import subprocess
import tempfile
from typing import Callable

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import support_ops as _support_ops
from .. import systemctl as sysctl
from ..ddns_update import normalise_url as _normalise_ddns_url
from ..security_helpers import _validate_ddns_url

DOMAINS_DIR = "/var/lib/domains"
NJALLA_SCRIPT = "/var/lib/njalla/njalla.sh"
NJALLA_DDNS_URLS_FILE = "/var/lib/njalla/ddns_urls.json"

CADDY_GENERATE_UNIT = "caddy-generate-config.service"
CADDY_UNIT = "caddy.service"

# Domain keys that produce a public HTTPS virtual host via Caddy
_SERVICE_DOMAIN_KEYS = frozenset([
    "matrix", "wordpress", "nextcloud", "btcpayserver",
    "vaultwarden", "nostr-rs-relay", "element-calling", "lightning",
])

_SAFE_NAME_RE = re.compile(r'^[a-zA-Z0-9_-]+$')
_NJALLA_HEADER_SENTINEL = "# SOVRAN_NJALLA_HEADER"
_LEGACY_NJALLA_CURL_RE = _support_ops._LEGACY_NJALLA_CURL_RE

# Hostname characters: letters, digits, hyphens only within labels; dots separate labels.
# Each label must start and end with a letter or digit; no consecutive dots.
_HOSTNAME_RE = re.compile(
    r'^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*$'
)

# Managed domain keys that produce Caddy virtual-host blocks (excluding sslemail)
_MANAGED_DOMAIN_KEYS: frozenset[str] = frozenset([
    "matrix", "nostr-rs-relay", "element-calling", "vaultwarden",
    "btcpayserver", "nextcloud", "wordpress", "lightning",
])

# Any save involving lightning must be unique across all managed service domains.
_LIGHTNING_DOMAIN_KEY = "lightning"


class DomainSetRequest(BaseModel):
    domain_name: str
    domain: str
    ddns_url: str = ""


class DomainSetEmailRequest(BaseModel):
    email: str


class DomainCheckRequest(BaseModel):
    domains: list[str]


def _ensure_domains_dir() -> None:
    """Create DOMAINS_DIR if needed and ensure it is owned by caddy:root."""
    os.makedirs(DOMAINS_DIR, exist_ok=True)
    try:
        pw = pwd.getpwnam("caddy")
        os.chown(DOMAINS_DIR, pw.pw_uid, 0)
    except KeyError:
        pass


def _chown_to_caddy(path: str) -> None:
    """Set the owner of a file to caddy:root (best-effort)."""
    # CodeQL path-injection: ensure path is inside DOMAINS_DIR or is NJALLA_SCRIPT
    try:
        base_dir = os.path.abspath(DOMAINS_DIR)
        njalla_file = os.path.abspath(NJALLA_SCRIPT)
        abs_path = os.path.abspath(path)
        if abs_path != njalla_file and not abs_path.startswith(base_dir + os.sep):
            return
        pw = pwd.getpwnam("caddy")
        os.chown(abs_path, pw.pw_uid, 0)
    except (KeyError, ValueError, OSError):
        pass


def _validate_safe_name(name: str) -> bool:
    """Return True if name contains only safe path characters (no separators)."""
    return bool(name) and _SAFE_NAME_RE.match(name) is not None


def _load_ddns_urls() -> list[str]:
    """Return the list of validated DDNS update URLs from the JSON store."""
    from .. import priv_helper

    client = priv_helper.get_client()
    if client is not None and NJALLA_DDNS_URLS_FILE in priv_helper.ALLOWED_SECRET_PATHS:
        try:
            raw = client.read_secret(NJALLA_DDNS_URLS_FILE)
            if raw is None:
                return []
            data = json.loads(raw)
            if isinstance(data, list):
                return [u for u in data if isinstance(u, str)]
        except (priv_helper.PrivHelperError, json.JSONDecodeError):
            pass
        return []
    try:
        with open(NJALLA_DDNS_URLS_FILE, "r") as f:
            data = json.load(f)
        if isinstance(data, list):
            return [u for u in data if isinstance(u, str)]
    except (OSError, json.JSONDecodeError):
        pass
    return []


def _save_ddns_urls(urls: list[str]) -> None:
    """Persist the list of DDNS update URLs to the JSON store (atomic write)."""
    from .. import priv_helper

    client = priv_helper.get_client()
    if client is not None and NJALLA_DDNS_URLS_FILE == "/var/lib/njalla/ddns_urls.json":
        client.write_ddns_urls(urls)
        return

    njalla_dir = os.path.dirname(NJALLA_DDNS_URLS_FILE)
    if njalla_dir:
        os.makedirs(njalla_dir, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=njalla_dir, prefix=".ddns_urls_tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(urls, f)
        os.replace(tmp, NJALLA_DDNS_URLS_FILE)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def migrate_legacy_njalla_script(*, audit_fn: Callable | None = None) -> None:
    """Safely migrate legacy curl DDNS lines from ``njalla.sh`` to JSON store.

    Reads ``njalla.sh`` without executing or sourcing it.  Parses only the
    exact narrow curl-pattern lines (quoted or unquoted) written by old Hub
    versions.  Delegates to ``support_ops.migrate_legacy_njalla_script`` so
    tests can exercise the same code path.

    After migration the script is archived with permissions 0o000 so it can
    no longer be executed.  If persistence fails the script is left untouched.
    """
    _support_ops.migrate_legacy_njalla_script(
        NJALLA_SCRIPT,
        _validate_ddns_url,
        _save_ddns_urls,
        _load_ddns_urls,
        audit_fn=audit_fn,
    )


def _run_njalla_ddns() -> None:
    """Ask the DDNS runner to update Njal.la right away (best-effort, non-blocking)."""
    if not _load_ddns_urls():
        return
    from .. import priv_helper

    client = priv_helper.get_client()
    if client is not None:
        try:
            client.systemctl_action("start", "sovran-ddns-update.service", no_block=True)
        except Exception:
            pass
        return
    try:
        subprocess.run(
            ["systemctl", "start", "--no-block", "sovran-ddns-update.service"],
            capture_output=True, timeout=10, check=False,
        )
    except Exception:
        pass


def _reload_caddy_for_domain_change() -> None:
    """Regenerate Caddy's runtime Caddyfile and reload it (best-effort)."""
    try:
        if sysctl.is_active(CADDY_UNIT) != "active":
            return
        sysctl.run_action("restart", CADDY_GENERATE_UNIT)
        sysctl.run_action("reload", CADDY_UNIT)
    except Exception:
        pass


def _normalize_hostname(raw: str) -> str:
    """Trim, lowercase, and remove exactly one trailing dot."""
    h = raw.strip().lower()
    if h.endswith("."):
        h = h[:-1]
    return h


def _validate_hostname(hostname: str) -> bool:
    """Return True if hostname is a valid safe FQDN-style value."""
    return bool(hostname) and _HOSTNAME_RE.match(hostname) is not None


def _read_managed_domain(key: str) -> str | None:
    """Read the stored hostname for a managed domain key, or None if absent/empty."""
    try:
        with open(os.path.join(DOMAINS_DIR, key), "r") as fh:
            val = fh.read().strip()
        return _normalize_hostname(val) if val else None
    except OSError:
        return None


def _check_domain_conflict(domain_name: str, new_hostname: str) -> str | None:
    """Return the conflicting managed key if new_hostname is already used by another key.

    The uniqueness rule is applied symmetrically: if either the target key or the
    conflicting candidate key is 'lightning', the check is enforced.
    """
    for key in _MANAGED_DOMAIN_KEYS:
        if key == domain_name:
            continue  # skip self; re-saving the same hostname is allowed
        existing = _read_managed_domain(key)
        if existing is None:
            continue
        if existing == new_hostname:
            if domain_name == _LIGHTNING_DOMAIN_KEY or key == _LIGHTNING_DOMAIN_KEY:
                return key
    return None


def create_router(
    *,
    trigger_hosts_update: Callable[[], None],
    get_cached_external_ip: Callable[[], str],
    resolve_all_addresses: Callable[[str], list[str]],
    is_loopback_address: Callable[[str], bool],
) -> APIRouter:
    """Create the Domains & DDNS APIRouter."""
    router = APIRouter()

    @router.post("/api/domains/set")
    async def api_domains_set(req: DomainSetRequest):
        """Save a domain and optionally register a DDNS URL."""
        if not _validate_safe_name(req.domain_name):
            raise HTTPException(status_code=400, detail="Invalid domain_name")

        normalized = _normalize_hostname(req.domain)
        if not _validate_hostname(normalized):
            raise HTTPException(status_code=400, detail="Invalid hostname value")

        if req.domain_name in _MANAGED_DOMAIN_KEYS:
            conflicting_key = _check_domain_conflict(req.domain_name, normalized)
            if conflicting_key is not None:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "error": "domain_conflict",
                        "conflicting_domain_key": conflicting_key,
                        "message": (
                            "Lightning Wallet Connections requires its own unique hostname. "
                            "Choose a new subdomain such as lightning.yourdomain.com. "
                            f"This hostname is already assigned to: {conflicting_key}."
                        ),
                    },
                )

        safe_name = os.path.basename(req.domain_name)
        if safe_name != req.domain_name or not _validate_safe_name(safe_name):
            raise HTTPException(status_code=400, detail="Invalid domain_name")

        from .. import priv_helper

        client = priv_helper.get_client()
        if (
            client is not None
            and DOMAINS_DIR == "/var/lib/domains"
            and safe_name in priv_helper.ALLOWED_DOMAIN_KEYS
        ):
            client.write_domain_file(safe_name, normalized)
        else:
            _ensure_domains_dir()
            base_dir = os.path.abspath(DOMAINS_DIR)
            domain_path = os.path.abspath(os.path.join(base_dir, safe_name))
            if not domain_path.startswith(base_dir + os.sep):
                raise HTTPException(status_code=400, detail="Invalid domain_name")

            with open(domain_path, "w") as f:
                f.write(normalized)
            _chown_to_caddy(domain_path)

        if req.ddns_url:
            ddns_url = req.ddns_url.strip()
            if ddns_url.lower().startswith("curl "):
                ddns_url = ddns_url[5:].strip()
            if len(ddns_url) >= 2 and ddns_url[0] in ('"', "'") and ddns_url[-1] == ddns_url[0]:
                ddns_url = ddns_url[1:-1]
            ddns_url = _normalise_ddns_url(ddns_url)
            try:
                _validate_ddns_url(ddns_url)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=f"Invalid DDNS URL: {exc}")
            existing_urls = list(dict.fromkeys(_normalise_ddns_url(u) for u in _load_ddns_urls()))
            if ddns_url not in existing_urls:
                existing_urls.append(ddns_url)
            try:
                _save_ddns_urls(existing_urls)
            except OSError:
                pass
            _run_njalla_ddns()

        if req.domain_name in _SERVICE_DOMAIN_KEYS:
            trigger_hosts_update()

        if req.domain_name in _SERVICE_DOMAIN_KEYS:
            loop = asyncio.get_event_loop()
            await loop.run_in_executor(None, _reload_caddy_for_domain_change)

        return {"ok": True}

    @router.post("/api/domains/set-email")
    async def api_domains_set_email(req: DomainSetEmailRequest):
        """Save the SSL certificate email address."""
        from .. import priv_helper

        client = priv_helper.get_client()
        if client is not None and DOMAINS_DIR == "/var/lib/domains":
            try:
                client.write_domain_file("sslemail", req.email.strip())
            except priv_helper.PrivHelperValidationError as exc:
                raise HTTPException(status_code=400, detail=str(exc))
        else:
            _ensure_domains_dir()
            email_path = os.path.join(DOMAINS_DIR, "sslemail")
            with open(email_path, "w") as f:
                f.write(req.email.strip())
            _chown_to_caddy(email_path)

        loop = asyncio.get_event_loop()
        await loop.run_in_executor(None, _reload_caddy_for_domain_change)

        return {"ok": True}

    @router.get("/api/domains/status")
    async def api_domains_status():
        """Return the value of each known domain file (or null if missing)."""
        known = [
            "matrix", "nostr-rs-relay", "element-calling", "sslemail",
            "vaultwarden", "btcpayserver", "nextcloud", "wordpress", "lightning",
        ]
        domains: dict[str, str | None] = {}
        for name in known:
            path = os.path.join(DOMAINS_DIR, name)
            try:
                with open(path, "r") as f:
                    domains[name] = f.read().strip()
            except FileNotFoundError:
                domains[name] = None
        return {"domains": domains}

    @router.post("/api/domains/check")
    async def api_domains_check(req: DomainCheckRequest):
        """Check DNS resolution for each domain and verify it points to this server."""
        loop = asyncio.get_event_loop()
        external_ip = get_cached_external_ip()

        def check_domain(domain: str) -> dict:
            addrs = resolve_all_addresses(domain)
            if not addrs:
                return {
                    "domain": domain, "status": "unresolvable",
                    "resolved_ip": None, "expected_ip": external_ip,
                }
            resolved_ip = addrs[0]
            if all(is_loopback_address(a) for a in addrs):
                return {
                    "domain": domain, "status": "local_override",
                    "resolved_ip": resolved_ip, "expected_ip": external_ip,
                }
            if external_ip == "unavailable":
                return {
                    "domain": domain, "status": "error",
                    "resolved_ip": resolved_ip, "expected_ip": external_ip,
                }
            if any(a == external_ip for a in addrs):
                return {
                    "domain": domain, "status": "connected",
                    "resolved_ip": resolved_ip, "expected_ip": external_ip,
                }
            return {
                "domain": domain, "status": "dns_mismatch",
                "resolved_ip": resolved_ip, "expected_ip": external_ip,
            }

        check_results = await asyncio.gather(*[
            loop.run_in_executor(None, check_domain, d) for d in req.domains
        ])
        return {"domains": list(check_results)}

    return router
