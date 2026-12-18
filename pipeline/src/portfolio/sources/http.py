"""Minimal HTTP GET helper. Adapters take a `fetch` callable so tests can
inject a fake transport instead of hitting real providers over the network."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable

Fetcher = Callable[[str], bytes]

# Identify the client honestly to every provider. Some (Yahoo) reject the
# default urllib agent outright; the rest simply deserve to know who is
# calling them.
USER_AGENT = 'AlphaSeek-portfolio-pipeline/0.1'

# Free providers occasionally stall or hiccup. Before retries were added, a
# single 10-second read timeout from Frankfurter failed the whole daily run
# (3 Nov and 16 Dec 2026). Transient errors are retried with backoff; anything
# that still fails after the last attempt is raised, so the build still fails
# loudly rather than valuing with missing data.
ATTEMPTS = 4
BACKOFF_SECONDS = (2.0, 5.0, 15.0)
TIMEOUT_SECONDS = 20.0


def _is_transient(exc: Exception) -> bool:
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code == 429 or exc.code >= 500
    # URLError covers DNS and connection failures; TimeoutError and
    # ConnectionError cover stalled or dropped sockets mid-read.
    return isinstance(exc, (urllib.error.URLError, TimeoutError, ConnectionError))


def _urlopen_once(url: str, timeout: float) -> bytes:
    request = urllib.request.Request(url, headers={'User-Agent': USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as resp:
        return resp.read()


def urlopen_fetcher(
    url: str,
    timeout: float = TIMEOUT_SECONDS,
    *,
    attempts: int = ATTEMPTS,
    backoff: tuple[float, ...] = BACKOFF_SECONDS,
    open_once: Callable[[str, float], bytes] = _urlopen_once,
    sleep: Callable[[float], None] = time.sleep,
) -> bytes:
    for attempt in range(attempts):
        try:
            return open_once(url, timeout)
        except Exception as exc:
            if attempt == attempts - 1 or not _is_transient(exc):
                raise
            # The URL may carry an API key in its query string, so log only
            # the host, never the full URL (ground rule 7).
            host = urllib.parse.urlsplit(url).hostname
            delay = backoff[min(attempt, len(backoff) - 1)]
            print(
                f'Fetch from {host} failed ({type(exc).__name__}); '
                f'retrying in {delay:g}s (attempt {attempt + 2} of {attempts})'
            )
            sleep(delay)
    raise AssertionError('unreachable')


def fetch_json(url: str, fetch: Fetcher = urlopen_fetcher) -> dict:
    return json.loads(fetch(url))
