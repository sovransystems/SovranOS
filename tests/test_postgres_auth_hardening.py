"""Security regression tests for F-03: PostgreSQL peer + scram-sha-256 auth.

Verifies that:
1. configuration.nix never enables PostgreSQL ``trust`` authentication on
   either Unix sockets or loopback TCP.
2. configuration.nix configures ``peer`` auth with an explicit ``identMap``
   mapping only ``root`` and ``postgres`` to the ``postgres`` superuser role,
   and requires ``scram-sha-256`` for all loopback TCP connections.
3. modules/synapse.nix connects over the local Unix domain socket
   (``/run/postgresql``) for peer authentication instead of passwordless
   TCP ``localhost``.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CONFIG_NIX = REPO_ROOT / "configuration.nix"
SYNAPSE_NIX = REPO_ROOT / "modules" / "synapse.nix"
NEXTCLOUD_NIX = REPO_ROOT / "modules" / "nextcloud.nix"


def _extract_pg_block(src: str) -> str:
    m = re.search(r"services\.postgresql\s*=\s*\{(?P<body>.*?)\n  \};", src, re.S)
    assert m is not None, "Could not locate services.postgresql block in configuration.nix"
    return m.group("body")


def test_postgresql_disables_trust_and_enforces_peer_and_scram() -> None:
    pg_block = _extract_pg_block(CONFIG_NIX.read_text(encoding="utf-8"))

    auth_match = re.search(r"authentication\s*=\s*lib\.mkForce\s*''(.*?)''\s*;", pg_block, re.S)
    assert auth_match is not None, "Expected services.postgresql.authentication block"
    auth_lines = [
        line.strip()
        for line in auth_match.group(1).splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]

    # No rule may ever use 'trust' or 'md5' or 'password'.
    for line in auth_lines:
        tokens = line.split()
        assert "trust" not in tokens, f"Unsafe PostgreSQL trust auth rule: {line}"
        assert "md5" not in tokens, f"Weak PostgreSQL md5 auth rule: {line}"
        assert "password" not in tokens, f"Cleartext PostgreSQL password auth rule: {line}"

    # Verify required peer and scram-sha-256 rules are present.
    assert any(
        re.match(r"^local\s+all\s+postgres\s+peer\s+map=root_as_postgres$", line)
        for line in auth_lines
    ), f"Missing root_as_postgres peer mapping rule in: {auth_lines}"
    assert any(
        re.match(r"^local\s+all\s+all\s+peer$", line)
        for line in auth_lines
    ), f"Missing local peer auth rule in: {auth_lines}"
    assert any(
        re.match(r"^host\s+all\s+all\s+127\.0\.0\.1/32\s+scram-sha-256$", line)
        for line in auth_lines
    ), f"Missing IPv4 loopback scram-sha-256 rule in: {auth_lines}"
    assert any(
        re.match(r"^host\s+all\s+all\s+::1/128\s+scram-sha-256$", line)
        for line in auth_lines
    ), f"Missing IPv6 loopback scram-sha-256 rule in: {auth_lines}"

    # Verify identMap restricts postgres superuser mapping strictly to root & postgres.
    ident_match = re.search(r"identMap\s*=\s*''(.*?)''\s*;", pg_block, re.S)
    assert ident_match is not None, "Expected services.postgresql.identMap block"
    ident_rules = [
        line.strip().split()
        for line in ident_match.group(1).splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert ["root_as_postgres", "root", "postgres"] in ident_rules
    assert ["root_as_postgres", "postgres", "postgres"] in ident_rules
    for rule in ident_rules:
        assert rule[0] == "root_as_postgres"
        assert rule[1] in {"root", "postgres"}, f"Unexpected OS user in identMap: {rule}"
        assert rule[2] == "postgres"

    # Explicit scram-sha-256 password encryption.
    assert 'password_encryption = "scram-sha-256";' in pg_block


def test_synapse_uses_unix_socket_peer_auth() -> None:
    src = SYNAPSE_NIX.read_text(encoding="utf-8")
    db_match = re.search(r"database\s*=\s*\{(?P<body>.*?)\n      \};", src, re.S)
    assert db_match is not None, "Could not locate matrix-synapse database block"
    db_block = db_match.group("body")

    assert 'host = "/run/postgresql";' in db_block
    assert 'host = "localhost";' not in db_block
    assert 'host = "127.0.0.1";' not in db_block
    assert 'user = "matrix-synapse";' in db_block
    assert 'database = "matrix-synapse";' in db_block


def test_nextcloud_syncs_postgres_credentials_for_scram_and_orders_phpfpm() -> None:
    src = NEXTCLOUD_NIX.read_text(encoding="utf-8")

    # nextcloud-db-init reads existing config.php credentials so pre-existing and
    # drifted installs receive matching scram-sha-256 role passwords.
    assert "/var/lib/www/nextcloud/config/config.php" in src
    assert "ALTER ROLE %I WITH LOGIN PASSWORD %L" in src
    assert "CREATE ROLE %I WITH LOGIN PASSWORD %L" in src
    assert "''" not in src.split("systemd.services.nextcloud-db-init")[1].split("systemd.services.nextcloud-init")[0].split("script = ''", 1)[1].rsplit("'';", 1)[0].replace("''${", "")

    # phpfpm-nextcloud starts only after nextcloud-db-init has synchronized auth.
    phpfpm_block = src.split("systemd.services.phpfpm-nextcloud", 1)[1]
    assert '"nextcloud-db-init.service"' in phpfpm_block
