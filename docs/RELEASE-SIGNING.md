# Release Signing & Verification Guide

A `.sha256` file hosted on the same server as an ISO only catches download corruption — if the download server or CDN is ever compromised, an attacker can replace both the `.iso` and the `.sha256` file.

SovranOS signs every official release checksum file with a dedicated **Ed25519 GPG release signing key**, allowing users to cryptographically verify that a release came from the maintainer before flashing.

### Official Release Signing Key

| Field | Value |
| :--- | :--- |
| **UID** | `Sovran Systems Release Signing Key <support@sovransystems.com>` |
| **Algorithm** | Ed25519 |
| **Key ID** | `E60B327163B39619` |
| **Fingerprint** | `B5BD 1140 B813 8FD3 1665 1AB9 E60B 3271 63B3 9619` |
| **Public key** | [`KEYS.asc`](../KEYS.asc) · `hkp://keys.openpgp.org` |

---

## 1. End-User Verification Instructions

Before flashing any SovranOS ISO:

```bash
# 1. Import the Sovran Systems release signing key (one time)
curl -fsSL https://raw.githubusercontent.com/sovransystems/SovranOS/main/KEYS.asc | gpg --import

# 2. Verify the cryptographic signature on the checksum file (from the GitHub Release)
gpg --verify Sovran_SystemsOS-1.2.9.iso.sha256.asc Sovran_SystemsOS-1.2.9.iso.sha256

# 3. Verify the ISO matches the signed checksum
sha256sum --check Sovran_SystemsOS-1.2.9.iso.sha256
```

Confirm:
1. `gpg --verify` reports **`Good signature`** from `B5BD 1140 B813 8FD3 1665 1AB9 E60B 3271 63B3 9619`.
2. `sha256sum --check` reports **`Sovran_SystemsOS-1.2.9.iso: OK`**.

---

## 2. Signing & Publishing Every Release (Maintainer)

After cutting a release tag with `./scripts/release-stable.sh`:

```bash
export GPG_KEY_ID="B5BD1140B8138FD316651AB9E60B327163B39619"

# Build/package ISO, generate relative .sha256, GPG-sign (.sha256.asc),
# attach .sha256 + .sha256.asc to the GitHub Release, and upload to CDN:
./scripts/upload-cdn.sh --sign --attach-release --upload
```

Or sign and attach an already-built checksum file independently:

```bash
./scripts/sign-release.sh --key "$GPG_KEY_ID" --attach-github ~/Sovran-builds/Sovran_SystemsOS-1.2.9.iso.sha256
```

Verify an existing signature at any time:

```bash
./scripts/sign-release.sh --verify-only ~/Sovran-builds/Sovran_SystemsOS-1.2.9.iso.sha256
```

---

## 3. Rotating or Regenerating the Release Key

If the signing key is ever rotated, generate a new Ed25519 key (`gpg --full-generate-key`), export the public key to `KEYS.asc`, publish to `keys.openpgp.org`, and update the fingerprint table above as well as `README.md`, `SECURITY.md`, and `sovransystems.com`.
