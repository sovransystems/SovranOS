"""Feature Manager & NixOS rebuild-status router for The Sovran Hub."""

from __future__ import annotations

import asyncio
import os
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from ..security_helpers import _hex_to_npub, _nostr_key_to_hex
from .domains import _run_njalla_ddns

router = APIRouter()

_srv: Any = None


def bind(server_module: Any) -> APIRouter:
    """Bind the router to the owning server module and return the router."""
    global _srv
    _srv = server_module
    return router


@router.get("/api/features")
async def api_features():
    """Return all toggleable features with current state and domain requirements."""
    loop = asyncio.get_event_loop()
    overrides, nostr_pubkey, *_ = await loop.run_in_executor(None, _srv._read_hub_overrides)

    ssl_email_path = os.path.join(_srv.DOMAINS_DIR, "sslemail")
    ssl_email_configured = os.path.exists(ssl_email_path)

    role = _srv.load_config().get("role", "server_plus_desktop")
    allowed_features = _srv.ROLE_FEATURES.get(role)
    registry = [
        f for f in _srv.FEATURE_REGISTRY
        if not f.get("modal_only")
        and (allowed_features is None or f["id"] in allowed_features)
    ]

    features = []
    for feat in registry:
        feat_id = feat["id"]

        if feat_id in overrides:
            enabled = overrides[feat_id]
        else:
            config_state = _srv._is_feature_enabled_in_config(feat_id)
            enabled = config_state if config_state is not None else False

        domain_name = feat.get("domain_name")
        domain_configured = True
        if domain_name:
            domain_path = os.path.join(_srv.DOMAINS_DIR, domain_name)
            try:
                with open(domain_path, "r") as f:
                    domain_configured = bool(f.read(256).strip())
            except OSError:
                domain_configured = False

        extra_fields = []
        for ef in feat.get("extra_fields", []):
            ef_copy = dict(ef)
            if ef["id"] == "nostr_pubkey":
                ef_copy["current_value"] = _hex_to_npub(nostr_pubkey or "") or nostr_pubkey or ""
            extra_fields.append(ef_copy)

        entry: dict = {
            "id": feat_id,
            "name": feat["name"],
            "description": feat["description"],
            "category": feat["category"],
            "enabled": enabled,
            "needs_domain": feat.get("needs_domain", False),
            "domain_configured": domain_configured,
            "domain_name": domain_name,
            "needs_ddns": feat.get("needs_ddns", False),
            "extra_fields": extra_fields,
            "conflicts_with": feat.get("conflicts_with", []),
            "port_requirements": feat.get("port_requirements", []),
        }
        if "requires" in feat:
            entry["requires"] = feat["requires"]
        features.append(entry)

    return {"features": features, "ssl_email_configured": ssl_email_configured}


class FeatureToggleRequest(BaseModel):
    feature: str
    enabled: bool
    extra: dict = {}


@router.post("/api/features/toggle")
async def api_features_toggle(req: FeatureToggleRequest):
    """Enable or disable a feature and trigger a system rebuild."""
    feat_meta = next((f for f in _srv.FEATURE_REGISTRY if f["id"] == req.feature), None)
    if not feat_meta:
        raise HTTPException(status_code=404, detail="Feature not found")

    # Enforce the per-role allowlist server-side too. On Desktop Only this
    # rejects "sshd" (SSH Remote Access) even if a crafted request tries to
    # toggle it directly, and keeps any stale Hub override from being written.
    role = _srv.load_config().get("role", "server_plus_desktop")
    allowed_features = _srv.ROLE_FEATURES.get(role)
    if allowed_features is not None and req.feature not in allowed_features:
        raise HTTPException(
            status_code=404,
            detail=f"Feature '{req.feature}' is not available on this role.",
        )

    loop = asyncio.get_event_loop()
    features, nostr_pubkey, cur_tz, cur_locale = await loop.run_in_executor(None, _srv._read_hub_overrides)

    if req.enabled:
        if req.feature == "bitcoin-tor-gossip":
            bitcoin_core_enabled = any(
                svc.get("unit") == "bitcoind.service"
                and svc.get("icon") == "bitcoin-core"
                and bool(svc.get("enabled", False))
                for svc in _srv.load_config().get("services", [])
            )
            if not bitcoin_core_enabled:
                raise HTTPException(
                    status_code=400,
                    detail="Enable the Bitcoin service before advertising its Tor IBD service.",
                )

        if req.feature == "element-calling":
            if not os.path.exists(os.path.join(_srv.DOMAINS_DIR, "matrix")):
                raise HTTPException(
                    status_code=400,
                    detail=(
                        "Element Calling requires a Matrix domain to be configured. "
                        "Element Calling requires a Matrix domain to be configured. Please configure it through the SovranOS Hub web interface."
                    ),
                )

        if feat_meta.get("needs_domain") and feat_meta.get("domain_name"):
            domain_path = os.path.join(_srv.DOMAINS_DIR, feat_meta["domain_name"])
            if not os.path.exists(domain_path):
                return JSONResponse(
                    status_code=400,
                    content={
                        "error": "domain_required",
                        "domain_name": feat_meta["domain_name"],
                    },
                )

        if req.feature == "nostr-rs-relay":
            pubkey = (req.extra or {}).get("nostr_pubkey", "").strip()
            if pubkey:
                normalized = _nostr_key_to_hex(pubkey)
                if normalized is None:
                    raise HTTPException(status_code=400, detail="Invalid Nostr public key (paste your npub1... key)")
                nostr_pubkey = normalized
            elif not nostr_pubkey:
                raise HTTPException(status_code=400, detail="nostr_pubkey is required for Nostr Relay")

        for conflict_id in feat_meta.get("conflicts_with", []):
            features[conflict_id] = False

        features[req.feature] = True
    else:
        if req.feature == "sshd":
            await loop.run_in_executor(None, _srv._revoke_support_for_sshd_disable)
        features[req.feature] = False

    new_pubkey = (req.extra or {}).get("nostr_pubkey", "").strip()
    if new_pubkey:
        normalized = _nostr_key_to_hex(new_pubkey)
        if normalized is None:
            raise HTTPException(status_code=400, detail="Invalid Nostr public key (paste your npub1... key)")
        nostr_pubkey = normalized
        from .. import priv_helper

        client = priv_helper.get_client()
        if client is not None and _srv.NOSTR_PUBKEY_FILE == "/var/lib/secrets/nostr_pubkey":
            try:
                await loop.run_in_executor(None, client.write_nostr_pubkey, nostr_pubkey)
            except priv_helper.PrivHelperError:
                pass
        else:
            try:
                os.makedirs(os.path.dirname(_srv.NOSTR_PUBKEY_FILE), exist_ok=True)
                with open(_srv.NOSTR_PUBKEY_FILE, "w") as f:
                    f.write(nostr_pubkey)
            except OSError:
                pass

    await loop.run_in_executor(None, _srv._write_hub_overrides, features, nostr_pubkey, cur_tz, cur_locale)

    if req.enabled and feat_meta.get("needs_ddns"):
        await loop.run_in_executor(None, _run_njalla_ddns)

    from .. import priv_helper

    try:
        priv_helper.truncate_log_or_direct("rebuild", _srv.REBUILD_LOG)
    except OSError:
        pass

    unit_to_start = _srv.FEATURE_SERVICE_MAP.get(req.feature)
    if req.enabled and unit_to_start is not None:
        with _srv._pending_service_starts_lock:
            _srv._pending_service_starts.add(unit_to_start)

    await priv_helper.trigger_unit_async(_srv.REBUILD_UNIT, reset_failed=True)

    return {"ok": True, "status": "rebuilding"}


@router.get("/api/rebuild/status")
async def api_rebuild_status(offset: int = 0):
    """Poll endpoint for rebuild progress."""
    loop = asyncio.get_event_loop()
    status = await loop.run_in_executor(None, _srv._read_rebuild_status)
    new_log, new_offset = await loop.run_in_executor(None, _srv._read_rebuild_log, offset)
    running = status == "RUNNING"
    result = "pending" if running else status.lower()

    if result == "success":
        with _srv._pending_service_starts_lock:
            units_to_start = set(_srv._pending_service_starts)
            _srv._pending_service_starts.clear()
        for unit in units_to_start:
            try:
                proc = await asyncio.create_subprocess_exec(
                    "systemctl", "start", unit,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                await proc.wait()
            except Exception:
                pass

    return {
        "running": running,
        "result": result,
        "log": new_log,
        "offset": new_offset,
    }
