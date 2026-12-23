"""Restricted Tech Support session & wallet-ACL router for The Sovran Hub."""

from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ..security_helpers import _validate_ssh_pubkey

router = APIRouter()

_srv: Any = None
WALLET_UNLOCK_DURATION_DEFAULT = 3600  # 1 hour
WALLET_UNLOCK_FILE = "/var/lib/sovran/support-wallet-unlock.json"


def bind(server_module: Any) -> APIRouter:
    """Bind the router to the owning server module and return the router."""
    global _srv
    _srv = server_module
    return router


def _require_support_role() -> None:
    _srv._require_support_role()


@router.get("/api/support/status")
async def api_support_status():
    """Check if tech support SSH access is currently enabled."""
    _require_support_role()
    loop = asyncio.get_event_loop()
    active = await loop.run_in_executor(None, _srv._is_support_active)
    sshd_enabled = await loop.run_in_executor(None, _srv._is_sshd_feature_enabled)
    session = await loop.run_in_executor(None, _srv._get_support_session_info)
    unlock_info = await loop.run_in_executor(None, _srv._get_wallet_unlock_info)
    wallet_unlocked = bool(unlock_info)
    return {
        "active": active,
        "sshd_enabled": sshd_enabled,
        "enabled_at": session.get("enabled_at"),
        "enabled_at_human": session.get("enabled_at_human"),
        "wallet_protected": session.get("wallet_protected", False),
        "acl_applied": session.get("acl_applied", False),
        "protected_paths": session.get("protected_paths", []),
        "wallet_unlocked": wallet_unlocked,
        "wallet_unlocked_until": unlock_info.get("expires_at") if wallet_unlocked else None,
        "wallet_unlocked_until_human": unlock_info.get("expires_at_human") if wallet_unlocked else None,
    }


class SupportEnableRequest(BaseModel):
    ssh_public_key: str


@router.post("/api/support/enable")
async def api_support_enable(req: SupportEnableRequest):
    """Install a per-session SSH public key for the restricted support account."""
    _require_support_role()
    try:
        validated_key = _validate_ssh_pubkey(req.ssh_public_key)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid SSH public key: {exc}")

    loop = asyncio.get_event_loop()
    sshd_on = await loop.run_in_executor(None, _srv._is_sshd_feature_enabled)
    if not sshd_on:
        raise HTTPException(
            status_code=400,
            detail="SSH must be enabled first. Please enable SSH Remote Access, then try again.",
        )

    ok = await loop.run_in_executor(None, _srv._enable_support, validated_key)
    if not ok:
        raise HTTPException(status_code=500, detail="Failed to enable support access")
    return {"ok": True, "message": "Support access enabled"}


@router.post("/api/support/disable")
async def api_support_disable():
    """Remove the Sovran support SSH key and end the session."""
    _require_support_role()
    loop = asyncio.get_event_loop()
    ok = await loop.run_in_executor(None, _srv._disable_support)
    if not ok:
        raise HTTPException(status_code=500, detail="Failed to disable support access")

    verified = await loop.run_in_executor(None, _srv._verify_support_removed)
    message = (
        "Support access removed and verified" if verified
        else "Support access removal was requested but could not be verified"
    )
    return {"ok": True, "verified": verified, "message": message}


class WalletUnlockRequest(BaseModel):
    duration: int = WALLET_UNLOCK_DURATION_DEFAULT


@router.post("/api/support/wallet-unlock")
async def api_support_wallet_unlock(req: WalletUnlockRequest):
    """Grant the support user time-limited access to wallet directories."""
    _require_support_role()

    loop = asyncio.get_event_loop()
    active = await loop.run_in_executor(None, _srv._is_support_active)
    if not active:
        raise HTTPException(status_code=400, detail="No active support session")

    duration = max(300, min(req.duration, 14400))  # clamp: 5 min – 4 hours
    expires_at = time.time() + duration
    expires_human = time.strftime("%Y-%m-%d %H:%M:%S %Z", time.localtime(expires_at))

    await loop.run_in_executor(None, _srv._revoke_wallet_acls)

    unlock_info = {
        "unlocked_at": time.time(),
        "expires_at": expires_at,
        "expires_at_human": expires_human,
        "duration": duration,
    }
    os.makedirs(os.path.dirname(WALLET_UNLOCK_FILE), exist_ok=True)
    with open(WALLET_UNLOCK_FILE, "w") as f:
        json.dump(unlock_info, f)

    _srv._log_support_audit(
        "WALLET_UNLOCKED",
        f"duration={duration}s expires={expires_human}",
    )
    return {
        "ok": True,
        "expires_at": expires_at,
        "expires_at_human": expires_human,
        "message": f"Wallet access granted for {duration // 60} minutes",
    }


@router.post("/api/support/wallet-lock")
async def api_support_wallet_lock():
    """Revoke wallet access and re-apply ACL protections."""
    _require_support_role()
    loop = asyncio.get_event_loop()

    try:
        os.remove(WALLET_UNLOCK_FILE)
    except FileNotFoundError:
        pass

    await loop.run_in_executor(None, _srv._apply_wallet_acls)
    _srv._log_support_audit("WALLET_LOCKED", "user-initiated")
    return {"ok": True, "message": "Wallet access revoked"}


@router.get("/api/support/audit-log")
async def api_support_audit_log(limit: int = 100):
    """Return the last N lines of the support audit log."""
    _require_support_role()
    limit = max(1, min(limit, 500))
    loop = asyncio.get_event_loop()
    lines = await loop.run_in_executor(None, _srv._get_support_audit_log, limit)
    return {"entries": lines}
