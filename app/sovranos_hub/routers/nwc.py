"""Lightning Wallet Connections (NWC) & LNURL QR router for The Sovran Hub."""

from __future__ import annotations

import asyncio
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from functools import lru_cache
from html import escape as _html_escape
from typing import Any, Callable

from fastapi import APIRouter
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel

from ..priv_helper import PrivHelperError, get_client, read_domain_file
from ..qr_utils import (
    _generate_qr_base64,
    _generate_qr_png_bytes,
    _generate_qr_svg,
    _nwc_lnurl_bech32,
)

# sovran_nwc is provided at runtime by the Sovran_Bitcoin flake. Import it
# lazily/optionally so server.py remains importable in unit-test and CI
# environments where only this repository is checked out.
try:
    from sovran_nwc import nwc_hub_manager as _nwc_mgr
except ImportError:  # pragma: no cover - exercised in repo-only CI
    _nwc_mgr = None

NWC_UNLOCK_PASSWORD_FILE = "/var/lib/albyhub/unlock-password"
NWC_DOMAIN_FILE = "/var/lib/domains/lightning"
NWC_ALIAS_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
NWC_MIN_SENDABLE_MSAT = getattr(_nwc_mgr, "NWC_MIN_SENDABLE_MSAT", 1_000)
NWC_MAX_SENDABLE_MSAT = getattr(_nwc_mgr, "NWC_MAX_SENDABLE_MSAT", 100_000_000_000)


class NwcWalletCreateRequest(BaseModel):
    name: str
    alias: str
    access_preset: str
    spending_limit_sats: int | None = None


def _nwc_error(status_code: int, error: str, message: str, **extra) -> JSONResponse:
    payload = {"error": error, "message": message}
    payload.update(extra)
    return JSONResponse(status_code=status_code, content=payload)


def _nwc_validate_alias(alias: str) -> bool:
    return bool(NWC_ALIAS_RE.match(alias))


def _get_nwc_mgr() -> Any:
    """Return the runtime sovran_nwc manager module, or None if unavailable."""
    return _nwc_mgr


@lru_cache(maxsize=1)
def _wallet_manager_for(mgr: Any, password: str) -> Any:
    """Keep one manager, and with it one login, until the password changes."""
    return mgr.AlbyHubManager(unlock_password=password)


def _wallet_manager(mgr: Any) -> Any:
    """Return the wallet manager, unlocked with the password only root may read."""
    client = get_client()
    if client is None:
        return mgr.get_manager()
    try:
        password = (client.read_secret(NWC_UNLOCK_PASSWORD_FILE) or "").strip()
    except (OSError, PrivHelperError):
        password = ""
    if not password:
        raise mgr.AlbyHubError(
            "unlock_password_unavailable",
            "Your wallets could not be unlocked. Restart this service under "
            "Service & Setup, then press Refresh.",
        )
    return _wallet_manager_for(mgr, password)


def _nwc_unavailable() -> JSONResponse:
    return _nwc_error(
        503,
        "nwc_unavailable",
        "Lightning Wallet Connections backend (sovran_nwc) is not available on this host.",
    )


def create_router(*, validate_domain: Callable[[str], bool]) -> APIRouter:
    """Create the NWC & LNURL QR APIRouter."""
    router = APIRouter()

    def _nwc_domain() -> str | None:
        try:
            domain = read_domain_file(NWC_DOMAIN_FILE).lower()
        except OSError:
            return None
        if not validate_domain(domain):
            return None
        return domain

    def _nwc_test_address(alias: str) -> dict:
        domain = _nwc_domain()
        if not domain:
            return {
                "ok": False,
                "error": "domain_not_configured",
                "message": "Lightning domain is not configured.",
            }
        url = f"https://{domain}/.well-known/lnurlp/{alias}"
        req = urllib.request.Request(url, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                if int(resp.status) >= 400:
                    return {
                        "ok": False,
                        "error": "public_endpoint_unreachable",
                        "message": f"Public LNURL discovery endpoint returned HTTP {resp.status}.",
                    }
                payload = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, json.JSONDecodeError):
            return {
                "ok": False,
                "error": "public_endpoint_unreachable",
                "message": "Public LNURL endpoint verification failed.",
            }
        if payload.get("tag") != "payRequest":
            return {
                "ok": False,
                "error": "public_endpoint_unreachable",
                "message": "Discovery endpoint returned an invalid LNURL response.",
            }
        return {"ok": True}

    def _nwc_lnurl_context(wallet_identifier: str) -> tuple[dict | None, str | None, JSONResponse | None]:
        mgr = _get_nwc_mgr()
        if mgr is None:
            return None, None, _nwc_unavailable()
        domain = _nwc_domain()
        if not domain:
            return None, None, _nwc_error(
                503, "domain_not_configured", "Lightning Address domain is not configured."
            )
        needle = wallet_identifier.strip().lower()
        try:
            wallets = _wallet_manager(mgr).list_wallets(domain)
        except mgr.AlbyHubError as exc:
            return None, domain, _nwc_error(503, exc.code, exc.args[0])
        for wallet in wallets:
            wid = str(wallet.get("id", "")).lower()
            wpk = str(wallet.get("pubkey", "")).lower()
            if needle and needle in (wid, wpk):
                if not wallet.get("alias"):
                    return None, domain, _nwc_error(
                        404, "wallet_not_found", "Wallet connection has no Lightning Address alias."
                    )
                return wallet, domain, None
        return None, domain, _nwc_error(404, "wallet_not_found", "Wallet connection not found.")

    def _nwc_lnurl_error_png() -> JSONResponse:
        return _nwc_error(500, "qr_unavailable", "QR code generation failed on this system.")

    @router.get("/api/nwc/wallets")
    async def api_nwc_wallets():
        mgr = _get_nwc_mgr()
        if mgr is None:
            return _nwc_unavailable()
        loop = asyncio.get_event_loop()
        domain = await loop.run_in_executor(None, _nwc_domain)
        try:
            wallets = await loop.run_in_executor(
                None, _wallet_manager(mgr).list_wallets, domain
            )
        except mgr.AlbyHubError as exc:
            return _nwc_error(503, exc.code, exc.args[0])
        return {"wallets": wallets, "domain": domain}

    @router.post("/api/nwc/wallets")
    async def api_nwc_create_wallet(req: NwcWalletCreateRequest):
        name = req.name.strip()
        alias = req.alias.strip().lower()
        if not name:
            return _nwc_error(400, "wallet_name_invalid", "Wallet connection name is required.")
        if not _nwc_validate_alias(alias):
            return _nwc_error(
                400,
                "alias_invalid",
                "Alias must start with a letter or number and use only lowercase letters, digits, '_' or '-'.",
            )
        if req.access_preset not in {"receive_only", "send_receive_limited"}:
            return _nwc_error(
                400,
                "preset_invalid",
                "Access preset must be receive_only or send_receive_limited.",
            )

        spending_limit_sats = (
            req.spending_limit_sats if req.access_preset == "send_receive_limited" else None
        )
        if req.access_preset == "send_receive_limited" and (
            spending_limit_sats is None or spending_limit_sats <= 0
        ):
            return _nwc_error(
                400,
                "spending_limit_invalid",
                "A positive spending limit is required for limited send access.",
            )

        mgr = _get_nwc_mgr()
        if mgr is None:
            return _nwc_unavailable()

        domain = _nwc_domain()
        loop = asyncio.get_event_loop()
        try:
            result = await loop.run_in_executor(
                None,
                lambda: _wallet_manager(mgr).create_wallet(
                    name, alias, req.access_preset, spending_limit_sats, domain
                ),
            )
        except mgr.AlbyHubError as exc:
            code_map = {
                "alias_exists": 409,
                "wallet_name_exists": 409,
            }
            status = code_map.get(exc.code, 502)
            return _nwc_error(status, exc.code, exc.args[0])

        pairing_uri: str = result.get("pairing_uri", "")
        pairing_qrcode: str | None = None
        if pairing_uri:
            pairing_qrcode = _generate_qr_base64(pairing_uri)

        verify = await loop.run_in_executor(None, _nwc_test_address, alias)

        response: dict = {
            "wallet": result["wallet"],
            "pairing_uri": pairing_uri,
            "lightning_address": f"{alias}@{domain}" if domain else None,
            "result": {
                **result.get("result", {}),
                "public_endpoint_verification": verify,
            },
        }
        if pairing_qrcode:
            response["pairing_qrcode"] = pairing_qrcode
        return JSONResponse(status_code=201, content=response)

    @router.delete("/api/nwc/wallets/{wallet_identifier}")
    async def api_nwc_delete_wallet(wallet_identifier: str):
        mgr = _get_nwc_mgr()
        if mgr is None:
            return _nwc_unavailable()
        loop = asyncio.get_event_loop()
        try:
            result = await loop.run_in_executor(
                None,
                _wallet_manager(mgr).delete_wallet,
                wallet_identifier,
            )
        except mgr.AlbyHubError as exc:
            code_map = {
                "wallet_not_found": 404,
                "pending_transactions": 409,
                "drain_incomplete": 409,
            }
            status = code_map.get(exc.code, 502)
            return _nwc_error(status, exc.code, exc.args[0])
        return result

    @router.post("/api/nwc/wallets/{wallet_identifier}/drain")
    async def api_nwc_drain_wallet(wallet_identifier: str):
        mgr = _get_nwc_mgr()
        if mgr is None:
            return _nwc_unavailable()
        loop = asyncio.get_event_loop()
        try:
            result = await loop.run_in_executor(
                None,
                _wallet_manager(mgr).drain_wallet,
                wallet_identifier,
            )
        except mgr.AlbyHubError as exc:
            code_map = {
                "wallet_not_found": 404,
                "pending_transactions": 409,
                "negative_balance": 409,
            }
            status = code_map.get(exc.code, 502)
            return _nwc_error(status, exc.code, exc.args[0])
        return result

    @router.post("/api/nwc/wallets/{wallet_identifier}/rotate-secret")
    async def api_nwc_rotate_wallet_secret(wallet_identifier: str):
        """Rotate the NWC pairing secret for a wallet connection."""
        mgr = _get_nwc_mgr()
        if mgr is None:
            return _nwc_unavailable()
        loop = asyncio.get_event_loop()
        try:
            result = await loop.run_in_executor(
                None,
                _wallet_manager(mgr).rotate_wallet_secret,
                wallet_identifier,
            )
        except mgr.AlbyHubError as exc:
            code_map = {
                "wallet_not_found": 404,
                "pending_transactions": 409,
                "negative_balance": 409,
            }
            status = code_map.get(exc.code, 502)
            return _nwc_error(status, exc.code, exc.args[0])

        pairing_uri: str = result.get("pairing_uri", "")
        pairing_qrcode: str | None = None
        if pairing_uri:
            pairing_qrcode = _generate_qr_base64(pairing_uri)

        response: dict = {
            "wallet_id": result.get("wallet_id", ""),
            "pairing_uri": pairing_uri,
            "message": result.get(
                "message",
                "New NWC connection secret generated. Save it now — it will not be shown again.",
            ),
        }
        if pairing_qrcode:
            response["pairing_qrcode"] = pairing_qrcode
        return JSONResponse(status_code=200, content=response)

    @router.post("/api/nwc/addresses/{alias}/test")
    async def api_nwc_test(alias: str):
        normalized_alias = alias.strip().lower()
        if not _nwc_validate_alias(normalized_alias):
            return _nwc_error(400, "alias_invalid", "Invalid alias.")
        mgr = _get_nwc_mgr()
        if mgr is None:
            return _nwc_unavailable()
        loop = asyncio.get_event_loop()
        try:
            found = await loop.run_in_executor(
                None,
                _wallet_manager(mgr).find_app_by_alias,
                normalized_alias,
            )
        except mgr.AlbyHubError as exc:
            return _nwc_error(503, exc.code, exc.args[0])
        if found is None:
            return _nwc_error(
                404, "wallet_not_found", "No wallet connection exists for this alias."
            )
        result = await loop.run_in_executor(None, _nwc_test_address, normalized_alias)
        if not result.get("ok"):
            return _nwc_error(
                502,
                result.get("error", "public_endpoint_unreachable"),
                result.get("message", "Public endpoint verification failed."),
            )
        return {"ok": True}

    @router.get("/api/nwc/wallets/{wallet_identifier}/lnurl")
    async def api_nwc_wallet_lnurl(wallet_identifier: str):
        """Return the bech32 LNURL + Lightning Address for a wallet connection."""
        loop = asyncio.get_event_loop()
        wallet, domain, err = await loop.run_in_executor(None, _nwc_lnurl_context, wallet_identifier)
        if err:
            return err
        return {
            "alias": wallet["alias"],
            "lightning_address": wallet.get("lightning_address"),
            "lnurl": _nwc_lnurl_bech32(wallet["alias"], domain),
        }

    @router.get("/api/nwc/wallets/{wallet_identifier}/lnurl-qr.png")
    async def api_nwc_wallet_lnurl_qr_png(wallet_identifier: str, download: bool = False, scale: int = 10):
        """Serve the LNURL QR code as a PNG (uppercase LNURL for scannability)."""
        loop = asyncio.get_event_loop()
        wallet, domain, err = await loop.run_in_executor(None, _nwc_lnurl_context, wallet_identifier)
        if err:
            return err
        scale = max(1, min(scale, 40))
        lnurl_qr = _nwc_lnurl_bech32(wallet["alias"], domain).upper()
        png = await loop.run_in_executor(
            None, lambda: _generate_qr_png_bytes(lnurl_qr, scale=scale, margin=4)
        )
        if png is None:
            return _nwc_lnurl_error_png()
        filename = f"lightning-{wallet['alias']}-{domain}.png"
        disposition = "attachment" if download else "inline"
        return Response(
            content=png,
            media_type="image/png",
            headers={
                "Content-Disposition": f'{disposition}; filename="{filename}"',
                "Cache-Control": "no-store",
            },
        )

    @router.get("/api/nwc/wallets/{wallet_identifier}/lnurl-qr.svg")
    async def api_nwc_wallet_lnurl_qr_svg(wallet_identifier: str, download: bool = False):
        """Serve the LNURL QR code as a resolution-independent SVG."""
        loop = asyncio.get_event_loop()
        wallet, domain, err = await loop.run_in_executor(None, _nwc_lnurl_context, wallet_identifier)
        if err:
            return err
        lnurl_qr = _nwc_lnurl_bech32(wallet["alias"], domain).upper()
        svg = await loop.run_in_executor(None, lambda: _generate_qr_svg(lnurl_qr, margin=4))
        if svg is None:
            return _nwc_error(500, "qr_unavailable", "QR code generation failed on this system.")
        filename = f"lightning-{wallet['alias']}-{domain}.svg"
        disposition = "attachment" if download else "inline"
        return Response(
            content=svg.encode("utf-8"),
            media_type="image/svg+xml",
            headers={
                "Content-Disposition": f'{disposition}; filename="{filename}"',
                "Cache-Control": "no-store",
            },
        )

    @router.get("/api/nwc/wallets/{wallet_identifier}/lnurl-qr/print")
    async def api_nwc_wallet_lnurl_qr_print(wallet_identifier: str):
        """Print-ready LNURL payment card — opens the browser print dialog."""
        loop = asyncio.get_event_loop()
        wallet, domain, err = await loop.run_in_executor(None, _nwc_lnurl_context, wallet_identifier)
        if err:
            return err
        address = wallet.get("lightning_address") or f"{wallet['alias']}@{domain}"
        name = _html_escape(str(wallet.get("name") or "Wallet"), quote=True)
        addr_html = _html_escape(address, quote=True)
        canonical_id = str(wallet.get("id") or wallet.get("pubkey") or wallet_identifier)
        safe_id = urllib.parse.quote(canonical_id, safe="")
        img_src_raw = f"/api/nwc/wallets/{safe_id}/lnurl-qr.png?scale=24"
        img_src = _html_escape(img_src_raw, quote=True)
        html_doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{addr_html}</title>
<style>
  body {{ font-family: system-ui, sans-serif; display:flex; flex-direction:column; align-items:center; justify-content:center; min-height:95vh; margin:0; color:#111; }}
  .card {{ text-align:center; padding:28px 36px; border:2px solid #111; border-radius:18px; max-width:90vw; }}
  h1 {{ font-size:20px; margin:0 0 18px; font-weight:700; }}
  img {{ width:64mm; max-width:70vw; image-rendering:pixelated; }}
  .addr {{ font-family:ui-monospace, monospace; font-size:15px; margin-top:18px; word-break:break-all; }}
  .hint {{ font-size:12px; color:#555; margin-top:10px; }}
  .actions {{ margin-top:22px; display:flex; gap:12px; }}
  .actions button {{ font:inherit; padding:10px 22px; border-radius:10px; border:1px solid #111; background:#111; color:#fff; cursor:pointer; }}
  .actions button.secondary {{ background:#fff; color:#111; }}
  @media print {{ .actions {{ display:none; }} body {{ min-height:auto; }} }}
</style>
</head>
<body>
  <div class="card">
    <h1>Pay {name} with Bitcoin ⚡</h1>
    <img src="{img_src}" alt="LNURL QR code for {addr_html}">
    <div class="addr">{addr_html}</div>
    <div class="hint">Scan with any Lightning wallet — this QR never expires.</div>
  </div>
  <div class="actions">
    <button onclick="window.print()">🖨 Print</button>
    <button class="secondary" onclick="window.close()">Close</button>
  </div>
  <script>
    window.addEventListener("load", function () {{
      var img = document.querySelector("img");
      function go() {{ setTimeout(function () {{ window.print(); }}, 250); }}
      if (img && !img.complete) {{ img.addEventListener("load", go); img.addEventListener("error", go); }}
      else {{ go(); }}
    }});
  </script>
</body>
</html>"""
        return HTMLResponse(
            content=html_doc,
            headers={
                "Cache-Control": "no-store",
                "Content-Security-Policy": "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'",
                "X-Content-Type-Options": "nosniff",
            },
        )

    return router
