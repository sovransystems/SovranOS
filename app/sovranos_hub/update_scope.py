"""Decide whether new commits on the tracked branch change the installed system.

The Hub offers an update whenever the commit pinned in ``/etc/nixos/flake.lock``
differs from the head of the tracked branch.  A commit hash changes for every
push, including ones that cannot alter the machine: a README edit, a new test,
a licence notice, an installer fix.  Offering those as updates asks the user to download, rebuild
and restart for a system that comes out byte-for-byte identical.

This module answers one question: *between two revisions, did anything change
that the installed system is built from?*  It compares the top-level git tree
of both revisions — each entry carries the hash of everything beneath it, so
two small listings give the exact net difference no matter how many commits
lie in between, and regardless of merges, reverts or rewritten history.

The policy is deliberately fail-open:

* Only entries on the short inert list below can be ignored.  Anything the
  list does not name — including files and directories added in the future —
  counts as a real update.
* If either tree is unknown the answer is "unknown", and the caller keeps
  offering the update exactly as it did before this module existed.

Wrongly offering an update costs the user a few minutes.  Wrongly hiding one
leaves a machine unpatched, so every doubt resolves towards offering.

This module has no FastAPI, network or systemd dependencies so the policy can
be tested without importing the Hub server.
"""

from __future__ import annotations

# Top-level repository entries that are never part of the installed system.
#
# KEEP THIS LIST SHORT AND BORING.  An entry belongs here only if no Nix module
# of the installed system reads it — tests/test_update_scope.py enforces that
# by scanning every module for path references.  ``scripts`` is NOT inert:
# modules/postgresql-major-upgrade.nix ships scripts/postgresql-major-upgrade.sh.
#
# ``iso`` is the installer: its NixOS configuration, UI and assets.  It builds
# the installation image and writes /etc/nixos on a NEW machine; an installed
# machine never evaluates it.  flake.nix reads iso/ only for the
# ``sovran_systemsos-iso`` output, never for ``nixosModules.Sovran_SystemsOS``.
#
# Removing a name is always safe.  Adding one needs the same care as a release:
# machines in the field judge future commits with the list they have installed.
INERT_TOP_LEVEL_NAMES = frozenset({
    "LICENSE",
    ".gitignore",
    ".github",
    "docs",
    "tests",
    "iso",
})

# Top-level *files* with these suffixes are documentation (README.md,
# CONTRIBUTING.md, SECURITY.md, THIRD_PARTY_NOTICES.md, ...).  Directories are
# never matched by suffix.
INERT_TOP_LEVEL_FILE_SUFFIXES = (".md",)

_FILE_TYPE = "blob"


def is_inert_entry(name: str, entry_type: str) -> bool:
    """Return whether a top-level tree entry cannot affect the installed system."""
    if name in INERT_TOP_LEVEL_NAMES:
        return True
    if entry_type == _FILE_TYPE and name.lower().endswith(INERT_TOP_LEVEL_FILE_SUFFIXES):
        return True
    return False


def changed_entries(old_tree: dict, new_tree: dict) -> dict:
    """Return the top-level entries that differ between two trees.

    Both arguments map an entry name to a ``(type, sha)`` tuple.  The result
    maps each differing name to the set of types it had on either side, so an
    entry that turned from a file into a directory is judged as both.
    """
    changed = {}
    for name in set(old_tree) | set(new_tree):
        old = old_tree.get(name)
        new = new_tree.get(name)
        if old == new:
            continue
        changed[name] = {entry[0] for entry in (old, new) if entry is not None}
    return changed


def change_affects_system(old_tree: dict | None, new_tree: dict | None) -> bool | None:
    """Return whether moving from ``old_tree`` to ``new_tree`` changes the system.

    ``True``  — at least one differing entry is not on the inert list.
    ``False`` — the trees are identical, or every difference is inert.
    ``None``  — a tree is missing or empty, so nothing can be concluded.
    """
    if not old_tree or not new_tree:
        return None
    for name, types in changed_entries(old_tree, new_tree).items():
        if not all(is_inert_entry(name, entry_type) for entry_type in types):
            return True
    return False
