"""Tests for Issue #438 — single-drive (full & pruned) Bitcoin Node installation.

Covers:
  - Pure storage planning & role-state.nix rendering extracted from iso/installer.py
  - Headless installer CLI argument & validation checks (iso/sovran-install-headless.sh)
  - NixOS module option & conditional Second_Drive / pruning invariants
  - SovranOS Hub & priv_helper SOVRAN_BITCOIN_DATADIR resolution
"""

from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

_REPO_ROOT = Path(__file__).resolve().parents[1]
_APP_PARENT = _REPO_ROOT / "app"
if str(_APP_PARENT) not in sys.path:
    sys.path.insert(0, str(_APP_PARENT))

INSTALLER_PY = _REPO_ROOT / "iso/installer.py"
HEADLESS_SH = _REPO_ROOT / "iso/sovran-install-headless.sh"
ROLES_NIX = _REPO_ROOT / "modules/core/roles.nix"
ROLE_LOGIC_NIX = _REPO_ROOT / "modules/core/role-logic.nix"
BTC_INTEGRATION_NIX = _REPO_ROOT / "modules/sovran-bitcoin-integration.nix"
WALLET_AUTOCONNECT_NIX = _REPO_ROOT / "modules/wallet-autoconnect.nix"
HUB_NIX = _REPO_ROOT / "modules/core/sovran-hub.nix"
BACKUP_SH = _REPO_ROOT / "app/sovranos_hub/scripts/sovran-hub-backup.sh"


def _load_installer_helpers() -> dict:
    """Extract pure helper functions and size constants from iso/installer.py
    without importing GTK/Adwaita (unavailable in headless CI)."""
    source = INSTALLER_PY.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(INSTALLER_PY))
    wanted_assigns = {"BYTES_256GB", "BYTES_2TB", "DEFAULT_PRUNE_MIB", "MIN_PRUNE_MIB"}
    wanted_funcs = {
        "human_size",
        "nix_string",
        "can_select_role",
        "plan_bitcoin_storage",
        "render_role_state",
    }

    selected = []
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
            if any(t in wanted_assigns for t in targets):
                selected.append(node)
        elif isinstance(node, ast.FunctionDef) and node.name in wanted_funcs:
            selected.append(node)

    mod = ast.Module(body=selected, type_ignores=[])
    ast.fix_missing_locations(mod)
    ns: dict = {}
    exec(compile(mod, str(INSTALLER_PY), "exec"), ns)
    return ns


_HELPERS = _load_installer_helpers()
BYTES_256GB = _HELPERS["BYTES_256GB"]
BYTES_2TB = _HELPERS["BYTES_2TB"]
DEFAULT_PRUNE_MIB = _HELPERS["DEFAULT_PRUNE_MIB"]
can_select_role = _HELPERS["can_select_role"]
plan_bitcoin_storage = _HELPERS["plan_bitcoin_storage"]
render_role_state = _HELPERS["render_role_state"]


class TestInstallerStoragePlan(unittest.TestCase):
    def test_single_drive_node_2tb_is_full_archival_on_bare_metal(self):
        plan = plan_bitcoin_storage(
            "Node (Bitcoin-only)",
            BYTES_2TB,
            data_disk=None,
            virtualization=None,
        )
        self.assertTrue(plan["allowed"])
        self.assertTrue(plan["single_drive"])
        self.assertIsNone(plan["prune_mib"])
        self.assertIn("/var/lib/bitcoind", plan["summary"])
        self.assertIn("full", plan["summary"].lower())

    def test_single_drive_node_under_2tb_rejected_on_bare_metal(self):
        plan = plan_bitcoin_storage(
            "Node (Bitcoin-only)",
            BYTES_256GB,
            data_disk=None,
            virtualization=None,
        )
        self.assertFalse(plan["allowed"])
        self.assertFalse(plan["single_drive"])
        self.assertIsNone(plan["prune_mib"])
        self.assertIn("2 TB", plan["error"])
        self.assertIn("VM", plan["error"])

    def test_single_drive_node_256gb_allowed_pruned_in_vm(self):
        plan = plan_bitcoin_storage(
            "Node (Bitcoin-only)",
            BYTES_256GB,
            data_disk=None,
            virtualization="kvm",
        )
        self.assertTrue(plan["allowed"])
        self.assertTrue(plan["single_drive"])
        self.assertEqual(plan["prune_mib"], DEFAULT_PRUNE_MIB)
        self.assertGreaterEqual(plan["prune_mib"], 550)
        self.assertIn("vm testing only", plan["summary"].lower())
        self.assertIn("Electrs", plan["summary"])

    def test_two_drive_node_preserves_second_drive_layout(self):
        plan = plan_bitcoin_storage(
            "Node (Bitcoin-only)",
            BYTES_256GB,
            data_disk="sdb",
            data_size=4 * 10**12,
            virtualization=None,
        )
        self.assertTrue(plan["allowed"])
        self.assertFalse(plan["single_drive"])
        self.assertIsNone(plan["prune_mib"])
        self.assertIn("/dev/sdb", plan["summary"])

    def test_desktop_only_never_sets_bitcoin_storage(self):
        plan = plan_bitcoin_storage("Desktop Only", BYTES_256GB, data_disk=None)
        self.assertTrue(plan["allowed"])
        self.assertFalse(plan["single_drive"])
        self.assertIsNone(plan["prune_mib"])
        self.assertEqual(plan["summary"], "")

    def test_role_gating_enforces_vm_only_pruned_sovereignty_policy(self):
        # Bare metal with 1x 512 GB disk: Desktop OK, Node & Server+Desktop blocked
        self.assertTrue(can_select_role("Desktop Only", [512 * 1024**3], virtualization=None))
        self.assertFalse(can_select_role("Node (Bitcoin-only)", [512 * 1024**3], virtualization=None))
        self.assertFalse(can_select_role("Server+Desktop", [512 * 1024**3], virtualization=None))

        # Bare metal with 1x 2 TB disk: Node allowed (full archival!), Server+Desktop still needs 2 drives
        self.assertTrue(can_select_role("Node (Bitcoin-only)", [BYTES_2TB], virtualization=None))
        self.assertFalse(can_select_role("Server+Desktop", [BYTES_2TB], virtualization=None))

        # Bare metal with 2 drives: all roles allowed
        self.assertTrue(can_select_role("Node (Bitcoin-only)", [BYTES_256GB, BYTES_2TB], virtualization=None))
        self.assertTrue(can_select_role("Server+Desktop", [BYTES_256GB, BYTES_2TB], virtualization=None))

        # VM with 1x 256 GB disk: Node allowed (VM testing-only pruned), Server+Desktop still needs 2 drives
        self.assertTrue(can_select_role("Node (Bitcoin-only)", [BYTES_256GB], virtualization="kvm"))
        self.assertFalse(can_select_role("Server+Desktop", [BYTES_256GB], virtualization="kvm"))

        # VM with tiny 64 GB disk: Node blocked
        self.assertFalse(can_select_role("Node (Bitcoin-only)", [64 * 1024**3], virtualization="kvm"))

    def test_installer_shows_explicit_sovereignty_warning_for_vm_pruned(self):
        source = INSTALLER_PY.read_text(encoding="utf-8")
        self.assertIn("Pruned Node — VM Testing Only", source)
        self.assertIn("Continue (VM Testing Only)", source)
        self.assertIn("Reduced sovereignty consequences", source)


class TestRenderRoleState(unittest.TestCase):
    def test_single_drive_full_node_role_state(self):
        out = render_role_state(
            role="Node (Bitcoin-only)",
            boot_disk="nvme0n1",
            boot_mode="uefi",
            virtualization=None,
            single_drive_bitcoin=True,
            bitcoin_prune_mib=None,
        )
        self.assertIn("sovran_systemsOS.roles.node = lib.mkDefault true;", out)
        self.assertIn("sovran_systemsOS.bitcoin.singleDrive = lib.mkDefault true;", out)
        self.assertNotIn("sovran_systemsOS.bitcoin.pruneMiB", out)

    def test_single_drive_pruned_node_vm_role_state(self):
        out = render_role_state(
            role="Node (Bitcoin-only)",
            boot_disk="vda",
            boot_mode="uefi",
            virtualization="kvm",
            single_drive_bitcoin=True,
            bitcoin_prune_mib=10000,
        )
        self.assertIn("sovran_systemsOS.roles.node = lib.mkDefault true;", out)
        self.assertIn("sovran_systemsOS.bitcoin.singleDrive = lib.mkDefault true;", out)
        self.assertIn("sovran_systemsOS.bitcoin.pruneMiB = lib.mkDefault 10000;", out)
        self.assertIn("boot.loader.efi.canTouchEfiVariables = lib.mkForce false;", out)

    def test_two_drive_node_role_state_unchanged(self):
        out = render_role_state(
            role="Node (Bitcoin-only)",
            boot_disk="sda",
            boot_mode="uefi",
            virtualization=None,
            single_drive_bitcoin=False,
            bitcoin_prune_mib=None,
        )
        self.assertIn("sovran_systemsOS.roles.node = lib.mkDefault true;", out)
        self.assertNotIn("sovran_systemsOS.bitcoin.singleDrive", out)
        self.assertNotIn("sovran_systemsOS.bitcoin.pruneMiB", out)


class TestHeadlessInstaller(unittest.TestCase):
    def test_bash_syntax_is_valid(self):
        proc = subprocess.run(
            ["bash", "-n", str(HEADLESS_SH)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_help_documents_prune_and_single_drive(self):
        proc = subprocess.run(
            ["bash", str(HEADLESS_SH), "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("--prune", proc.stdout)
        self.assertIn("--prune-mib", proc.stdout)
        self.assertIn("single-drive", proc.stdout.lower())

    def test_rejects_prune_with_desktop_role(self):
        proc = subprocess.run(
            ["bash", str(HEADLESS_SH), "--disk", "/dev/null", "--role", "desktop", "--prune"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("desktop", (proc.stdout + proc.stderr).lower())

    def test_rejects_prune_mib_below_550(self):
        proc = subprocess.run(
            ["bash", str(HEADLESS_SH), "--disk", "/dev/null", "--role", "node", "--prune-mib", "100"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("550", proc.stdout + proc.stderr)

    def test_rejects_non_integer_prune_mib(self):
        proc = subprocess.run(
            ["bash", str(HEADLESS_SH), "--disk", "/dev/null", "--role", "node", "--prune-mib", "abc"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("--prune-mib", proc.stdout + proc.stderr)


class TestNixModuleInvariants(unittest.TestCase):
    def test_roles_nix_defines_bitcoin_storage_options_with_safe_defaults(self):
        text = ROLES_NIX.read_text(encoding="utf-8")
        self.assertIn("singleDrive = lib.mkOption", text)
        self.assertIn("pruneMiB = lib.mkOption", text)
        # Default must stay two-drive + unpruned for backwards compatibility
        m_sd = re.search(r"singleDrive\s*=\s*lib\.mkOption\s*\{[^}]*default\s*=\s*false;", text, re.S)
        self.assertIsNotNone(m_sd, "singleDrive must default to false")
        m_pr = re.search(r"pruneMiB\s*=\s*lib\.mkOption\s*\{[^}]*default\s*=\s*null;", text, re.S)
        self.assertIsNotNone(m_pr, "pruneMiB must default to null")

    def test_bitcoin_integration_supports_single_drive_and_pruning(self):
        text = BTC_INTEGRATION_NIX.read_text(encoding="utf-8")
        self.assertIn("/var/lib/bitcoind", text)
        self.assertIn("/var/lib/electrs", text)
        self.assertIn("/run/media/Second_Drive/BTCEcoandBackup/Bitcoin_Node", text)
        self.assertIn('mountDeps = lib.optionals (!singleDrive) [ "run-media-Second_Drive.mount" ];', text)
        self.assertIn("pruneMiB >= 550", text)
        self.assertIn("txindex = lib.mkForce false;", text)
        self.assertIn("electrs = !isPruned;", text)
        self.assertIn("SOVRAN_BITCOIN_DATADIR = btcDataDir;", text)
        self.assertIn("lib.mkIf (cfg.services.bitcoin && !singleDrive)", text)

    def test_role_logic_disables_mempool_when_pruned(self):
        text = ROLE_LOGIC_NIX.read_text(encoding="utf-8")
        self.assertIn("config.sovran_systemsOS.bitcoin.pruneMiB != null", text)
        self.assertIn("sovran_systemsOS.features.mempool = lib.mkForce false;", text)

    def test_wallet_autoconnect_gates_sparrow_when_pruned(self):
        text = WALLET_AUTOCONNECT_NIX.read_text(encoding="utf-8")
        self.assertIn("cfg.bitcoin.pruneMiB == null", text)
        self.assertIn("systemd.services.sparrow-autoconnect = lib.mkIf electrsEnabled", text)

    def test_hub_gates_electrs_and_sparrow_in_monitored_services(self):
        text = HUB_NIX.read_text(encoding="utf-8")
        self.assertIn("electrsEnabled = cfg.services.bitcoin && (cfg.bitcoin.pruneMiB == null);", text)
        self.assertIn("unit = \"electrs.service\";", text)
        self.assertIn("enabled = electrsEnabled;", text)

    def test_backup_script_excludes_var_lib_bitcoind_and_electrs(self):
        text = BACKUP_SH.read_text(encoding="utf-8")
        self.assertIn("--exclude='bitcoind/'", text)
        self.assertIn("--exclude='electrs/'", text)


class TestHubBitcoinDatadirEnv(unittest.TestCase):
    def test_priv_helper_uses_env_datadir(self):
        from sovranos_hub import priv_helper

        helper = priv_helper.PrivHelperDispatcher()
        fake_proc = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout='{"blocks": 900000, "pruned": true}',
            stderr="",
        )
        with mock.patch.dict(os.environ, {"SOVRAN_BITCOIN_DATADIR": "/var/lib/bitcoind"}):
            with mock.patch.object(helper, "_run_cmd", return_value=fake_proc) as run_mock:
                res = helper._op_get_bitcoin_sync({})
        self.assertEqual(res["info"]["blocks"], 900000)
        self.assertTrue(res["info"]["pruned"])
        called_cmd = run_mock.call_args[0][0]
        self.assertIn("-datadir=/var/lib/bitcoind", called_cmd)

    def test_priv_helper_defaults_to_second_drive_when_env_unset(self):
        from sovranos_hub import priv_helper

        helper = priv_helper.PrivHelperDispatcher()
        fake_proc = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout='{"blocks": 900000}',
            stderr="",
        )
        env = {k: v for k, v in os.environ.items() if k != "SOVRAN_BITCOIN_DATADIR"}
        with mock.patch.dict(os.environ, env, clear=True):
            with mock.patch.object(helper, "_run_cmd", return_value=fake_proc) as run_mock:
                res = helper._op_get_bitcoin_sync({})
        self.assertEqual(res["info"]["blocks"], 900000)
        called_cmd = run_mock.call_args[0][0]
        self.assertIn("-datadir=/run/media/Second_Drive/BTCEcoandBackup/Bitcoin_Node", called_cmd)


if __name__ == "__main__":
    unittest.main()
