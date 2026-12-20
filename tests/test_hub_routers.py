"""Tests for modularized Hub FastAPI routers (Issue #439).

Verifies:
1. All extracted routes (NWC, Matrix, Timezone/Locale, Domains, Security,
   Onboarding, Backups, Network) are mounted on ``sovran_systemsos_web.server.app``
   with their expected paths and methods.
2. ``server.py`` imports cleanly even when the out-of-repo ``sovran_nwc``
   package is absent (unlocking FastAPI security tests in CI).
3. Auth middleware on ``server.app`` guards every extracted protected route
   with 401 while keeping ``/api/ping`` exempt.
4. Each extracted router validates inputs, handles missing dependencies
   gracefully, and preserves expected status codes.
5. ``qr_utils`` reuses ``security_helpers._bech32_encode`` for LUD-01 LNURLs.
"""

from __future__ import annotations

import os
import sys
import tempfile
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
    from sovran_systemsos_web.routers import backups as backups_router
    from sovran_systemsos_web.routers import domains as domains_router
    from sovran_systemsos_web.routers import matrix as matrix_router
    from sovran_systemsos_web.routers import network as network_router
    from sovran_systemsos_web.routers import nwc as nwc_router
    from sovran_systemsos_web.routers import onboarding as onboarding_router
    from sovran_systemsos_web.routers import security as security_router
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
            # Phase 1: NWC & LNURL QR router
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
            # Phase 1: Timezone / Locale router
            ("/api/system/timezones", "GET"),
            ("/api/system/timezone", "POST"),
            ("/api/system/locales", "GET"),
            ("/api/system/locale", "POST"),
            # Phase 1: Matrix router
            ("/api/matrix/create-user", "POST"),
            ("/api/matrix/change-password", "POST"),
            # Phase 2: Domains router
            ("/api/domains/set", "POST"),
            ("/api/domains/set-email", "POST"),
            ("/api/domains/status", "GET"),
            ("/api/domains/check", "POST"),
            # Phase 2: Security & password router
            ("/api/security/banner-status", "GET"),
            ("/api/security/banner-dismiss", "POST"),
            ("/api/security/reset", "POST"),
            ("/api/security/verify-integrity", "POST"),
            ("/api/change-password", "POST"),
            # Phase 2: Onboarding, autolaunch, config & role-upgrade router
            ("/api/onboarding/status", "GET"),
            ("/api/onboarding/complete", "POST"),
            ("/api/migration/password-status", "GET"),
            ("/api/migration/password-acknowledge", "POST"),
            ("/api/autolaunch/status", "GET"),
            ("/api/autolaunch/toggle", "POST"),
            ("/api/config", "GET"),
            ("/api/role/upgrade-to-server", "POST"),
            # Phase 2: Backups router
            ("/api/backup/status", "GET"),
            ("/api/backup/drives", "GET"),
            ("/api/backup/run", "POST"),
            ("/api/backup/eject", "POST"),
            # Phase 2: Network & ports router
            ("/api/network", "GET"),
            ("/api/ports/status", "POST"),
            ("/api/ports/health", "GET"),
            ("/api/ping", "GET"),
            # Phase 3: Auth & pages router
            ("/login", "GET"),
            ("/auto-login", "GET"),
            ("/api/login", "POST"),
            ("/api/logout", "POST"),
            ("/", "GET"),
            ("/onboarding", "GET"),
            # Phase 3: Services, credentials & Bitcoin sync router
            ("/api/bitcoin/sync", "GET"),
            ("/api/bitcoin/version", "GET"),
            ("/api/services", "GET"),
            ("/api/credentials/{unit}", "GET"),
            ("/api/service-detail/{unit}", "GET"),
            ("/api/service/{unit}/restart", "POST"),
            # Phase 3: Updates & guarded reboot router
            ("/api/updates/check", "GET"),
            ("/api/updates/run", "POST"),
            ("/api/updates/status", "GET"),
            ("/api/reboot", "POST"),
            # Phase 3: Tech Support router
            ("/api/support/status", "GET"),
            ("/api/support/enable", "POST"),
            ("/api/support/disable", "POST"),
            ("/api/support/wallet-unlock", "POST"),
            ("/api/support/wallet-lock", "POST"),
            ("/api/support/audit-log", "GET"),
            # Phase 3: Feature Manager & rebuild router
            ("/api/features", "GET"),
            ("/api/features/toggle", "POST"),
            ("/api/rebuild/status", "GET"),
        }
        missing = expected - mounted
        self.assertEqual(missing, set(), f"Missing mounted routes: {missing}")

    def test_no_inline_route_decorators_remain_in_server_py(self):
        """All HTTP routes must live under app/sovran_systemsos_web/routers/."""
        import ast

        server_path = os.path.join(_APP_DIR, "sovran_systemsos_web", "server.py")
        with open(server_path, encoding="utf-8") as fh:
            tree = ast.parse(fh.read())
        inline_routes = []
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for dec in node.decorator_list:
                    if (
                        isinstance(dec, ast.Call)
                        and isinstance(dec.func, ast.Attribute)
                        and getattr(dec.func.value, "id", None) == "app"
                        and dec.func.attr in {"get", "post", "put", "delete", "patch"}
                    ):
                        inline_routes.append(node.name)
        self.assertEqual(inline_routes, [], f"Inline routes left in server.py: {inline_routes}")

    def test_hub_templates_use_sovranos_branding(self):
        """Desktop launcher & Hub HTML templates must consistently use SovranOS Hub."""
        templates_dir = os.path.join(_APP_DIR, "sovran_systemsos_web", "templates")
        for filename in ("index.html", "login.html", "onboarding.html"):
            with open(os.path.join(templates_dir, filename), encoding="utf-8") as fh:
                content = fh.read()
            self.assertNotIn("Sovran_SystemsOS", content, f"Legacy brand string found in {filename}")
            self.assertNotIn("The Hub", content, f"Inconsistent 'The Hub' label found in {filename}")
            self.assertNotIn("The <em>Hub</em>", content, f"Inconsistent 'The Hub' title found in {filename}")
            self.assertIn("SovranOS", content, f"Expected SovranOS branding in {filename}")

        hub_nix = os.path.normpath(
            os.path.join(_APP_DIR, "..", "modules", "core", "sovran-hub.nix")
        )
        with open(hub_nix, encoding="utf-8") as fh:
            nix_src = fh.read()
        self.assertIn("Name=SovranOS Hub\n", nix_src)
        self.assertIn("Comment=Open SovranOS Hub dashboard\n", nix_src)
        self.assertIn("Name=SovranOS Hub Auto-Launch\n", nix_src)

    def test_extracted_routes_remain_auth_protected_on_server_app(self):
        """Auth middleware on server.app must still guard every mounted router."""
        client = TestClient(server.app, client=("192.168.1.10", 51234))
        for method, path in [
            ("GET", "/api/nwc/wallets"),
            ("GET", "/api/system/locales"),
            ("POST", "/api/matrix/create-user"),
            ("GET", "/api/domains/status"),
            ("GET", "/api/security/banner-status"),
            ("GET", "/api/onboarding/status"),
            ("GET", "/api/backup/status"),
            ("GET", "/api/network"),
        ]:
            resp = client.request(method, path)
            self.assertEqual(
                resp.status_code,
                401,
                f"{method} {path} should require Hub auth (got {resp.status_code})",
            )

    def test_ping_remains_auth_exempt_on_server_app(self):
        client = TestClient(server.app, client=("192.168.1.10", 51234))
        resp = client.get("/api/ping")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"ok": True})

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


@unittest.skipUnless(HAVE_FASTAPI, "FastAPI/TestClient not installed")
class TestDomainsRouter(unittest.TestCase):
    """Domain validation, lightning conflict check, and DNS classification."""

    def setUp(self):
        app = FastAPI()
        app.include_router(
            domains_router.create_router(
                trigger_hosts_update=lambda: None,
                get_cached_external_ip=lambda: "198.51.100.10",
                resolve_all_addresses=lambda d: ["198.51.100.10"] if d == "ok.example.com" else [],
                is_loopback_address=lambda ip: ip.startswith("127."),
            )
        )
        self.client = TestClient(app)

    def test_rejects_path_traversal_domain_name(self):
        resp = self.client.post(
            "/api/domains/set",
            json={"domain_name": "../etc/passwd", "domain": "ok.example.com"},
        )
        self.assertEqual(resp.status_code, 400)

    def test_rejects_invalid_hostname(self):
        resp = self.client.post(
            "/api/domains/set",
            json={"domain_name": "matrix", "domain": "bad host name!"},
        )
        self.assertEqual(resp.status_code, 400)

    def test_rejects_lightning_domain_conflict(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with open(os.path.join(tmpdir, "matrix"), "w") as fh:
                fh.write("chat.example.com")
            with mock.patch.object(domains_router, "DOMAINS_DIR", tmpdir):
                resp = self.client.post(
                    "/api/domains/set",
                    json={"domain_name": "lightning", "domain": "chat.example.com"},
                )
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()["detail"]["error"], "domain_conflict")

    def test_domains_check_classifies_connected_and_unresolvable(self):
        resp = self.client.post(
            "/api/domains/check",
            json={"domains": ["ok.example.com", "missing.example.com"]},
        )
        self.assertEqual(resp.status_code, 200)
        statuses = {d["domain"]: d["status"] for d in resp.json()["domains"]}
        self.assertEqual(statuses["ok.example.com"], "connected")
        self.assertEqual(statuses["missing.example.com"], "unresolvable")


@unittest.skipUnless(HAVE_FASTAPI, "FastAPI/TestClient not installed")
class TestSecurityRouter(unittest.TestCase):
    """Security banner state & password change validation."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.onboarding = os.path.join(self.tmpdir.name, "onboarding-complete")
        self.dismissed = os.path.join(self.tmpdir.name, "banner-dismissed")
        app = FastAPI()
        app.include_router(
            security_router.create_router(
                onboarding_flag=self.onboarding,
                security_banner_dismissed_flag=self.dismissed,
                generate_diceware_password=lambda: "alpha-bravo-charlie-delta",
            )
        )
        self.client = TestClient(app)

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_banner_hidden_before_onboarding_and_dismissable_after(self):
        self.assertEqual(self.client.get("/api/security/banner-status").json(), {"show": False})
        open(self.onboarding, "w").close()
        self.assertEqual(self.client.get("/api/security/banner-status").json(), {"show": True})
        self.assertEqual(self.client.post("/api/security/banner-dismiss").status_code, 200)
        self.assertEqual(self.client.get("/api/security/banner-status").json(), {"show": False})

    def test_change_password_rejects_wrong_current_password(self):
        with mock.patch.object(security_router.sp, "verify_system_password", return_value=False):
            resp = self.client.post(
                "/api/change-password",
                json={
                    "current_password": "wrong",
                    "new_password": "new-strong-password",
                    "confirm_password": "new-strong-password",
                },
            )
        self.assertEqual(resp.status_code, 403)

    def test_change_password_rejects_short_password(self):
        with mock.patch.object(security_router.sp, "verify_system_password", return_value=True):
            resp = self.client.post(
                "/api/change-password",
                json={
                    "current_password": "ok",
                    "new_password": "short",
                    "confirm_password": "short",
                },
            )
        self.assertEqual(resp.status_code, 400)


@unittest.skipUnless(HAVE_FASTAPI, "FastAPI/TestClient not installed")
class TestOnboardingAndBackupsAndNetworkRouters(unittest.TestCase):
    """Focused checks for onboarding, backups, and network routers."""

    def test_autolaunch_toggle_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            flag = os.path.join(tmpdir, "autolaunch-disabled")
            app = FastAPI()
            app.include_router(
                onboarding_router.create_router(
                    onboarding_flag=os.path.join(tmpdir, "onboarding"),
                    autolaunch_disable_flag=flag,
                    rebuild_log=os.path.join(tmpdir, "rebuild.log"),
                    rebuild_unit="sovran-hub-rebuild.service",
                    reboot_unit="sovran-hub-reboot.service",
                    role_categories={},
                    role_labels={},
                    category_order=[],
                    ensure_onboarding_reopened_for_migration=lambda: None,
                )
            )
            client = TestClient(app)
            self.assertEqual(client.get("/api/autolaunch/status").json(), {"enabled": True})
            self.assertEqual(client.post("/api/autolaunch/toggle", json={"enabled": False}).json(), {"ok": True, "enabled": False})
            self.assertEqual(client.get("/api/autolaunch/status").json(), {"enabled": False})
            self.assertEqual(client.post("/api/autolaunch/toggle", json={"enabled": True}).json(), {"ok": True, "enabled": True})
            self.assertEqual(client.get("/api/autolaunch/status").json(), {"enabled": True})

    def test_backup_eject_refused_while_running(self):
        app = FastAPI()
        app.include_router(
            backups_router.create_router(
                backup_log="/tmp/unused.log",
                backup_unit="sovran-hub-backup.service",
                backup_script="/tmp/unused.sh",
                recover_stale_backup_status=lambda: None,
                read_backup_status=lambda: "RUNNING",
                write_backup_status=lambda s: None,
                read_backup_log=lambda offset: ("", offset),
                append_backup_log=lambda msg: None,
                read_backup_target=lambda: "/run/media/free/USB",
                write_backup_target=lambda t: None,
                is_backup_genuinely_running=lambda: True,
                detect_external_drives=lambda: [],
                is_supported_backup_fstype=lambda p, f: True,
                set_backup_launch_monotonic=lambda v: None,
            )
        )
        client = TestClient(app)
        resp = client.post("/api/backup/eject", json={"target": "/run/media/free/USB"})
        self.assertEqual(resp.status_code, 409)

    def test_network_router_returns_ips_and_updates_cache(self):
        cached = []
        app = FastAPI()
        app.include_router(
            network_router.create_router(
                get_internal_ip=lambda: "192.168.1.42",
                get_external_ip=lambda: "198.51.100.77",
                save_internal_ip=lambda ip: None,
                set_cached_external_ip=lambda ip: cached.append(ip),
                get_listening_ports=lambda: {"tcp": set(), "udp": set()},
                get_firewall_allowed_ports=lambda: {"tcp": set(), "udp": set()},
                check_port_status=lambda p, proto, l, a: "closed",
                read_hub_overrides=lambda: ({}, None, None, None),
                feature_service_map={},
                feature_icon_map={},
                router_forward_only_units=frozenset(),
                service_port_requirements={},
            )
        )
        client = TestClient(app)
        resp = client.get("/api/network")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"internal_ip": "192.168.1.42", "external_ip": "198.51.100.77"})
        self.assertEqual(cached, ["198.51.100.77"])


if __name__ == "__main__":
    unittest.main()
