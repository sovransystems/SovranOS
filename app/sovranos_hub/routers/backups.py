"""Manual external-drive backup & safe-eject router for The Sovran Hub."""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import time
from typing import Callable

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import backup_ops as _backup_ops

logger = logging.getLogger(__name__)


class BackupEjectRequest(BaseModel):
    target: str = ""


def create_router(
    *,
    backup_log: str,
    backup_unit: str,
    backup_script: str,
    recover_stale_backup_status: Callable[[], None],
    read_backup_status: Callable[[], str],
    write_backup_status: Callable[[str], None],
    read_backup_log: Callable[[int], tuple[str, int]],
    append_backup_log: Callable[[str], None],
    read_backup_target: Callable[[], str],
    write_backup_target: Callable[[str], None],
    is_backup_genuinely_running: Callable[[], bool],
    detect_external_drives: Callable[[], list[dict]],
    is_supported_backup_fstype: Callable[[str, str], bool],
    set_backup_launch_monotonic: Callable[[float], None],
) -> APIRouter:
    """Create the Manual Backup & Drive Eject APIRouter."""
    router = APIRouter()

    async def _monitor_backup_subprocess(proc: asyncio.subprocess.Process) -> None:
        """Drain stderr, then mark status FAILED if fallback subprocess exits unexpectedly."""
        stderr_chunks: list[bytes] = []

        async def _drain_stderr() -> None:
            if proc.stderr is not None:
                async for line in proc.stderr:
                    stderr_chunks.append(line)

        drain_task = asyncio.create_task(_drain_stderr())
        rc = await proc.wait()
        await drain_task

        if rc == 0:
            return

        loop = asyncio.get_event_loop()
        status = await loop.run_in_executor(None, read_backup_status)
        if status in {"SUCCESS", "FAILED"}:
            return

        detail = ""
        if stderr_chunks:
            stderr_text = b"".join(stderr_chunks).decode("utf-8", errors="replace").strip()
            if stderr_text:
                detail = f" — stderr: {stderr_text}"
        msg = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] ERROR: Backup subprocess exited unexpectedly (code {rc}).{detail}"
        await loop.run_in_executor(None, append_backup_log, msg)
        await loop.run_in_executor(None, write_backup_status, "FAILED")

    @router.get("/api/backup/status")
    async def api_backup_status(offset: int = 0):
        """Poll endpoint: reads backup status file + log file (healing stale RUNNING state)."""
        loop = asyncio.get_event_loop()
        await loop.run_in_executor(None, recover_stale_backup_status)
        status = await loop.run_in_executor(None, read_backup_status)
        new_log, new_offset = await loop.run_in_executor(None, read_backup_log, offset)
        target = await loop.run_in_executor(None, read_backup_target)
        running = (status == "RUNNING")
        result = "pending" if running else status.lower()
        return {
            "running": running,
            "result": result,
            "log": new_log,
            "offset": new_offset,
            "target": target,
        }

    @router.get("/api/backup/drives")
    async def api_backup_drives():
        """Return a list of detected external drives under /run/media/."""
        loop = asyncio.get_event_loop()
        drives = await loop.run_in_executor(None, detect_external_drives)
        return {"drives": drives}

    @router.post("/api/backup/run")
    async def api_backup_run(target: str = ""):
        """Start the detached backup unit (with subprocess fallback in dev/test).
        Returns immediately; progress is read via /api/backup/status.
        """
        loop = asyncio.get_event_loop()
        await loop.run_in_executor(None, recover_stale_backup_status)
        status = await loop.run_in_executor(None, read_backup_status)
        if status == "RUNNING" or await loop.run_in_executor(None, is_backup_genuinely_running):
            return {"ok": True, "status": "already_running"}

        drives = await loop.run_in_executor(None, detect_external_drives)
        if not drives:
            raise HTTPException(status_code=400, detail="No external backup drive detected.")

        drive_map = {d.get("path", ""): d for d in drives if d.get("path")}
        if target:
            if target not in drive_map:
                raise HTTPException(
                    status_code=400,
                    detail="Selected backup target is not an available external drive.",
                )
            selected = drive_map[target]
        else:
            selected = drives[0]

        selected_target = selected.get("path", "")
        selected_fstype = (selected.get("fstype") or "").lower()
        if selected_fstype and not is_supported_backup_fstype(selected_target, selected_fstype):
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Selected drive filesystem '{selected_fstype}' is not supported for manual backup. "
                    "Manual Backup requires an ext4-formatted drive."
                ),
            )

        try:
            await loop.run_in_executor(None, write_backup_target, selected_target)
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"Could not record backup target: {exc}")

        try:
            with open(backup_log, "w") as f:
                f.write("")
        except OSError:
            pass

        try:
            await loop.run_in_executor(None, write_backup_status, "RUNNING")
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"Could not set backup status: {exc}")

        set_backup_launch_monotonic(time.monotonic())

        await loop.run_in_executor(
            None,
            append_backup_log,
            f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] Starting backup process…",
        )

        from .. import priv_helper

        client = priv_helper.get_client()
        if client is not None and backup_unit in priv_helper.ALLOWED_SYSTEMD_UNITS:
            started = await loop.run_in_executor(
                None, lambda: client.systemctl_action("start", backup_unit, no_block=True)
            )
            if started:
                return {"ok": True, "status": "started", "target": selected_target}

        systemctl_bin = "/run/current-system/sw/bin/systemctl"
        if not os.path.exists(systemctl_bin):
            systemctl_bin = shutil.which("systemctl") or ""

        if systemctl_bin:
            try:
                unit_proc = await asyncio.create_subprocess_exec(
                    systemctl_bin, "start", "--no-block", backup_unit,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.PIPE,
                )
                _, unit_stderr = await unit_proc.communicate()
                if unit_proc.returncode == 0:
                    return {"ok": True, "status": "started", "target": selected_target}
                logger.warning(
                    "systemctl start %s returned %d (%s); falling back to detached subprocess",
                    backup_unit,
                    unit_proc.returncode,
                    unit_stderr.decode("utf-8", errors="replace").strip(),
                )
            except Exception as exc:
                logger.warning(
                    "Failed to invoke systemctl for %s (%s); falling back to subprocess",
                    backup_unit,
                    exc,
                )

        env = dict(os.environ)
        env["BACKUP_TARGET"] = selected_target

        bash_path = shutil.which("bash")
        if bash_path is None:
            no_bash_msg = (
                f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] ERROR: Cannot start backup:"
                " interpreter 'bash' not found on PATH."
                " Ensure pkgs.bash is in the sovran-hub-web service PATH."
            )
            await loop.run_in_executor(None, append_backup_log, no_bash_msg)
            await loop.run_in_executor(None, write_backup_status, "FAILED")
            raise HTTPException(
                status_code=500,
                detail="Backup interpreter (bash) not available. Check service PATH configuration.",
            )

        try:
            proc = await asyncio.create_subprocess_exec(
                bash_path, backup_script,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
                env=env,
                start_new_session=True,
            )
        except Exception as exc:
            await loop.run_in_executor(
                None,
                append_backup_log,
                f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] ERROR: Failed to launch backup script: {exc}",
            )
            await loop.run_in_executor(None, write_backup_status, "FAILED")
            raise HTTPException(status_code=500, detail="Failed to launch backup process.")

        asyncio.create_task(_monitor_backup_subprocess(proc))
        return {"ok": True, "status": "started", "target": selected_target}

    @router.post("/api/backup/eject")
    async def api_backup_eject(req: BackupEjectRequest | None = None, target: str = ""):
        """Flush buffers, unmount, and power off an external USB backup drive."""
        loop = asyncio.get_event_loop()
        await loop.run_in_executor(None, recover_stale_backup_status)
        status = await loop.run_in_executor(None, read_backup_status)
        if status == "RUNNING" or await loop.run_in_executor(None, is_backup_genuinely_running):
            raise HTTPException(
                status_code=409,
                detail="Cannot eject the drive while a backup is running.",
            )

        effective_target = (
            (req.target if req and req.target else target)
            or await loop.run_in_executor(None, read_backup_target)
        )
        if not effective_target:
            raise HTTPException(status_code=400, detail="No backup drive specified to eject.")

        from .. import priv_helper

        client = priv_helper.get_client()
        try:
            if client is not None:
                return await loop.run_in_executor(
                    None,
                    lambda: client.eject_backup_drive(effective_target),
                )
            return await loop.run_in_executor(
                None,
                lambda: _backup_ops.eject_external_drive(effective_target),
            )
        except _backup_ops.DriveEjectError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message)
        except priv_helper.PrivHelperError as exc:
            raise HTTPException(status_code=500, detail=str(exc))

    return router
