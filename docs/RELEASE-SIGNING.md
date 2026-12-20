# Release Signing & Verification Guide

A `.sha256` file hosted on the same server as an ISO only catches download corruption — if the download server or CDN is ever compromised, an attacker can replace both the `.iso` and the `.sha256` file.

Signing the checksum file with an offline/dedicated **GPG release signing key** (and publishing the public key in `KEYS.asc` inside Git, on your website, and on Nostr) lets users cryptographically prove that a release came from the maintainer.

---

## 1. One-Time Maintainer Setup (Generate & Publish Your Release Key)

Create a dedicated Ed25519 release-signing key (ideally stored on a hardware token such as a YubiKey, or an encrypted offline machine):

```bash
gpg --full-generate-key
# Recommended choices:
#   Kind:     (9) ECC (sign and encrypt)  [or ECC (set your own capabilities) -> Sign only]
#   Curve:    (1) Curve 25519
#   Expiry:   2y (extendable later; never lose the primary key)
#   Name:     Sovran Systems Release Signing Key
#   Email:    releases@sovransystems.com  (or support@sovransystems.com)
```

Find your full 40-character key fingerprint:

```bash
gpg --list-secret-keys --keyid-format=long
```

Export the **public** key into the repository root as `KEYS.asc` and commit it:

```bash
gpg --armor --export <YOUR_40_CHAR_FINGERPRINT> > KEYS.asc
git add KEYS.asc
git commit -m "security: publish GPG release signing key in KEYS.asc"
```

Also publish your 40-character fingerprint across independent channels so users can cross-check it:
- GitHub `README.md` and `SECURITY.md`
- `https://sovransystems.com/`
- Your Nostr profile (`npub...`)
- Keyserver: `gpg --keyserver keys.openpgp.org --send-keys <YOUR_40_CHAR_FINGERPRINT>`

---

## 2. Signing & Publishing Every Release

After cutting a release tag with `./scripts/release-stable.sh`:

```bash
export GPG_KEY_ID="<YOUR_40_CHAR_FINGERPRINT>"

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

## 3. End-User Verification Instructions (For `README.md` & Website)

Once `KEYS.asc` is committed and releases are signed, give users these three commands:

```bash
# 1. Import the Sovran Systems release signing key (one time)
curl -fsSL https://raw.githubusercontent.com/sovransystems/SovranOS/main/KEYS.asc | gpg --import

# 2. Verify the cryptographic signature on the checksum file
gpg --verify Sovran_SystemsOS-1.2.9.iso.sha256.asc Sovran_SystemsOS-1.2.9.iso.sha256

# 3. Verify the ISO matches the signed checksum
sha256sum --check Sovran_SystemsOS-1.2.9.iso.sha256
```

Users should confirm:
1. `gpg --verify` reports **`Good signature`** from the published fingerprint.
2. `sha256sum --check` reports **`Sovran_SystemsOS-1.2.9.iso: OK`**.
