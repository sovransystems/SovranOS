"""Regression tests for cryptographic release signing (scripts/sign-release.sh)
and portable relative checksum generation in scripts/upload-cdn.sh.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SIGN_SCRIPT = REPO_ROOT / "scripts" / "sign-release.sh"
UPLOAD_SCRIPT = REPO_ROOT / "scripts" / "upload-cdn.sh"


def _have_gpg() -> bool:
    return shutil.which("gpg") is not None


class UploadCdnChecksumFormatTests(unittest.TestCase):
    def test_upload_script_uses_relative_sha256_paths(self):
        src = UPLOAD_SCRIPT.read_text(encoding="utf-8")
        self.assertIn('(cd "$OUT_DIR" && sha256sum "$ISO_NAME" > "$SHA_NAME")', src)
        self.assertIn('(cd "$OUT_DIR" && sha256sum --check "$SHA_NAME")', src)
        self.assertNotIn('sha256sum "$ISO_PATH" > "$SHA_PATH"', src)


@unittest.skipUnless(_have_gpg(), "gpg is not installed")
class ReleaseSigningTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sovran-gpg-test-"))
        self.gnupg = self.tmp / "gnupg"
        self.gnupg.mkdir(mode=0o700)
        os.chmod(self.gnupg, 0o700)

        self.env = os.environ.copy()
        self.env["GNUPGHOME"] = str(self.gnupg)
        self.env["GPG_TTY"] = ""

        # Generate an ephemeral, passwordless test keypair in GNUPGHOME
        batch = (
            "%no-protection\n"
            "Key-Type: eddsa\n"
            "Key-Curve: ed25519\n"
            "Name-Real: Sovran Test Signer\n"
            "Name-Email: test-signer@example.invalid\n"
            "Expire-Date: 0\n"
            "%commit\n"
        )
        res = subprocess.run(
            ["gpg", "--batch", "--gen-key"],
            input=batch,
            text=True,
            capture_output=True,
            env=self.env,
            check=False,
        )
        if res.returncode != 0:
            self.fail(f"Failed to generate ephemeral GPG key: {res.stderr}")

        # Build a realistic dummy ISO + relative .sha256 file
        self.iso = self.tmp / "Sovran_SystemsOS-9.9.9.iso"
        self.iso.write_bytes(b"sovran-test-iso-payload\n")
        digest = hashlib.sha256(self.iso.read_bytes()).hexdigest()
        self.sha = self.tmp / "Sovran_SystemsOS-9.9.9.iso.sha256"
        self.sha.write_text(f"{digest}  {self.iso.name}\n", encoding="utf-8")

    def tearDown(self):
        subprocess.run(
            ["gpgconf", "--kill", "gpg-agent"],
            env=self.env,
            capture_output=True,
            check=False,
        )
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_sign_and_verify_roundtrip(self):
        sign = subprocess.run(
            ["bash", str(SIGN_SCRIPT), str(self.sha)],
            env=self.env,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(sign.returncode, 0, msg=sign.stdout + sign.stderr)

        asc = Path(f"{self.sha}.asc")
        self.assertTrue(asc.is_file())
        self.assertIn("BEGIN PGP SIGNATURE", asc.read_text(encoding="utf-8"))

        verify = subprocess.run(
            ["bash", str(SIGN_SCRIPT), "--verify-only", str(self.sha)],
            env=self.env,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(verify.returncode, 0, msg=verify.stdout + verify.stderr)

    def test_tampered_checksum_fails_verification(self):
        subprocess.run(
            ["bash", str(SIGN_SCRIPT), str(self.sha)],
            env=self.env,
            check=True,
            capture_output=True,
        )
        # Flip one hex digit in the signed checksum file
        original = self.sha.read_text(encoding="utf-8")
        flipped = ("0" if original[0] != "0" else "1") + original[1:]
        self.sha.write_text(flipped, encoding="utf-8")

        verify = subprocess.run(
            ["bash", str(SIGN_SCRIPT), "--verify-only", str(self.sha)],
            env=self.env,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertNotEqual(verify.returncode, 0, "Tampered checksum must fail GPG verification")

    def test_rejects_absolute_path_in_checksum_file(self):
        bad_sha = self.tmp / "bad.sha256"
        digest = hashlib.sha256(self.iso.read_bytes()).hexdigest()
        bad_sha.write_text(f"{digest}  /home/builder/Sovran_SystemsOS-9.9.9.iso\n", encoding="utf-8")

        res = subprocess.run(
            ["bash", str(SIGN_SCRIPT), str(bad_sha)],
            env=self.env,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("absolute file path", res.stderr)

    def test_dry_run_creates_no_signature_file(self):
        res = subprocess.run(
            ["bash", str(SIGN_SCRIPT), "--dry-run", "--attach-github", str(self.sha)],
            env=self.env,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(res.returncode, 0, msg=res.stdout + res.stderr)
        self.assertIn("[dry-run] Would sign:", res.stdout)
        self.assertIn("[dry-run] Would attach to GitHub Release", res.stdout)
        self.assertFalse(Path(f"{self.sha}.asc").exists())

    def test_sign_script_is_executable(self):
        mode = SIGN_SCRIPT.stat().st_mode
        self.assertTrue(bool(mode & stat.S_IXUSR), "scripts/sign-release.sh should be executable")


if __name__ == "__main__":
    unittest.main()
