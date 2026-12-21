"""Security banner, security reset, system integrity & password-change router."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import subprocess
import tempfile
from typing import Callable

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import system_password as sp

logger = logging.getLogger(__name__)


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str
    confirm_password: str


def create_router(
    *,
    onboarding_flag: str,
    security_banner_dismissed_flag: str,
    generate_diceware_password: Callable[[], str],
) -> APIRouter:
    """Create the Security & Password management APIRouter."""
    router = APIRouter()

    @router.get("/api/security/banner-status")
    async def api_security_banner_status():
        """Return whether the first-login security banner should be shown.

        The banner is shown only when:
        1. The machine has completed onboarding (ONBOARDING_FLAG exists).
        2. The banner has not been dismissed yet (SECURITY_BANNER_DISMISSED_FLAG absent).

        Legacy machines (no ONBOARDING_FLAG) will never see the banner.
        """
        onboarded = os.path.isfile(onboarding_flag)
        dismissed = os.path.isfile(security_banner_dismissed_flag)
        return {"show": onboarded and not dismissed}

    @router.post("/api/security/banner-dismiss")
    async def api_security_banner_dismiss():
        """Mark the first-login security banner as dismissed."""
        try:
            os.makedirs(os.path.dirname(security_banner_dismissed_flag), exist_ok=True)
            open(security_banner_dismissed_flag, "w").close()
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"Could not write dismiss flag: {exc}")
        return {"ok": True}

    @router.post("/api/security/reset")
    async def api_security_reset():
        """Perform a full security reset.

        Wipes secrets, LND wallet, SSH keys, drops databases, removes app configs,
        clears Vaultwarden data, removes the onboarding-complete flag so onboarding
        re-runs.  Generates a new diceware password for the 'free' and 'root' users,
        and returns the new passwords to the caller.  Does NOT reboot — the caller
        must trigger a separate POST /api/reboot after showing the password.
        """
        new_free_password = generate_diceware_password()
        new_root_password = generate_diceware_password()

        from .. import priv_helper

        client = priv_helper.get_client()
        if client is not None:
            loop = asyncio.get_event_loop()
            res = await loop.run_in_executor(
                None, lambda: client.security_reset(new_free_password, new_root_password)
            )
            try:
                os.makedirs(os.path.dirname(security_banner_dismissed_flag), exist_ok=True)
                with open(security_banner_dismissed_flag, "w"):
                    pass
            except OSError:
                pass
            return {
                "ok": True,
                "new_password": new_free_password,
                "new_root_password": new_root_password,
                "errors": list(res.get("errors", [])),
            }

        wipe_paths = [
            "/var/lib/secrets",
            "/var/lib/sovran",
            "/root/.ssh",
            "/home/free/.ssh",
            "/var/lib/lnd",
            "/var/lib/vaultwarden",
            "/etc/nix-bitcoin-secrets",
            "/home/free/.local/share/Bisq",
            "/home/free/.bisq",
        ]

        errors: list[str] = []

        for path in wipe_paths:
            if os.path.exists(path):
                try:
                    shutil.rmtree(path, ignore_errors=True)
                except Exception as exc:
                    logger.warning("Failed to wipe path %s: %s", path, exc)
                    errors.append("wipe_path_failed")

        # Drop PostgreSQL databases (matrix-synapse, nextcloud, etc.)
        try:
            result = subprocess.run(
                [
                    "sudo", "-u", "postgres", "psql", "-c",
                    "SELECT datname FROM pg_database WHERE datistemplate = false AND datname NOT IN ('postgres')",
                ],
                capture_output=True, text=True, timeout=30,
            )
            if result.returncode == 0:
                for line in result.stdout.splitlines():
                    dbname = line.strip()
                    if dbname and not dbname.startswith("-") and dbname != "datname":
                        subprocess.run(
                            ["sudo", "-u", "postgres", "dropdb", "--if-exists", dbname],
                            capture_output=True, text=True, timeout=30,
                        )
        except Exception as exc:
            logger.warning("Postgres wipe failed: %s", exc)
            errors.append("postgres_wipe_failed")

        # Drop MariaDB databases
        try:
            result = subprocess.run(
                ["mysql", "-u", "root", "-e", "SHOW DATABASES"],
                capture_output=True, text=True, timeout=30,
            )
            if result.returncode == 0:
                skip = {"Database", "information_schema", "performance_schema", "mysql", "sys"}
                for line in result.stdout.splitlines():
                    dbname = line.strip()
                    if dbname and dbname not in skip:
                        subprocess.run(
                            ["mysql", "-u", "root", "-e", f"DROP DATABASE IF EXISTS `{dbname}`"],
                            capture_output=True, text=True, timeout=30,
                        )
        except Exception as exc:
            logger.warning("MariaDB wipe failed: %s", exc)
            errors.append("mariadb_wipe_failed")

        for setter, pw, tag in (
            (sp.set_free_password, new_free_password, "free"),
            (sp.set_root_password, new_root_password, "root"),
        ):
            try:
                setter(pw)
            except Exception as exc:
                logger.warning("security reset: set %s password failed: %s", tag, exc)
                errors.append(f"set_{tag}_password_failed")

        try:
            os.makedirs(os.path.dirname(security_banner_dismissed_flag), exist_ok=True)
            with open(security_banner_dismissed_flag, "w"):
                pass
        except OSError:
            pass  # Non-fatal

        return {
            "ok": True,
            "new_password": new_free_password,
            "new_root_password": new_root_password,
            "errors": errors,
        }

    @router.post("/api/security/verify-integrity")
    async def api_security_verify_integrity():
        """Verify system integrity using NixOS reproducibility features.

        Reads /etc/nixos/flake.lock for the current commit hash, runs
        `nix store verify --all` to check binary integrity, and compares the
        current running system to what the flake says it should be.
        """
        from .. import priv_helper

        client = priv_helper.get_client()
        if client is not None:
            loop = asyncio.get_event_loop()
            return await loop.run_in_executor(None, client.verify_integrity)

        # ── 1. Read flake commit ──────────────────────────────────────
        flake_commit = ""
        repo_url = ""
        try:
            with open("/etc/nixos/flake.lock", "r") as f:
                lock_data = json.load(f)
            nodes = lock_data.get("nodes", {})
            root_inputs = nodes.get("root", {}).get("inputs", {})
            for input_name in root_inputs.values():
                node_name = (
                    input_name
                    if isinstance(input_name, str)
                    else (input_name[0] if input_name else "")
                )
                node = nodes.get(node_name, {})
                locked = node.get("locked", {})
                if locked.get("rev"):
                    flake_commit = locked["rev"]
                    owner = locked.get("owner", "")
                    repo = locked.get("repo", "")
                    if owner and repo:
                        repo_url = f"https://github.com/{owner}/{repo}/commit/{flake_commit}"
                    break
        except Exception:
            pass

        # ── 2. Verify Nix store ───────────────────────────────────────
        store_verified = False
        store_errors: list[str] = []
        try:
            result = subprocess.run(
                ["/run/current-system/sw/bin/nix", "store", "verify", "--all", "--no-trust"],
                capture_output=True, text=True, timeout=300,
            )
            combined = (result.stdout + result.stderr).strip()
            if result.returncode == 0:
                store_verified = True
            else:
                store_errors = [line for line in combined.splitlines() if line.strip()]
        except subprocess.TimeoutExpired:
            store_errors = ["Verification timed out after 5 minutes."]
        except Exception as exc:
            logger.warning("Nix store verification failed: %s", exc)
            store_errors = ["Verification failed unexpectedly."]

        # ── 3. Compare running system to flake build ──────────────────
        system_matches = False
        current_system_path = ""
        expected_system_path = ""
        try:
            current_system_path = os.path.realpath("/run/current-system")
            tmpdir = tempfile.mkdtemp(prefix="sovran-verify-")
            try:
                result_link = os.path.join(tmpdir, "result")
                result = subprocess.run(
                    [
                        "/run/current-system/sw/bin/nix", "build",
                        "/etc/nixos#nixosConfigurations.nixos.config.system.build.toplevel",
                        "--out-link", result_link,
                    ],
                    capture_output=True, text=True, timeout=600,
                    cwd=tmpdir,
                )
                if result.returncode == 0:
                    if os.path.islink(result_link):
                        expected_system_path = os.path.realpath(result_link)
                        system_matches = (current_system_path == expected_system_path)
                    else:
                        expected_system_path = "Build succeeded but no result symlink found"
                else:
                    logger.warning(
                        "System verification build failed: %s",
                        (result.stderr or result.stdout).strip()[:500],
                    )
                    expected_system_path = "Build failed"
            finally:
                shutil.rmtree(tmpdir, ignore_errors=True)
        except subprocess.TimeoutExpired:
            expected_system_path = "Build timed out"
        except Exception as exc:
            logger.warning("System verification failed: %s", exc)
            expected_system_path = "Verification failed"

        return {
            "flake_commit": flake_commit,
            "repo_url": repo_url,
            "store_verified": store_verified,
            "store_errors": store_errors,
            "system_matches": system_matches,
            "current_system_path": current_system_path,
            "expected_system_path": expected_system_path,
        }

    @router.post("/api/change-password")
    async def api_change_password(req: ChangePasswordRequest):
        """Change the system 'free' user password (also the Hub login password).

        Updates /etc/shadow via system_password.set_free_password, which also keeps
        the /var/lib/secrets/free-password display copy in sync.
        """
        from .. import priv_helper

        client = priv_helper.get_client()
        loop = asyncio.get_event_loop()
        if client is not None:
            pw_ok = await loop.run_in_executor(
                None, lambda: client.verify_system_password(req.current_password)
            )
        else:
            pw_ok = sp.verify_system_password(req.current_password)
        if not pw_ok:
            raise HTTPException(status_code=403, detail="Current password is incorrect.")
        if not req.new_password:
            raise HTTPException(status_code=400, detail="New password must not be empty.")
        if req.new_password != req.confirm_password:
            raise HTTPException(status_code=400, detail="Passwords do not match.")
        if len(req.new_password) < 8:
            raise HTTPException(status_code=400, detail="Password must be at least 8 characters long.")
        try:
            if client is not None:
                await loop.run_in_executor(None, client.set_system_password, req.new_password)
            else:
                await loop.run_in_executor(None, sp.set_free_password, req.new_password)
        except subprocess.CalledProcessError as exc:
            raise HTTPException(status_code=500, detail=(exc.stderr or "chpasswd failed").strip())
        except priv_helper.PrivHelperError as exc:
            raise HTTPException(status_code=500, detail=str(exc))
        return {"ok": True}

    return router
