"""Onboarding, password-migration, auto-launch, config & role-upgrade router."""

from __future__ import annotations

import asyncio
import os
import subprocess
from typing import Callable

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import system_password as sp
from ..config import load_config

ROLE_STATE_NIX = """\
# THIS FILE IS AUTO-GENERATED. DO NOT EDIT.
{ config, lib, ... }:
{
  sovran_systemsOS.roles.server_plus_desktop = lib.mkDefault true;
  sovran_systemsOS.roles.desktop = lib.mkDefault false;
  sovran_systemsOS.roles.node = lib.mkDefault false;
}
"""


class AutolaunchToggleRequest(BaseModel):
    enabled: bool


def create_router(
    *,
    onboarding_flag: str,
    autolaunch_disable_flag: str,
    rebuild_log: str,
    rebuild_unit: str,
    reboot_unit: str,
    role_categories: dict,
    role_labels: dict,
    category_order: list,
    ensure_onboarding_reopened_for_migration: Callable[[], None],
) -> APIRouter:
    """Create the Onboarding, Autolaunch, Config & Role-upgrade APIRouter."""
    router = APIRouter()

    @router.get("/api/onboarding/status")
    async def api_onboarding_status():
        # Talks to the privilege helper: keep it off the event loop.
        await asyncio.get_running_loop().run_in_executor(
            None, ensure_onboarding_reopened_for_migration
        )
        complete = os.path.exists(onboarding_flag)
        return {"complete": complete}

    @router.post("/api/onboarding/complete")
    async def api_onboarding_complete():
        os.makedirs(os.path.dirname(onboarding_flag), exist_ok=True)
        try:
            with open(onboarding_flag, "w") as f:
                f.write("")
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"Could not write flag file: {exc}")

        from .. import priv_helper

        try:
            priv_helper.truncate_log_or_direct("rebuild", rebuild_log)
        except OSError:
            pass

        await priv_helper.trigger_unit_async(rebuild_unit, reset_failed=True)

        return {"ok": True}

    @router.get("/api/migration/password-status")
    async def api_migration_password_status():
        """Return whether a migration-generated password is awaiting acknowledgement."""
        from .. import priv_helper

        client = priv_helper.get_client()
        if client is not None:
            res = await asyncio.get_event_loop().run_in_executor(
                None, lambda: client.password_migration("status")
            )
            pw = res.get("password")
            return {"pending": True, "password": pw} if pw else {"pending": False}
        pw = sp.migration_pending()
        return {"pending": True, "password": pw} if pw else {"pending": False}

    @router.post("/api/migration/password-acknowledge")
    async def api_migration_password_acknowledge():
        """Acknowledge the migration password: apply it to /etc/shadow and the display copy."""
        from .. import priv_helper

        client = priv_helper.get_client()
        try:
            if client is not None:
                res = await asyncio.get_event_loop().run_in_executor(
                    None, lambda: client.password_migration("acknowledge")
                )
                ok = bool(res.get("acknowledged"))
            else:
                ok = await asyncio.get_event_loop().run_in_executor(None, sp.acknowledge_migration)
        except subprocess.CalledProcessError as exc:
            raise HTTPException(status_code=500, detail=(exc.stderr or "chpasswd failed").strip())
        except priv_helper.PrivHelperError as exc:
            raise HTTPException(status_code=500, detail=str(exc))
        if not ok:
            raise HTTPException(status_code=404, detail="No migration password pending.")
        return {"ok": True}

    @router.get("/api/autolaunch/status")
    async def api_autolaunch_status():
        """Check if Hub auto-launch on login is enabled."""
        disabled = os.path.exists(autolaunch_disable_flag)
        return {"enabled": not disabled}

    @router.post("/api/autolaunch/toggle")
    async def api_autolaunch_toggle(req: AutolaunchToggleRequest):
        """Enable or disable Hub auto-launch on login."""
        if req.enabled:
            try:
                os.remove(autolaunch_disable_flag)
            except FileNotFoundError:
                pass
        else:
            os.makedirs(os.path.dirname(autolaunch_disable_flag), exist_ok=True)
            try:
                with open(autolaunch_disable_flag, "w") as f:
                    f.write("")
            except OSError as exc:
                raise HTTPException(status_code=500, detail=f"Could not write flag file: {exc}")
        return {"ok": True, "enabled": req.enabled}

    @router.get("/api/config")
    async def api_config():
        cfg = load_config()
        role = cfg.get("role", "server_plus_desktop")
        allowed_cats = role_categories.get(role)
        cats = category_order if allowed_cats is None else [
            c for c in category_order if c[0] in allowed_cats
        ]
        return {
            "role": role,
            "role_label": role_labels.get(role, role),
            "category_order": cats,
            "feature_manager": True,
        }

    @router.post("/api/role/upgrade-to-server")
    async def api_upgrade_to_server():
        """Upgrade from Node role to Server+Desktop role."""
        cfg = load_config()
        if cfg.get("role", "server_plus_desktop") != "node":
            raise HTTPException(status_code=400, detail="Upgrade is only available for the Node role.")

        from .. import priv_helper

        client = priv_helper.get_client()
        try:
            if client is not None:
                await asyncio.get_event_loop().run_in_executor(None, client.write_role_state)
            else:
                with open("/etc/nixos/role-state.nix", "w") as f:
                    f.write(ROLE_STATE_NIX)
        except (OSError, priv_helper.PrivHelperError) as exc:
            raise HTTPException(status_code=500, detail=f"Failed to write role-state.nix: {exc}")

        try:
            os.remove(onboarding_flag)
        except FileNotFoundError:
            pass

        try:
            await priv_helper.trigger_unit_async(
                reboot_unit,
                systemctl_bin="/run/current-system/sw/bin/systemctl",
            )
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Failed to initiate reboot: {exc}")

        return {"ok": True, "status": "rebooting_to_onboarding"}

    return router
