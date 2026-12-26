"""Regression tests for websites (Caddy/PHP-FPM) and Nextcloud PostgreSQL auth fixes."""

from __future__ import annotations

import os
import re
import stat
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "app"))


def _read(*parts: str) -> str:
    return (REPO_ROOT / Path(*parts)).read_text(encoding="utf-8")


def _extract_nix_indented_script(block_text: str) -> str:
    """Extract a Nix indented string ''...'' body, strip Nix's common indent, and unescape ''${ -> ${."""
    m = re.search(r"script\s*=\s*''(.*?)'';", block_text, re.S)
    assert m is not None, "Could not locate Nix indented script string"
    raw = m.group(1)
    assert "''" not in raw.replace("''${", ""), "Unescaped '' inside Nix indented string"
    # Nix strips the common leading whitespace of all non-empty lines in an indented string.
    lines = raw.splitlines()
    indents = [len(line) - len(line.lstrip(" ")) for line in lines if line.strip()]
    min_indent = min(indents) if indents else 0
    stripped = "\n".join(line[min_indent:] if len(line) >= min_indent and line.strip() else "" for line in lines) + "\n"
    return stripped.replace("''${", "${")


def test_phpfpm_pools_grant_socket_access_to_caddy_user_and_group() -> None:
    caddy = _read("modules", "core", "caddy.nix")
    wordpress = _read("modules", "wordpress.nix")
    nextcloud = _read("modules", "nextcloud.nix")
    php = _read("modules", "php.nix")
    custom_template = _read("custom.template.nix")

    for name, src in (("wordpress", wordpress), ("nextcloud", nextcloud)):
        pool_block = src.split(f"services.phpfpm.pools.{name}", 1)[1]
        assert '"listen.owner" = "caddy";' in pool_block
        assert '"listen.group" = "caddy";' in pool_block
        assert '"listen.mode" = "0660";' in pool_block

    assert 'config.services.caddy.enable && config.services.caddy.user == "caddy"' in caddy
    # Must wrap the entire users.users attrset in lib.mkIf, NOT leaf-level
    # users.users.caddy.extraGroups = lib.mkIf ..., which instantiates an
    # incomplete users.users.caddy submodule when services.caddy.enable is false
    # (failing NixOS assertions on the desktop role).
    assert "users.users.caddy.extraGroups = lib.mkIf" not in caddy
    assert re.search(
        r"users\.users\s*=\s*lib\.mkIf\s*\([^)]*config\.services\.caddy\.enable\s*&&\s*config\.services\.caddy\.user\s*==\s*\"caddy\"\)\s*\{\s*caddy\.extraGroups\s*=\s*\[\s*\"php\"\s*\];\s*\}\s*;",
        caddy,
        re.S,
    ), "Expected users.users = lib.mkIf (...) { caddy.extraGroups = [ \"php\" ]; }; in caddy.nix"
    assert 'users.groups.php = {};' in php
    assert '"listen.owner" = "caddy";' in custom_template
    assert '"listen.group" = "caddy";' in custom_template


def test_domain_files_are_chowned_to_caddy_group_not_root() -> None:
    domains_py = _read("app", "sovranos_hub", "routers", "domains.py")
    priv_helper_py = _read("app", "sovranos_hub", "priv_helper.py")

    assert "os.chown(DOMAINS_DIR, pw.pw_uid, pw.pw_gid)" in domains_py
    assert "os.chown(abs_path, pw.pw_uid, pw.pw_gid)" in domains_py
    assert "os.chown(DOMAINS_DIR, pw.pw_uid, 0)" not in domains_py
    assert "os.chown(abs_path, pw.pw_uid, 0)" not in domains_py

    assert "os.chown(tmp_path, pw.pw_uid, pw.pw_gid)" in priv_helper_py
    assert "os.chown(tmp_path, pw.pw_uid, 0)" not in priv_helper_py


def test_nextcloud_config_php_reads_the_config_variable() -> None:
    """Nextcloud config.php assigns $CONFIG instead of returning it."""
    src = _read("modules", "nextcloud.nix")
    assert "$cfg = @include $argv[1];" not in src
    assert "$cfg = @include $path;" not in src
    assert src.count("$CONFIG = null;") >= 3
    assert src.count("is_array($CONFIG) ? $CONFIG : $returned") >= 3


def test_nextcloud_init_scripts_have_valid_bash_syntax() -> None:
    nextcloud = _read("modules", "nextcloud.nix")
    wordpress = _read("modules", "wordpress.nix")

    for name, src, marker in (
        ("nextcloud-db-init", nextcloud, "systemd.services.nextcloud-db-init"),
        ("nextcloud-init", nextcloud, "systemd.services.nextcloud-init"),
        ("nextcloud-db-maintenance", nextcloud, "systemd.services.nextcloud-db-maintenance"),
        ("wordpress-init", wordpress, "systemd.services.wordpress-init"),
    ):
        section = src.split(marker, 1)[1]
        script = _extract_nix_indented_script(section)
        proc = subprocess.run(
            ["bash", "-n"],
            input=script,
            text=True,
            capture_output=True,
            check=False,
        )
        assert proc.returncode == 0, f"{name} failed bash -n: {proc.stderr}"


def test_check_domain_reachable_treats_5xx_as_unreachable(monkeypatch) -> None:
    try:
        from sovranos_hub import server
        check_fn = server._check_domain_reachable
    except ImportError:
        # Extract and execute _check_domain_reachable directly when FastAPI is absent.
        src = _read("app", "sovranos_hub", "server.py")
        fn_src = src.split("def _check_domain_reachable(", 1)[1].split("\ndef _check_domain_health_fast(", 1)[0]
        ns = {"subprocess": subprocess}
        exec("def _check_domain_reachable(" + fn_src, ns)
        check_fn = ns["_check_domain_reachable"]

    class _Proc:
        def __init__(self, stdout: str, stderr: str = ""):
            self.stdout = stdout
            self.stderr = stderr

    for code, expected in (("200", True), ("301", True), ("404", True), ("500", False), ("502", False), ("503", False), ("504", False)):
        monkeypatch.setattr(subprocess, "run", lambda *a, _c=code, **k: _Proc(_c))
        res = check_fn("example.com")
        assert res["reachable"] is expected, (code, res)
        assert res["status_code"] == int(code)
        if not expected:
            assert "error" in res


def _run_nextcloud_db_init_scenario(
    tmp_path: Path,
    *,
    secret_initial: str | None,
    config_initial: dict | None,
) -> dict:
    """Run the actual nextcloud-db-init bash script with mocked php, psql, pwgen."""
    nextcloud = _read("modules", "nextcloud.nix")
    unit_section = nextcloud.split("systemd.services.nextcloud-db-init", 1)[1].split("systemd.services.nextcloud-init", 1)[0]
    script = _extract_nix_indented_script(unit_section)

    # Substitute Nix PHP path, secret path, and config path for isolated test dir.
    secret_file = tmp_path / "secrets" / "nextclouddb"
    nc_config = tmp_path / "nextcloud" / "config" / "config.php"
    secret_file.parent.mkdir(parents=True, exist_ok=True)
    nc_config.parent.mkdir(parents=True, exist_ok=True)

    if secret_initial is not None:
        secret_file.write_text(secret_initial + "\n", encoding="utf-8")
    if config_initial is not None:
        nc_config.write_text("<?php\n// placeholder\n", encoding="utf-8")

    cfg_json = tmp_path / "cfg.json"
    cfg_json.write_text("null" if config_initial is None else __import__("json").dumps(config_initial), encoding="utf-8")
    psql_log = tmp_path / "psql.log"

    fake_bin = tmp_path / "bin"
    php_bin_dir = tmp_path / "php"
    fake_bin.mkdir(exist_ok=True)
    php_bin_dir.mkdir(exist_ok=True)

    # Mock pwgen -> deterministic strong password
    pwgen = fake_bin / "pwgen"
    pwgen.write_text("#!/usr/bin/env bash\necho 'GENERATED_RANDOM_PASSWORD_64_CHARS_0123456789abcdefghijklmnopqrstuv'\n", encoding="utf-8")
    pwgen.chmod(0o755)

    # Mock psql -> record stdin and argv
    psql = fake_bin / "psql"
    psql.write_text(
        f"#!/usr/bin/env bash\n"
        f"echo \"ARGS: $*\" >> {psql_log}\n"
        f"cat >> {psql_log}\n"
        f"echo '---' >> {psql_log}\n",
        encoding="utf-8",
    )
    psql.chmod(0o755)

    # Mock php -> emulates the exact read/write CLI calls from nextcloud-db-init
    mock_php = php_bin_dir / "php"
    mock_php.write_text(
        f"""#!{sys.executable}
import json, os, stat, sys
from pathlib import Path

code = sys.argv[2]
if "CONFIG_HAS_PG=1" in code:
    cfg = json.loads(Path({str(cfg_json)!r}).read_text())
    if not isinstance(cfg, dict):
        sys.exit(0)
    if str(cfg.get("dbtype", "")).lower() != "pgsql":
        sys.exit(0)
    out = (
        "CONFIG_HAS_PG=1\\0"
        + "CFG_DB_USER=" + str(cfg.get("dbuser", "")) + "\\0"
        + "CFG_DB_NAME=" + str(cfg.get("dbname", "")) + "\\0"
        + "CFG_DB_PASS=" + str(cfg.get("dbpassword", "")) + "\\0"
        + "CFG_DB_HOST=" + str(cfg.get("dbhost", "localhost")) + "\\0"
    )
    sys.stdout.buffer.write(out.encode("utf-8"))
elif "CONFIG = " in code:
    cfg_path = Path(sys.argv[3])
    new_pass = sys.argv[4]
    new_host = sys.argv[5]
    cfg = json.loads(Path({str(cfg_json)!r}).read_text())
    st = cfg_path.stat()
    cfg["dbpassword"] = new_pass
    cfg["dbhost"] = new_host
    cfg_path.write_text("<?php\\n$CONFIG = " + json.dumps(cfg) + ";\\n", encoding="utf-8")
    os.chmod(cfg_path, stat.S_IMODE(st.st_mode))
    Path({str(cfg_json)!r}).write_text(json.dumps(cfg), encoding="utf-8")
""",
        encoding="utf-8",
    )
    mock_php.chmod(0o755)

    script = script.replace("${config.sovran_systemsOS.phpPackage}/bin/php", str(mock_php))
    script = script.replace('SECRET_FILE="/var/lib/secrets/nextclouddb"', f'SECRET_FILE="{secret_file}"')
    script = script.replace('NC_CONFIG="/var/lib/www/nextcloud/config/config.php"', f'NC_CONFIG="{nc_config}"')

    env = os.environ.copy()
    env["PATH"] = f"{fake_bin}:{env.get('PATH', '/usr/bin:/bin')}"
    proc = subprocess.run(["bash", "-c", script], env=env, text=True, capture_output=True, check=False)
    assert proc.returncode == 0, f"Script failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"

    return {
        "secret": secret_file.read_text(encoding="utf-8").strip() if secret_file.exists() else None,
        "config": __import__("json").loads(cfg_json.read_text(encoding="utf-8")),
        "psql_log": psql_log.read_text(encoding="utf-8") if psql_log.exists() else "",
    }


def test_nextcloud_db_init_all_upgrade_scenarios(tmp_path: Path) -> None:
    # 1. Fresh install (no config.php, no secret file)
    r = _run_nextcloud_db_init_scenario(tmp_path / "fresh", secret_initial=None, config_initial=None)
    assert r["secret"].startswith("GENERATED_RANDOM_PASSWORD_")
    assert "db_user=ncusr" in r["psql_log"]
    assert "CREATE DATABASE nextclouddb WITH OWNER %I" in r["psql_log"]

    # 2. Normal SovranOS install (config.php matches secret file)
    r = _run_nextcloud_db_init_scenario(
        tmp_path / "normal",
        secret_initial="matchingpass123",
        config_initial={"dbtype": "pgsql", "dbuser": "ncusr", "dbname": "nextclouddb", "dbpassword": "matchingpass123", "dbhost": "localhost"},
    )
    assert r["secret"] == "matchingpass123"
    assert r["config"]["dbpassword"] == "matchingpass123"
    assert r["config"]["dbhost"] == "localhost"
    assert "db_user=ncusr" in r["psql_log"]
    assert "db_pass=matchingpass123" in r["psql_log"]

    # 3. Drifted password (config.php differs from /var/lib/secrets/nextclouddb)
    r = _run_nextcloud_db_init_scenario(
        tmp_path / "drifted",
        secret_initial="oldsecret",
        config_initial={"dbtype": "pgsql", "dbuser": "ncusr", "dbname": "nextclouddb", "dbpassword": "actual_pass'with\"quotes$1", "dbhost": "localhost"},
    )
    assert r["secret"] == "actual_pass'with\"quotes$1"
    assert "db_pass=actual_pass'with\"quotes$1" in r["psql_log"]

    # 4. Pre-SovranOS install with custom DB user (e.g. 'nextcloud') and md5/legacy password
    r = _run_nextcloud_db_init_scenario(
        tmp_path / "preexisting_custom_user",
        secret_initial=None,
        config_initial={"dbtype": "pgsql", "dbuser": "nextcloud", "dbname": "nextcloud", "dbpassword": "legacy_pass", "dbhost": "127.0.0.1"},
    )
    assert "db_user=nextcloud" in r["psql_log"]
    assert "db_pass=legacy_pass" in r["psql_log"]
    # Does not overwrite custom config.php
    assert r["config"]["dbpassword"] == "legacy_pass"

    # 5. Pre-SovranOS install with empty DB password (worked only under old trust auth)
    r = _run_nextcloud_db_init_scenario(
        tmp_path / "preexisting_empty_pass",
        secret_initial=None,
        config_initial={"dbtype": "pgsql", "dbuser": "nextcloud", "dbname": "nextcloud", "dbpassword": "", "dbhost": "localhost"},
    )
    assert r["config"]["dbpassword"].startswith("GENERATED_RANDOM_PASSWORD_")
    assert "db_user=nextcloud" in r["psql_log"]
    assert f"db_pass={r['config']['dbpassword']}" in r["psql_log"]

    # 6. Pre-SovranOS install using Unix socket dbhost (/run/postgresql)
    r = _run_nextcloud_db_init_scenario(
        tmp_path / "preexisting_unix_socket",
        secret_initial=None,
        config_initial={"dbtype": "pgsql", "dbuser": "ncusr", "dbname": "nextclouddb", "dbpassword": "sockpass", "dbhost": "/run/postgresql"},
    )
    assert r["config"]["dbhost"] == "127.0.0.1"
    assert r["config"]["dbpassword"] == "sockpass"
    assert "db_user=ncusr" in r["psql_log"]
    assert "db_pass=sockpass" in r["psql_log"]

    # 7. Pre-existing non-PostgreSQL Nextcloud (e.g. sqlite) leaves config.php untouched
    r = _run_nextcloud_db_init_scenario(
        tmp_path / "sqlite",
        secret_initial="sec123",
        config_initial={"dbtype": "sqlite"},
    )
    assert r["config"] == {"dbtype": "sqlite"}
    assert r["secret"] == "sec123"
