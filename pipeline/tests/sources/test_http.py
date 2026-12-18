import urllib.error

import pytest

from portfolio.sources.http import urlopen_fetcher

URL = "https://example.invalid/prices?symbol=TEST:AAA&apikey=secret"


def _flaky(failures):
    """An opener that raises each exception in `failures` in turn, then succeeds."""
    calls = []

    def open_once(url, timeout):
        calls.append(url)
        if len(calls) <= len(failures):
            raise failures[len(calls) - 1]
        return b"{}"

    return open_once, calls


def test_retries_a_timeout_then_succeeds():
    open_once, calls = _flaky([TimeoutError("The read operation timed out")])
    sleeps = []
    assert urlopen_fetcher(URL, open_once=open_once, sleep=sleeps.append) == b"{}"
    assert len(calls) == 2
    assert sleeps == [2.0]


def test_retries_server_errors_and_rate_limits():
    errors = [
        urllib.error.HTTPError(URL, 503, "Service Unavailable", {}, None),
        urllib.error.HTTPError(URL, 429, "Too Many Requests", {}, None),
        urllib.error.URLError("connection reset"),
    ]
    open_once, calls = _flaky(errors)
    sleeps = []
    assert urlopen_fetcher(URL, open_once=open_once, sleep=sleeps.append) == b"{}"
    assert len(calls) == 4
    assert sleeps == [2.0, 5.0, 15.0]


def test_gives_up_after_the_last_attempt():
    open_once, calls = _flaky([TimeoutError()] * 4)
    with pytest.raises(TimeoutError):
        urlopen_fetcher(URL, open_once=open_once, sleep=lambda s: None)
    assert len(calls) == 4


def test_does_not_retry_client_errors():
    open_once, calls = _flaky([urllib.error.HTTPError(URL, 404, "Not Found", {}, None)])
    with pytest.raises(urllib.error.HTTPError):
        urlopen_fetcher(URL, open_once=open_once, sleep=lambda s: None)
    assert len(calls) == 1


def test_retry_log_names_the_host_but_not_the_query(capsys):
    open_once, _ = _flaky([TimeoutError()])
    urlopen_fetcher(URL, open_once=open_once, sleep=lambda s: None)
    out = capsys.readouterr().out
    assert "example.invalid" in out
    assert "secret" not in out
