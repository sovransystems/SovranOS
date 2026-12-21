"""Matrix Synapse user-management router for The Sovran Hub."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

logger = logging.getLogger(__name__)

MATRIX_HUB_ADMIN_FILE = "/var/lib/secrets/matrix-hub-admin"
MATRIX_DOMAINS_FILE = "/var/lib/domains/matrix"

_SAFE_USERNAME_RE = re.compile(r'^[a-z0-9._\-]+$')

router = APIRouter()


def _validate_matrix_username(username: str) -> bool:
    """Return True if username is a valid Matrix localpart."""
    return bool(username) and len(username) <= 255 and bool(_SAFE_USERNAME_RE.match(username))


def _parse_matrix_hub_admin_creds() -> tuple[str, str]:
    """Read the private Matrix service-admin credentials used by the Hub.

    These credentials are provisioned independently from the visible bootstrap
    admin, so user management also works on systems where that account existed
    before Sovran and its password is unavailable.
    """
    from .. import priv_helper

    client = priv_helper.get_client()
    if client is not None and MATRIX_HUB_ADMIN_FILE in priv_helper.ALLOWED_SECRET_PATHS:
        raw = client.read_secret(MATRIX_HUB_ADMIN_FILE)
        if raw is None:
            raise FileNotFoundError(MATRIX_HUB_ADMIN_FILE)
        lines = raw.splitlines()
    else:
        with open(MATRIX_HUB_ADMIN_FILE, "r") as f:
            lines = f.readlines()

    values = dict(
        line.strip().split("=", 1)
        for line in lines
        if "=" in line
    )

    username = values.get("username", "")
    password = values.get("password", "")
    if not _validate_matrix_username(username) or not password:
        raise ValueError("Matrix Hub service credentials are invalid.")
    return username, password


class MatrixAdminAPIError(Exception):
    """An HTTP error returned by Synapse's local Admin API."""

    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


def _matrix_error_detail(exc: urllib.error.HTTPError) -> str:
    """Extract Synapse's non-sensitive error description from an HTTP error."""
    body = exc.read().decode(errors="replace")
    try:
        return str(json.loads(body).get("error", body))
    except (ValueError, TypeError):
        return body or f"Synapse returned HTTP {exc.code}"


def _matrix_get_admin_token(admin_user: str, admin_pass: str) -> str:
    """Log in to the local Synapse instance and return an access token."""
    url = "http://[::1]:8008/_matrix/client/v3/login"
    payload = json.dumps({
        "type": "m.login.password",
        "identifier": {"type": "m.id.user", "user": admin_user},
        "password": admin_pass,
    }).encode()
    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            body = json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        raise MatrixAdminAPIError(exc.code, _matrix_error_detail(exc)) from exc
    token: str = body.get("access_token", "")
    if not token:
        raise ValueError("No access_token in Synapse login response")
    return token


def _matrix_update_user(
    domain: str, admin_user: str, admin_pass: str, username: str, payload: dict
) -> None:
    """Update a Matrix user through Synapse without blocking the web event loop."""
    token = _matrix_get_admin_token(admin_user, admin_pass)
    target_user_id = f"@{username}:{domain}"
    url = (
        "http://[::1]:8008/_synapse/admin/v2/users/"
        f"{urllib.parse.quote(target_user_id, safe='@:')}"
    )
    api_req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        },
        method="PUT",
    )
    try:
        with urllib.request.urlopen(api_req, timeout=15) as resp:
            resp.read()
    except urllib.error.HTTPError as exc:
        raise MatrixAdminAPIError(exc.code, _matrix_error_detail(exc)) from exc


async def _matrix_update_user_async(domain: str, username: str, payload: dict) -> None:
    """Load Hub service credentials and make a local Synapse Admin API call."""
    try:
        admin_user, admin_pass = _parse_matrix_hub_admin_creds()
    except FileNotFoundError:
        raise HTTPException(
            status_code=503,
            detail="Matrix user management is still being provisioned. Try again shortly.",
        )
    except ValueError as exc:
        logger.error("Invalid Matrix Hub service credentials: %s", exc)
        raise HTTPException(status_code=500, detail="Matrix Hub service credentials are invalid.")

    loop = asyncio.get_running_loop()
    try:
        await loop.run_in_executor(
            None, _matrix_update_user, domain, admin_user, admin_pass, username, payload
        )
    except MatrixAdminAPIError as exc:
        if exc.status_code == 409:
            raise HTTPException(status_code=400, detail=exc.detail)
        if exc.status_code in (401, 403):
            logger.error("Matrix Hub service account was rejected by Synapse: HTTP %s", exc.status_code)
            raise HTTPException(status_code=502, detail="Matrix Hub service account was rejected by Synapse.")
        if 400 <= exc.status_code < 500:
            raise HTTPException(status_code=400, detail=exc.detail)
        raise HTTPException(status_code=502, detail="Synapse could not complete the request.")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        logger.warning("Matrix Synapse Admin API is unavailable: %s", exc)
        raise HTTPException(status_code=503, detail="Matrix Synapse is temporarily unavailable.")
    except Exception:
        logger.exception("Unexpected Matrix Synapse Admin API failure")
        raise HTTPException(status_code=502, detail="Matrix Synapse user-management request failed.")


class MatrixCreateUserRequest(BaseModel):
    username: str
    password: str
    admin: bool = False


@router.post("/api/matrix/create-user")
async def api_matrix_create_user(req: MatrixCreateUserRequest):
    """Create a new Matrix user via the Synapse Admin API."""
    if not _validate_matrix_username(req.username):
        raise HTTPException(
            status_code=400,
            detail="Invalid username. Use only lowercase letters, digits, '.', '_', '-'.",
        )
    if not req.password:
        raise HTTPException(status_code=400, detail="Password must not be empty.")

    try:
        with open(MATRIX_DOMAINS_FILE, "r") as f:
            domain = f.read().strip()
    except FileNotFoundError:
        raise HTTPException(status_code=500, detail="Matrix domain not configured.")

    await _matrix_update_user_async(
        domain, req.username, {"password": req.password, "admin": req.admin}
    )

    return {"ok": True, "username": req.username}


class MatrixChangePasswordRequest(BaseModel):
    username: str
    new_password: str


@router.post("/api/matrix/change-password")
async def api_matrix_change_password(req: MatrixChangePasswordRequest):
    """Change a Matrix user's password via the Synapse Admin API."""
    if not _validate_matrix_username(req.username):
        raise HTTPException(
            status_code=400,
            detail="Invalid username. Use only lowercase letters, digits, '.', '_', '-'.",
        )
    if not req.new_password:
        raise HTTPException(status_code=400, detail="New password must not be empty.")

    try:
        with open(MATRIX_DOMAINS_FILE, "r") as f:
            domain = f.read().strip()
    except FileNotFoundError:
        raise HTTPException(status_code=500, detail="Matrix domain not configured.")

    await _matrix_update_user_async(
        domain, req.username, {"password": req.new_password}
    )

    return {"ok": True, "username": req.username}
