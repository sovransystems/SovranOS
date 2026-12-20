"""Which upstream changes count as a system update.

A push to the tracked branch always changes the commit hash, but only some
pushes change what the installed system is built from.  These tests pin the
policy in ``update_scope.py`` and — most importantly — the invariant it relies
on: nothing on the inert list is read by any Nix module of the installed
system.
"""

from __future__ import annotations

import ast
import json
import re
import sys
import unittest
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
_APP_PARENT = _REPO_ROOT / "app"
if str(_APP_PARENT) not in sys.path:
    sys.path.insert(0, str(_APP_PARENT))

from sovran_systemsos_web import update_scope  # noqa: E402
from sovran_systemsos_web.update_scope import (  # noqa: E402
    change_affects_system,
    changed_entries,
    is_inert_entry,
)

SERVER = _REPO_ROOT / "app/sovran_systemsos_web/server.py"

# Top level of the repository at 70f4e16 (flake.lock update), abbreviated hashes.
BASE_TREE = {
    ".gitignore": ("blob", "bbc69d6cda"),
    "CONTRIBUTING.md": ("blob", "dc2153792d"),
    "LICENSE": ("blob", "be3f7b28e5"),
    "README.md": ("blob", "3344033341"),
    "SECURITY.md": ("blob", "6a764cc03d"),
    "THIRD_PARTY_NOTICES.md": ("blob", "bf2ddb97f6"),
    "VERSION": ("blob", "c04c650a7a"),
    "app": ("tree", "61d5553483"),
    "assets": ("tree", "fc4418fb02"),
    "configuration.nix": ("blob", "c20bb8f969"),
    "custom.template.nix": ("blob", "e88754f1fc"),
    "docs": ("tree", "3b3694f64f"),
    "flake.lock": ("blob", "8d58104910"),
    "flake.nix": ("blob", "d5f7049fd2"),
    "iso": ("tree", "f8530ee849"),
    "modules": ("tree", "cdc3b853ae"),
    "scripts": ("tree", "5e666cb838"),
    "tests": ("tree", "6664956d34"),
}


def tree(**changes):
    """BASE_TREE with entries replaced (``name=(type, sha)``) or removed (``name=None``)."""
    result = dict(BASE_TREE)
    for name, entry in changes.items():
        if entry is None:
            result.pop(name, None)
        else:
            result[name] = entry
    return result


def changed(*names):
    """BASE_TREE with a new hash for each named entry."""
    return {**BASE_TREE, **{n: (BASE_TREE[n][0], "ffffffffff") for n in names}}


class TestScopePolicy(unittest.TestCase):
    def test_readme_only_change_is_not_an_update(self):
        # The incident: a945d0b "Revise hardware requirements in README" on
        # stable made every machine offer an update that rebuilt nothing.
        self.assertIs(change_affects_system(BASE_TREE, changed("README.md")), False)

    def test_documentation_tests_and_licence_are_inert(self):
        inert = ["README.md", "CONTRIBUTING.md", "SECURITY.md", "THIRD_PARTY_NOTICES.md",
                 "LICENSE", ".gitignore", "docs", "tests"]
        self.assertIs(change_affects_system(BASE_TREE, changed(*inert)), False)

    def test_installer_only_change_is_not_an_update(self):
        # iso/ builds the installation image; an installed machine never
        # evaluates it, so an installer fix rebuilds nothing there.
        self.assertIs(change_affects_system(BASE_TREE, changed("iso")), False)

    def test_installer_change_alongside_a_system_change_is_an_update(self):
        self.assertIs(change_affects_system(BASE_TREE, changed("iso", "modules")), True)

    def test_inert_entries_together_are_not_an_update(self):
        inert = ["README.md", "LICENSE", "docs", "tests", "iso"]
        self.assertIs(change_affects_system(BASE_TREE, changed(*inert)), False)

    def test_everything_the_system_is_built_from_is_an_update(self):
        for name in ["flake.lock", "flake.nix", "configuration.nix", "modules", "app",
                     "assets", "VERSION", "scripts", "custom.template.nix"]:
            with self.subTest(name=name):
                self.assertIs(change_affects_system(BASE_TREE, changed(name)), True)

    def test_one_relevant_change_among_documentation_is_an_update(self):
        self.assertIs(change_affects_system(BASE_TREE, changed("README.md", "docs", "flake.lock")), True)

    def test_identical_trees_are_not_an_update(self):
        # Different commit hashes, same content: an empty commit or a revert.
        self.assertIs(change_affects_system(BASE_TREE, dict(BASE_TREE)), False)

    def test_unknown_entries_are_an_update(self):
        # Fail open: a file or directory nobody classified yet must be offered.
        self.assertIs(change_affects_system(BASE_TREE, tree(newthing=("tree", "1"))), True)
        self.assertIs(change_affects_system(BASE_TREE, tree(**{"Makefile": ("blob", "1")})), True)

    def test_added_and_removed_documentation_is_inert(self):
        self.assertIs(change_affects_system(BASE_TREE, tree(**{"CHANGELOG.md": ("blob", "1")})), False)
        self.assertIs(change_affects_system(BASE_TREE, tree(**{"SECURITY.md": None})), False)

    def test_removing_a_relevant_entry_is_an_update(self):
        self.assertIs(change_affects_system(BASE_TREE, tree(scripts=None)), True)

    def test_a_directory_named_like_a_document_is_not_inert(self):
        self.assertFalse(is_inert_entry("notes.md", "tree"))
        self.assertIs(change_affects_system(BASE_TREE, tree(**{"notes.md": ("tree", "1")})), True)

    def test_a_file_that_becomes_a_directory_is_judged_as_both(self):
        self.assertEqual(changed_entries(BASE_TREE, tree(**{"README.md": ("tree", "1")})),
                         {"README.md": {"blob", "tree"}})
        self.assertIs(change_affects_system(BASE_TREE, tree(**{"README.md": ("tree", "1")})), True)

    def test_missing_tree_is_unknown(self):
        for old, new in ((None, BASE_TREE), (BASE_TREE, None), ({}, BASE_TREE), (None, None)):
            with self.subTest(old=bool(old), new=bool(new)):
                self.assertIsNone(change_affects_system(old, new))


class TestInertListMatchesTheBuild(unittest.TestCase):
    """Nothing on the inert list may be read by the installed system's modules.

    If this fails you referenced an inert path from a Nix module.  Remove that
    name from ``INERT_TOP_LEVEL_NAMES`` in the same commit — otherwise machines
    will stop being offered updates that change it.
    """

    # A Nix path literal: ./x, ../x, ../../x/y — not preceded by characters
    # that would make it part of a URL, an absolute path or an identifier.
    PATH_LITERAL = re.compile(r"(?<![A-Za-z0-9_/.~-])(\.\.?(?:/[A-Za-z0-9_.+-]+)+)")

    # References that are deliberately outside the installed system.  The only
    # one: flake.nix builds the installer image from iso/.  Installed machines
    # consume ``nixosModules.Sovran_SystemsOS`` and never evaluate that output
    # (test_installer_is_only_read_by_the_installer_image pins exactly that).
    NOT_PART_OF_THE_INSTALLED_SYSTEM = {("flake.nix", "./iso/common.nix")}

    def system_nix_files(self):
        files = [_REPO_ROOT / "flake.nix", _REPO_ROOT / "configuration.nix"]
        files += sorted((_REPO_ROOT / "modules").rglob("*.nix"))
        return files

    def referenced_top_level_entries(self):
        found = {}
        for nix_file in self.system_nix_files():
            for line in nix_file.read_text().splitlines():
                if line.lstrip().startswith("#"):
                    continue
                for literal in self.PATH_LITERAL.findall(line):
                    target = (nix_file.parent / literal).resolve()
                    try:
                        relative = target.relative_to(_REPO_ROOT)
                    except ValueError:
                        continue  # points outside the repository
                    if not relative.parts or not target.exists():
                        continue  # the repo root itself, or shell text that is not a repo path
                    source = str(nix_file.relative_to(_REPO_ROOT))
                    if (source, literal) in self.NOT_PART_OF_THE_INSTALLED_SYSTEM:
                        continue
                    found.setdefault(relative.parts[0], set()).add(
                        f"{nix_file.relative_to(_REPO_ROOT)}: {literal}")
        return found

    def test_scanner_sees_the_known_references(self):
        # Guards the regex: if it stops matching, the invariant below is vacuous.
        found = self.referenced_top_level_entries()
        for name in ("app", "assets", "VERSION", "scripts", "modules"):
            self.assertIn(name, found)

    def test_installer_is_only_read_by_the_installer_image(self):
        # iso/ may be ignored by the updater only while the installed system
        # never reads it.  Nothing under modules/ or configuration.nix may
        # mention it, and in flake.nix it may appear only inside the
        # ``sovran_systemsos-iso`` output — never in the module that installed
        # machines build from.
        for nix_file in self.system_nix_files():
            if nix_file.name == "flake.nix" and nix_file.parent == _REPO_ROOT:
                continue
            for number, line in enumerate(nix_file.read_text().splitlines(), 1):
                if line.lstrip().startswith("#"):
                    continue
                for literal in self.PATH_LITERAL.findall(line):
                    target = (nix_file.parent / literal).resolve()
                    self.assertFalse(
                        target == _REPO_ROOT / "iso" or _REPO_ROOT / "iso" in target.parents,
                        f"{nix_file.relative_to(_REPO_ROOT)}:{number} reads the installer "
                        f"directory ({literal}); remove 'iso' from INERT_TOP_LEVEL_NAMES")

        flake = (_REPO_ROOT / "flake.nix").read_text()
        iso_output = flake.index("nixosConfigurations.sovran_systemsos-iso")
        installed_module = flake.index("nixosModules.SovranOS = ")
        self.assertLess(iso_output, installed_module)
        mentions = [m.start() for m in re.finditer(r"\./iso\b", flake)]
        self.assertEqual(len(mentions), 1, "flake.nix should read iso/ exactly once")
        self.assertTrue(
            iso_output < mentions[0] < installed_module,
            "flake.nix reads iso/ outside the installer image output; "
            "remove 'iso' from INERT_TOP_LEVEL_NAMES")
        self.assertNotIn("iso", flake[installed_module:].replace("sovran_systemsos-iso", ""))

    def test_no_module_reads_an_inert_path(self):
        for name, where in self.referenced_top_level_entries().items():
            kind = "tree" if (_REPO_ROOT / name).is_dir() else "blob"
            self.assertFalse(
                is_inert_entry(name, kind),
                f"{name!r} is treated as not affecting the system, but is referenced by: "
                f"{sorted(where)}",
            )

    def test_no_module_reads_the_whole_repository(self):
        # `src = ./.` or `${../..}` from a module would make every file part of
        # the build, including README.md, and void the whole policy.
        whole_repo = re.compile(r"(?<![A-Za-z0-9_/.~-])((?:\.\./)*\.\.?/?)(?=[\s;}\"')\]]|$)")
        for nix_file in self.system_nix_files():
            for number, line in enumerate(nix_file.read_text().splitlines(), 1):
                if line.lstrip().startswith("#"):
                    continue
                for literal in whole_repo.findall(line):
                    if (nix_file.parent / literal).resolve() == _REPO_ROOT:
                        self.fail(f"{nix_file.relative_to(_REPO_ROOT)}:{number} references the "
                                  f"repository root ({literal!r})")

    def test_flake_does_not_embed_its_own_source_or_revision(self):
        # Using the flake's own store path, revision or date in the build
        # would make every commit — README edits included — a different system.
        own_source = re.compile(
            r"\$\{\s*self\s*\}|toString\s+self\b|"
            r"\bself\s*\.\s*(outPath|rev|shortRev|dirtyRev|dirtyShortRev|lastModified"
            r"|lastModifiedDate|narHash|sourceInfo)\b")
        for nix_file in self.system_nix_files():
            for number, line in enumerate(nix_file.read_text().splitlines(), 1):
                if line.lstrip().startswith("#"):
                    continue
                self.assertIsNone(
                    own_source.search(line),
                    f"{nix_file.relative_to(_REPO_ROOT)}:{number} makes the build depend on "
                    f"the whole repository: {line.strip()}")

    def test_inert_names_that_exist_are_what_they_claim(self):
        self.assertTrue((_REPO_ROOT / "docs").is_dir())
        self.assertTrue((_REPO_ROOT / "tests").is_dir())
        self.assertTrue((_REPO_ROOT / "iso").is_dir())
        self.assertNotIn("scripts", update_scope.INERT_TOP_LEVEL_NAMES)


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def read(self):
        return json.dumps(self.payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def server_namespace(responses):
    """The production tree-fetching functions with the network replaced.

    ``responses`` maps a revision to a JSON payload, or to an exception to raise.
    """
    wanted = {"_get_remote_tree", "_revision_change_affects_system"}
    source = ast.parse(SERVER.read_text())
    body = [n for n in source.body if isinstance(n, ast.FunctionDef) and n.name in wanted]
    assert {n.name for n in body} == wanted
    requested = []

    class Request:
        def __init__(self, url, method="GET"):
            self.url = url

        def add_header(self, *args):
            pass

    def urlopen(req, timeout=None):
        rev = req.url.rsplit("/", 1)[-1]
        requested.append(rev)
        response = responses[rev]
        if isinstance(response, Exception):
            raise response
        return FakeResponse(response)

    class urllib_stub:
        class request:
            pass

    urllib_stub.request.Request = Request
    urllib_stub.request.urlopen = urlopen

    from concurrent.futures import ThreadPoolExecutor
    namespace = {
        "json": json, "urllib": urllib_stub, "ThreadPoolExecutor": ThreadPoolExecutor,
        "_REVISION_RE": re.compile(r"[0-9a-f]{40,64}"),
        "_REMOTE_TREE_TIMEOUT": 8,
        "GITEA_TREES_API_BASE": "https://example.invalid/git/trees",
        "_revision_scope_cache": {}, "_REVISION_SCOPE_CACHE_MAX": 32,
        "change_affects_system": change_affects_system,
        "requested": requested,
    }
    exec(compile(ast.Module(body=body, type_ignores=[]), str(SERVER), "exec"), namespace)
    return namespace


def payload(entries, **extra):
    listing = [{"path": name, "type": kind, "sha": sha} for name, (kind, sha) in entries.items()]
    return {"tree": listing, "truncated": False, "total_count": len(listing), **extra}


OLD = "a" * 40
NEW = "b" * 40


class TestRemoteTreeComparison(unittest.TestCase):
    def affects(self, old, new):
        self.ns = server_namespace({OLD: old, NEW: new})
        return self.ns["_revision_change_affects_system"](OLD, NEW)

    def test_readme_only_revision(self):
        self.assertIs(self.affects(payload(BASE_TREE), payload(changed("README.md"))), False)

    def test_flake_lock_revision(self):
        self.assertIs(self.affects(payload(BASE_TREE), payload(changed("flake.lock"))), True)

    def test_definite_answers_are_cached(self):
        self.affects(payload(BASE_TREE), payload(changed("README.md")))
        self.assertEqual(sorted(self.ns["requested"]), [OLD, NEW])
        self.assertIs(self.ns["_revision_change_affects_system"](OLD, NEW), False)
        self.assertEqual(len(self.ns["requested"]), 2)

    def test_network_failure_is_unknown_and_retried(self):
        self.assertIsNone(self.affects(OSError("offline"), payload(BASE_TREE)))
        self.assertIsNone(self.ns["_revision_change_affects_system"](OLD, NEW))
        self.assertEqual(len(self.ns["requested"]), 4)

    def test_incomplete_listings_are_unknown(self):
        good = payload(changed("README.md"))
        for label, bad in {
            "truncated": payload(BASE_TREE, truncated=True),
            "paginated": payload(BASE_TREE, total_count=len(BASE_TREE) + 1),
            "empty": {"tree": [], "truncated": False, "total_count": 0},
            "not a tree": {"message": "not found"},
            "missing hash": {"tree": [{"path": "README.md", "type": "blob"}]},
        }.items():
            with self.subTest(label):
                self.assertIsNone(self.affects(bad, good))

    def test_only_commit_hashes_are_requested(self):
        ns = server_namespace({})
        for rev in (None, "", "stable", "../../etc/passwd", "abc", "A" * 40):
            self.assertIsNone(ns["_get_remote_tree"](rev))
        self.assertEqual(ns["requested"], [])


if __name__ == "__main__":
    unittest.main()
