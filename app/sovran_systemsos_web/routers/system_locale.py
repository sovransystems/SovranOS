"""System timezone & locale configuration router for The Sovran Hub."""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
from typing import Callable

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

SUPPORTED_LOCALES = [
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
]


class TimezoneRequest(BaseModel):
    timezone: str


class LocaleRequest(BaseModel):
    locale: str


def create_router(
    *,
    read_hub_overrides: Callable[[], tuple],
    write_hub_overrides: Callable[..., None],
    rebuild_log: str,
    rebuild_unit: str,
) -> APIRouter:
    """Create the timezone/locale APIRouter wired to the Hub override helpers."""
    router = APIRouter()

    def _get_current_timezone() -> str | None:
        """Return the currently configured timezone string, or None if unset."""
        try:
            result = subprocess.run(
                ["timedatectl", "show", "--property=Timezone", "--value"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            tz = result.stdout.strip()
            if tz and tz != "n/a":
                return tz
        except Exception:
            pass
        _, _, timezone, _ = read_hub_overrides()
        return timezone

    def _get_current_locale() -> str | None:
        """Return the currently configured LANG locale, or None if unset."""
        try:
            result = subprocess.run(
                ["localectl", "status"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            for line in result.stdout.splitlines():
                if "LANG=" in line:
                    return line.split("LANG=", 1)[1].strip()
        except Exception:
            pass
        _, _, _, locale = read_hub_overrides()
        return locale

    async def _trigger_rebuild() -> None:
        try:
            open(rebuild_log, "w").close()
        except OSError:
            pass
        await asyncio.create_subprocess_exec(
            "systemctl", "reset-failed", rebuild_unit,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        proc = await asyncio.create_subprocess_exec(
            "systemctl", "start", "--no-block", rebuild_unit,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await proc.wait()

    @router.get("/api/system/timezones")
    async def api_system_timezones():
        """Return list of available timezones and the currently configured one."""
        loop = asyncio.get_event_loop()
        try:
            result = await loop.run_in_executor(
                None,
                lambda: subprocess.run(
                    ["timedatectl", "list-timezones"],
                    capture_output=True,
                    text=True,
                    timeout=15,
                ),
            )
            timezones = [tz for tz in result.stdout.splitlines() if tz.strip()]
        except Exception:
            timezones = []
            zoneinfo_dir = "/usr/share/zoneinfo"
            if os.path.isdir(zoneinfo_dir):
                for root, dirs, files in os.walk(zoneinfo_dir):
                    dirs[:] = [d for d in dirs if d not in ("posix", "right")]
                    for fname in files:
                        full = os.path.join(root, fname)
                        rel = os.path.relpath(full, zoneinfo_dir)
                        if "/" in rel:
                            timezones.append(rel)
                timezones.sort()

        current_tz = await loop.run_in_executor(None, _get_current_timezone)
        return {"timezones": timezones, "current": current_tz}

    @router.post("/api/system/timezone")
    async def api_system_set_timezone(req: TimezoneRequest):
        """Set the system timezone declaratively via custom.nix and trigger a rebuild."""
        tz = req.timezone.strip()
        if not tz:
            raise HTTPException(status_code=400, detail="Timezone must not be empty.")
        if not re.match(r'^[A-Za-z0-9/_\-+]+$', tz):
            raise HTTPException(status_code=400, detail="Invalid timezone format.")

        loop = asyncio.get_event_loop()
        features, nostr_pubkey, _, cur_locale = await loop.run_in_executor(None, read_hub_overrides)
        await loop.run_in_executor(None, write_hub_overrides, features, nostr_pubkey, tz, cur_locale)
        await _trigger_rebuild()

        return {"ok": True, "timezone": tz, "status": "rebuilding"}

    @router.get("/api/system/locales")
    async def api_system_locales():
        """Return the list of supported locales and the currently configured one."""
        loop = asyncio.get_event_loop()
        current_locale = await loop.run_in_executor(None, _get_current_locale)
        return {"locales": SUPPORTED_LOCALES, "current": current_locale}

    @router.post("/api/system/locale")
    async def api_system_set_locale(req: LocaleRequest):
        """Set the system locale declaratively via custom.nix and trigger a rebuild."""
        locale = req.locale.strip()
        if not locale:
            raise HTTPException(status_code=400, detail="Locale must not be empty.")
        if locale not in SUPPORTED_LOCALES:
            raise HTTPException(status_code=400, detail=f"Unsupported locale: {locale}")

        loop = asyncio.get_event_loop()
        features, nostr_pubkey, cur_tz, _ = await loop.run_in_executor(None, read_hub_overrides)
        await loop.run_in_executor(None, write_hub_overrides, features, nostr_pubkey, cur_tz, locale)
        await _trigger_rebuild()

        return {"ok": True, "locale": locale, "status": "rebuilding"}

    return router
