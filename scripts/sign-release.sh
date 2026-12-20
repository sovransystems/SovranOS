#!/usr/bin/env bash
#
# sign-release.sh
# Cryptographically signs a Sovran_SystemsOS release checksum file (.sha256)
# with GPG (detached ASCII-armored .asc signature), verifies the signature,
# and optionally attaches checksum + signature assets to the GitHub Release.
#
# Usage:
#   ./scripts/sign-release.sh [options] [path-to-checksum-file]
#
# Options:
#   --key <KEY_ID>       GPG key ID or fingerprint to sign with (default: $GPG_KEY_ID or default GPG key)
#   --verify-only        Only verify an existing .sha256.asc signature (do not sign)
#   --attach-github      Upload .sha256 and .sha256.asc to GitHub Release v<VERSION> via `gh`
#   --repo <OWNER/REPO>  GitHub repo slug (default: $GITHUB_REPO or sovransystems/SovranOS)
#   --tag <TAG>          Release tag to attach to (default: v<VERSION> from VERSION file)
#   --dry-run            Print actions without signing or uploading
#   -h, --help           Show this help message
#
# Environment variables:
#   ISO_OUT_DIR          Directory containing Sovran_SystemsOS-<VERSION>.iso.sha256 (default: ~/Sovran-builds)
#   GPG_KEY_ID           Default GPG key fingerprint/ID for --local-user
#   GITHUB_REPO          GitHub repository slug for --attach-github
#   GNUPGHOME            Optional custom GPG home directory (useful in CI/tests)
#

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

GPG_KEY="${GPG_KEY_ID:-}"
VERIFY_ONLY=0
ATTACH_GITHUB=0
DRY_RUN=0
GITHUB_REPO="${GITHUB_REPO:-sovransystems/SovranOS}"
TAG=""
SHA_PATH=""

usage() {
    sed -n '3,26p' "$0" | sed 's/^# \{0,1\}//'
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --key)
            [[ $# -ge 2 ]] || { echo "Error: --key requires an argument." >&2; exit 1; }
            GPG_KEY="$2"
            shift 2
            ;;
        --verify-only)
            VERIFY_ONLY=1
            shift
            ;;
        --attach-github)
            ATTACH_GITHUB=1
            shift
            ;;
        --repo)
            [[ $# -ge 2 ]] || { echo "Error: --repo requires an argument." >&2; exit 1; }
            GITHUB_REPO="$2"
            shift 2
            ;;
        --tag)
            [[ $# -ge 2 ]] || { echo "Error: --tag requires an argument." >&2; exit 1; }
            TAG="$2"
            shift 2
            ;;
        --dry-run)
            DRY_RUN=1
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        -*)
            echo "Error: unknown option '$1'." >&2
            usage >&2
            exit 1
            ;;
        *)
            if [[ -n "$SHA_PATH" ]]; then
                echo "Error: multiple checksum paths provided." >&2
                exit 1
            fi
            SHA_PATH="$1"
            shift
            ;;
    esac
done

# Resolve version and default checksum path if not explicitly supplied
VERSION=""
if [[ -f "$REPO_ROOT/VERSION" ]]; then
    VERSION="$(tr -d '\n\r ' < "$REPO_ROOT/VERSION")"
fi

if [[ -z "$SHA_PATH" ]]; then
    if [[ -z "$VERSION" ]]; then
        echo "Error: VERSION file not found and no checksum file argument provided." >&2
        exit 1
    fi
    OUT_DIR="${ISO_OUT_DIR:-$HOME/Sovran-builds}"
    SHA_PATH="${OUT_DIR}/Sovran_SystemsOS-${VERSION}.iso.sha256"
fi

if [[ -z "$TAG" && -n "$VERSION" ]]; then
    TAG="v${VERSION#v}"
fi

if [[ ! -f "$SHA_PATH" ]]; then
    echo "Error: checksum file not found: ${SHA_PATH}" >&2
    exit 1
fi

# Validate that checksum entries use relative basenames (not local absolute paths)
if grep -Eq '^[0-9a-fA-F]{64}[[:space:]]+\*?/' "$SHA_PATH"; then
    echo "Error: ${SHA_PATH} contains an absolute file path." >&2
    echo "Users running 'sha256sum --check' require relative filenames (e.g. Sovran_SystemsOS-1.2.9.iso)." >&2
    exit 1
fi

ASC_PATH="${SHA_PATH}.asc"

if ! command -v gpg >/dev/null 2>&1; then
    echo "Error: gpg is required but was not found in PATH." >&2
    exit 1
fi

if [[ "$VERIFY_ONLY" -eq 1 ]]; then
    if [[ ! -f "$ASC_PATH" ]]; then
        echo "Error: signature file not found: ${ASC_PATH}" >&2
        exit 1
    fi
    echo "Verifying GPG signature: ${ASC_PATH}"
    gpg --verify "$ASC_PATH" "$SHA_PATH"
    echo "OK: Signature verified for ${SHA_PATH}"
    exit 0
fi

# Build GPG signing arguments
GPG_ARGS=(--armor --detach-sign --yes --digest-algo SHA256 --output "$ASC_PATH")
if [[ -n "$GPG_KEY" ]]; then
    GPG_ARGS+=(--local-user "$GPG_KEY")
fi

if [[ "$DRY_RUN" -eq 1 ]]; then
    echo "[dry-run] Would sign: gpg ${GPG_ARGS[*]} ${SHA_PATH}"
    echo "[dry-run] Would verify: gpg --verify ${ASC_PATH} ${SHA_PATH}"
    if [[ "$ATTACH_GITHUB" -eq 1 ]]; then
        echo "[dry-run] Would attach to GitHub Release ${TAG} (${GITHUB_REPO}): ${SHA_PATH}, ${ASC_PATH}"
    fi
    exit 0
fi

echo "Signing checksum file: ${SHA_PATH}"
gpg "${GPG_ARGS[@]}" "$SHA_PATH"

echo "Verifying generated signature: ${ASC_PATH}"
gpg --verify "$ASC_PATH" "$SHA_PATH"
echo "OK: Created and verified ${ASC_PATH}"

if [[ "$ATTACH_GITHUB" -eq 1 ]]; then
    if [[ -z "$TAG" ]]; then
        echo "Error: --tag or VERSION file is required for --attach-github." >&2
        exit 1
    fi
    if ! command -v gh >/dev/null 2>&1; then
        echo "Error: gh CLI is required for --attach-github." >&2
        exit 1
    fi
    echo "Uploading checksum and signature to GitHub Release ${TAG} (${GITHUB_REPO})..."
    gh release upload "$TAG" "$SHA_PATH" "$ASC_PATH" \
        --repo "$GITHUB_REPO" \
        --clobber
    echo "OK: Attached $(basename "$SHA_PATH") and $(basename "$ASC_PATH") to ${TAG}"
fi
