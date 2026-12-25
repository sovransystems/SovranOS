#!/usr/bin/env bash
#
# update-download-links.sh
# Points the README download links at an ISO that is already online.
#
# upload-cdn.sh runs this after a successful upload. Until then the README
# keeps linking to the previous ISO, so its download links never break while a
# new one is being built and uploaded.
#
# Usage:
#   ./scripts/update-download-links.sh [version]     (default: VERSION file)
#
# It checks that the public ISO has the same size as the local one and that the
# public checksum matches, then commits the README change to GitHub main, Gitea
# staging-dev and Gitea stable (the page Gitea shows). Only README.md changes, so
# the Hub does not offer it as an update (see app/sovranos_hub/update_scope.py).
# The commit is made in a temporary worktree, so your current branch and any
# uncommitted work are not touched.
#
# Keep the previous ISO online until this has finished.
#
# Environment variables (optional):
#   ISO_OUT_DIR        - directory with the local ISO + checksum
#                        (default: ~/Sovran-builds)
#   DOWNLOAD_BASE_URL  - public download URL
#                        (default: https://downloads.sovransystems.com)
#

set -euo pipefail
shopt -s inherit_errexit  # also stop on errors inside $(...)

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$REPO_ROOT"

die() { echo "Error: $1" >&2; exit 1; }

VERSION="${1:-$(tr -d '\n\r ' < VERSION)}"
VERSION="${VERSION#v}"
[[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "version must use MAJOR.MINOR.PATCH format, got '${VERSION}'."

OUT_DIR="${ISO_OUT_DIR:-$HOME/Sovran-builds}"
BASE_URL="${DOWNLOAD_BASE_URL:-https://downloads.sovransystems.com}"
ISO_NAME="SovranOS-${VERSION}.iso"

# Same remote detection as release-stable.sh.
detect_remote() {
    local preferred="$1" keyword="$2" found
    if git remote | grep -q -x "$preferred"; then
        echo "$preferred"
        return
    fi
    found=$(git remote -v | grep -i "$keyword" | head -n 1 | awk '{print $1}' || true)
    echo "${found:-$preferred}"
}
GITEA_REMOTE=$(detect_remote "gitea" "sovransystems\|gitea")
GITHUB_REMOTE=$(detect_remote "origin" "github")

# ── 1. The new files must be online and complete ─────────────────────────────
for local_file in "$ISO_NAME" "$ISO_NAME.sha256"; do
    [[ -f "$OUT_DIR/$local_file" ]] || die "$OUT_DIR/$local_file not found; cannot check the upload."
done

echo "Checking ${BASE_URL}/${ISO_NAME}..."
LOCAL_SIZE=$(wc -c < "$OUT_DIR/$ISO_NAME" | tr -d ' ')
HEADERS=$(curl -fsSIL --retry 3 "$BASE_URL/$ISO_NAME") || die "the ISO is not online yet. README links were not changed."
PUBLIC_SIZE=$(tr -d '\r' <<< "$HEADERS" | awk 'tolower($1) == "content-length:" { size = $2 } END { print size }')
[[ "$PUBLIC_SIZE" == "$LOCAL_SIZE" ]] || \
    die "the public ISO is ${PUBLIC_SIZE:-an unknown number of} bytes, expected ${LOCAL_SIZE}. README links were not changed."

PUBLIC_SHA=$(curl -fsSL --retry 3 "$BASE_URL/$ISO_NAME.sha256") || die "the checksum is not online yet. README links were not changed."
[[ "$PUBLIC_SHA" == "$(cat "$OUT_DIR/$ISO_NAME.sha256")" ]] || \
    die "the public checksum differs from the local one. README links were not changed."

# The README also links to the signature.
curl -fsSIL --retry 3 -o /dev/null "$BASE_URL/$ISO_NAME.sha256.asc" || \
    die "the signature is not online yet (use --sign). README links were not changed."
echo "OK: ISO, checksum and signature are online"

# ── 2. Update the README on each published branch ────────────────────────────
WORK_DIR=$(mktemp -d)
cleanup() {
    git worktree remove --force "$WORK_DIR/tree" 2>/dev/null || true
    rm -rf "$WORK_DIR"
}
trap cleanup EXIT

branch_tip() {
    git fetch --quiet --no-tags "$1" "$2"
    git rev-parse FETCH_HEAD
}

# readme_commit COMMIT -> prints COMMIT with its README links updated, or COMMIT
# itself when they already are.
readme_commit() {
    local base="$1" tree="$WORK_DIR/tree" old_link old_ver newest
    git worktree add --quiet --detach "$tree" "$base" >&2
    # Match both the current SovranOS-<ver>.iso name and legacy
    # Sovran_SystemsOS-<ver>.iso links so the first SovranOS release migrates
    # README.md automatically once the new ISO is online on the CDN.
    old_link=$(grep -oE '(SovranOS|Sovran_SystemsOS)-[0-9]+\.[0-9]+\.[0-9]+\.iso' "$tree/README.md" \
        | head -n 1 || true)
    [[ -n "$old_link" ]] || die "no versioned ISO link found in README.md."
    old_ver=$(printf '%s' "$old_link" | sed -E 's/^(SovranOS|Sovran_SystemsOS)-//; s/\.iso$//')
    if [[ "$old_link" != "$ISO_NAME" ]] || grep -q "Sovran_SystemsOS-${old_ver//./\\.}" "$tree/README.md"; then
        newest=$(printf '%s\n' "$old_ver" "$VERSION" | sort -V | tail -n 1)
        [[ "$newest" == "$VERSION" ]] || \
            die "README already links to the newer ${old_ver}; refusing to go back to ${VERSION}."
        sed -E "s/(SovranOS|Sovran_SystemsOS)-${old_ver//./\\.}/SovranOS-${VERSION}/g" \
            "$tree/README.md" > "$WORK_DIR/README.md"
        cat "$WORK_DIR/README.md" > "$tree/README.md"
        # "build:" commits are left out of the generated release notes.
        git -C "$tree" commit --quiet -m "build: point README downloads at v${VERSION}" -- README.md >&2
    fi
    git -C "$tree" rev-parse HEAD
    git worktree remove --force "$tree" >&2
}

# True when going from commit $1 to $2 adds nothing except README changes.
only_readme_changes() {
    local changed
    git merge-base --is-ancestor "$1" "$2" || return 1
    changed=$(git diff --name-only "$1" "$2")
    [[ -z "$changed" || "$changed" == "README.md" ]]
}

publish() {  # publish REMOTE BRANCH OLD NEW LABEL
    if [[ "$3" == "$4" ]]; then
        echo "OK: ${5} already links to ${VERSION}"
    else
        git push --quiet "$1" "$4:refs/heads/$2"
        echo "OK: ${5} now links to ${VERSION}"
    fi
}

MAIN=$(branch_tip "$GITHUB_REMOTE" main)
STAGING=$(branch_tip "$GITEA_REMOTE" staging-dev)
STABLE=$(branch_tip "$GITEA_REMOTE" stable)

NEW_MAIN=$(readme_commit "$MAIN")
if only_readme_changes "$STABLE" "$NEW_MAIN"; then
    NEW_STABLE="$NEW_MAIN"
else
    # main has moved on since the release. Stable gets only the README change,
    # never the newer commits. The next release replaces it.
    NEW_STABLE=$(readme_commit "$STABLE")
fi

publish "$GITHUB_REMOTE" main "$MAIN" "$NEW_MAIN" "GitHub main"
publish "$GITEA_REMOTE" stable "$STABLE" "$NEW_STABLE" "Gitea stable"
if only_readme_changes "$STAGING" "$NEW_MAIN"; then
    publish "$GITEA_REMOTE" staging-dev "$STAGING" "$NEW_MAIN" "Gitea staging-dev"
else
    echo "Note: Gitea staging-dev was not in sync with GitHub main, so it was left alone."
    echo "      Sync it as usual before the next release."
fi

echo
echo "The previous ISO is no longer linked and can be removed from the server."
echo "Run 'git pull' on your local main to get the README commit."
