"""Security regression tests for F-02: structured custom.nix Hub RPC.

Verifies that:
1. The legacy raw ``write_custom_nix`` RPC operation is removed from the
   privilege helper so a compromised web process cannot inject arbitrary Nix.
2. ``write_hub_overrides`` strictly allowlists feature IDs, boolean values,
   Nostr pubkeys, IANA timezones, and locales.
3. Operator-authored Nix outside the HUB_BEGIN..HUB_END markers is preserved
   byte-for-byte, and /etc/nixos/custom.nix is written with mode 0600.
4. ``server._write_hub_overrides`` delegates structured parameters to
   ``client.write_hub_overrides`` and strips deprecated feature IDs.
"""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "app"))

from sovranos_hub import priv_helper  # noqa: E402
from sovranos_hub.priv_helper import (  # noqa: E402
    ALLOWED_HUB_FEATURE_IDS,
    ALLOWED_HUB_LOCALES,
    HUB_CUSTOM_NIX_BEGIN,
    HUB_CUSTOM_NIX_END,
    PrivHelperDispatcher,
    PrivHelperValidationError,
)


def _make_dispatcher(tmp_path: Path) -> tuple[PrivHelperDispatcher, Path]:
    custom_nix = tmp_path / "etc" / "nixos" / "custom.nix"
    custom_nix.parent.mkdir(parents=True, exist_ok=True)
    dispatcher = PrivHelperDispatcher(
        custom_nix_path=str(custom_nix),
        domains_dir=str(tmp_path / "var" / "lib" / "domains"),
        ddns_urls_path=str(tmp_path / "var" / "lib" / "ddns" / "urls"),
        secret_root_prefix=str(tmp_path),
    )
    return dispatcher, custom_nix


def test_raw_write_custom_nix_op_is_removed(tmp_path: Path) -> None:
    dispatcher, _ = _make_dispatcher(tmp_path)
    assert "write_custom_nix" not in dispatcher._handlers
    assert not hasattr(priv_helper.PrivHelperClient, "write_custom_nix")
    with pytest.raises(PrivHelperValidationError, match="Unknown or disallowed operation"):
        dispatcher.dispatch({
            "op": "write_custom_nix",
            "params": {"content": "{ systemd.services.pwn.script = \"id\"; }\n"},
        })


def test_write_hub_overrides_preserves_operator_nix_and_sets_0600(tmp_path: Path) -> None:
    dispatcher, custom_nix = _make_dispatcher(tmp_path)
    custom_nix.write_text(
        "{ config, pkgs, lib, ... }:\n"
        "{\n"
        "  # Operator custom setting\n"
        "  services.postgresql.settings.shared_buffers = lib.mkForce \"1GB\";\n"
        "}\n",
        encoding="utf-8",
    )

    res = dispatcher.dispatch({
        "op": "write_hub_overrides",
        "params": {
            "features": {"rdp": True, "btcpay-web": False, "sshd": True},
            "nostr_pubkey": "ABCDEF" + "0" * 58,
            "timezone": "America/New_York",
            "locale": "es_ES.UTF-8",
        },
    })
    assert res["written"] is True

    text = custom_nix.read_text(encoding="utf-8")
    assert 'services.postgresql.settings.shared_buffers = lib.mkForce "1GB";' in text
    assert HUB_CUSTOM_NIX_BEGIN in text
    assert HUB_CUSTOM_NIX_END in text
    assert "  sovran_systemsOS.web.btcpayserver = lib.mkForce false;" in text
    assert "  sovran_systemsOS.features.rdp = lib.mkForce true;" in text
    assert "  sovran_systemsOS.features.sshd = lib.mkForce true;" in text
    assert f'  sovran_systemsOS.nostr_pubkey = lib.mkForce "{"abcdef" + "0" * 58}";' in text
    assert '  time.timeZone = lib.mkForce "America/New_York";' in text
    assert '  i18n.defaultLocale = lib.mkForce "es_ES.UTF-8";' in text
    assert stat.S_IMODE(os.stat(custom_nix).st_mode) == 0o600

    # Updating again replaces ONLY the managed block without duplicating markers.
    dispatcher.dispatch({
        "op": "write_hub_overrides",
        "params": {
            "features": {"rdp": False},
            "nostr_pubkey": None,
            "timezone": "UTC",
            "locale": "en_US.UTF-8",
        },
    })
    text2 = custom_nix.read_text(encoding="utf-8")
    assert text2.count(HUB_CUSTOM_NIX_BEGIN) == 1
    assert text2.count(HUB_CUSTOM_NIX_END) == 1
    assert 'services.postgresql.settings.shared_buffers = lib.mkForce "1GB";' in text2
    assert "  sovran_systemsOS.features.rdp = lib.mkForce false;" in text2
    assert "sovran_systemsOS.features.sshd" not in text2


@pytest.mark.parametrize(
    "bad_params",
    [
        # Arbitrary Nix injection via feature key
        {"features": {"rdp = true; systemd.services.pwn.enable": True}},
        {"features": {"unknown-feature": True}},
        # Non-boolean feature values (including int 1/0 and strings)
        {"features": {"rdp": "true; pwn = 1"}},
        {"features": {"rdp": 1}},
        {"features": ["rdp"]},
        # Bad nostr pubkeys (injection, wrong length, non-hex)
        {"features": {}, "nostr_pubkey": '"; systemd.services.pwn = {}; #'},
        {"features": {}, "nostr_pubkey": "z" * 64},
        {"features": {}, "nostr_pubkey": "a" * 63},
        {"features": {}, "nostr_pubkey": 12345},
        # Bad timezones (Nix quote breakout, path traversal, unknown IANA)
        {"features": {}, "timezone": 'UTC"; systemd.services.pwn = {}; #'},
        {"features": {}, "timezone": "../../etc/shadow"},
        {"features": {}, "timezone": "NotA/RealTimezone"},
        {"features": {}, "timezone": "UTC\n  pwn = true;"},
        # Bad locales (Nix quote breakout, not in allowlist)
        {"features": {}, "locale": 'en_US.UTF-8"; pwn = true; #'},
        {"features": {}, "locale": "xx_XX.UTF-8"},
    ],
)
def test_write_hub_overrides_rejects_nix_injection_and_invalid_inputs(
    tmp_path: Path, bad_params: dict
) -> None:
    dispatcher, custom_nix = _make_dispatcher(tmp_path)
    original = "{ config, pkgs, lib, ... }:\n{\n}\n"
    custom_nix.write_text(original, encoding="utf-8")

    with pytest.raises(PrivHelperValidationError):
        dispatcher.dispatch({"op": "write_hub_overrides", "params": bad_params})

    # File must remain untouched on validation failure.
    assert custom_nix.read_text(encoding="utf-8") == original


def test_allowlists_cover_all_registry_features_and_locales() -> None:
    """Guard against bidirectional drift between server.py / system_locale.py and priv_helper.py."""
    import re

    server_src = (REPO_ROOT / "app" / "sovranos_hub" / "server.py").read_text(encoding="utf-8")
    registry_match = re.search(r"FEATURE_REGISTRY\s*(?::[^=]+)?=\s*\[(.*?)\n\]", server_src, re.S)
    assert registry_match is not None
    registry_ids = set(re.findall(r'^ {8}"id":\s*"([^"]+)"', registry_match.group(1), re.M))
    assert ALLOWED_HUB_FEATURE_IDS == registry_ids

    locale_src = (
        REPO_ROOT / "app" / "sovranos_hub" / "routers" / "system_locale.py"
    ).read_text(encoding="utf-8")
    loc_match = re.search(r"SUPPORTED_LOCALES\s*=\s*\[(.*?)\]", locale_src, re.S)
    assert loc_match is not None
    supported_locales = set(re.findall(r'"([^"]+)"', loc_match.group(1)))
    assert ALLOWED_HUB_LOCALES == supported_locales

    assert "client.write_custom_nix" not in server_src
    assert "client.write_hub_overrides(" in server_src
