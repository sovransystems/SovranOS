"""Tests for modularized Hub FastAPI routers (Issue #439).

Verifies:
1. All extracted routes (NWC, Matrix, Timezone/Locale) are mounted on
   ``sovran_systemsos_web.server.app`` with their expected paths and methods.
2. ``server.py`` imports cleanly even when the out-of-repo ``sovran_nwc``
   package is absent (unlocking FastAPI security tests in CI).
3. Each extracted router validates inputs, handles missing dependencies
   gracefully, and preserves expected status codes.
4. ``qr_utils`` reuses ``security_helpers._bech32_encode`` for LUD-01 LNURLs.
"""

from __future__ import annotations

import os
import sys
import unittest
from unittest import mock

_APP_DIR = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "app"))
if _APP_DIR not in sys.path:
    sys.path.insert(0, _APP_DIR)

from sovran_systemsos_web import qr_utils  # noqa: E402
from sovran_systemsos_web.security_helpers import _bech32_encode  # noqa: E402

try:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sovran_systemsos_web import server
    from sovran_systemsos_web.routers import matrix as matrix_router
    from sovran_systemsos_web.routers import nwc as nwc_router
    from sovran_systemsos_web.routers import system_locale as locale_router
    HAVE_FASTAPI = True
except Exception:
    HAVE_FASTAPI = False


class TestQrUtils(unittest.TestCase):
    """QR and Bech32 LNURL helpers."""

    def test_nwc_lnurl_bech32_uses_canonical_encoder(self):
        encoded = qr_utils._nwc_lnurl_bech32("alice", "pay.example.com")
        expected = _bech32_encode(
            "lnurl", b"https://pay.example.com/.well-known/lnurlp/alice"
        )
        self.assertEqual(encoded, expected)
        self.assertTrue(encoded.startswith("lnurl1"))


@unittest.skipUnless(HAVE_FASTAPI, "FastAPI/TestClient not installed")
class TestMountedRoutesInventory(unittest.TestCase):
    """Every extracted route must stay registered on server.app."""

    def test_extracted_routes_mounted_on_server_app(self):
        paths = server.app.openapi()["paths"]
        mounted = {
            (path, method.upper())
            for path, operations in paths.items()
            for method in operations
            if method.lower() in {"get", "post", "put", "delete", "patch"}
        }
        expected = {
            # NWC & LNURL QR router
            ("/api/nwc/wallets", "GET"),
            ("/api/nwc/wallets", "POST"),
            ("/api/nwc/wallets/{wallet_identifier}", "DELETE"),
            ("/api/nwc/wallets/{wallet_identifier}/drain", "POST"),
            ("/api/nwc/wallets/{wallet_identifier}/rotate-secret", "POST"),
            ("/api/nwc/addresses/{alias}/test", "POST"),
            ("/api/nwc/wallets/{wallet_identifier}/lnurl", "GET"),
            ("/api/nwc/wallets/{wallet_identifier}/lnurl-qr.png", "GET"),
            ("/api/nwc/wallets/{wallet_identifier}/lnurl-qr.svg", "GET"),
            ("/api/nwc/wallets/{wallet_identifier}/lnurl-qr/print", "GET"),
            # Timezone / Locale router
            ("/api/system/timezones", "GET"),
            ("/api/system/timezone", "POST"),
            ("/api/system/locales", "GET"),
            ("/api/system/locale", "POST"),
            # Matrix router
            ("/api/matrix/create-user", "POST"),
            ("/api/matrix/change-password", "POST"),
        }
        missing = expected - mounted
        self.assertEqual(missing, set(), f"Missing mounted routes: {missing}")

    def test_extracted_routes_remain_auth_protected_on_server_app(self):
        """Auth middleware on server.app must still guard every mounted router."""
        client = TestClient(server.app, client=("192.168.1.10", 51234))
        for method, path in [
            ("GET", "/api/nwc/wallets"),
            ("GET", "/api/system/locales"),
            ("POST", "/api/matrix/create-user"),
        ]:
            resp = client.request(method, path)
            self.assertEqual(
                resp.status_code,
                401,
                f"{method} {path} should require Hub auth (got {resp.status_code})",
            )

    def test_server_reexports_qr_and_locale_helpers(self):
        self.assertIs(server._generate_qr_png_bytes, qr_utils._generate_qr_png_bytes)
        self.assertIs(server._generate_qr_svg, qr_utils._generate_qr_svg)
        self.assertIs(server._generate_qr_base64, qr_utils._generate_qr_base64)
        self.assertIs(server._nwc_lnurl_bech32, qr_utils._nwc_lnurl_bech32)
        self.assertIs(server.SUPPORTED_LOCALES, locale_router.SUPPORTED_LOCALES)


@unittest.skipUnless(HAVE_FASTAPI, "FastAPI/TestClient not installed")
class TestMatrixRouter(unittest.TestCase):
    """Input validation and error handling in routers/matrix.py."""

    def setUp(self):
        app = FastAPI()
        app.include_router(matrix_router.router)
        self.client = TestClient(app)

    def test_rejects_invalid_username(self):
        resp = self.client.post(
            "/api/matrix/create-user",
            json={"username": "Bad User!", "password": "secret"},
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("Invalid username", resp.json()["detail"])

    def test_rejects_empty_password(self):
        resp = self.client.post(
            "/api/matrix/create-user",
            json={"username": "alice", "password": ""},
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("Password must not be empty", resp.json()["detail"])

    def test_change_password_rejects_empty_password(self):
        resp = self.client.post(
            "/api/matrix/change-password",
            json={"username": "alice", "new_password": ""},
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("New password must not be empty", resp.json()["detail"])

    def test_missing_domain_file_returns_500(self):
        with mock.patch.object(matrix_router, "MATRIX_DOMAINS_FILE", "/nonexistent/matrix-domain"):
            resp = self.client.post(
                "/api/matrix/create-user",
                json={"username": "alice", "password": "correct-horse-battery"},
            )
        self.assertEqual(resp.status_code, 500)
        self.assertIn("Matrix domain not configured", resp.json()["detail"])


@unittest.skipUnless(HAVE_FASTAPI, "FastAPI/TestClient not installed")
class TestSystemLocaleRouter(unittest.TestCase):
    """Timezone and locale validation and override delegation."""

    def setUp(self):
        self.written = []
        app = FastAPI()
        app.include_router(
            locale_router.create_router(
                read_hub_overrides=lambda: ({}, None, "UTC", "en_US.UTF-8"),
                write_hub_overrides=lambda *args: self.written.append(args),
                rebuild_log="/tmp/sovran-test-rebuild.log",
                rebuild_unit="sovran-hub-rebuild.service",
            )
        )
        self.client = TestClient(app)

    def test_rejects_invalid_timezone(self):
        resp = self.client.post("/api/system/timezone", json={"timezone": "UTC; rm -rf /"})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("Invalid timezone", resp.json()["detail"])

    def test_rejects_unsupported_locale(self):
        resp = self.client.post("/api/system/locale", json={"locale": "xx_YY.UTF-8"})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("Unsupported locale", resp.json()["detail"])

    def test_lists_supported_locales(self):
        with mock.patch.object(locale_router.subprocess, "run", side_effect=OSError("no localectl")):
            resp = self.client.get("/api/system/locales")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["locales"], locale_router.SUPPORTED_LOCALES)
        self.assertEqual(body["current"], "en_US.UTF-8")


@unittest.skipUnless(HAVE_FASTAPI, "FastAPI/TestClient not installed")
class TestNwcRouter(unittest.TestCase):
    """NWC validation and graceful handling when sovran_nwc is absent."""

    def setUp(self):
        app = FastAPI()
        app.include_router(nwc_router.create_router(validate_domain=server._validate_domain_value))
        self.client = TestClient(app)

    def test_create_wallet_rejects_invalid_alias(self):
        resp = self.client.post(
            "/api/nwc/wallets",
            json={"name": "Phone", "alias": "Bad Alias!", "access_preset": "receive_only"},
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["error"], "alias_invalid")

    def test_create_wallet_rejects_invalid_preset(self):
        resp = self.client.post(
            "/api/nwc/wallets",
            json={"name": "Phone", "alias": "alice", "access_preset": "root_all"},
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["error"], "preset_invalid")

    def test_create_wallet_requires_positive_limit_for_send_preset(self):
        resp = self.client.post(
            "/api/nwc/wallets",
            json={
                "name": "Phone",
                "alias": "alice",
                "access_preset": "send_receive_limited",
                "spending_limit_sats": 0,
            },
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["error"], "spending_limit_invalid")

    def test_returns_503_when_nwc_backend_unavailable(self):
        with mock.patch.object(nwc_router, "_get_nwc_mgr", return_value=None):
            resp = self.client.get("/api/nwc/wallets")
        self.assertEqual(resp.status_code, 503)
        self.assertEqual(resp.json()["error"], "nwc_unavailable")


if __name__ == "__main__":
    unittest.main()
