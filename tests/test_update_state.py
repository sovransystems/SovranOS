"""Regression tests for Hub update completion and polling recovery."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


_REPO_ROOT = Path(__file__).resolve().parents[1]
_APP_PARENT = _REPO_ROOT / "app"
if str(_APP_PARENT) not in sys.path:
    sys.path.insert(0, str(_APP_PARENT))

from sovranos_hub.update_state import (  # noqa: E402
    effective_update_status,
    reboot_is_pending,
)


# Real store paths observed on the incident machine that prompted this rework.
RUNNING_GENERATION = (
    "84rsiqi66nc68jbikd26ms50ap831xf8-nixos-system-nixos-26.11.20260817.ec2d622"
)
PREVIOUS_GENERATION = (
    "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-nixos-system-nixos-26.11.20260816.old"
)
# What the stale Hub log still claimed was staged: a two-week-old update cycle.
HUB_LOG_GENERATION = (
    "yis0saq6p8fhqcaii0h2yzqf0blhdwns-nixos-system-nixos-26.11.20260804.e72e4f2"
)


class TestRebootPendingState(unittest.TestCase):
    """Reboot-pending state is derived from NixOS, not from Hub marker files.

    The system profile (what boots next) is compared against
    /run/current-system (what is running).  This stays correct no matter
    which tool performed the update: Hub "Update System", a terminal
    ``nixos-rebuild``, or an SSH support session.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.store = root / "store"
        self.store.mkdir()
        # /nix/var/nix/profiles/system is a two-hop chain: the diagnostics on
        # the incident box showed ``system`` -> ``system-148-link`` -> store.
        self.profile = root / "system"
        self.profile_entry = root / "system-148-link"
        # /run/current-system links straight to the running store path.
        self.current = root / "current-system"

    def _store_dir(self, name: str) -> str:
        path = self.store / name
        path.mkdir(exist_ok=True)
        return str(path)

    def _stage(self, booted: str, running: str) -> None:
        """Stage ``booted`` as the boot default with ``running`` live."""
        os.symlink(self._store_dir(booted), self.profile_entry)
        os.symlink(self.profile_entry, self.profile)
        os.symlink(self._store_dir(running), self.current)

    def test_hub_update_staged_and_not_yet_rebooted_is_pending(self):
        self._stage(booted=RUNNING_GENERATION, running=PREVIOUS_GENERATION)
        self.assertTrue(
            reboot_is_pending(str(self.profile), str(self.current))
        )

    def test_staged_generation_booted_is_no_longer_pending(self):
        self._stage(booted=RUNNING_GENERATION, running=RUNNING_GENERATION)
        self.assertFalse(
            reboot_is_pending(str(self.profile), str(self.current))
        )

    def test_terminal_switch_needs_no_reboot(self):
        # nixos-rebuild switch moves the profile AND current-system together.
        self._stage(booted=RUNNING_GENERATION, running=RUNNING_GENERATION)
        self.assertFalse(
            reboot_is_pending(str(self.profile), str(self.current))
        )

    def test_rollback_leaves_nothing_pending(self):
        # nixos-rebuild switch --rollback points both at the rollback target.
        self._stage(booted=PREVIOUS_GENERATION, running=PREVIOUS_GENERATION)
        self.assertFalse(
            reboot_is_pending(str(self.profile), str(self.current))
        )

    def test_unverifiable_state_is_never_a_reboot_demand(self):
        # No profile and no running system readable: the Hub must not nag
        # about a reboot it cannot substantiate.
        self.assertFalse(
            reboot_is_pending(str(self.profile), str(self.current))
        )

    def test_stale_hub_marker_clears_after_terminal_updates(self):
        """The exact incident: terminal-updated machine, frozen Hub marker.

        The user's last Hub update (old updater, weeks prior) left
        REBOOT_REQUIRED behind.  Every update since ran in a terminal and
        never touched the Hub's files, so the log still records a staged
        generation from 2026-08-04 while the machine runs a 2026-08-17
        build.  With the profile and the running system in agreement, the
        stale claim must reconcile to IDLE regardless of anything the old
        marker/log files say.
        """
        root = Path(self.tmp.name)
        log = root / "sovran-hub-update.log"
        log.write_text(
            "Done. The new configuration is "
            f"/nix/store/{HUB_LOG_GENERATION}\n"
            "✓ Update staged successfully\n",
            encoding="utf-8",
        )
        # Deliberately no sovran-hub-update.generation marker: the updater
        # that produced this state predates the marker feature.
        self.assertFalse(
            (root / "sovran-hub-update.generation").exists()
        )

        self._stage(booted=RUNNING_GENERATION, running=RUNNING_GENERATION)
        self.assertEqual(
            effective_update_status(
                "REBOOT_REQUIRED", str(self.profile), str(self.current)
            ),
            "IDLE",
        )

    def test_genuine_pending_reboot_claim_survives(self):
        # A staged generation that has NOT been booted yet: the claim is
        # true and must keep surfacing until the reboot really happens.
        self._stage(booted=RUNNING_GENERATION, running=PREVIOUS_GENERATION)
        self.assertEqual(
            effective_update_status(
                "REBOOT_REQUIRED", str(self.profile), str(self.current)
            ),
            "REBOOT_REQUIRED",
        )

    def test_other_statuses_pass_through_unchanged(self):
        self._stage(booted=RUNNING_GENERATION, running=RUNNING_GENERATION)
        for status in ("RUNNING", "FAILED", "SUCCESS", "IDLE"):
            self.assertEqual(
                effective_update_status(
                    status, str(self.profile), str(self.current)
                ),
                status,
            )


class TestUpdatePollingWiring(unittest.TestCase):
    """Guard the browser failure modes that caused a permanent spinner."""

    @classmethod
    def setUpClass(cls):
        js_dir = _REPO_ROOT / "app" / "sovranos_hub" / "static" / "js"
        cls.update_js = (js_dir / "update.js").read_text(encoding="utf-8")
        cls.rebuild_js = (js_dir / "rebuild.js").read_text(encoding="utf-8")
        cls.helpers_js = (js_dir / "helpers.js").read_text(encoding="utf-8")
        cls.events_js = (js_dir / "events.js").read_text(encoding="utf-8")
        cls.template = (
            _REPO_ROOT / "app" / "sovranos_hub" / "templates" / "index.html"
        ).read_text(encoding="utf-8")

    def test_status_fetches_have_an_abort_timeout(self):
        self.assertIn("function apiFetchWithTimeout", self.helpers_js)
        self.assertIn("new AbortController()", self.helpers_js)
        self.assertIn("controller.abort()", self.helpers_js)
        self.assertIn("apiFetchWithTimeout(", self.update_js)
        self.assertIn("STATUS_POLL_FETCH_TIMEOUT", self.update_js)

    def test_async_update_polls_cannot_overlap(self):
        self.assertIn("_updatePollInFlight", self.update_js)
        self.assertIn(
            "if (_updateFinished || _updatePollInFlight) return;", self.update_js
        )
        self.assertIn("finally", self.update_js)

    def test_connection_failure_has_explicit_non_running_ui(self):
        self.assertIn("showUpdateStatusUnavailable", self.update_js)
        self.assertIn("Update status unavailable", self.update_js)
        self.assertIn("Retry Status", self.template)
        self.assertIn("retryUpdateStatus", self.events_js)

    def test_rdp_or_tab_resume_forces_reconciliation(self):
        self.assertIn("resumeUpdateStatusAfterInterruption", self.events_js)
        self.assertIn('window.addEventListener("focus"', self.events_js)
        self.assertIn('document.addEventListener("visibilitychange"', self.events_js)

    def test_verbose_log_rendering_is_bounded(self):
        self.assertIn("UPDATE_VISIBLE_LOG_MAX_CHARS", self.update_js)
        self.assertIn("document.createTextNode(text)", self.update_js)
        self.assertNotIn("$modalLog.textContent += text", self.update_js)

    def test_page_reload_restores_running_or_completed_update(self):
        self.assertIn("restoreUpdateModalIfNeeded", self.update_js)
        self.assertIn("await restoreUpdateModalIfNeeded();", self.events_js)
        self.assertIn('current.result === "reboot_required"', self.update_js)

    def test_all_javascript_remains_syntax_valid(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not available in this test environment")
        for script in (
            _REPO_ROOT / "app" / "sovranos_hub" / "static" / "js"
        ).glob("*.js"):
            result = subprocess.run(
                [node, "--check", str(script)], capture_output=True, text=True
            )
            self.assertEqual(result.returncode, 0, result.stderr)


class TestUpdateScriptOutcome(unittest.TestCase):
    """Run the real update script from sovran-hub.nix against a fake machine.

    The script is lifted out of the Nix module verbatim; only its two Nix
    interpolations and the absolute paths it touches are redirected into a
    temporary directory, and nix / nixos-rebuild / flatpak are stubbed.
    """

    HUB_NIX = _REPO_ROOT / "modules" / "core" / "sovran-hub.nix"

    @staticmethod
    def _nix_string(source: str, binding: str) -> str:
        start = source.index(binding)
        start = source.index("''\n", start) + 3
        return source[start:source.index("\n  '';", start)]

    def setUp(self):
        if not shutil.which("bash"):
            self.skipTest("bash is not available in this test environment")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.profile = self.root / "profile-system"
        self.current = self.root / "current-system"
        self.status = self.root / "sovran-hub-update.status"
        self.log = self.root / "sovran-hub-update.log"
        self.old_system = self.root / "store-old-system"
        self.new_system = self.root / "store-new-system"
        self.old_system.mkdir()
        self.new_system.mkdir()
        self.profile.symlink_to(self.old_system)
        self.current.symlink_to(self.old_system)
        self.lock = self.root / "etc-nixos-flake.lock"
        self.lock_backup = self.root / "run-flake.lock.backup"
        self.legacy_marker = self.root / "sovran-hub-update.generation"
        self.lock.write_text(self.OLD_LOCK, encoding="utf-8")

        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        stubs = {
            # A real `nix flake update` rewrites flake.lock before anything is
            # built — also when it then fails part-way through.
            "nix": 'printf %s "$FAKE_NEW_LOCK" > "$FAKE_LOCK"; exit "$FAKE_FLAKE_UPDATE_RC"',
            "flatpak": "exit 0",
            # A real `nixos-rebuild boot` repoints the system profile at
            # whatever it built — the same store path when nothing changed.
            "nixos-rebuild": 'ln -sfn "$FAKE_BUILT_SYSTEM" "$FAKE_PROFILE"; exit "$FAKE_REBUILD_RC"',
        }
        for name, body in stubs.items():
            stub = bin_dir / name
            stub.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
            stub.chmod(0o755)

        source = self.HUB_NIX.read_text(encoding="utf-8")
        script = self._nix_string(source, "update-script = pkgs.writeShellScript")
        prelude = self._nix_string(source, "nix-self-heal-prelude =")
        script = script.replace("${nix-self-heal-prelude}", prelude)
        script = re.sub(r"\$\{lib\.makeBinPath \[[^\]]*\]\}", str(bin_dir), script)
        self.assertNotIn("${", script, "unhandled Nix interpolation in the update script")
        for path, replacement in {
            "/var/log/sovran-hub-update": str(self.root / "sovran-hub-update"),
            "/nix/var/nix/profiles/system": str(self.profile),
            "/run/current-system": str(self.current),
            "/etc/nixos/flake.lock": str(self.lock),
            "/run/sovran-hub-update.flake.lock": str(self.lock_backup),
        }.items():
            self.assertIn(path, script)
            script = script.replace(path, replacement)
        self.script = self.root / "sovran-hub-update.sh"
        self.script.write_text(script, encoding="utf-8")

    OLD_LOCK = '{"nodes": {"Sovran_Systems": {"locked": {"rev": "old-release"}}}}\n'
    NEW_LOCK = '{"nodes": {"Sovran_Systems": {"locked": {"rev": "new-release"}}}}\n'

    def _run(self, built: Path, rebuild_rc: int = 0,
             flake_update_rc: int = 0) -> subprocess.CompletedProcess:
        env = dict(
            os.environ,
            FAKE_BUILT_SYSTEM=str(built),
            FAKE_PROFILE=str(self.profile),
            FAKE_REBUILD_RC=str(rebuild_rc),
            FAKE_LOCK=str(self.lock),
            FAKE_NEW_LOCK=self.NEW_LOCK,
            FAKE_FLAKE_UPDATE_RC=str(flake_update_rc),
        )
        return subprocess.run(
            ["bash", str(self.script)], env=env, capture_output=True, text=True, timeout=60
        )

    def test_update_that_stages_a_new_system_requires_a_reboot(self):
        result = self._run(built=self.new_system)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.status.read_text().strip(), "REBOOT_REQUIRED")
        self.assertIn("Reboot required", self.log.read_text())
        self.assertTrue(reboot_is_pending(str(self.profile), str(self.current)))
        self.assertEqual(
            effective_update_status("REBOOT_REQUIRED", str(self.profile), str(self.current)),
            "REBOOT_REQUIRED",
        )

    def test_update_that_rebuilds_the_running_system_needs_no_reboot(self):
        # Upstream changed, but nothing this machine is built from did.  The
        # old script wrote REBOOT_REQUIRED, the Hub reconciled that to IDLE
        # (nothing is staged), and the dialog reported "Update failed".
        result = self._run(built=self.old_system)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.status.read_text().strip(), "SUCCESS")
        log = self.log.read_text()
        self.assertIn("no restart needed", log)
        self.assertNotIn("Reboot required", log)
        self.assertEqual(
            effective_update_status("SUCCESS", str(self.profile), str(self.current)),
            "SUCCESS",
        )

    def test_failed_rebuild_is_reported_as_failed(self):
        result = self._run(built=self.old_system, rebuild_rc=1)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.status.read_text().strip(), "FAILED")

    def _no_leftovers(self):
        self.assertFalse(self.lock_backup.exists(), "flake.lock backup left behind")
        self.assertEqual(
            sorted(p.name for p in self.root.glob("etc-nixos-flake.lock*")),
            [self.lock.name],
        )

    def test_failed_rebuild_puts_flake_lock_back(self):
        # `nix flake update` already moved flake.lock to the new release when
        # the build fails.  Left like that, the next Hub rebuild (enabling a
        # feature) builds the release that just failed, and the update check
        # sees "locked == latest" for a machine that never changed.
        result = self._run(built=self.old_system, rebuild_rc=1)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.lock.read_text(), self.OLD_LOCK)
        self.assertIn("flake.lock restored", self.log.read_text())
        self._no_leftovers()

    def test_failed_flake_update_puts_flake_lock_back(self):
        result = self._run(built=self.old_system, flake_update_rc=1)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.status.read_text().strip(), "FAILED")
        self.assertEqual(self.lock.read_text(), self.OLD_LOCK)
        self._no_leftovers()

    def test_successful_update_keeps_the_new_flake_lock(self):
        for built in (self.new_system, self.old_system):
            with self.subTest(staged=built.name):
                self.lock.write_text(self.OLD_LOCK, encoding="utf-8")
                result = self._run(built=built)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(self.lock.read_text(), self.NEW_LOCK)
                self.assertNotIn("flake.lock restored", self.log.read_text())
                self._no_leftovers()

    def test_stale_backup_from_an_interrupted_run_is_never_restored(self):
        # A backup left by a run that was killed belongs to that run.  Only a
        # backup taken by THIS run may be put back.
        self.lock_backup.write_text("stale backup from an earlier run\n", encoding="utf-8")
        result = self._run(built=self.old_system, rebuild_rc=1)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.lock.read_text(), self.OLD_LOCK)
        self._no_leftovers()

    def test_failure_without_a_flake_lock_does_not_invent_one(self):
        self.lock.unlink()
        result = self._run(built=self.old_system, flake_update_rc=1)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.status.read_text().strip(), "FAILED")
        # The stub wrote a lock, as a real `nix flake update` would; there was
        # no earlier one to go back to, so it is left alone.
        self.assertEqual(self.lock.read_text(), self.NEW_LOCK)
        self._no_leftovers()

    def test_legacy_generation_marker_is_removed(self):
        self.legacy_marker.write_text("/nix/store/old\n", encoding="utf-8")
        # A successful, staged update is exactly when older updaters wrote it.
        result = self._run(built=self.new_system)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.legacy_marker.exists())


if __name__ == "__main__":
    unittest.main()
