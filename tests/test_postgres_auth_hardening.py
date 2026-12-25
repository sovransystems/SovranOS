"""Security regression tests for F-03: PostgreSQL peer + scram-sha-256 auth.

Verifies that:
1. configuration.nix never enables PostgreSQL ``trust`` authentication on
   either Unix sockets or loopback TCP.
2. configuration.nix configures ``peer`` auth with explicit least-privilege
   ``identMap`` entries:
   - ``root_as_postgres`` maps only ``root`` and ``postgres`` to the
     ``postgres`` superuser role.
   - ``nbxplorer_peer`` maps only ``nbxplorer`` and ``btcpayserver`` to role
     ``nbxplorer``, and is restricted in ``pg_hba.conf`` strictly to
     ``local nbxplorer nbxplorer peer map=nbxplorer_peer`` so BTCPay Server
     can connect to NBXplorer's database over /run/postgresql without trust,
     md5, or password auth while all other OS users and databases remain denied.
   - All loopback TCP connections require ``scram-sha-256``.
3. modules/synapse.nix connects over the local Unix domain socket
   (``/run/postgresql``) for peer authentication instead of passwordless
   TCP ``localhost``.
4. modules/sovran-bitcoin-integration.nix orders NBXplorer and BTCPay Server
   behind ``postgresql-setup.service`` and restarts them cleanly on PostgreSQL
   restarts and major upgrades.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CONFIG_NIX = REPO_ROOT / "configuration.nix"
SYNAPSE_NIX = REPO_ROOT / "modules" / "synapse.nix"
NEXTCLOUD_NIX = REPO_ROOT / "modules" / "nextcloud.nix"
BTC_INTEGRATION_NIX = REPO_ROOT / "modules" / "sovran-bitcoin-integration.nix"


def _extract_pg_block(src: str) -> str:
    m = re.search(r"services\.postgresql\s*=\s*\{(?P<body>.*?)\n  \};", src, re.S)
    assert m is not None, "Could not locate services.postgresql block in configuration.nix"
    return m.group("body")


def _parse_pg_hba_and_ident() -> tuple[list[list[str]], list[list[str]]]:
    pg_block = _extract_pg_block(CONFIG_NIX.read_text(encoding="utf-8"))

    auth_match = re.search(r"authentication\s*=\s*lib\.mkForce\s*''(.*?)''\s*;", pg_block, re.S)
    assert auth_match is not None, "Expected services.postgresql.authentication block"
    auth_rules = [
        line.strip().split()
        for line in auth_match.group(1).splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]

    ident_match = re.search(r"identMap\s*=\s*''(.*?)''\s*;", pg_block, re.S)
    assert ident_match is not None, "Expected services.postgresql.identMap block"
    ident_rules = [
        line.strip().split()
        for line in ident_match.group(1).splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]

    return auth_rules, ident_rules


def _eval_pg_hba(
    auth_rules: list[list[str]],
    ident_rules: list[list[str]],
    *,
    conn_type: str,
    database: str,
    db_user: str,
    os_user: str,
    address: str = "",
) -> tuple[bool, str]:
    """Evaluate PostgreSQL first-match pg_hba.conf + pg_ident.conf rules.

    Returns (allowed, reason_or_method).
    """
    ident_maps: dict[str, set[tuple[str, str]]] = {}
    for rule in ident_rules:
        assert len(rule) == 3, f"Invalid pg_ident.conf entry: {rule}"
        ident_maps.setdefault(rule[0], set()).add((rule[1], rule[2]))

    def _matches(pattern: str, value: str) -> bool:
        return pattern == "all" or pattern == value

    for tokens in auth_rules:
        if tokens[0] != conn_type:
            continue
        if not _matches(tokens[1], database) or not _matches(tokens[2], db_user):
            continue

        if conn_type == "local":
            assert len(tokens) in (4, 5), f"Invalid local pg_hba.conf rule: {tokens}"
            method = tokens[3]
            opt = tokens[4] if len(tokens) == 5 else ""
            if method == "trust":
                return True, "trust"
            if method == "peer":
                if not opt:
                    return (os_user == db_user), "peer"
                assert opt.startswith("map="), f"Unexpected peer option: {opt}"
                map_name = opt.split("=", 1)[1]
                allowed_pairs = ident_maps.get(map_name, set())
                return ((os_user, db_user) in allowed_pairs), f"peer map={map_name}"
            return False, f"unsupported method {method}"

        if conn_type == "host":
            assert len(tokens) >= 5, f"Invalid host pg_hba.conf rule: {tokens}"
            cidr = tokens[3]
            method = tokens[4]
            if cidr == "127.0.0.1/32" and address in ("127.0.0.1", "localhost"):
                return True, method
            if cidr == "::1/128" and address in ("::1", "localhost"):
                return True, method
    return False, "no matching rule"


def test_postgresql_disables_trust_and_enforces_peer_and_scram() -> None:
    auth_rules, ident_rules = _parse_pg_hba_and_ident()
    pg_block = _extract_pg_block(CONFIG_NIX.read_text(encoding="utf-8"))
    auth_lines = [" ".join(rule) for rule in auth_rules]

    # No rule may ever use 'trust' or 'md5' or 'password'.
    for line in auth_lines:
        tokens = line.split()
        assert "trust" not in tokens, f"Unsafe PostgreSQL trust auth rule: {line}"
        assert "md5" not in tokens, f"Weak PostgreSQL md5 auth rule: {line}"
        assert "password" not in tokens, f"Cleartext PostgreSQL password auth rule: {line}"

    # Verify required peer and scram-sha-256 rules are present in safe order.
    assert any(
        re.match(r"^local\s+all\s+postgres\s+peer\s+map=root_as_postgres$", line)
        for line in auth_lines
    ), f"Missing root_as_postgres peer mapping rule in: {auth_lines}"
    assert any(
        re.match(r"^local\s+nbxplorer\s+nbxplorer\s+peer\s+map=nbxplorer_peer$", line)
        for line in auth_lines
    ), f"Missing nbxplorer_peer mapping rule in: {auth_lines}"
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

    # The scoped nbxplorer rule must precede the catch-all `local all all peer`.
    nbx_idx = next(i for i, r in enumerate(auth_rules) if r[:3] == ["local", "nbxplorer", "nbxplorer"])
    all_idx = next(i for i, r in enumerate(auth_rules) if r[:3] == ["local", "all", "all"])
    assert nbx_idx < all_idx

    # Verify identMap restricts postgres superuser mapping strictly to root & postgres.
    assert ["root_as_postgres", "root", "postgres"] in ident_rules
    assert ["root_as_postgres", "postgres", "postgres"] in ident_rules
    for rule in ident_rules:
        assert len(rule) == 3, f"Invalid identMap entry: {rule}"
        if rule[0] == "root_as_postgres":
            assert rule[1] in {"root", "postgres"}, f"Unexpected OS user in root_as_postgres: {rule}"
            assert rule[2] == "postgres"
        elif rule[0] == "nbxplorer_peer":
            assert (rule[1], rule[2]) in {("nbxplorer", "nbxplorer"), ("btcpayserver", "nbxplorer")}, (
                f"Unexpected nbxplorer_peer entry: {rule}"
            )
        else:
            raise AssertionError(f"Unexpected identMap rule: {rule}")

    # Every peer map=... referenced in authentication must be defined in identMap.
    defined_maps = {rule[0] for rule in ident_rules}
    for rule in auth_rules:
        if len(rule) == 5 and rule[3] == "peer" and rule[4].startswith("map="):
            map_name = rule[4].split("=", 1)[1]
            assert map_name in defined_maps, f"Undefined peer map={map_name} in {rule}"

    # Explicit scram-sha-256 password encryption.
    assert 'password_encryption = "scram-sha-256";' in pg_block


def test_pg_hba_and_ident_allow_btcpay_nbxplorer_and_deny_unauthorized() -> None:
    auth_rules, ident_rules = _parse_pg_hba_and_ident()

    # Legitimate local Unix socket peer connections must succeed.
    allowed_cases = [
        ("root", "postgres", "postgres"),
        ("postgres", "postgres", "postgres"),
        ("btcpayserver", "btcpayserver", "btcpayserver"),
        ("nbxplorer", "nbxplorer", "nbxplorer"),
        ("btcpayserver", "nbxplorer", "nbxplorer"),
        ("matrix-synapse", "matrix-synapse", "matrix-synapse"),
    ]
    for os_user, database, db_user in allowed_cases:
        ok, reason = _eval_pg_hba(
            auth_rules,
            ident_rules,
            conn_type="local",
            database=database,
            db_user=db_user,
            os_user=os_user,
        )
        assert ok, f"Expected local peer ALLOW for os={os_user} db={database} user={db_user}, got {reason}"

    # Unauthorized local Unix socket connections must be denied.
    denied_cases = [
        # Unprivileged and service OS users cannot become postgres superuser.
        ("free", "postgres", "postgres"),
        ("sovran-hub", "postgres", "postgres"),
        ("caddy", "postgres", "postgres"),
        ("btcpayserver", "postgres", "postgres"),
        ("nbxplorer", "postgres", "postgres"),
        # Unprivileged and unrelated service OS users cannot access nbxplorer DB as nbxplorer.
        ("free", "nbxplorer", "nbxplorer"),
        ("sovran-hub", "nbxplorer", "nbxplorer"),
        ("caddy", "nbxplorer", "nbxplorer"),
        ("root", "nbxplorer", "nbxplorer"),
        # btcpayserver may ONLY connect to database `nbxplorer` as role `nbxplorer`, not other DBs.
        ("btcpayserver", "postgres", "nbxplorer"),
        ("btcpayserver", "nextclouddb", "nbxplorer"),
        ("btcpayserver", "matrix-synapse", "nbxplorer"),
        ("btcpayserver", "btcpayserver", "nbxplorer"),
        # Cross-service peer impersonation remains denied.
        ("caddy", "nextclouddb", "ncusr"),
        ("free", "btcpayserver", "btcpayserver"),
        ("free", "nbxplorer", "nbxplorer"),
    ]
    for os_user, database, db_user in denied_cases:
        ok, reason = _eval_pg_hba(
            auth_rules,
            ident_rules,
            conn_type="local",
            database=database,
            db_user=db_user,
            os_user=os_user,
        )
        assert not ok, f"Expected DENY for os={os_user} db={database} user={db_user}, got {reason}"

    # Loopback TCP connections require scram-sha-256 (Nextcloud caddy -> ncusr).
    for addr in ("127.0.0.1", "::1"):
        ok, method = _eval_pg_hba(
            auth_rules,
            ident_rules,
            conn_type="host",
            database="nextclouddb",
            db_user="ncusr",
            os_user="caddy",
            address=addr,
        )
        assert ok and method == "scram-sha-256", f"Expected scram-sha-256 on {addr}, got {(ok, method)}"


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


def test_btcpay_and_nbxplorer_order_with_postgresql_setup_and_upgrades() -> None:
    src = BTC_INTEGRATION_NIX.read_text(encoding="utf-8")

    nbx_block = src.split("systemd.services.nbxplorer", 1)[1].split("systemd.services.btcpayserver", 1)[0]
    assert '"postgresql.service"' in nbx_block
    assert '"postgresql-setup.service"' in nbx_block
    assert 'partOf = [ "postgresql.service" ];' in nbx_block
    assert "postgresql-major-trigger" in nbx_block

    btcpay_block = src.split("systemd.services.btcpayserver", 1)[1].split("systemd.services.sovran-btc-permissions", 1)[0]
    assert '"postgresql.service"' in btcpay_block
    assert '"postgresql-setup.service"' in btcpay_block
    assert '"nbxplorer.service"' in btcpay_block
    assert 'partOf = [ "postgresql.service" ];' in btcpay_block
    assert "postgresql-major-trigger" in btcpay_block
