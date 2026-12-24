"""Offline tests for reusing and refreshing cached pages."""

from itertools import count
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from modern_gopher.browser.terminal import GopherBrowser
from modern_gopher.core.client import GopherClient
from modern_gopher.core.url import parse_gopher_url

URL = "gopher://example.com/"


@pytest.fixture(name="server")
def server_fixture():
    """A fake server whose menu changes with every request."""
    numbers = count(1)

    def respond(*_args, **_kwargs):
        yield f"0Version {next(numbers)}\t/a\texample.com\t70\r\n.\r\n".encode()

    with patch("modern_gopher.core.client.request_gopher_resource", side_effect=respond) as mock:
        yield mock


def title(client, url=URL):
    return client.get_resource(url)[0].display_string


def test_menu_is_requested_once_and_kept_between_runs(server, tmp_path):
    client = GopherClient(cache_dir=str(tmp_path))
    assert [title(client), title(client)] == ["Version 1", "Version 1"]
    assert title(GopherClient(cache_dir=str(tmp_path))) == "Version 1"
    assert server.call_count == 1


@pytest.mark.parametrize("on_disk", [True, False])
def test_refresh_loads_the_page_from_the_server(server, tmp_path, on_disk):
    client = GopherClient(cache_dir=str(tmp_path) if on_disk else None)
    assert title(client) == "Version 1"

    shown = []
    browser = SimpleNamespace(
        client=client,
        current_url=str(parse_gopher_url(URL)),  # as the browser stores it
        navigate_to=lambda url: shown.append(title(client, url)),
    )
    GopherBrowser.refresh(browser)

    assert shown == ["Version 2"]
    assert title(client) == "Version 2"
    assert server.call_count == 2


def test_removing_one_page_keeps_the_others(server, tmp_path):
    other = "gopher://example.com/1/other"
    client = GopherClient(cache_dir=str(tmp_path))
    title(client)
    title(client, other)

    client.remove_from_cache(URL)
    client.remove_from_cache("gopher://example.com/1/never-visited")

    assert title(client, other) == "Version 2"
    assert title(client) == "Version 3"


def test_a_file_that_cannot_be_removed_is_not_fatal(server, tmp_path, caplog):
    client = GopherClient(cache_dir=str(tmp_path))
    title(client)
    with patch("modern_gopher.core.client.os.remove", side_effect=PermissionError("locked")):
        client.remove_from_cache(URL)
    assert "Could not remove cached file" in caplog.text
