"""System updates & guarded reboot router for The Sovran Hub."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException

from .. import priv_helper as _priv_helper

router = APIRouter()

_srv: Any = None

UPDATE_LOG = "/var/log/sovran-hub-update.log"
UPDATE_STATUS = "/var/log/sovran-hub-update.status"
UPDATE_UNIT = "sovran-hub-update.service"
REBUILD_UNIT = "sovran-hub-rebuild.service"
REBOOT_UNIT = "sovran-hub-reboot.service"


def bind(server_module: Any) -> APIRouter:
    """Bind the router to the owning server module and return the router."""
    global _srv
    _srv = server_module
    return router


def _recover_stale_backup_status():
    return _srv._recover_stale_backup_status()


def _read_backup_status() -> str:
    return _srv._read_backup_status()


def _is_backup_genuinely_running() -> bool:
    return _srv._is_backup_genuinely_running()


def _unit_is_running(unit_name: str) -> bool:
    return _srv._unit_is_running(unit_name)


def _read_update_status() -> str:
    return _srv._read_update_status()


def _write_update_status(status: str) -> None:
    _srv._write_update_status(status)


def check_for_updates():
    return _srv.check_for_updates()


@router.get("/api/updates/check")
async def api_updates_check():
    loop = asyncio.get_event_loop()
    status = await loop.run_in_executor(None, _read_update_status)
    if status in {"RUNNING", "REBOOT_REQUIRED", "FAILED"}:
        return {"available": True, "status": status.lower()}

    comparison = await loop.run_in_executor(None, _srv.get_update_comparison)
    status = await loop.run_in_executor(None, _read_update_status)
    if status in {"RUNNING", "REBOOT_REQUIRED", "FAILED"}:
        return {"available": True, "status": status.lower()}
    comparison["status"] = status.lower()
    return comparison


@router.post("/api/reboot")
async def api_reboot():
    loop = asyncio.get_event_loop()
    await loop.run_in_executor(None, _recover_stale_backup_status)
    if (
        await loop.run_in_executor(None, _read_backup_status) == "RUNNING"
        or await loop.run_in_executor(None, _is_backup_genuinely_running)
    ):
        raise HTTPException(
            status_code=409,
            detail="Cannot restart while a manual backup is running. Wait for the backup to finish and eject your USB drive first.",
        )
    if await loop.run_in_executor(None, _unit_is_running, UPDATE_UNIT):
        raise HTTPException(
            status_code=409,
            detail="Cannot restart while a system update is in progress.",
        )
    if await loop.run_in_executor(None, _unit_is_running, REBUILD_UNIT):
        raise HTTPException(
            status_code=409,
            detail="Cannot restart while a system rebuild is in progress.",
        )
    _ph = globals().get("_priv_helper")
    try:
        if _ph is not None and _ph.get_client() is not None:
            await _ph.trigger_unit_async(
                REBOOT_UNIT,
                systemctl_bin="/run/current-system/sw/bin/systemctl",
            )
        else:
            proc = await asyncio.create_subprocess_exec(
                "/run/current-system/sw/bin/systemctl", "start", "--no-block", REBOOT_UNIT,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await proc.wait()
    except Exception:
        raise HTTPException(status_code=500, detail="Failed to initiate reboot")
    return {"ok": True}


@router.post("/api/updates/run")
async def api_updates_run():
    """Kick off the detached update systemd unit."""
    loop = asyncio.get_event_loop()

    status = await loop.run_in_executor(None, _read_update_status)
    if status == "REBOOT_REQUIRED":
        return {"ok": True, "status": "reboot_required"}
    if status == "RUNNING":
        if await loop.run_in_executor(None, _unit_is_running, UPDATE_UNIT):
            return {"ok": True, "status": "already_running"}
        _write_update_status("IDLE")
        try:
            with open(UPDATE_LOG, "w") as f:
                f.write("")
        except OSError:
            pass

    persisted_status = await loop.run_in_executor(None, _read_update_status)
    last_failed = persisted_status == "FAILED"

    available = await loop.run_in_executor(None, check_for_updates)
    if available is False and not last_failed:
        _write_update_status("IDLE")
        try:
            with open(UPDATE_LOG, "w") as f:
                f.write("")
        except OSError:
            pass
        return {"ok": True, "status": "no_updates"}

    _ph = globals().get("_priv_helper")
    _write_update_status("RUNNING")
    try:
        if _ph is not None and _ph.get_client() is not None:
            _ph.truncate_log_or_direct("update", UPDATE_LOG)
        else:
            with open(UPDATE_LOG, "w") as f:
                f.write("")
    except OSError:
        pass

    if _ph is not None and _ph.get_client() is not None:
        await _ph.trigger_unit_async(UPDATE_UNIT, reset_failed=True)
    else:
        await asyncio.create_subprocess_exec(
            "systemctl", "reset-failed", UPDATE_UNIT,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )

        proc = await asyncio.create_subprocess_exec(
            "systemctl", "start", "--no-block", UPDATE_UNIT,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await proc.wait()

    return {"ok": True, "status": "started"}


@router.get("/api/updates/status")
async def api_updates_status(offset: int = 0):
    """Poll endpoint: reads status file + log file."""
    loop = asyncio.get_event_loop()
    status = await loop.run_in_executor(None, _read_update_status)
    use_full_log = False

    if status == "RUNNING":
        corrected = await loop.run_in_executor(
            None, _srv._recover_stale_status, UPDATE_STATUS, UPDATE_LOG, UPDATE_UNIT
        )
        if corrected:
            use_full_log = True
        status = await loop.run_in_executor(None, _read_update_status)

    if _srv._update_recovery_happened:
        use_full_log = True
        _srv._update_recovery_happened = False

    effective_offset = 0 if use_full_log else offset
    new_log, new_offset = await loop.run_in_executor(None, _srv._read_log, effective_offset)

    running = (status == "RUNNING")
    result = "pending" if running else status.lower()

    return {
        "running": running,
        "result": result,
        "log": new_log,
        "offset": new_offset,
    }
