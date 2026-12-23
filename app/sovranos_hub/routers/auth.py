"""Authentication, session login/logout, and HTML page router for The Sovran Hub."""

from __future__ import annotations

import asyncio
import os
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.requests import Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel

router = APIRouter()

_srv: Any = None
SESSION_COOKIE_NAME = "hub_session"
MANUAL_LOGOUT_COOKIE_NAME = "hub_manual_logout"  # Set before v1.2.2; only cleared now
SESSION_MAX_AGE = 86400


def bind(server_module: Any) -> APIRouter:
    """Bind the router to the owning server module and return the router."""
    global _srv
    _srv = server_module
    return router


class LoginRequest(BaseModel):
    password: str


def _destroy_session(token: str) -> None:
    _srv._destroy_session(token)


def _is_this_computer(request: Request) -> bool:
    return bool(request.client) and request.client.host in ("127.0.0.1", "::1")


def _set_desktop_signed_out(signed_out: bool) -> None:
    """Remember whether the desktop icon must ask for the password."""
    path = _srv.DESKTOP_SIGNED_OUT_FILE
    try:
        if signed_out:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w"):
                pass
        else:
            os.remove(path)
    except FileNotFoundError:
        pass
    except OSError as exc:
        _srv.logger.warning("Could not save the desktop sign-out state: %s", exc)


@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    return _srv.templates.TemplateResponse(
        request=request,
        name="login.html",
        context={
            "asset_version": _srv.ASSET_VERSION,
        },
    )


@router.get("/auto-login")
async def auto_login_redirect(request: Request):
    """Localhost-only auto-login: create a session, set the cookie, and redirect to /.

    Only direct top-level local launches from loopback (127.0.0.1 / ::1) with a
    loopback Host header and no cross-site fetch/origin/referer metadata are
    accepted, blocking LAN clients, DNS rebinding, and drive-by browser links.

    After a sign-out on this computer the password is needed once. The desktop
    never locks itself, so the icon must not undo a sign-out.
    """
    client_ip = request.client.host if request.client else None
    if not _is_this_computer(request) or not _srv.check_auto_login_request(
        client_ip=client_ip,
        host_header=request.headers.get("host"),
        sec_fetch_site=request.headers.get("sec-fetch-site"),
        sec_fetch_mode=request.headers.get("sec-fetch-mode"),
        origin_header=request.headers.get("origin"),
        referer_header=request.headers.get("referer"),
    ):
        raise HTTPException(status_code=403, detail="Forbidden")
    if os.path.exists(_srv.DESKTOP_SIGNED_OUT_FILE):
        return RedirectResponse(url="/login", status_code=303)
    token = _srv._create_session()
    response = RedirectResponse(url="/", status_code=303)
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=SESSION_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=False,  # LAN-only appliance; no TLS on the Hub port
    )
    response.delete_cookie(key=MANUAL_LOGOUT_COOKIE_NAME)
    return response


@router.post("/api/login")
async def api_login(req: LoginRequest, request: Request):
    """Validate the Hub password and issue a session cookie."""
    client_ip = request.client.host if request.client else "unknown"
    loop = asyncio.get_event_loop()

    if _srv._is_locked_out(client_ip):
        remaining = int(_srv._login_throttle.remaining_lockout(client_ip) // 60) + 1
        raise HTTPException(
            status_code=429,
            detail=f"Too many failed attempts. Try again in about {remaining} minute(s).",
        )

    ok = await loop.run_in_executor(None, _srv._check_password, req.password)
    if not ok:
        await loop.run_in_executor(None, _srv._record_failure, client_ip)
        raise HTTPException(status_code=401, detail="Incorrect password")

    _srv._login_throttle.clear(client_ip)
    if _is_this_computer(request):
        _set_desktop_signed_out(False)
    token = _srv._create_session()
    response = JSONResponse({"ok": True})
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=SESSION_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=False,  # LAN-only appliance; no TLS on the Hub port
    )
    response.delete_cookie(key=MANUAL_LOGOUT_COOKIE_NAME)
    return response


@router.post("/api/logout")
async def api_logout(request: Request):
    """Destroy the session. On this computer, also stop the automatic sign-in."""
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if token:
        _destroy_session(token)
    if _is_this_computer(request):
        _set_desktop_signed_out(True)
    response = JSONResponse({"ok": True})
    response.delete_cookie(key=SESSION_COOKIE_NAME)
    response.delete_cookie(key=MANUAL_LOGOUT_COOKIE_NAME)
    return response


def _get_sovran_version(fallback: bool = True) -> str | None:
    """Read the OS version to display in the Hub header."""
    try:
        version = _srv.load_config().get("sovran_version")
        if version and str(version).strip().lower() != "dev":
            return str(version).strip().lstrip("vV")
    except Exception:
        pass

    pkg_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for candidate in (
        "/etc/nixos/VERSION",
        os.path.join(pkg_dir, "VERSION"),
        "VERSION",
    ):
        try:
            with open(candidate, "r") as f:
                version = f.read().strip().lstrip("vV")
                if version and version.lower() != "dev":
                    return version
        except (FileNotFoundError, OSError):
            continue

    return "1.0.0" if fallback else None


@router.get("/", response_class=HTMLResponse)
async def index(request: Request):
    sovran_version = _get_sovran_version()
    return _srv.templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "asset_version": _srv.ASSET_VERSION,
            "sovran_version": sovran_version,
        },
    )


@router.get("/onboarding", response_class=HTMLResponse)
async def onboarding(request: Request):
    # Talks to the privilege helper: keep it off the event loop.
    await asyncio.get_running_loop().run_in_executor(
        None, _srv._ensure_onboarding_reopened_for_migration
    )
    return _srv.templates.TemplateResponse(
        request=request,
        name="onboarding.html",
        context={
            "asset_version": _srv.ASSET_VERSION,
            "onboarding_js_hash": _srv._ONBOARDING_JS_HASH,
        },
    )
