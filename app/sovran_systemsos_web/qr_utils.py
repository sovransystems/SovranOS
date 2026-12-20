"""QR code and LNURL Bech32 helpers for The Sovran Hub.

Reuses the canonical BIP-173 Bech32 encoder in ``security_helpers`` rather than
duplicating the implementation.
"""

from __future__ import annotations

import base64
import subprocess

from .security_helpers import _bech32_encode


def _generate_qr_png_bytes(data: str, scale: int = 6, margin: int = 2) -> bytes | None:
    """Generate a QR code PNG and return the raw bytes.
    Uses qrencode CLI (available on the system via credentials.nix).

    High error-correction (H) is preferred for short payloads. Long
    lndconnect URIs can exceed version-40 capacity at H, so fall back to
    quartile then low ECC — otherwise the Hub shows an empty Zeus QR.
    """
    for ecc in ("H", "Q", "L"):
        try:
            result = subprocess.run(
                ["qrencode", "-o", "-", "-t", "PNG", "-s", str(scale), "-m", str(margin), "-l", ecc, data],
                capture_output=True,
                timeout=10,
            )
            if result.returncode == 0 and result.stdout:
                return result.stdout
        except Exception:
            pass
    return None


def _generate_qr_svg(data: str, scale: int = 10, margin: int = 4) -> str | None:
    """Generate a QR code SVG document (resolution-independent, ideal if the
    user wants to embed the QR in a website or print it at any size)."""
    for ecc in ("H", "Q", "L"):
        try:
            result = subprocess.run(
                ["qrencode", "-o", "-", "-t", "SVG", "-s", str(scale), "-m", str(margin), "-l", ecc, data],
                capture_output=True,
                timeout=10,
            )
            if result.returncode == 0 and result.stdout:
                return result.stdout.decode("utf-8", errors="replace")
        except Exception:
            pass
    return None


def _generate_qr_base64(data: str) -> str | None:
    """Generate a QR code PNG and return it as a base64-encoded data URI."""
    png = _generate_qr_png_bytes(data, scale=6, margin=2)
    if png:
        b64 = base64.b64encode(png).decode("ascii")
        return f"data:image/png;base64,{b64}"
    return None


def _nwc_lnurl_bech32(alias: str, domain: str) -> str:
    """Return the LUD-01 bech32 LNURL for a wallet connection alias."""
    url = f"https://{domain}/.well-known/lnurlp/{alias}"
    return _bech32_encode("lnurl", url.encode("utf-8"))
