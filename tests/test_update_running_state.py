"""An update or rebuild that is in progress must be recognised as running.

The update, rebuild and backup jobs are ``Type=oneshot`` systemd units without
``RemainAfterExit``.  systemd reports such a unit as ``activating`` for as long
as its script runs and never as ``active``.  Code that asked "is it active?"
therefore never saw a running update: the Hub would restart the machine in the
middle of one, and treated a live update as a stale leftover.

These tests run the production functions from server.py with systemd and the
filesystem replaced.
"""

from __future__ import annotations

import ast
import asyncio
import re
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "app/sovran_systemsos_web/server.py"

UPDATE_UNIT = "sovran-hub-update.service"
REBUILD_UNIT = "sovran-hub-rebuild.service"
REBOOT_UNIT = "sovran-hub-reboot.service"


class HTTPException(Exception):
    def __init__(self, status_code, detail=""):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class Harness:
    """server.py functions executed against a fake systemd."""

    def __init__(self, test, unit_states, update_status="IDLE", available=True):
        self.unit_states = unit_states
        self.update_status = update_status
        self.status_writes = []
        self.started = []
        self.tmp = tempfile.TemporaryDirectory()
        test.addCleanup(self.tmp.cleanup)
        self.log = Path(self.tmp.name) / "sovran-hub-update.log"
        self.log.write_text("building the new system...\n", encoding="utf-8")

        harness = self

        class sysctl:
            @staticmethod
            def is_active(unit, scope="system"):
                return harness.unit_states.get(unit, "inactive")

        class fake_asyncio:
            get_event_loop = staticmethod(asyncio.get_event_loop)

            class subprocess:
                DEVNULL = PIPE = None

            @staticmethod
            async def create_subprocess_exec(*cmd, **kwargs):
                harness.started.append(cmd)

                class Proc:
                    async def wait(self):
                        return 0
                return Proc()

        def write_status(status):
            harness.status_writes.append(status)
            harness.update_status = status

        wanted_server = {"_unit_is_running"}
        wanted_updates = {"api_reboot", "api_updates_run"}
        body = []
        for node in ast.parse(SERVER.read_text()).body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in wanted_server:
                node.decorator_list = []
                body.append(node)
            elif isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "_UNIT_RUNNING_STATES":
                body.append(node)
        updates_path = ROOT / "app/sovran_systemsos_web/routers/updates.py"
        for node in ast.parse(updates_path.read_text()).body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in wanted_updates:
                node.decorator_list = []
                body.append(node)
        assert {n.name for n in body if hasattr(n, "name")} == (wanted_server | wanted_updates)

        self.ns = {
            "asyncio": fake_asyncio, "sysctl": sysctl, "HTTPException": HTTPException,
            "UPDATE_UNIT": UPDATE_UNIT, "REBUILD_UNIT": REBUILD_UNIT, "REBOOT_UNIT": REBOOT_UNIT,
            "UPDATE_LOG": str(self.log),
            "_recover_stale_backup_status": lambda: False,
            "_read_backup_status": lambda: "IDLE",
            "_is_backup_genuinely_running": lambda: False,
            "_read_update_status": lambda: harness.update_status,
            "_write_update_status": write_status,
            "check_for_updates": lambda: available,
        }
        exec(compile(ast.Module(body=body, type_ignores=[]), str(SERVER), "exec"), self.ns)

    def call(self, name):
        return asyncio.run(self.ns[name]())

    def reboot_requested(self):
        return any(REBOOT_UNIT in cmd for cmd in self.started)

    def update_started(self):
        return any("start" in cmd and UPDATE_UNIT in cmd for cmd in self.started)


class TestUnitIsRunning(unittest.TestCase):
    def test_a_running_oneshot_job_is_running(self):
        for state, running in {
            "activating": True,    # what systemd reports while the job's script runs
            "active": True,
            "inactive": False,     # finished successfully
            "failed": False,
            "unknown": False,      # systemctl could not be asked
        }.items():
            with self.subTest(state=state):
                harness = Harness(self, {UPDATE_UNIT: state})
                self.assertIs(harness.ns["_unit_is_running"](UPDATE_UNIT), running)

    def test_units_really_are_oneshot_without_remain_after_exit(self):
        # The premise of this file.  If a unit stops being oneshot the states
        # above still cover it; this pins why "activating" matters today.
        hub = (ROOT / "modules/core/sovran-hub.nix").read_text()
        for unit in ("sovran-hub-update", "sovran-hub-rebuild"):
            block = hub[hub.index(f"systemd.services.{unit} = {{"):]
            block = block[:block.index("\n    };\n")]
            self.assertRegex(block, r'Type\s*=\s*"oneshot"')
            self.assertNotIn("RemainAfterExit", block)


class TestRebootIsRefusedWhileAJobRuns(unittest.TestCase):
    def test_reboot_is_refused_during_an_update(self):
        harness = Harness(self, {UPDATE_UNIT: "activating"})
        with self.assertRaises(HTTPException) as caught:
            harness.call("api_reboot")
        self.assertEqual(caught.exception.status_code, 409)
        self.assertIn("update is in progress", caught.exception.detail)
        self.assertFalse(harness.reboot_requested())

    def test_reboot_is_refused_during_a_rebuild(self):
        harness = Harness(self, {REBUILD_UNIT: "activating"})
        with self.assertRaises(HTTPException) as caught:
            harness.call("api_reboot")
        self.assertEqual(caught.exception.status_code, 409)
        self.assertIn("rebuild is in progress", caught.exception.detail)
        self.assertFalse(harness.reboot_requested())

    def test_reboot_is_allowed_when_nothing_runs(self):
        for state in ("inactive", "failed"):
            with self.subTest(state=state):
                harness = Harness(self, {UPDATE_UNIT: state, REBUILD_UNIT: state})
                self.assertEqual(harness.call("api_reboot"), {"ok": True})
                self.assertTrue(harness.reboot_requested())


class TestStartingAnUpdateWhileOneRuns(unittest.TestCase):
    def test_running_update_is_joined_not_restarted(self):
        # Previously judged "stale": the status was reset to IDLE and the live
        # log of the running update was emptied.
        harness = Harness(self, {UPDATE_UNIT: "activating"}, update_status="RUNNING")
        self.assertEqual(harness.call("api_updates_run"), {"ok": True, "status": "already_running"})
        self.assertEqual(harness.status_writes, [])
        self.assertEqual(harness.log.read_text(), "building the new system...\n")
        self.assertFalse(harness.update_started())

    def test_running_update_is_not_reported_as_up_to_date(self):
        # Step 1 of a running update has already moved flake.lock to the
        # newest revision, so the check says "nothing available".  That must
        # not be turned into "already up to date" while the build is running.
        harness = Harness(self, {UPDATE_UNIT: "activating"}, update_status="RUNNING", available=False)
        self.assertEqual(harness.call("api_updates_run")["status"], "already_running")
        self.assertEqual(harness.update_status, "RUNNING")

    def test_genuinely_stale_running_status_is_still_cleared(self):
        harness = Harness(self, {UPDATE_UNIT: "inactive"}, update_status="RUNNING")
        self.assertEqual(harness.call("api_updates_run"), {"ok": True, "status": "started"})
        self.assertEqual(harness.status_writes, ["IDLE", "RUNNING"])
        self.assertTrue(harness.update_started())


class TestNoActiveOnlyChecksRemain(unittest.TestCase):
    def test_update_and_rebuild_units_are_never_compared_with_active_alone(self):
        source = SERVER.read_text()
        for unit in ("UPDATE_UNIT", "REBUILD_UNIT"):
            pattern = re.compile(r"is_active\(\s*" + unit + r"[^\n]*\)\s*==\s*\"active\"")
            self.assertIsNone(pattern.search(source), f"{unit} is compared with \"active\" only")
        stale = source[source.index("def _recover_stale_status"):]
        stale = stale[:stale.index("\n@app.")]
        self.assertNotIn('== "active"', stale)


if __name__ == "__main__":
    unittest.main()
