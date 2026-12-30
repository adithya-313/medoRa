"""The files of the owner app, as the API serves them."""

from __future__ import annotations

import re
from pathlib import Path

import httpx
import pytest

from cloud import pages
from cloud.app import create_app
from tools.testing.identity import call_app

pytestmark = pytest.mark.unit
ISSUER = "https://login.example/realms/medora"


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    """A small app that was built."""
    (tmp_path / "ui" / "assets").mkdir(parents=True)
    (tmp_path / "ui" / "index.html").write_text("<!doctype html><title>medoRa</title>", encoding="utf-8")
    (tmp_path / "ui" / "assets" / "index-1a2b.js").write_text("// " + "x" * 5000, encoding="utf-8")
    (tmp_path / "secret.txt").write_text("not for anybody", encoding="utf-8")
    return tmp_path / "ui"


def get(folder: Path, path: str) -> httpx.Response:
    """Ask an API with this app for one file."""
    api = create_app("test")
    assert pages.add_owner_pages(api, ISSUER, folder)
    return call_app(api, "GET", path, {"Accept-Encoding": "gzip"})


def test_the_first_page_has_strict_rules_and_is_asked_for_again(folder: Path) -> None:
    """The browser may load only our own files, and ask only our API and the login page."""
    answer = get(folder, "/owner/")
    assert answer.status_code == 200 and "medoRa" in answer.text
    rules = answer.headers["content-security-policy"]
    assert rules == f"{pages.RULES}; connect-src 'self' https://login.example"
    assert "unsafe-inline" not in rules.replace("style-src 'self' 'unsafe-inline'", "")
    assert (answer.headers["cache-control"], answer.headers["referrer-policy"]) == ("no-cache", "no-referrer")
    assert answer.headers["x-content-type-options"] == "nosniff"


def test_files_with_a_fingerprint_stay_in_the_browser_and_travel_small(folder: Path) -> None:
    """A slow phone loads them once."""
    answer = get(folder, "/owner/assets/index-1a2b.js")
    assert answer.headers["cache-control"] == pages.FOREVER
    assert answer.headers["content-encoding"] == "gzip"
    # A wrong address must not be remembered for a year.
    missing = get(folder, "/owner/assets/index-9z.js")
    assert missing.status_code == 404 and "cache-control" not in missing.headers


@pytest.mark.parametrize("path", ["/owner/../secret.txt", "/owner/%2e%2e/secret.txt", "/owner/..%2fsecret.txt"])  # fmt: skip
def test_nothing_outside_the_folder_can_be_read(folder: Path, path: str) -> None:
    """Whatever the address looks like."""
    assert get(folder, path).status_code == 404


def test_without_the_built_app_nothing_is_added(tmp_path: Path) -> None:
    """The API then works as before."""
    api = create_app("test")
    assert pages.add_owner_pages(api, ISSUER, tmp_path) is False
    assert call_app(api, "GET", "/owner/", {}).status_code == 404


def test_the_browser_tests_run_under_the_same_rules() -> None:
    """owner/vite.config.ts has a copy, because a browser test without the rules would not notice a forbidden file."""
    text = Path("owner/vite.config.ts").read_text(encoding="utf-8")
    copy = re.search(r'RULES = "([^"]+)"', text)
    assert copy is not None and copy.group(1) == pages.RULES
