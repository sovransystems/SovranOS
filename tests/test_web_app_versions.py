"""Installed Nextcloud and WordPress versions, read through the helper."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "app"))

pytest.importorskip("fastapi")

from sovranos_hub import priv_helper, server  # noqa: E402
from test_priv_helper import _start_test_server  # noqa: E402

NEXTCLOUD = "phpfpm-nextcloud.service"
WORDPRESS = "phpfpm-wordpress.service"


@pytest.fixture
def web(tmp_path, monkeypatch):
    """/var/lib/www as only the helper sees it."""
    www = tmp_path / "var/lib/www"
    (www / "nextcloud").mkdir(parents=True)
    (www / "wordpress/wp-includes").mkdir(parents=True)
    (www / "nextcloud/version.php").write_text(
        "<?php\n$OC_Version = [32, 0, 3, 2];\n$OC_VersionString = '32.0.3';\n")
    (www / "wordpress/wp-includes/version.php").write_text(
        "<?php\n$wp_version = '6.9';\n$wp_db_version = 60717;\n")
    srv, client, sock = _start_test_server(tmp_path)
    monkeypatch.setenv(priv_helper.SOCKET_ENV_VAR, sock)
    yield www, client
    srv.stop()


def test_versions_come_from_the_installed_applications(web):
    assert server._get_service_version(NEXTCLOUD) == "v32.0.3"
    assert server._get_service_version(WORDPRESS) == "v6.9"


def test_missing_application_has_no_version(web):
    (web[0] / "nextcloud/version.php").unlink()
    assert server._get_service_version(NEXTCLOUD) is None


def test_unreachable_helper_has_no_version(web, monkeypatch, tmp_path):
    monkeypatch.setenv(priv_helper.SOCKET_ENV_VAR, str(tmp_path / "gone.sock"))
    assert server._get_service_version(NEXTCLOUD) is None


def test_links_are_refused(web, tmp_path):
    www, client = web
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "version.php").write_text("$OC_VersionString = '1.0';\n$wp_version = '1.0';\n")

    (www / "nextcloud/version.php").unlink()
    (www / "nextcloud/version.php").symlink_to(elsewhere / "version.php")
    assert client.web_app_version(NEXTCLOUD) is None

    (www / "wordpress/wp-includes/version.php").unlink()
    (www / "wordpress/wp-includes").rmdir()
    (www / "wordpress/wp-includes").symlink_to(elsewhere)
    assert client.web_app_version(WORDPRESS) is None


def test_named_pipe_does_not_hang_the_helper(web):
    www, client = web
    (www / "nextcloud/version.php").unlink()
    os.mkfifo(www / "nextcloud/version.php")
    assert client.web_app_version(NEXTCLOUD) is None


def test_only_a_plain_version_number_is_returned(web):
    www, client = web
    for value in ("<b>1.0</b>", "1.0\nroot:x:0", "9" * 65):
        (www / "nextcloud/version.php").write_text(f"$OC_VersionString = '{value}';\n")
        assert client.web_app_version(NEXTCLOUD) is None


def test_other_units_are_refused(web):
    with pytest.raises(priv_helper.PrivHelperError):
        web[1].web_app_version("sshd.service")
