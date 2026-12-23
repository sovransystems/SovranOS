"""Sovran Hub — pure security validation helpers.

This module contains the dependency-light security helper functions used by
the Hub server.  Keeping them here allows tests to import and exercise the
exact production implementations rather than maintaining separate copies.

All functions in this module depend only on the Python standard library.
"""

from __future__ import annotations

import base64
import ipaddress
import json
import os
import re
import tempfile
import threading
import time
import urllib.parse

# ── Nix string escaping ────────────────────────────────────────────────────────

def _nix_escape(value: str) -> str:
    """Escape *value* for use inside a Nix double-quoted string literal.

    Handles backslashes, double-quotes, newlines, carriage returns, tabs, and
    Nix-specific anti-quotation sequences (``${...}``).  The returned value is
    safe to embed as ``"<returned_value>"`` in generated Nix source.
    """
    value = value.replace("\\", "\\\\")
    value = value.replace('"', '\\"')
    value = value.replace("\n", "\\n")
    value = value.replace("\r", "\\r")
    value = value.replace("\t", "\\t")
    value = value.replace("${", "\\${")
    return value


# ── Nostr npub validation (NIP-19 / Bech32) ───────────────────────────────────

# Fast pre-filter: "npub1" followed by exactly 58 lower-case bech32 characters.
NPUB_RE = re.compile(r"^npub1[023456789acdefghjklmnpqrstuvwxyz]{58}$")

_BECH32_CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
_BECH32_GENERATOR = (0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3)


def _bech32_polymod(values: list[int]) -> int:
    chk = 1
    for value in values:
        top = chk >> 25
        chk = ((chk & 0x1FFFFFF) << 5) ^ value
        for i in range(5):
            if (top >> i) & 1:
                chk ^= _BECH32_GENERATOR[i]
    return chk


def _bech32_hrp_expand(hrp: str) -> list[int]:
    return [ord(c) >> 5 for c in hrp] + [0] + [ord(c) & 31 for c in hrp]


def _bech32_create_checksum(hrp: str, data: list[int]) -> list[int]:
    values = _bech32_hrp_expand(hrp) + data
    polymod = _bech32_polymod(values + [0, 0, 0, 0, 0, 0]) ^ 1
    return [(polymod >> (5 * (5 - i))) & 31 for i in range(6)]


def _bech32_convertbits_decode(data: list[int]) -> list[int] | None:
    """Convert a 5-bit integer sequence to 8-bit bytes, stripping padding."""
    acc = 0
    bits = 0
    ret: list[int] = []
    for value in data:
        acc = (acc << 5) | value
        bits += 5
        while bits >= 8:
            bits -= 8
            ret.append((acc >> bits) & 0xFF)
    if bits >= 5 or ((acc << (8 - bits)) & 0xFF):
        return None  # invalid padding
    return ret


def _bech32_decode(bech: str) -> tuple[str, bytes] | None:
    """Decode a bech32 string.  Returns ``(hrp, payload_bytes)`` or ``None``.

    Verifies:
    - Lowercase-only (mixed case rejected per BIP-173).
    - Only valid bech32 charset characters.
    - Valid checksum.
    - Exactly one separator (``1``).
    - Minimum data part length (≥ 8 chars = 6 checksum + ≥ 2 data).
    """
    if bech != bech.lower():
        return None  # mixed case
    sep = bech.rfind("1")
    if sep < 1 or sep + 7 > len(bech):
        return None
    hrp = bech[:sep]
    data_part = bech[sep + 1:]
    if any(c not in _BECH32_CHARSET for c in data_part):
        return None
    decoded = [_BECH32_CHARSET.index(c) for c in data_part]
    if _bech32_polymod(_bech32_hrp_expand(hrp) + decoded) != 1:
        return None  # bad checksum
    converted = _bech32_convertbits_decode(decoded[:-6])
    if converted is None:
        return None
    return hrp, bytes(converted)


def _validate_npub(value: str) -> bool:
    """Return ``True`` iff *value* is a valid NIP-19 Nostr npub.

    Checks:
    - Lowercase ``npub`` HRP.
    - Valid bech32 charset (no uppercase, no invalid chars).
    - Valid bech32 checksum.
    - Exactly 32 decoded payload bytes (256-bit public key).
    - Retains the original regex as a fast pre-filter.
    """
    if not NPUB_RE.fullmatch(value):
        return False
    result = _bech32_decode(value)
    if result is None:
        return False
    hrp, payload = result
    return hrp == "npub" and len(payload) == 32



def _bech32_convertbits_encode(data: bytes, frombits: int, tobits: int) -> list[int]:
    """Convert an 8-bit byte sequence to 5-bit groups, padding as needed."""
    acc = 0
    bits = 0
    ret: list[int] = []
    maxv = (1 << tobits) - 1
    for value in data:
        acc = (acc << frombits) | value
        bits += frombits
        while bits >= tobits:
            bits -= tobits
            ret.append((acc >> bits) & maxv)
    if bits:
        ret.append((acc << (tobits - bits)) & maxv)
    return ret


def _bech32_encode(hrp: str, payload: bytes) -> str:
    data = _bech32_convertbits_encode(payload, 8, 5)
    checksum = _bech32_create_checksum(hrp, data)
    return hrp + "1" + "".join(_BECH32_CHARSET[d] for d in data + checksum)


def _npub_to_hex(value: str) -> str | None:
    """Decode an ``npub1...`` NIP-19 key to 64 lowercase hex chars, or ``None``."""
    if not isinstance(value, str):
        return None
    v = value.strip().lower()
    if not _validate_npub(v):
        return None
    result = _bech32_decode(v)
    if result is None:
        return None
    _, payload = result
    return payload.hex()


def _hex_to_npub(value: str) -> str | None:
    """Encode a 64-char hex public key as an ``npub1...`` NIP-19 string, or ``None``."""
    if not _validate_nostr_pubkey(value):
        return None
    return _bech32_encode("npub", bytes.fromhex(value.strip().lower()))


def _nostr_key_to_hex(value: str) -> str | None:
    """Normalize a user-supplied Nostr public key to 64 lowercase hex chars.

    Accepts either an ``npub1...`` NIP-19 key (what Nostr clients display) or
    the 64-char hex form (what nostr-rs-relay's whitelist expects). Returns
    ``None`` when the value is not a valid key in either form.
    """
    if not isinstance(value, str):
        return None
    v = value.strip()
    if v.lower().startswith("npub1"):
        return _npub_to_hex(v)
    if _validate_nostr_pubkey(v):
        return v.lower()
    return None

NOSTR_PUBKEY_RE = re.compile(r"^[0-9a-fA-F]{64}$")


def _validate_nostr_pubkey(value: str) -> bool:
    """Return ``True`` iff *value* is a 64-character hex Nostr public key.

    nostr-rs-relay expects raw hex public keys for its
    ``[authorization] pubkey_whitelist``. The Hub normalizes ``npub1...``
    input to hex via :func:`_nostr_key_to_hex` before it reaches the system,
    so this validator only covers the hex form. Leading/trailing whitespace
    is ignored; the match is case-insensitive hex.
    """
    if not isinstance(value, str):
        return False
    return bool(NOSTR_PUBKEY_RE.fullmatch(value.strip()))



# ── DDNS URL validation ────────────────────────────────────────────────────────

_DDNS_URL_MAX_LEN = 2048
_DDNS_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")

# Allowlist: only the official Njal.la provider hostnames are accepted for
# DDNS update URLs.  Any other host would allow SSRF against the Hub's
# internal network.
_DDNS_ALLOWED_HOSTNAMES: frozenset[str] = frozenset(["njal.la", "www.njal.la"])


def _validate_ddns_url(url: str) -> str:
    """Validate *url* as a safe DDNS update URL and return it normalised.

    Rules:
    - Must be a valid URL parseable by urllib.parse.
    - Scheme must be ``https`` (case-insensitive).
    - No userinfo (credentials must not be embedded in the URL).
    - No fragment.
    - No control characters.
    - Must not exceed ``_DDNS_URL_MAX_LEN`` bytes.
    - Hostname must be the exact Njal.la provider hostname (njal.la or www.njal.la).
    - Port must be absent or the default HTTPS port 443.
    - No percent-encoded null bytes.

    Raises ``ValueError`` with a safe (non-secret) message on failure.
    """
    if not url:
        raise ValueError("DDNS URL must not be empty")
    if len(url) > _DDNS_URL_MAX_LEN:
        raise ValueError("DDNS URL exceeds maximum length")
    if _DDNS_CONTROL_RE.search(url):
        raise ValueError("DDNS URL contains control characters")
    try:
        parsed = urllib.parse.urlparse(url)
    except Exception:
        raise ValueError("DDNS URL could not be parsed")
    if parsed.scheme.lower() != "https":
        raise ValueError("DDNS URL must use the https scheme")
    if parsed.username or parsed.password:
        raise ValueError("DDNS URL must not contain credentials")
    if parsed.fragment:
        raise ValueError("DDNS URL must not contain a fragment")
    if parsed.port is not None and parsed.port != 443:
        raise ValueError("DDNS URL must use the default HTTPS port")
    hostname = parsed.hostname or ""
    if not hostname:
        raise ValueError("DDNS URL must contain a hostname")
    # Reject raw IP addresses
    try:
        ipaddress.ip_address(hostname)
        raise ValueError("DDNS URL hostname must not be a raw IP address")
    except ValueError as exc:
        if "raw IP" in str(exc):
            raise
    # Allowlist: only Njal.la
    if hostname.lower() not in _DDNS_ALLOWED_HOSTNAMES:
        raise ValueError(
            f"DDNS URL hostname is not an allowed Njal.la host "
            f"(got {hostname!r})"
        )
    if "%00" in url.lower():
        raise ValueError("DDNS URL must not contain encoded null bytes")
    # Reject any remaining $ expressions — after ${IP} substitution there
    # must be none.  Callers that store ${IP} placeholder URLs must substitute
    # before calling this function.
    if "$" in url:
        raise ValueError("DDNS URL must not contain $ expressions")
    # Require the exact /update/ path used by Njal.la
    if parsed.path != "/update/":
        raise ValueError("DDNS URL path must be exactly /update/")
    return url


# ── SSH public-key validation ─────────────────────────────────────────────────

_SSH_PUBKEY_ALGORITHMS = frozenset([
    "ssh-ed25519",
    "ecdsa-sha2-nistp256",
    "ecdsa-sha2-nistp384",
    "ecdsa-sha2-nistp521",
    "sk-ssh-ed25519@openssh.com",
])


def _validate_ssh_pubkey(key: str) -> str:
    """Validate *key* as a single OpenSSH public key and return it normalised.

    Accepts only single-line keys with a supported algorithm, valid base64
    payload, and an optional comment.  Rejects options, multiple lines,
    control characters, and unsupported algorithms.

    Raises ``ValueError`` with a safe message on failure.
    """
    key = key.strip()
    if not key:
        raise ValueError("SSH public key must not be empty")
    if _DDNS_CONTROL_RE.search(key):
        raise ValueError("SSH public key contains control characters")
    if "\n" in key or "\r" in key:
        raise ValueError("SSH public key must be a single line")
    parts = key.split()
    if len(parts) < 2:
        raise ValueError("SSH public key is malformed")
    algo, b64 = parts[0], parts[1]
    if algo not in _SSH_PUBKEY_ALGORITHMS:
        raise ValueError(f"Unsupported SSH key algorithm: {algo!r}")
    try:
        decoded = base64.b64decode(b64, validate=True)
    except Exception:
        raise ValueError("SSH public key payload is not valid base64")
    if len(decoded) < 20:
        raise ValueError("SSH public key payload is too short")
    return key


# ── Login throttling ──────────────────────────────────────────────────────────
#
# Delays applied after each failed login, and the lockout that follows once an
# address has tripped LOGIN_FAIL_MAX inside the window.
#
# LOGIN_FAIL_WINDOW has to be longer than the time it takes to reach
# LOGIN_FAIL_MAX failures under the ramping delay: with a 2s ramp capped at
# LOGIN_FAIL_MAX_DELAY, 10 attempts take about 80 seconds, so a 60 second
# window would silently expire the earliest failures and the counter could
# never reach the limit. 900s (15 minutes) keeps the whole ramp inside it.
LOGIN_FAIL_DELAY = 2.0         # base delay; the nth failure waits n x this
LOGIN_FAIL_MAX_DELAY = 10.0    # ceiling for a single delay
LOGIN_FAIL_WINDOW = 900.0      # rolling window failures are counted in
LOGIN_FAIL_MAX = 10            # failures in the window that trigger a lockout
LOGIN_LOCKOUT_SECONDS = 300.0  # how long the lockout lasts

# Cap on how many addresses are tracked, so a distributed sweep cannot grow
# the table without bound.
_LOGIN_THROTTLE_MAX_IPS = 4096


class LoginThrottle:
    """Per-address failed-login tracking with a ramping delay and a lockout.

    The delay ramps so a script hammering the login form slows down as it goes,
    and once LOGIN_FAIL_MAX failures land inside the window the address is
    refused outright for LOGIN_LOCKOUT_SECONDS. A successful login clears the
    address so a legitimate user who fumbles a password is not penalised later.

    ``sleep`` and ``clock`` are injectable so tests run without waiting.
    """

    def __init__(
        self,
        fail_delay=LOGIN_FAIL_DELAY,
        max_delay=LOGIN_FAIL_MAX_DELAY,
        window=LOGIN_FAIL_WINDOW,
        max_failures=LOGIN_FAIL_MAX,
        lockout=LOGIN_LOCKOUT_SECONDS,
        max_tracked_ips=_LOGIN_THROTTLE_MAX_IPS,
        sleep=None,
        clock=None,
    ):
        self._fail_delay = float(fail_delay)
        self._max_delay = float(max_delay)
        self._window = float(window)
        self._max_failures = int(max_failures)
        self._lockout = float(lockout)
        self._max_tracked_ips = int(max_tracked_ips)
        self._sleep = sleep if sleep is not None else time.sleep
        self._clock = clock if clock is not None else time.monotonic
        self._lock = threading.Lock()
        self._failures: dict[str, list[float]] = {}

    # ── internals ────────────────────────────────────────────────────────────

    def _prune(self, ip, now):
        """Drop timestamps outside the window; return what is left."""
        keep = [t for t in self._failures.get(ip, ()) if now - t < self._window]
        if keep:
            self._failures[ip] = keep
        else:
            self._failures.pop(ip, None)
        return keep

    def _evict(self, now):
        """Forget addresses that can no longer affect anything."""
        horizon = max(self._window, self._lockout)
        for ip in [i for i, ts in self._failures.items()
                   if ts and now - max(ts) > horizon]:
            self._failures.pop(ip, None)
        while len(self._failures) > self._max_tracked_ips:
            oldest = min(self._failures, key=lambda i: max(self._failures[i]))
            self._failures.pop(oldest, None)

    # ── public API ───────────────────────────────────────────────────────────

    def delay_for(self, count):
        """Return the delay owed after *count* failures in the current window."""
        if count <= 0:
            return 0.0
        return min(self._fail_delay * count, self._max_delay)

    def failure_count(self, ip):
        """Return the failures currently counted against *ip*."""
        with self._lock:
            return len(self._prune(ip, self._clock()))

    def is_locked_out(self, ip):
        """Return True while *ip* is inside a lockout."""
        now = self._clock()
        with self._lock:
            failures = self._prune(ip, now)
            if len(failures) < self._max_failures:
                return False
            return (now - failures[-1]) < self._lockout

    def remaining_lockout(self, ip):
        """Return the seconds left in *ip*'s lockout, or 0.0 if not locked out."""
        now = self._clock()
        with self._lock:
            failures = self._prune(ip, now)
            if len(failures) < self._max_failures:
                return 0.0
            return max(0.0, self._lockout - (now - failures[-1]))

    def record_failure(self, ip):
        """Record a failure for *ip* and serve out the delay it has earned.

        Returns the delay that was applied. The lock is never held across the
        sleep, so one slow client cannot stall every other login.
        """
        now = self._clock()
        with self._lock:
            failures = list(self._prune(ip, now))
            failures.append(now)
            self._failures[ip] = failures
            count = len(failures)
            self._evict(now)
        delay = self.delay_for(count)
        if delay > 0:
            self._sleep(delay)
        return delay

    def clear(self, ip):
        """Forget *ip*, e.g. after a successful login."""
        with self._lock:
            self._failures.pop(ip, None)

    def tracked_addresses(self):
        """Return how many addresses are currently being tracked."""
        with self._lock:
            return len(self._failures)


# ── Local-network client policy ───────────────────────────────────────────────
#
# The Hub runs as root: it can display stored credentials, reboot the machine
# and rebuild the system. It answers this computer and the local network and
# nobody else. Whether a packet may reach its port is the firewall's and the
# router's business; this is the second lock, applied by the application itself
# so that a port forward, a firewall mistake, or a machine that has a public
# address does not put the login page in front of the internet.
#
# The Hub listens on IPv4 only (see sovran-hub.nix), so IPv6 clients never
# reach it directly and the IPv6 ranges below only matter if that bind is ever
# widened. Global IPv6 addresses (2000::/3) are deliberately not listed: a
# global address belonging to a laptop on the LAN cannot be told apart from a
# stranger's by the address alone, and allowing the range would let the whole
# IPv6 internet through.
LAN_ONLY_IPV4 = (
    "127.0.0.0/8",     # this computer
    "10.0.0.0/8",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "100.64.0.0/10",   # Tailscale and other VPN/CGNAT ranges
    "169.254.0.0/16",  # link-local
)
LAN_ONLY_IPV6 = (
    "::1/128",
    "fc00::/7",        # unique-local (covers fd00::/8)
    "fe80::/10",       # link-local
)


class LanPolicy:
    """Decides whether a client address counts as local.

    ``extra_networks`` are CIDR blocks an operator has declared local in
    addition to the built-in ranges, of either address family. ``enabled=False``
    turns the check off entirely; it is the one explicit way to do that.
    """

    def __init__(self, extra_networks=(), enabled=True):
        self.enabled = bool(enabled)
        nets = [ipaddress.ip_network(c, strict=False)
                for c in LAN_ONLY_IPV4 + LAN_ONLY_IPV6]
        for cidr in (extra_networks or ()):
            try:
                net = ipaddress.ip_network(cidr, strict=False)
            except ValueError:
                # A malformed entry must never widen the policy. Ignore it and
                # stay at the strictest interpretation.
                continue
            if net.prefixlen == 0:
                # 0.0.0.0/0 and ::/0 are "everyone". That is lan_only = false,
                # and it should be asked for by name, not arrive as a "network".
                continue
            nets.append(net)
        self._nets = tuple(nets)

    def allows(self, ip):
        """Return True if *ip* may reach the service."""
        if not self.enabled:
            return True
        if not ip:
            return False
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            return False
        # A dual-stack socket reports IPv4 clients as ::ffff:a.b.c.d. The
        # address that matters is the IPv4 one inside it.
        if addr.version == 6 and addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        return any(addr.version == n.version and addr in n for n in self._nets)

    @property
    def networks(self):
        return self._nets


# ── Host header (anti-DNS-rebinding), CSRF, and /auto-login guards ───────────

_SINGLE_LABEL_HOST_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_MDNS_LOCAL_HOST_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.local$")
_LOOPBACK_HOSTS: frozenset[str] = frozenset({"localhost", "127.0.0.1", "::1"})
_MUTATING_METHODS: frozenset[str] = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def _parse_host_header(host_header: str | None) -> tuple[str, int | None] | None:
    """Parse an HTTP Host header into ``(normalized_host, port)`` or ``None``.

    Rejects empty headers, whitespace, userinfo, paths, and invalid ports.
    Bracketed IPv6 literals (``[::1]:8937``) return the bare IPv6 address
    (``::1``) without brackets.
    """
    if not host_header or not isinstance(host_header, str):
        return None
    raw = host_header.strip()
    if not raw or any(ch in raw for ch in (" ", "\t", "\r", "\n", "/", "\\", "@", "?", "#")):
        return None
    port: int | None = None
    if raw.startswith("["):
        end = raw.find("]")
        if end == -1:
            return None
        host = raw[1:end].lower()
        rest = raw[end + 1:]
        if rest:
            if not rest.startswith(":"):
                return None
            port_str = rest[1:]
            if not port_str.isdigit():
                return None
            port = int(port_str)
            if not (1 <= port <= 65535):
                return None
        # Bracketed form must be a valid IPv6 literal
        try:
            addr = ipaddress.ip_address(host)
            if addr.version != 6:
                return None
            host = str(addr)
        except ValueError:
            return None
        return host, port

    if raw.count(":") > 1:
        # Unbracketed IPv6 literal (no port)
        try:
            addr = ipaddress.ip_address(raw.lower())
            if addr.version != 6:
                return None
            return str(addr), None
        except ValueError:
            return None

    if ":" in raw:
        host_part, port_str = raw.rsplit(":", 1)
        if not port_str.isdigit():
            return None
        port = int(port_str)
        if not (1 <= port <= 65535):
            return None
        host = host_part.lower()
    else:
        host = raw.lower()

    if not host:
        return None
    return host, port


def _normalized_authority(host: str, port: int | None) -> str:
    """Format a parsed ``(host, port)`` into a canonical comparison string."""
    try:
        addr = ipaddress.ip_address(host)
        if addr.version == 6:
            host = f"[{addr}]"
        else:
            host = str(addr)
    except ValueError:
        pass
    return f"{host}:{port}" if port is not None else host


def _extract_url_authority(url_header: str) -> str | None:
    """Return canonical ``host[:port]`` from an Origin or Referer URL, or None."""
    if not url_header or not isinstance(url_header, str):
        return None
    raw = url_header.strip()
    if not raw or raw.lower() == "null":
        return None
    try:
        parsed = urllib.parse.urlparse(raw)
    except ValueError:
        return None
    if parsed.scheme.lower() not in ("http", "https"):
        return None
    if not parsed.netloc or parsed.username is not None or parsed.password is not None:
        return None
    parsed_host = _parse_host_header(parsed.netloc)
    if parsed_host is None:
        return None
    return _normalized_authority(*parsed_host)


def is_loopback_host(host_header: str | None) -> bool:
    """Return True iff *host_header* refers strictly to loopback."""
    parsed = _parse_host_header(host_header)
    if parsed is None:
        return False
    host, _ = parsed
    if host in _LOOPBACK_HOSTS:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class HostPolicy:
    """Rejects DNS-rebinding Host headers while allowing LAN, mDNS, and loopback hosts.

    Accepts:
    - Loopback and single-label local hostnames (e.g. ``localhost``, ``nixos``,
      ``sovransystemsos`` — single-label names cannot be registered on public DNS).
    - ``<label>.local`` mDNS hostnames (RFC 6762).
    - IPv4/IPv6 literals accepted by ``lan_policy``.
    Rejects all multi-label external DNS domains (e.g. ``evil.com``,
    ``127.0.0.1.nip.io``) and public IP addresses.
    """

    def __init__(self, lan_policy: LanPolicy | None = None):
        self._lan_policy = lan_policy if lan_policy is not None else LanPolicy()

    def allows(self, host_header: str | None) -> bool:
        if not self._lan_policy.enabled:
            return _parse_host_header(host_header) is not None
        parsed = _parse_host_header(host_header)
        if parsed is None:
            return False
        host, _ = parsed
        if host in _LOOPBACK_HOSTS:
            return True
        try:
            addr = ipaddress.ip_address(host)
            return self._lan_policy.allows(str(addr))
        except ValueError:
            pass
        if _SINGLE_LABEL_HOST_RE.fullmatch(host):
            return True
        if _MDNS_LOCAL_HOST_RE.fullmatch(host):
            return True
        return False


def check_csrf_request(
    method: str,
    host_header: str | None,
    origin_header: str | None,
    referer_header: str | None,
    sec_fetch_site: str | None,
) -> tuple[bool, str]:
    """Validate browser CSRF headers on state-changing HTTP requests.

    Returns ``(allowed, reason)``. Safe methods (GET/HEAD/OPTIONS) pass.
    On mutating methods (POST/PUT/PATCH/DELETE):
    - ``Sec-Fetch-Site``, if present, must be ``same-origin`` or ``none``.
    - ``Origin``, if present, must parse to an http(s) origin matching ``Host``.
    - ``Referer``, if present, must parse to an http(s) URL matching ``Host``.
    """
    if (method or "").upper() not in _MUTATING_METHODS:
        return True, ""

    if sec_fetch_site:
        sfs = sec_fetch_site.strip().lower()
        if sfs not in ("same-origin", "none"):
            return False, "Cross-site request blocked"

    parsed_host = _parse_host_header(host_header)
    expected_authority = _normalized_authority(*parsed_host) if parsed_host else None

    if origin_header is not None:
        origin_auth = _extract_url_authority(origin_header)
        if not expected_authority or origin_auth != expected_authority:
            return False, "Cross-origin request blocked"

    if referer_header is not None:
        ref_auth = _extract_url_authority(referer_header)
        if not expected_authority or ref_auth != expected_authority:
            return False, "Cross-origin referer blocked"

    return True, ""


def check_auto_login_request(
    client_ip: str | None,
    host_header: str | None,
    sec_fetch_site: str | None,
    sec_fetch_mode: str | None,
    origin_header: str | None,
    referer_header: str | None,
) -> bool:
    """Return True iff a ``GET /auto-login`` request is a genuine local launch.

    Enforces:
    - Client IP is strictly loopback (``127.0.0.1``, ``::1``, ``::ffff:127.0.0.1``).
    - ``Host`` header is strictly loopback (kills DNS rebinding).
    - ``Sec-Fetch-Site``, if present, is ``none`` (blocks cross-site/same-site
      links, iframes, redirects, images, scripts, and fetch calls).
    - ``Sec-Fetch-Mode``, if present, is ``navigate``.
    - Neither ``Origin`` nor ``Referer`` is present (a desktop launcher opens
      ``http://localhost:8937/auto-login`` directly as a top-level window).
    """
    if not client_ip:
        return False
    try:
        addr = ipaddress.ip_address(client_ip)
        if addr.version == 6 and addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        if not addr.is_loopback:
            return False
    except ValueError:
        return False

    if not is_loopback_host(host_header):
        return False

    if sec_fetch_site and sec_fetch_site.strip().lower() != "none":
        return False

    if sec_fetch_mode and sec_fetch_mode.strip().lower() != "navigate":
        return False

    if origin_header or referer_header:
        return False

    return True


# ── Persistent Hub session store ─────────────────────────────────────────────

def load_session_store(path: str) -> dict[str, float]:
    """Load persisted Hub sessions from *path*.

    Returns a mapping of session token → expiry timestamp (epoch seconds).
    Expired entries are discarded.  A missing, unreadable or malformed file
    yields an empty mapping — losing sessions is a UX inconvenience (the user
    must log in again), never a fatal error.

    Persistence exists so that authenticated sessions survive a restart of
    the Hub service itself.  ``nixos-rebuild switch`` restarts
    ``sovran-hub-web.service`` during activation (its unit definition changes
    with every feature toggle), and without persistence the in-progress
    rebuild/update status polling loses authentication and the UI hangs.
    """
    try:
        with open(path, "r") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    now = time.time()
    sessions: dict[str, float] = {}
    for token, expiry in data.items():
        if not isinstance(token, str) or not token:
            continue
        if isinstance(expiry, bool) or not isinstance(expiry, (int, float)):
            continue
        if expiry > now:
            sessions[token] = float(expiry)
    return sessions


def save_session_store(path: str, sessions: dict[str, float]) -> bool:
    """Atomically persist *sessions* (token → expiry) to *path* with mode 0600.

    Writes to a temp file in the same directory and renames it into place so
    the store is never left partially written.  Returns True on success,
    False otherwise (persistence is best-effort).
    """
    directory = os.path.dirname(path) or "."
    fd = None
    tmp_path = None
    try:
        os.makedirs(directory, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(dir=directory, prefix=".hub_sessions_tmp")
        with os.fdopen(fd, "w") as f:
            fd = None  # os.fdopen takes ownership of the descriptor
            json.dump(sessions, f)
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
        return True
    except OSError:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        return False
