#!/usr/bin/env bash
#
# update-cdn-manifest.sh
# Generates and publishes https://downloads.sovransystems.com/latest.json ONLY
# after verifying that the ISO, SHA-256 checksum, and GPG signature are online
# and complete on the CDN, and refusing to roll backward from a newer version.
#
# Usage:
#   ./scripts/update-cdn-manifest.sh [version]    (default: VERSION file)
#
# Environment variables (optional):
#   ISO_OUT_DIR        - directory with local ISO + checksum (+ optional .asc)
#                        (default: ~/Sovran-builds)
#   DOWNLOAD_BASE_URL  - public download URL
#                        (default: https://downloads.sovransystems.com)
#   CDN_RSYNC_TARGET   - rsync destination (e.g. user@host:/var/www/downloads/)
#   CDN_MANIFEST_CMD   - custom command to publish $MANIFEST_PATH as latest.json
#   REQUIRE_SIGNATURE  - "auto" (default: require .asc if present locally),
#                        "1" (always require .asc online), "0" (skip .asc check)

set -euo pipefail
shopt -s inherit_errexit

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$REPO_ROOT"

die() { echo "Error: $1" >&2; exit 1; }

VERSION="${1:-$(tr -d '\n\r ' < VERSION)}"
VERSION="${VERSION#v}"
[[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || \
    die "version must use MAJOR.MINOR.PATCH format, got '${VERSION}'."

OUT_DIR="${ISO_OUT_DIR:-$HOME/Sovran-builds}"
BASE_URL="${DOWNLOAD_BASE_URL:-https://downloads.sovransystems.com}"
BASE_URL="${BASE_URL%/}"
ISO_NAME="SovranOS-${VERSION}.iso"
SHA_NAME="${ISO_NAME}.sha256"
ASC_NAME="${SHA_NAME}.asc"
ISO_PATH="$OUT_DIR/$ISO_NAME"
SHA_PATH="$OUT_DIR/$SHA_NAME"
ASC_PATH="$OUT_DIR/$ASC_NAME"
MANIFEST_PATH="$OUT_DIR/latest.json"

# ── 1. Verify local artifacts exist ──────────────────────────────────────────
[[ -f "$ISO_PATH" ]] || die "$ISO_PATH not found; cannot verify upload."
[[ -f "$SHA_PATH" ]] || die "$SHA_PATH not found; cannot verify upload."

LOCAL_SIZE=$(wc -c < "$ISO_PATH" | tr -d ' ')
LOCAL_SHA_LINE=$(tr -d '\r\n' < "$SHA_PATH")
LOCAL_SHA_HEX=$(printf '%s' "$LOCAL_SHA_LINE" | awk '{ print tolower($1) }')
[[ "$LOCAL_SHA_HEX" =~ ^[0-9a-f]{64}$ ]] || die "Invalid SHA-256 digest in $SHA_PATH."

REQUIRE_SIG="${REQUIRE_SIGNATURE:-auto}"
HAS_LOCAL_SIG=0
[[ -f "$ASC_PATH" ]] && HAS_LOCAL_SIG=1

# ── 2. Verify ISO, checksum, and signature are live & complete on CDN ────────
echo "Verifying ${BASE_URL}/${ISO_NAME}..."
HEADERS=$(curl -fsSIL --retry 3 "$BASE_URL/$ISO_NAME") || \
    die "the ISO is not online yet. latest.json was not updated."
PUBLIC_SIZE=$(tr -d '\r' <<< "$HEADERS" | awk 'tolower($1) == "content-length:" { size = $2 } END { print size }')
[[ "$PUBLIC_SIZE" == "$LOCAL_SIZE" ]] || \
    die "the public ISO is ${PUBLIC_SIZE:-an unknown number of} bytes, expected ${LOCAL_SIZE}. latest.json was not updated."

PUBLIC_SHA=$(curl -fsSL --retry 3 "$BASE_URL/$SHA_NAME") || \
    die "the checksum is not online yet. latest.json was not updated."
[[ "$(printf '%s' "$PUBLIC_SHA" | tr -d '\r\n')" == "$LOCAL_SHA_LINE" ]] || \
    die "the public checksum differs from the local one. latest.json was not updated."

SIGNATURE_URL=""
if [[ "$REQUIRE_SIG" == "1" || ("$REQUIRE_SIG" == "auto" && "$HAS_LOCAL_SIG" -eq 1) ]]; then
    curl -fsSIL --retry 3 -o /dev/null "$BASE_URL/$ASC_NAME" || \
        die "the signature is not online yet. latest.json was not updated."
    SIGNATURE_URL="${BASE_URL}/${ASC_NAME}"
    echo "OK: ISO, checksum, and signature are online"
else
    echo "OK: ISO and checksum are online"
fi

# ── 3. Refuse to roll latest.json backward from a newer published version ────
EXISTING_JSON=$(curl -fsSL --max-time 10 "$BASE_URL/latest.json" 2>/dev/null || true)
if [[ -n "$EXISTING_JSON" ]]; then
    EXISTING_VER=$(python3 -c '
import json, re, sys
try:
    data = json.loads(sys.argv[1])
    ver = str(data.get("version", "")).strip().lstrip("v")
    if re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", ver):
        print(ver)
except Exception:
    pass
' "$EXISTING_JSON")
    if [[ -n "$EXISTING_VER" && "$EXISTING_VER" != "$VERSION" ]]; then
        NEWEST=$(printf '%s\n' "$EXISTING_VER" "$VERSION" | sort -V | tail -n 1)
        if [[ "$NEWEST" != "$VERSION" ]]; then
            die "latest.json already points to newer ${EXISTING_VER}; refusing to go back to ${VERSION}."
        fi
    fi
fi

# ── 4. Write validated latest.json atomically ────────────────────────────────
RELEASED_AT=$(date -u +"%Y-%m-%dT%H:%M:%SZ")
TMP_MANIFEST="$OUT_DIR/.latest.json.tmp.$$"
trap 'rm -f "$TMP_MANIFEST"' EXIT

MANIFEST_PATH="$MANIFEST_PATH" \
VERSION="$VERSION" \
ISO_NAME="$ISO_NAME" \
BASE_URL="$BASE_URL" \
SIGNATURE_URL="$SIGNATURE_URL" \
LOCAL_SHA_HEX="$LOCAL_SHA_HEX" \
LOCAL_SIZE="$LOCAL_SIZE" \
RELEASED_AT="$RELEASED_AT" \
TMP_MANIFEST="$TMP_MANIFEST" \
python3 - <<'PY'
import json, os

base_url = os.environ["BASE_URL"].rstrip("/")
version = os.environ["VERSION"]
iso_name = os.environ["ISO_NAME"]
sig_url = os.environ["SIGNATURE_URL"] or (f"{base_url}/{iso_name}.sha256.asc")
payload = {
    "version": version,
    "tag": f"v{version}",
    "fileName": iso_name,
    "downloadUrl": f"{base_url}/{iso_name}",
    "checksumUrl": f"{base_url}/{iso_name}.sha256",
    "signatureUrl": sig_url,
    "sha256": os.environ["LOCAL_SHA_HEX"],
    "size": int(os.environ["LOCAL_SIZE"]),
    "releasedAt": os.environ["RELEASED_AT"],
}
with open(os.environ["TMP_MANIFEST"], "w", encoding="utf-8") as f:
    json.dump(payload, f, indent=2)
    f.write("\n")
PY

mv -f "$TMP_MANIFEST" "$MANIFEST_PATH"
trap - EXIT
echo "Generated $MANIFEST_PATH (v${VERSION}, ${ISO_NAME})"

# ── 5. Publish latest.json to CDN ────────────────────────────────────────────
PUBLISHED=0
if [[ -n "${CDN_MANIFEST_CMD:-}" ]]; then
    MANIFEST_PATH="$MANIFEST_PATH" eval "$CDN_MANIFEST_CMD"
    PUBLISHED=1
elif [[ -n "${CDN_RSYNC_TARGET:-}" ]]; then
    rsync -avP "$MANIFEST_PATH" "${CDN_RSYNC_TARGET}latest.json"
    PUBLISHED=1
fi

if [[ "$PUBLISHED" -eq 0 ]]; then
    echo "Note: latest.json written locally at $MANIFEST_PATH, but neither CDN_MANIFEST_CMD nor CDN_RSYNC_TARGET is set."
    exit 0
fi

# ── 6. Verify published latest.json on CDN ───────────────────────────────────
LIVE_JSON=$(curl -fsSL --retry 3 "$BASE_URL/latest.json") || \
    die "latest.json could not be read back from ${BASE_URL}/latest.json."
LIVE_CHECK=$(python3 -c '
import json, sys
data = json.loads(sys.argv[1])
print(str(data.get("version", "")) + "|" + str(data.get("fileName", "")))
' "$LIVE_JSON")
[[ "$LIVE_CHECK" == "${VERSION}|${ISO_NAME}" ]] || \
    die "public latest.json mismatch (got '${LIVE_CHECK}', expected '${VERSION}|${ISO_NAME}')."
echo "OK: ${BASE_URL}/latest.json now points to v${VERSION} (${ISO_NAME})"
