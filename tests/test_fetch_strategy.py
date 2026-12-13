"""Unit tests for per-domain HTTP fetch strategy chain."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


class _FakeResponse:
    def __init__(self, status_code: int = 200, text: str = "ok", headers=None):
        self.status_code = status_code
        self.text = text
        self.headers = headers or {}
        self._json = None

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            err = requests.HTTPError(f"HTTP {self.status_code}")
            err.response = self
            raise err

    def json(self):
        return self._json


def test_strategy_falls_through_on_remote_disconnected_and_caches_domain():
    from sentivo_extractor.core import http_client as hc

    hc.clear_domain_strategy_cache()

    url = "https://livsupplies.co.uk/"
    domain = "livsupplies.co.uk"
    calls: list[str] = []

    remote_exc = requests.exceptions.ConnectionError(
        "('Connection aborted.', RemoteDisconnected('Remote end closed connection without response'))"
    )

    plain_ok = _FakeResponse(200, "<html>plain ok</html>")

    def fake_execute(name, fetched_url, **kwargs):
        calls.append(name)
        assert fetched_url == url
        if name == hc.STRATEGY_EXISTING:
            raise remote_exc
        if name == hc.STRATEGY_PLAIN:
            return plain_ok
        raise AssertionError(f"unexpected strategy {name}")

    with patch.object(hc, "_execute_fetch_strategy", side_effect=fake_execute):
        with patch.object(hc, "STRATEGY_BACKOFF_SEC", 0):
            resp = hc.fetch_with_strategies(url, timeout=5, logger=None)

    assert resp is plain_ok
    assert calls == [hc.STRATEGY_EXISTING, hc.STRATEGY_PLAIN]
    assert hc.get_cached_fetch_strategy(url) == hc.STRATEGY_PLAIN
    assert hc._domain_strategy.get(domain) == hc.STRATEGY_PLAIN

    # Second fetch for same domain uses cached strategy first.
    calls.clear()

    def fake_cached(name, fetched_url, **kwargs):
        calls.append(name)
        if name == hc.STRATEGY_PLAIN:
            return _FakeResponse(200, "cached")
        raise AssertionError(f"should not reach {name}")

    with patch.object(hc, "_execute_fetch_strategy", side_effect=fake_cached):
        with patch.object(hc, "STRATEGY_BACKOFF_SEC", 0):
            resp2 = hc.fetch_with_strategies(
                "https://livsupplies.co.uk/sitemap.xml",
                timeout=5,
                logger=None,
            )

    assert resp2.text == "cached"
    assert calls == [hc.STRATEGY_PLAIN]
    assert hc.get_cached_fetch_strategy(
        "https://www.livsupplies.co.uk/anything"
    ) == hc.STRATEGY_PLAIN


def test_cached_strategy_failure_rewalks_chain():
    from sentivo_extractor.core import http_client as hc

    hc.clear_domain_strategy_cache()
    hc._domain_strategy["example.com"] = hc.STRATEGY_PLAIN

    remote_exc = requests.exceptions.ConnectionError("RemoteDisconnected")
    chrome_ok = _FakeResponse(200, "chrome tls ok")
    calls: list[str] = []

    def fake_execute(name, url, **kwargs):
        calls.append(name)
        if name == hc.STRATEGY_PLAIN:
            raise remote_exc
        if name == hc.STRATEGY_EXISTING:
            raise remote_exc
        if name == hc.STRATEGY_CHROME_TLS:
            return chrome_ok
        if name == hc.STRATEGY_LEGACY:
            raise AssertionError("should stop at chrome_tls")
        raise AssertionError(name)

    with patch.object(hc, "_execute_fetch_strategy", side_effect=fake_execute):
        with patch.object(hc, "STRATEGY_BACKOFF_SEC", 0):
            # Force curl_cffi path available (no RuntimeError skip).
            resp = hc.fetch_with_strategies(
                "https://example.com/page",
                timeout=5,
                logger=None,
            )

    assert resp is chrome_ok
    assert hc.STRATEGY_PLAIN in calls
    assert hc.STRATEGY_CHROME_TLS in calls
    assert hc.get_cached_fetch_strategy("https://example.com/") == hc.STRATEGY_CHROME_TLS


def test_working_existing_strategy_does_not_fall_through():
    from sentivo_extractor.core import http_client as hc

    hc.clear_domain_strategy_cache()
    ok = _FakeResponse(200, "existing works")
    calls: list[str] = []

    def fake_execute(name, url, **kwargs):
        calls.append(name)
        if name == hc.STRATEGY_EXISTING:
            return ok
        raise AssertionError(f"must not fall through to {name}")

    with patch.object(hc, "_execute_fetch_strategy", side_effect=fake_execute):
        resp = hc.fetch_with_strategies("https://goodshop.example/", timeout=5)

    assert resp is ok
    assert calls == [hc.STRATEGY_EXISTING]
    assert hc.get_cached_fetch_strategy("https://goodshop.example/") == hc.STRATEGY_EXISTING
