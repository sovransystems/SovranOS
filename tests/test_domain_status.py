"""Domain and port status on computers set up by the old installer."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "app"))

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from sovranos_hub import priv_helper, server  # noqa: E402
from sovranos_hub.routers import domains, matrix, nwc  # noqa: E402
from test_priv_helper import _start_test_server  # noqa: E402

VAULT = "vaultwarden.service"
DOMAIN = "vault.example.com"


@pytest.fixture
def domains_dir(tmp_path, monkeypatch):
    path = tmp_path / "domains"
    path.mkdir()
    monkeypatch.setattr(server, "DOMAINS_DIR", str(path))
    monkeypatch.setattr(domains, "DOMAINS_DIR", str(path))
    return path


@pytest.fixture
def locked_files(domains_dir, tmp_path, monkeypatch):
    """Domain files the Hub's own user may not open, and a real helper that can."""
    if os.geteuid() == 0:
        pytest.skip("root can open every file")
    for key in ("vaultwarden", "matrix", "lightning"):
        (domains_dir / key).write_text(DOMAIN + "\n")
        (domains_dir / key).chmod(0)
    paths = {str(domains_dir / key) for key in ("vaultwarden", "matrix", "lightning")}
    monkeypatch.setattr(priv_helper, "ALLOWED_SECRET_PATHS", frozenset(paths))

    # Stands in for root: the test helper runs as the same user as the test.
    def read_as_root(self, params):
        assert params["path"] in paths
        path = Path(params["path"])
        if not path.exists():
            return {"exists": False, "content": ""}
        return {"exists": True, "content": DOMAIN + "\n"}

    monkeypatch.setattr(priv_helper.PrivHelperDispatcher, "_op_read_secret", read_as_root)
    srv, _, sock = _start_test_server(tmp_path)
    monkeypatch.setenv(priv_helper.SOCKET_ENV_VAR, sock)
    yield domains_dir
    srv.stop()


@pytest.fixture
def client(monkeypatch):
    """A signed-in Hub with VaultWarden running and all ports open."""
    from sovranos_hub import systemctl

    monkeypatch.setattr(server, "_is_authenticated", lambda *a, **k: True)
    monkeypatch.setattr(server, "load_config", lambda: {"services": [{
        "name": "VaultWarden", "unit": VAULT, "type": "system",
        "icon": "vaultwarden", "enabled": True, "category": "apps"}]})
    monkeypatch.setattr(server, "_read_hub_overrides", lambda: ({}, None))
    monkeypatch.setattr(systemctl, "active_states",
                        lambda units: {(s, u): "active" for s, us in units.items() for u in us})
    monkeypatch.setattr(systemctl, "is_active", lambda *a, **k: "active")
    monkeypatch.setattr(server, "_check_port_status", lambda *a: "listening")
    monkeypatch.setattr(server, "_resolve_all_addresses", lambda d: ["127.0.0.1"])
    monkeypatch.setattr(server, "_save_internal_ip", lambda ip: None)
    monkeypatch.setattr(server, "_domain_reachability_cache", {
        DOMAIN: {"reachable": True, "status_code": 200, "checked_at": time.time()}})
    return TestClient(server.app, client=("127.0.0.1", 50000))


def _tile_and_detail(client):
    return client.get("/api/services").json()[0], client.get(f"/api/service-detail/{VAULT}").json()


def test_domain_in_a_locked_file_is_still_found(locked_files, client):
    tile, detail = _tile_and_detail(client)
    assert tile["domain"] == detail["domain"] == DOMAIN
    assert tile["domain_reachability"] == "reachable"
    assert tile["health"] == detail["health"] == "healthy"
    assert [s["status"] for s in detail["domain_check_steps"]] == ["ok", "ok", "ok"]


def test_tile_and_detail_agree_when_no_domain_is_set(domains_dir, client):
    tile, detail = _tile_and_detail(client)
    assert detail["domain"] is None
    assert tile["health"] == detail["health"] == "needs_attention"


def test_domain_list_survives_locked_files(locked_files, client):
    answer = client.get("/api/domains/status")
    assert answer.status_code == 200
    assert answer.json()["domains"]["vaultwarden"] == DOMAIN
    assert answer.json()["domains"]["wordpress"] is None


def test_conflicting_domain_in_a_locked_file_is_noticed(locked_files):
    assert domains._check_domain_conflict("lightning", DOMAIN) in ("matrix", "vaultwarden")


def test_locked_file_without_helper_stays_an_error(domains_dir, monkeypatch):
    if os.geteuid() == 0:
        pytest.skip("root can open every file")
    monkeypatch.delenv(priv_helper.SOCKET_ENV_VAR, raising=False)
    path = domains_dir / "matrix"
    path.write_text(DOMAIN)
    path.chmod(0)
    with pytest.raises(PermissionError):
        priv_helper.read_domain_file(str(path))


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node.js")
@pytest.mark.parametrize("answers, verdict", [
    ([None, "reachable"], "are open"),             # first service has no domain
    (["unreachable", "reachable"], "are open"),    # one broken site, ports fine
    (["checking", "unreachable"], "Checking"),
    (["unreachable"], "are not open"),
    ([None], "Add a domain"),
])
def test_router_card_only_blames_ports_after_a_failed_check(answers, verdict):
    source = (REPO / "app/sovranos_hub/static/js/dashboard.js").read_text()
    start = source.index("  function portsVerdict(")
    function = source[start:source.index("\n  }\n", start) + 5]
    tiles = [{"enabled": True, "domain_reachability": a} for a in answers]
    script = f"{function}\nconsole.log(portsVerdict({json.dumps(tiles)}).text)"
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    assert verdict in out.stdout


def test_every_domain_file_is_read_the_same_way():
    """A plain open() would bring the false "No domain configured" back."""
    for name in ("server.py", "routers/services.py", "routers/features.py",
                 "routers/domains.py", "routers/matrix.py", "routers/nwc.py"):
        source = (REPO / "app/sovranos_hub" / name).read_text()
        for bad in ("open(domain_path, \"r\")", "open(domain_path_feat", "open(MATRIX_DOMAINS_FILE",
                    "open(NWC_DOMAIN_FILE", "open(os.path.join(DOMAINS_DIR", "open(path, \"r\")"):
            assert bad not in source, (name, bad)


def test_old_domain_files_are_made_readable_at_boot():
    rules = (REPO / "modules/core/caddy.nix").read_text()
    assert '"z /var/lib/domains/* 0644 - - -"' in rules
