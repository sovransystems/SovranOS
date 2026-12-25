"""The README may only link to an ISO that is already online.

Runs scripts/update-download-links.sh against local bare repositories and a
local web server.
"""

from __future__ import annotations

import functools
import hashlib
import http.server
import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = REPO_ROOT / "scripts"
README = (
    "[ISO](https://downloads.sovransystems.com/SovranOS-{v}.iso)\n"
    "[SHA](https://downloads.sovransystems.com/SovranOS-{v}.iso.sha256)\n"
)
LEGACY_README = (
    "[ISO](https://downloads.sovransystems.com/Sovran_SystemsOS-{v}.iso)\n"
    "[SHA](https://downloads.sovransystems.com/Sovran_SystemsOS-{v}.iso.sha256)\n"
)


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


class UpdateDownloadLinksTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.out, self.web = self.tmp / "out", self.tmp / "web"
        self.out.mkdir()
        self.web.mkdir()

        self.env = {
            **os.environ,
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
            "ISO_OUT_DIR": str(self.out),
        }

        # The remotes are named as on the maintainer's machine. The directory
        # has a space in it because the real checkout does too.
        self.repo = self.tmp / "my checkout"
        self.git("init", "-q", "-b", "main", str(self.repo), cwd=self.tmp)
        for name in ("github", "gitea"):
            self.git("init", "-q", "--bare", str(self.tmp / f"{name}.git"), cwd=self.tmp)
            self.git("remote", "add", name, str(self.tmp / f"{name}.git"))
        (self.repo / "scripts").mkdir()
        shutil.copy2(SCRIPTS / "update-download-links.sh", self.repo / "scripts")
        (self.repo / "VERSION").write_text("1.3.1\n")
        (self.repo / "README.md").write_text(README.format(v="1.3.0"))
        self.git("add", "-A")
        self.git("commit", "-qm", "release")
        self.git("push", "-q", "github", "main")
        self.git("push", "-q", "gitea", "main:staging-dev", "main:stable")

        handler = functools.partial(QuietHandler, directory=str(self.web))
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.env["DOWNLOAD_BASE_URL"] = f"http://127.0.0.1:{server.server_port}"

        self.iso = "SovranOS-1.3.1.iso"
        data = b"iso contents"
        (self.out / self.iso).write_bytes(data)
        (self.out / f"{self.iso}.sha256").write_text(
            f"{hashlib.sha256(data).hexdigest()}  {self.iso}\n")
        (self.out / f"{self.iso}.sha256.asc").write_text("signature\n")

    def git(self, *args, cwd=None):
        return subprocess.run(["git", *args], cwd=cwd or self.repo, env=self.env,
                              check=True, capture_output=True, text=True).stdout.strip()

    def upload(self):
        for f in self.out.iterdir():
            shutil.copy(f, self.web)

    def run_script(self, *args):
        return subprocess.run([str(self.repo / "scripts/update-download-links.sh"), *args],
                              env=self.env, capture_output=True, text=True)

    def tip(self, remote, branch):
        return self.git("ls-remote", remote, f"refs/heads/{branch}").split()[0]

    def published_readme(self):
        self.git("fetch", "-q", "github", "main")
        return self.git("show", "FETCH_HEAD:README.md") + "\n"

    def assert_refused(self, reason):
        before = self.tip("github", "main")
        result = self.run_script()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(reason, result.stderr)
        self.assertEqual(self.tip("github", "main"), before)
        self.assertEqual(self.tip("gitea", "staging-dev"), before)
        self.assertEqual(self.tip("gitea", "stable"), before)

    def test_updates_links_once_files_are_online(self):
        self.upload()
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.published_readme(), README.format(v="1.3.1"))
        self.assertEqual(self.tip("github", "main"), self.tip("gitea", "staging-dev"))
        self.assertEqual(self.tip("github", "main"), self.tip("gitea", "stable"))
        self.assertEqual(self.git("diff", "--name-only", "main", "FETCH_HEAD"), "README.md")
        self.assertEqual(self.git("worktree", "list").count("\n"), 0)

        # Running it again changes nothing.
        tip = self.tip("github", "main")
        self.assertEqual(self.run_script().returncode, 0)
        self.assertEqual(self.tip("github", "main"), tip)

    def test_leaves_local_work_alone_and_keeps_newer_commits(self):
        self.upload()
        (self.repo / "new.txt").write_text("merged during the upload\n")
        self.git("add", "new.txt")
        self.git("commit", "-qm", "newer")
        self.git("push", "-q", "github", "main")
        newer = self.tip("github", "main")
        self.git("switch", "-qc", "feature", "HEAD~1")
        (self.repo / "README.md").write_text("unfinished edit\n")

        staging = self.tip("gitea", "staging-dev")
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.repo / "README.md").read_text(), "unfinished edit\n")
        self.assertEqual(self.git("branch", "--show-current"), "feature")
        self.git("fetch", "-q", "github", "main")
        self.assertEqual(self.git("rev-parse", "FETCH_HEAD~1"), newer)
        # staging-dev was behind main, so it is left for the normal sync.
        self.assertEqual(self.tip("gitea", "staging-dev"), staging)
        # stable gets the README change on top of the release, and nothing else.
        self.git("fetch", "-q", "gitea", "stable")
        self.assertEqual(self.git("rev-parse", "FETCH_HEAD~1"), staging)
        self.assertEqual(self.git("diff", "--name-only", staging, "FETCH_HEAD"), "README.md")

    def test_can_be_rerun_after_a_failed_push(self):
        self.upload()
        gitea = self.tmp / "gitea.git"
        hook = gitea / "hooks" / "pre-receive"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        self.assertNotEqual(self.run_script().returncode, 0)
        hook.unlink()
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.published_readme(), README.format(v="1.3.1"))
        for branch in ("staging-dev", "stable"):
            self.assertEqual(self.tip("gitea", branch), self.tip("github", "main"))

    def test_failed_commit_is_not_reported_as_success(self):
        self.upload()
        hook = self.repo / ".git" / "hooks" / "pre-commit"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        before = self.tip("github", "main")
        result = self.run_script()
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("OK: GitHub", result.stdout)
        self.assertEqual(self.tip("github", "main"), before)

    def test_refuses_when_iso_is_missing(self):
        self.assert_refused("not online yet")

    def test_refuses_partial_upload(self):
        self.upload()
        (self.web / self.iso).write_bytes(b"iso")
        self.assert_refused("expected 12")

    def test_refuses_wrong_checksum(self):
        self.upload()
        (self.web / f"{self.iso}.sha256").write_text(f"{'0' * 64}  {self.iso}\n")
        self.assert_refused("checksum differs")

    def test_refuses_missing_signature(self):
        self.upload()
        (self.web / f"{self.iso}.sha256.asc").unlink()
        self.assert_refused("signature is not online")

    def test_refuses_to_go_back_to_an_older_version(self):
        self.upload()
        (self.repo / "README.md").write_text(README.format(v="1.3.10"))
        self.git("commit", "-qam", "newer")
        self.git("push", "-q", "github", "main")
        self.git("push", "-q", "gitea", "main:staging-dev", "main:stable")
        self.assert_refused("newer 1.3.10")

    def test_upload_script_can_be_rerun_and_then_switches_the_links(self):
        shutil.copy2(SCRIPTS / "upload-cdn.sh", self.repo / "scripts")
        shutil.copy2(SCRIPTS / "update-cdn-manifest.sh", self.repo / "scripts")
        # A build result as Nix leaves it: the ISO is read-only.
        built = self.out / "result" / "iso" / self.iso
        built.parent.mkdir(parents=True)
        shutil.copy(self.out / self.iso, built)
        built.chmod(0o444)
        (self.out / self.iso).unlink()

        script = str(self.repo / "scripts/upload-cdn.sh")
        env = {k: v for k, v in self.env.items() if not k.startswith("CDN_")}
        for _ in range(2):
            result = subprocess.run([script], env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.published_readme(), README.format(v="1.3.0"))
        self.assertFalse((self.web / "latest.json").exists())

        env["CDN_UPLOAD_CMD"] = 'cp -f "${UPLOAD_FILES[@]}" "$TEST_WEB"'
        env["CDN_MANIFEST_CMD"] = 'cp -f "$MANIFEST_PATH" "$TEST_WEB/latest.json"'
        env["TEST_WEB"] = str(self.web)
        result = subprocess.run([script, "--upload"], env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.published_readme(), README.format(v="1.3.1"))
        manifest = json.loads((self.web / "latest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["version"], "1.3.1")
        self.assertEqual(manifest["fileName"], "SovranOS-1.3.1.iso")
        self.assertEqual(manifest["downloadUrl"], f"{self.env['DOWNLOAD_BASE_URL']}/SovranOS-1.3.1.iso")
        self.assertEqual(manifest["checksumUrl"], f"{self.env['DOWNLOAD_BASE_URL']}/SovranOS-1.3.1.iso.sha256")
        self.assertEqual(manifest["signatureUrl"], f"{self.env['DOWNLOAD_BASE_URL']}/SovranOS-1.3.1.iso.sha256.asc")
        self.assertEqual(manifest["size"], len(b"iso contents"))
        self.assertEqual(manifest["sha256"], hashlib.sha256(b"iso contents").hexdigest())

    def test_migrates_legacy_sovran_systemsos_readme_links_to_sovranos(self):
        # Start from a README still linking to Sovran_SystemsOS-1.3.2.iso
        (self.repo / "README.md").write_text(LEGACY_README.format(v="1.3.0"))
        self.git("commit", "-qam", "legacy readme")
        self.git("push", "-q", "github", "main")
        self.git("push", "-q", "gitea", "main:staging-dev", "main:stable")

        self.upload()
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.published_readme(), README.format(v="1.3.1"))
        # Running it again is idempotent (no extra commit).
        tip = self.tip("github", "main")
        self.assertEqual(self.run_script().returncode, 0)
        self.assertEqual(self.tip("github", "main"), tip)

    def _run_manifest_script(self, *args):
        shutil.copy2(SCRIPTS / "update-cdn-manifest.sh", self.repo / "scripts")
        env = {
            **self.env,
            "CDN_MANIFEST_CMD": 'cp -f "$MANIFEST_PATH" "$TEST_WEB/latest.json"',
            "TEST_WEB": str(self.web),
        }
        return subprocess.run(
            [str(self.repo / "scripts/update-cdn-manifest.sh"), *args],
            env=env,
            capture_output=True,
            text=True,
        )

    def test_manifest_publishes_once_files_are_online_and_verified(self):
        self.upload()
        result = self._run_manifest_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        manifest = json.loads((self.web / "latest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["version"], "1.3.1")
        self.assertEqual(manifest["tag"], "v1.3.1")
        self.assertEqual(manifest["fileName"], "SovranOS-1.3.1.iso")
        self.assertEqual(manifest["size"], len(b"iso contents"))
        self.assertEqual(manifest["sha256"], hashlib.sha256(b"iso contents").hexdigest())
        self.assertTrue(manifest["releasedAt"].endswith("Z"))

    def test_manifest_refuses_missing_or_partial_iso(self):
        # Missing ISO -> refused, no latest.json created
        res = self._run_manifest_script()
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("not online yet", res.stderr)
        self.assertFalse((self.web / "latest.json").exists())

        # Partial ISO (wrong Content-Length) -> refused, no latest.json created
        self.upload()
        (self.web / self.iso).write_bytes(b"iso")
        res = self._run_manifest_script()
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("expected 12", res.stderr)
        self.assertFalse((self.web / "latest.json").exists())

    def test_manifest_refuses_wrong_checksum_or_missing_signature(self):
        self.upload()
        (self.web / f"{self.iso}.sha256").write_text(f"{'0' * 64}  {self.iso}\n")
        res = self._run_manifest_script()
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("checksum differs", res.stderr)
        self.assertFalse((self.web / "latest.json").exists())

        # Restore valid checksum, remove signature -> refused
        self.upload()
        (self.web / f"{self.iso}.sha256.asc").unlink()
        res = self._run_manifest_script()
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("signature is not online", res.stderr)
        self.assertFalse((self.web / "latest.json").exists())

    def test_manifest_refuses_to_roll_back_to_older_version(self):
        self.upload()
        (self.web / "latest.json").write_text(
            json.dumps({"version": "1.3.10", "fileName": "SovranOS-1.3.10.iso"}),
            encoding="utf-8",
        )
        res = self._run_manifest_script()
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("newer 1.3.10", res.stderr)
        # Existing newer latest.json remains untouched.
        self.assertEqual(json.loads((self.web / "latest.json").read_text())["version"], "1.3.10")


class ReleaseFlowTests(unittest.TestCase):
    def test_links_change_after_the_upload_not_at_release(self):
        release = (SCRIPTS / "release-stable.sh").read_text(encoding="utf-8")
        self.assertNotIn("README_FILE", release)
        upload = (SCRIPTS / "upload-cdn.sh").read_text(encoding="utf-8")
        self.assertIn("rsync -avP --delay-updates", upload)
        self.assertGreater(upload.index('/update-cdn-manifest.sh" "$VERSION"'),
                           upload.index("Upload complete."))
        self.assertGreater(upload.index('/update-download-links.sh" "$VERSION"'),
                           upload.index('/update-cdn-manifest.sh" "$VERSION"'))

    def test_iso_and_release_pipeline_use_sovranos_branding(self):
        common = (REPO_ROOT / "iso" / "common.nix").read_text(encoding="utf-8")
        upload = (SCRIPTS / "upload-cdn.sh").read_text(encoding="utf-8")
        sign = (SCRIPTS / "sign-release.sh").read_text(encoding="utf-8")
        update_links = (SCRIPTS / "update-download-links.sh").read_text(encoding="utf-8")
        release = (SCRIPTS / "release-stable.sh").read_text(encoding="utf-8")
        flake = (REPO_ROOT / "flake.nix").read_text(encoding="utf-8")

        self.assertIn('image.baseName = lib.mkForce "SovranOS-${cleanVersion}";', common)
        self.assertIn('ISO_NAME="SovranOS-${VERSION}.iso"', upload)
        self.assertIn('ISO_ATTR="${ISO_CONFIG:-nixosConfigurations.sovranos-iso}"', upload)
        self.assertIn('SHA_PATH="${OUT_DIR}/SovranOS-${VERSION}.iso.sha256"', sign)
        self.assertIn('ISO_NAME="SovranOS-${VERSION}.iso"', update_links)
        self.assertIn('RELEASE_MESSAGE="SovranOS ${TAG} — Stable Release"', release)
        self.assertIn('echo "## SovranOS ${TAG}"', release)
        # Gitea repository slug still lives at Sovran_Systems/Sovran_SystemsOS.
        self.assertIn('GITEA_REPO="Sovran_Systems/Sovran_SystemsOS"', release)
        # Legacy flake aliases must remain so existing installs upgrade seamlessly.
        self.assertIn("nixosModules.Sovran_SystemsOS = self.nixosModules.SovranOS;", flake)
        self.assertIn("nixosConfigurations.sovranos-iso = self.nixosConfigurations.sovran_systemsos-iso;", flake)


if __name__ == "__main__":
    unittest.main()
