"""Security hardening regression tests (PR 2: Host allowlist, CSRF, headers, /auto-login)."""

from __future__ import annotations

import os
import sys
import unittest

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
_APP_DIR = os.path.join(_REPO_ROOT, "app")
if _APP_DIR not in sys.path:
    sys.path.insert(0, _APP_DIR)

from sovranos_hub.security_helpers import (  # noqa: E402
    HostPolicy,
    LanPolicy,
    check_auto_login_request,
    check_csrf_request,
    is_loopback_host,
)


def _read(*parts: str) -> str:
    with open(os.path.join(_REPO_ROOT, *parts), encoding="utf-8") as f:
        return f.read()


class TestHostPolicyAntiDnsRebinding(unittest.TestCase):
    """F-01: HostPolicy must reject DNS-rebinding domains and public IPs."""

    def setUp(self):
        self.policy = HostPolicy(LanPolicy())

    def test_allows_loopback_mdns_and_private_lan_hosts(self):
        for host in (
            "localhost",
            "localhost:8937",
            "127.0.0.1:8937",
            "[::1]:8937",
            "::1",
            "sovransystemsos.local:8937",
            "sovransystemsos.local",
            "192.168.1.50:8937",
            "10.0.0.2:8937",
            "172.16.4.9:8937",
            "[fd12:3456:789a::1]:8937",
            "nixos:8937",
            "testserver",
        ):
            with self.subTest(host=host):
                self.assertTrue(self.policy.allows(host), f"Expected allow for {host!r}")

    def test_rejects_public_dns_rebinding_domains_and_public_ips(self):
        for host in (
            "evil.com:8937",
            "rebind.attacker.io:8937",
            "localhost.evil.com:8937",
            "127.0.0.1.nip.io:8937",
            "sovransystemsos.local.evil.com:8937",
            "203.0.113.5:8937",
            "8.8.8.8:8937",
            "[2001:db8::1]:8937",
            "",
            None,
            "localhost:99999",
            "localhost:abc",
            "user@localhost:8937",
            "localhost/path",
        ):
            with self.subTest(host=host):
                self.assertFalse(self.policy.allows(host), f"Expected reject for {host!r}")

    def test_extra_lan_networks_also_allow_matching_ip_host(self):
        policy = HostPolicy(LanPolicy(extra_networks=("203.0.113.0/24",)))
        self.assertTrue(policy.allows("203.0.113.42:8937"))
        self.assertFalse(policy.allows("198.51.100.10:8937"))


class TestCsrfProtection(unittest.TestCase):
    """F-01: State-changing requests must fail closed on cross-site browser metadata."""

    def test_safe_methods_are_allowed(self):
        ok, _ = check_csrf_request(
            "GET", "localhost:8937", "http://evil.com", None, "cross-site"
        )
        self.assertTrue(ok)

    def test_same_origin_post_is_allowed(self):
        ok, _ = check_csrf_request(
            "POST",
            "192.168.1.50:8937",
            "http://192.168.1.50:8937",
            "http://192.168.1.50:8937/",
            "same-origin",
        )
        self.assertTrue(ok)

    def test_non_browser_client_without_fetch_headers_is_allowed(self):
        ok, _ = check_csrf_request("POST", "192.168.1.50:8937", None, None, None)
        self.assertTrue(ok)

    def test_cross_site_sec_fetch_site_is_blocked(self):
        for sfs in ("cross-site", "same-site"):
            with self.subTest(sec_fetch_site=sfs):
                ok, _ = check_csrf_request(
                    "POST", "localhost:8937", "http://localhost:8937", None, sfs
                )
                self.assertFalse(ok)

    def test_mismatched_or_null_origin_is_blocked(self):
        for origin in ("http://evil.com", "http://evil.com:8937", "null", ""):
            with self.subTest(origin=origin):
                ok, _ = check_csrf_request(
                    "POST", "localhost:8937", origin, None, None
                )
                self.assertFalse(ok)

    def test_mismatched_referer_is_blocked(self):
        ok, _ = check_csrf_request(
            "DELETE", "localhost:8937", None, "https://evil.com/attack", None
        )
        self.assertFalse(ok)


class TestAutoLoginHardening(unittest.TestCase):
    """F-01: /auto-login must accept only direct loopback top-level launches."""

    def test_desktop_launcher_direct_navigation_succeeds(self):
        self.assertTrue(
            check_auto_login_request(
                client_ip="127.0.0.1",
                host_header="localhost:8937",
                sec_fetch_site="none",
                sec_fetch_mode="navigate",
                origin_header=None,
                referer_header=None,
            )
        )
        self.assertTrue(
            check_auto_login_request(
                client_ip="::1",
                host_header="[::1]:8937",
                sec_fetch_site=None,
                sec_fetch_mode=None,
                origin_header=None,
                referer_header=None,
            )
        )

    def test_blocks_lan_clients(self):
        self.assertFalse(
            check_auto_login_request(
                client_ip="192.168.1.25",
                host_header="localhost:8937",
                sec_fetch_site="none",
                sec_fetch_mode="navigate",
                origin_header=None,
                referer_header=None,
            )
        )

    def test_blocks_dns_rebinding_host_even_from_loopback(self):
        self.assertFalse(is_loopback_host("evil.com:8937"))
        self.assertFalse(is_loopback_host("192.168.1.50:8937"))
        self.assertFalse(
            check_auto_login_request(
                client_ip="127.0.0.1",
                host_header="evil.com:8937",
                sec_fetch_site="none",
                sec_fetch_mode="navigate",
                origin_header=None,
                referer_header=None,
            )
        )

    def test_blocks_cross_site_navigation_iframe_fetch_and_referer(self):
        cases = [
            ("cross-site", "navigate", None, None),
            ("same-site", "navigate", None, None),
            ("same-origin", "navigate", None, None),
            ("none", "cors", None, None),
            ("none", "no-cors", None, None),
            ("none", "navigate", "http://evil.com", None),
            ("none", "navigate", None, "https://evil.com/"),
        ]
        for sfs, sfm, origin, referer in cases:
            with self.subTest(sfs=sfs, sfm=sfm, origin=origin, referer=referer):
                self.assertFalse(
                    check_auto_login_request(
                        client_ip="127.0.0.1",
                        host_header="localhost:8937",
                        sec_fetch_site=sfs,
                        sec_fetch_mode=sfm,
                        origin_header=origin,
                        referer_header=referer,
                    )
                )


class TestServerWiring(unittest.TestCase):
    """Verify server.py and routers/auth.py wire up all PR 2 protections."""

    @classmethod
    def setUpClass(cls):
        cls.server = _read("app", "sovranos_hub", "server.py")
        cls.auth = _read("app", "sovranos_hub", "routers", "auth.py")

    def test_security_headers_are_set_in_middleware(self):
        self.assertIn('response.headers["X-Frame-Options"] = "DENY"', self.server)
        self.assertIn('response.headers["X-Content-Type-Options"] = "nosniff"', self.server)
        self.assertIn('response.headers["Referrer-Policy"] = "same-origin"', self.server)
        self.assertIn(
            'response.headers["Content-Security-Policy"] = "frame-ancestors \'none\'"',
            self.server,
        )

    def test_host_and_csrf_middlewares_are_registered_in_correct_order(self):
        auth = self.server.index("app.add_middleware(AuthMiddleware)")
        csrf = self.server.index("app.add_middleware(CsrfProtectionMiddleware)")
        nocache = self.server.index("app.add_middleware(NoCacheMiddleware)")
        sec_hdrs = self.server.index("app.add_middleware(SecurityHeadersMiddleware)")
        host = self.server.index("app.add_middleware(HostHeaderMiddleware")
        lan = self.server.index("app.add_middleware(LanOnlyMiddleware")
        self.assertLess(auth, csrf)
        self.assertLess(csrf, nocache)
        self.assertLess(nocache, sec_hdrs)
        self.assertLess(sec_hdrs, host)
        self.assertLess(host, lan)

    def test_auto_login_calls_hardened_validator(self):
        self.assertIn("check_auto_login_request(", self.auth)

    def test_server_fallback_wallet_acl_uses_physical_flag_and_second_drive(self):
        self.assertIn("/run/media/Second_Drive/BTCEcoandBackup", self.server)
        self.assertNotIn('["setfacl", "-R",', self.server)
        self.assertIn('["setfacl", "-RP", "-m"', self.server)
        self.assertIn('["setfacl", "-RP", "-x"', self.server)


if __name__ == "__main__":
    unittest.main()
