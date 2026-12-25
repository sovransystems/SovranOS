"""Security hardening regression tests (PR 1: Caddy, wallet ACLs, DB wipe, CI pinning)."""

from __future__ import annotations

import os
import re
import unittest

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def _read(*parts: str) -> str:
    with open(os.path.join(_REPO_ROOT, *parts), encoding="utf-8") as f:
        return f.read()


class TestCaddyHardening(unittest.TestCase):
    """F-04: Caddy must not run in root group, expose WordPress listings, or omit headers."""

    @classmethod
    def setUpClass(cls):
        cls.caddy = _read("modules", "core", "caddy.nix")

    def test_caddy_does_not_run_in_root_group(self):
        self.assertIn('group = "caddy";', self.caddy)
        self.assertNotIn('group = "root";', self.caddy)

    def test_wordpress_does_not_enable_directory_browsing(self):
        self.assertNotIn("file_server browse", self.caddy)

    def test_wordpress_blocks_sensitive_files_without_breaking_xmlrpc_or_well_known(self):
        # wp-config.php and dotfiles (except /.well-known) are blocked,
        # while /xmlrpc.php remains accessible for Jetpack / WP mobile apps.
        self.assertNotIn("@blocked_files path /xmlrpc.php", self.caddy)
        self.assertIn("/wp-config.php", self.caddy)
        self.assertIn("path_regexp ^/\\.", self.caddy)
        self.assertIn("not path /.well-known /.well-known/*", self.caddy)
        self.assertIn("respond @blocked_files 403", self.caddy)
        self.assertIn("respond @blocked_dotfiles 403", self.caddy)

    def test_public_vhosts_import_security_headers(self):
        self.assertIn("(sovran_security_headers)", self.caddy)
        self.assertIn('Strict-Transport-Security "max-age=31536000"', self.caddy)
        self.assertNotIn('Strict-Transport-Security "max-age=31536000;"', self.caddy)
        self.assertIn("X-Content-Type-Options", self.caddy)
        self.assertIn("Referrer-Policy", self.caddy)
        # All 7 public domain vhosts import the shared security header snippet.
        self.assertGreaterEqual(
            self.caddy.count("import sovran_security_headers"), 7
        )


class TestPrivHelperWalletAclAndDbWipe(unittest.TestCase):
    """F-07 & F-08: physical setfacl (-RP), Second_Drive ACL coverage, safe DB wipe."""

    @classmethod
    def setUpClass(cls):
        cls.priv_helper = _read("app", "sovranos_hub", "priv_helper.py")

    def test_second_drive_backup_path_is_wallet_protected(self):
        self.assertIn("/run/media/Second_Drive/BTCEcoandBackup", self.priv_helper)

    def test_setfacl_uses_physical_flag_no_symlink_follow(self):
        self.assertNotIn('["setfacl", "-R",', self.priv_helper)
        self.assertIn('["setfacl", "-RP", "-m", "u:sovran-support:---"', self.priv_helper)
        self.assertIn('["setfacl", "-RP", "-x", "u:sovran-support"', self.priv_helper)

    def test_security_reset_uses_psql_tuples_only_and_validates_dbnames(self):
        self.assertIn('"psql", "-At", "-c"', self.priv_helper)
        self.assertIn("_SAFE_DB_NAME_RE", self.priv_helper)
        self.assertGreaterEqual(
            self.priv_helper.count("_SAFE_DB_NAME_RE.fullmatch(dbname)"), 2
        )


class TestCiActionsPinnedToCommitShas(unittest.TestCase):
    """F-10: Third-party GitHub Actions must be pinned to 40-char commit SHAs."""

    @classmethod
    def setUpClass(cls):
        cls.ci = _read(".github", "workflows", "ci.yml")

    def test_all_uses_entries_are_pinned_to_full_commit_shas(self):
        uses_refs = re.findall(r"^\s*uses:\s*(\S+)", self.ci, flags=re.MULTILINE)
        self.assertGreater(len(uses_refs), 0, "Expected at least one action in ci.yml")
        sha_re = re.compile(r"^[^@]+@[0-9a-f]{40}$")
        for ref in uses_refs:
            self.assertRegex(
                ref,
                sha_re,
                f"GitHub Action {ref!r} must be pinned to a 40-character commit SHA",
            )


if __name__ == "__main__":
    unittest.main()
