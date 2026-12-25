"""Security regression tests for F-05 & F-09: webapp download integrity & credential handling.

Verifies that:
1. modules/wordpress.nix and modules/nextcloud.nix enforce HTTPS + TLS 1.2+
   (``curl -fsSL --proto '=https' --tlsv1.2``) and verify upstream checksums
   before extracting downloaded archives.
2. modules/wordpress.nix additionally verifies extracted PHP core files via
   ``wp core verify-checksums``.
3. Both modules pass credentials via direct ``runuser -u caddy --`` argv or
   environment variables (and parameterized ``psql -v`` / escaped SQL) instead
   of interpolating ``$DB_PASS`` / ``$ADMIN_PASS`` into ``su -c "..."`` shells.
4. Secret files are created under ``umask 077`` to prevent any world-readable
   race window before ``chmod 600``.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
WORDPRESS_NIX = REPO_ROOT / "modules" / "wordpress.nix"
NEXTCLOUD_NIX = REPO_ROOT / "modules" / "nextcloud.nix"


def test_wordpress_verifies_download_checksum_and_core_files() -> None:
    src = WORDPRESS_NIX.read_text(encoding="utf-8")

    # Enforce fail-closed HTTPS/TLS 1.2+ curl flags (no bare `curl -L -o`).
    assert "curl -L -o" not in src
    assert "curl -fsSL --proto '=https' --tlsv1.2 -o \"$TEMP_DIR/wordpress.zip\" \"https://wordpress.org/latest.zip\"" in src
    assert "curl -fsSL --proto '=https' --tlsv1.2 -o \"$TEMP_DIR/wordpress.zip.sha1\" \"https://wordpress.org/latest.zip.sha1\"" in src
    assert "sha1sum -c -" in src
    assert "wp core verify-checksums" in src

    # Ensure no shell-interpolated `su -c` calls remain in wordpress-init.
    assert "/run/wrappers/bin/su -s /bin/sh caddy -c" not in src
    assert "runuser -u caddy -- wp config create" in src
    assert "runuser -u caddy -- wp core install" in src

    # Secret files created under umask 077 and DB password SQL-escaped.
    assert src.count("umask 077") >= 2
    assert "DB_PASS_SQL=" in src


def test_nextcloud_verifies_sha256_and_avoids_shell_and_sql_interpolation() -> None:
    src = NEXTCLOUD_NIX.read_text(encoding="utf-8")

    # Enforce fail-closed HTTPS/TLS 1.2+ curl flags and SHA-256 verification.
    assert "curl -L -o" not in src
    assert "curl -fsSL --proto '=https' --tlsv1.2 -o \"$TEMP_DIR/nextcloud.zip\" \"https://download.nextcloud.com/server/releases/latest.zip\"" in src
    assert "curl -fsSL --proto '=https' --tlsv1.2 -o \"$TEMP_DIR/nextcloud.zip.sha256\" \"https://download.nextcloud.com/server/releases/latest.zip.sha256\"" in src
    assert "sha256sum -c -" in src

    # Parameterized psql role creation (no bash interpolation into SQL).
    assert "psql -U postgres -v ON_ERROR_STOP=1 -v db_user=\"$DB_USER\" -v db_pass=\"$DB_PASS\" <<'SQL'" in src
    assert "format('ALTER ROLE %I WITH LOGIN PASSWORD %L', :'db_user', :'db_pass')" in src
    assert "format('ALTER ROLE %I WITH LOGIN PASSWORD %L', 'ncusr', :'db_pass')" in src
    assert "WITH LOGIN PASSWORD '$DB_PASS'" not in src

    # No shell-interpolated `su -c` calls with credentials; PDO check uses env vars.
    assert "new PDO('pgsql:host=$DB_HOST;dbname=$DB_NAME', '$DB_USER', '$DB_PASS')" not in src
    assert 'getenv("DB_PASS")' in src
    assert "runuser -u caddy -- php \"$INSTALL_DIR/occ\" maintenance:install" in src
    assert not re.search(r"su\s+-s\s+/bin/sh\s+caddy\s+-c\s+\"[^\"]*\$DB_PASS", src)
    assert not re.search(r"su\s+-s\s+/bin/sh\s+caddy\s+-c\s+\"[^\"]*\$ADMIN_PASS", src)

    # Secret files created under umask 077.
    assert src.count("umask 077") >= 2
