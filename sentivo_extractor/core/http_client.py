"""HTTP client with rate limiting, retries, robots awareness, and Cloudflare bypass."""

from __future__ import annotations

import logging
import os
import time
from typing import Any
from urllib.parse import urlparse

import requests
from requests.exceptions import (
    ConnectionError as RequestsConnectionError,
    ReadTimeout,
    SSLError,
    Timeout,
)

from sentivo_extractor.core.cloudflare import (
    clear_cloudscraper_cache,
    domain_uses_cloudscraper,
    fetch_with_cloudscraper,
    is_cloudflare_challenge,
)
from sentivo_extractor.core.utils import (
    BROWSER_HEADERS,
    BROWSER_USER_AGENT,
    DEFAULT_USER_AGENT,
    RateLimiter,
    RobotsCache,
)

# Per-domain fetch strategies (SiteGround/nginx drops Chrome-UA + plain TLS).
# Order: keep existing path first so working domains stay unchanged; fall through
# only after connection-level failure or HTTP 403/429/503.
STRATEGY_EXISTING = "existing"
STRATEGY_PLAIN = "plain"
STRATEGY_CHROME_TLS = "chrome_tls"
STRATEGY_LEGACY = "legacy"
STRATEGY_ORDER: tuple[str, ...] = (
    STRATEGY_EXISTING,
    STRATEGY_PLAIN,
    STRATEGY_CHROME_TLS,
    STRATEGY_LEGACY,
)
PLAIN_USER_AGENT = "curl/8.4.0"
PLAIN_HEADERS: dict[str, str] = {
    "User-Agent": PLAIN_USER_AGENT,
    "Accept": "*/*",
}
STRATEGY_BACKOFF_SEC = 0.35
_FALLBACK_HTTP_STATUS = frozenset({403, 429, 503})

_domain_strategy: dict[str, str] = {}
_curl_cffi_warned = False

# Optional residential / datacenter proxy for blocked storefronts.
# GUI / CLI call set_proxy(); subprocesses inherit via SENTIVO_HTTP_PROXY.
_proxy_url: str | None = None
_PROXY_ENV = "SENTIVO_HTTP_PROXY"


def set_proxy(proxy_url: str | None) -> None:
    """Set global HTTP(S) proxy used by requests + cloudscraper fetch paths."""
    global _proxy_url
    cleaned = (proxy_url or "").strip() or None
    _proxy_url = cleaned
    if cleaned:
        os.environ[_PROXY_ENV] = cleaned
    else:
        os.environ.pop(_PROXY_ENV, None)
    # New proxy → drop sticky scrapers so they pick up proxies= on next use.
    clear_cloudscraper_cache()


def get_proxy_url() -> str | None:
    if _proxy_url:
        return _proxy_url
    return (os.environ.get(_PROXY_ENV) or "").strip() or None


def get_proxy() -> str | None:
    """Return the current `_proxy_url` (GUI / env). Alias of get_proxy_url()."""
    return get_proxy_url()


def proxy_dict() -> dict[str, str] | None:
    url = get_proxy()
    if not url:
        return None
    return {"http": url, "https": url}


def clear_domain_strategy_cache() -> None:
    """Reset per-domain strategy cache (tests / new runs)."""
    _domain_strategy.clear()


def get_cached_fetch_strategy(url: str) -> str | None:
    key = _strategy_domain(url)
    return _domain_strategy.get(key) if key else None


def _strategy_domain(url: str) -> str:
    try:
        host = (urlparse(url).netloc or "").lower()
    except Exception:
        return ""
    if host.startswith("www."):
        host = host[4:]
    return host


def _is_connection_level_failure(exc: BaseException) -> bool:
    """True for abrupt TLS/connection drops that warrant a strategy switch."""
    if isinstance(
        exc,
        (
            RequestsConnectionError,
            ConnectionError,
            SSLError,
            ReadTimeout,
            Timeout,
            requests.exceptions.ChunkedEncodingError,
        ),
    ):
        return True
    name = type(exc).__name__
    if name in {
        "RemoteDisconnected",
        "ProtocolError",
        "SSLEOFError",
        "SSLError",
        "ReadTimeoutError",
    }:
        return True
    msg = str(exc).lower()
    if "remotedisconnected" in msg or "connection aborted" in msg:
        return True
    if "missing close_notify" in msg or "connection reset" in msg:
        return True
    return False


def _should_fallback_status(status: int | None) -> bool:
    return status in _FALLBACK_HTTP_STATUS if status is not None else False


def _set_domain_strategy(
    domain: str, name: str, logger: logging.Logger | None
) -> None:
    if not domain:
        return
    prev = _domain_strategy.get(domain)
    _domain_strategy[domain] = name
    if prev != name and logger is not None:
        logger.info("[Fetch] %s -> strategy=%s", domain, name)


def _execute_fetch_strategy(
    name: str,
    url: str,
    *,
    session: requests.Session | None,
    timeout: float,
    proxies: dict[str, str] | None,
    request_kwargs: dict[str, Any],
) -> Any:
    """Run a single named strategy once. Returns a response-like object."""
    opts = dict(request_kwargs)
    opts.setdefault("timeout", timeout)
    opts.setdefault("allow_redirects", True)
    if proxies:
        opts["proxies"] = proxies
        opts["timeout"] = max(float(opts.get("timeout") or timeout), 60.0)

    if name == STRATEGY_EXISTING:
        sess = session or requests.Session()
        if session is None and "headers" not in opts:
            opts["headers"] = {"User-Agent": DEFAULT_USER_AGENT}
        return sess.get(url, **opts)

    if name == STRATEGY_PLAIN:
        # Curl-style UA only — SiteGround accepts this where Chrome UA fails.
        plain_opts = {
            "timeout": opts.get("timeout", timeout),
            "allow_redirects": opts.get("allow_redirects", True),
            "headers": dict(PLAIN_HEADERS),
        }
        if proxies:
            plain_opts["proxies"] = proxies
        return requests.get(url, **plain_opts)

    if name == STRATEGY_CHROME_TLS:
        global _curl_cffi_warned
        try:
            from curl_cffi import requests as curl_requests  # type: ignore
        except Exception as exc:  # pragma: no cover - optional dep
            if not _curl_cffi_warned:
                logging.getLogger("sentivo_extractor").warning(
                    "[Fetch] curl_cffi unavailable — skipping chrome_tls (%s)",
                    exc,
                )
                _curl_cffi_warned = True
            raise RuntimeError("curl_cffi_unavailable") from exc
        chrome_opts: dict[str, Any] = {
            "timeout": opts.get("timeout", timeout),
            "allow_redirects": opts.get("allow_redirects", True),
            "impersonate": "chrome124",
        }
        # Do not set UA / browser headers manually — impersonate owns the TLS+JA3 fingerprint.
        if proxies:
            chrome_opts["proxies"] = proxies
        return curl_requests.get(url, **chrome_opts)

    if name == STRATEGY_LEGACY:
        legacy_opts = {
            "timeout": opts.get("timeout", timeout),
            "allow_redirects": opts.get("allow_redirects", True),
            "headers": dict(BROWSER_HEADERS),
        }
        if proxies:
            legacy_opts["proxies"] = proxies
        return requests.get(url, **legacy_opts)

    raise ValueError(f"Unknown fetch strategy: {name}")


def fetch_with_strategies(
    url: str,
    *,
    session: requests.Session | None = None,
    timeout: float = 25.0,
    proxies: dict[str, str] | None = None,
    logger: logging.Logger | None = None,
    request_kwargs: dict[str, Any] | None = None,
    raise_for_status: bool = True,
) -> Any:
    """
    Fetch URL with per-domain strategy chain.

    1) existing (shared session / DEFAULT_USER_AGENT) — unchanged for working hosts
    2) plain curl UA
    3) curl_cffi chrome124 impersonation
    4) legacy BROWSER_USER_AGENT + BROWSER_HEADERS

    One attempt per strategy; short backoff between fall-throughs.
    Caches the first working strategy per domain for the process lifetime.
    """
    log = logger or logging.getLogger("sentivo_extractor")
    domain = _strategy_domain(url)
    kwargs = dict(request_kwargs or {})
    proxy = proxies if proxies is not None else proxy_dict()

    order = list(STRATEGY_ORDER)
    cached = _domain_strategy.get(domain) if domain else None
    if cached and cached in STRATEGY_ORDER:
        order = [cached] + [s for s in STRATEGY_ORDER if s != cached]

    last_exc: BaseException | None = None
    for idx, name in enumerate(order):
        try:
            resp = _execute_fetch_strategy(
                name,
                url,
                session=session,
                timeout=timeout,
                proxies=proxy,
                request_kwargs=kwargs,
            )
            if resp is None:
                raise requests.RequestException(f"GET returned None for {url}")

            status = getattr(resp, "status_code", None)
            body = ""
            try:
                body = str(getattr(resp, "text", None) or "")
            except Exception:
                body = ""

            # Cloudflare challenge pages: keep response for caller's cloudscraper path.
            if is_cloudflare_challenge(body, status_code=status):
                _set_domain_strategy(domain, name, log)
                return resp

            if _should_fallback_status(status if isinstance(status, int) else None):
                last_exc = requests.HTTPError(
                    f"HTTP {status} for {url}", response=resp
                )
                if idx < len(order) - 1:
                    time.sleep(STRATEGY_BACKOFF_SEC)
                continue

            if raise_for_status:
                raise_fn = getattr(resp, "raise_for_status", None)
                if callable(raise_fn):
                    raise_fn()
                elif isinstance(status, int) and status >= 400:
                    raise requests.HTTPError(
                        f"HTTP {status} for {url}", response=resp
                    )

            _set_domain_strategy(domain, name, log)
            return resp

        except RuntimeError as exc:
            # Missing curl_cffi — skip chrome_tls only.
            if "curl_cffi_unavailable" in str(exc):
                last_exc = exc
                continue
            raise
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            status = None
            resp = getattr(exc, "response", None)
            if resp is not None:
                status = getattr(resp, "status_code", None)
            if _is_connection_level_failure(exc) or _should_fallback_status(
                status if isinstance(status, int) else None
            ):
                if idx < len(order) - 1:
                    time.sleep(STRATEGY_BACKOFF_SEC)
                continue
            raise

    if last_exc is not None:
        raise last_exc
    raise requests.RequestException(f"All fetch strategies failed for {url}")


def _playwright_proxy_from_url(raw: str | None) -> dict[str, str] | None:
    """Parse http://user:pass@host:port into Playwright launch proxy config."""
    from urllib.parse import unquote, urlparse

    if not (raw or "").strip():
        return None
    raw = raw.strip()
    parsed = urlparse(raw)
    if not parsed.hostname:
        return {"server": raw}
    scheme = parsed.scheme or "http"
    server = f"{scheme}://{parsed.hostname}"
    if parsed.port:
        server = f"{server}:{parsed.port}"
    cfg: dict[str, str] = {"server": server}
    if parsed.username:
        cfg["username"] = unquote(parsed.username)
    if parsed.password:
        cfg["password"] = unquote(parsed.password)
    return cfg


def playwright_proxy() -> dict[str, str] | None:
    """Playwright chromium.launch(proxy=...) from get_proxy() / SENTIVO_HTTP_PROXY."""
    return _playwright_proxy_from_url(get_proxy())


def fetch_with_playwright(
    url: str,
    proxy_url: str | None = None,
    *,
    timeout_ms: int = 60_000,
    logger_: logging.Logger | None = None,
    extract_woo_gallery: bool = False,
    headless: bool = True,
) -> str | tuple[str, list[dict[str, Any]]]:
    """
    Fetch HTML via headless Chromium, optional HTTP(S) proxy.
    """
    log = logger_ or logging.getLogger("sentivo_extractor")

    proxy_cfg = (
        _playwright_proxy_from_url(proxy_url)
        if proxy_url
        else playwright_proxy()
    )

    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        log.warning("Playwright unavailable for %s: %s", url, exc)
        return ("", []) if extract_woo_gallery else ""

    log.info(
        "Playwright fetch %s (proxy=%s headless=%s)",
        url,
        (proxy_cfg or {}).get("server") or ("yes" if proxy_cfg else "no"),
        bool(headless),
    )
    html = ""
    gallery: list[dict[str, Any]] = []
    try:
        with sync_playwright() as p:
            launch_kwargs: dict[str, Any] = {
                "headless": bool(headless),
            }
            if proxy_cfg:
                launch_kwargs["proxy"] = proxy_cfg
            browser = p.chromium.launch(**launch_kwargs)
            try:
                page = browser.new_page()
                page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                page.wait_for_timeout(3000)
                if extract_woo_gallery:
                    try:
                        from sentivo_extractor.core.woocommerce_images import (
                            extract_woocommerce_gallery_from_page,
                        )

                        gallery = extract_woocommerce_gallery_from_page(
                            page, url, logger=log
                        )
                    except Exception as gallery_exc:
                        log.warning(
                            "[WooCommerce] In-page gallery extract failed %s: %s",
                            url,
                            gallery_exc,
                        )
                        gallery = []
                html = page.content() or ""
                log.info("Playwright fetch OK %s → %s chars", url, len(html))
            finally:
                browser.close()
    except Exception as exc:
        log.warning("Playwright fetch failed for %s: %s", url, exc)
        return ("", []) if extract_woo_gallery else ""

    if extract_woo_gallery:
        return html, gallery
    return html


def fetch_woocommerce_with_playwright(
    url: str,
    proxy_url: str | None = None,
    *,
    timeout_ms: int = 60_000,
    logger_: logging.Logger | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """
    WooCommerce PDP fetch: HTML + gallery images from the same proxied page.
    """
    result = fetch_with_playwright(
        url,
        proxy_url,
        timeout_ms=timeout_ms,
        logger_=logger_,
        extract_woo_gallery=True,
        headless=True,
    )
    if isinstance(result, tuple):
        return result[0] or "", list(result[1] or [])
    return result or "", []


def is_proxy_or_payment_fetch_error(exc: BaseException) -> bool:
    """True for ProxyError / HTTP 402 (common paid-proxy auth failures)."""
    try:
        import requests as req
    except Exception:
        req = None  # type: ignore[assignment]

    if req is not None and isinstance(
        exc, (req.exceptions.ProxyError, req.exceptions.ConnectTimeout)
    ):
        return True
    resp = getattr(exc, "response", None)
    status = getattr(resp, "status_code", None) if resp is not None else None
    if status == 402:
        return True
    msg = str(exc).lower()
    if "402" in msg or "proxyerror" in msg or "tunnel connection failed" in msg:
        return True
    if "unable to connect to proxy" in msg or "proxy connection" in msg:
        return True
    return False


class HttpClient:
    def __init__(
        self,
        *,
        user_agent: str = DEFAULT_USER_AGENT,
        timeout: float = 25.0,
        delay_sec: float = 1.0,
        retries: int = 3,
        respect_robots: bool = True,
        logger: logging.Logger | None = None,
        browser_headers: bool = False,
    ) -> None:
        self.user_agent = user_agent
        self.timeout = timeout
        self.retries = retries
        self.respect_robots = respect_robots
        self.logger = logger or logging.getLogger("sentivo_extractor")
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": user_agent})
        self.limiter = RateLimiter(delay_sec)
        self.robots = RobotsCache(user_agent, headers={"User-Agent": user_agent})
        self._browser_headers = False
        if browser_headers:
            self.apply_browser_headers()

    def apply_browser_headers(self) -> None:
        """Apply Magento-friendly browser headers (avoids 403 on some storefronts)."""
        self._browser_headers = True
        self.user_agent = BROWSER_USER_AGENT
        self.session.headers.update(BROWSER_HEADERS)
        self.robots = RobotsCache(self.user_agent, headers=dict(BROWSER_HEADERS))

    def _cloudscraper_get(self, url: str, **kwargs: Any) -> requests.Response:
        self.limiter.wait()
        timeout = float(kwargs.pop("timeout", self.timeout) or self.timeout)
        # Prefer a slightly longer timeout for CF solve.
        timeout = max(timeout, 60.0)
        headers = kwargs.pop("headers", None)
        if headers is None and self._browser_headers:
            headers = dict(self.session.headers)
        kwargs.pop("proxies", None)  # always use global proxy setting
        resp = fetch_with_cloudscraper(
            url,
            timeout=timeout,
            headers=headers,
            proxies=proxy_dict(),
            logger_=self.logger,
        )
        if resp is None:
            raise requests.RequestException(
                f"cloudscraper returned None for {url} (CF hard block / proxy failure)"
            )
        status = getattr(resp, "status_code", None)
        if status is not None and int(status) >= 400:
            # Avoid AttributeError if a weird mock has no raise_for_status.
            raise_for_status = getattr(resp, "raise_for_status", None)
            if callable(raise_for_status):
                raise_for_status()
            raise requests.HTTPError(
                f"HTTP {status} for {url}", response=resp
            )
        return resp

    def get(self, url: str, **kwargs: Any) -> requests.Response:
        if not self.robots.allowed(url, self.respect_robots):
            raise PermissionError(f"Blocked by robots.txt: {url}")

        proxies = proxy_dict()

        # Sticky: once a host needed cloudscraper, keep using it.
        if domain_uses_cloudscraper(url):
            return self._cloudscraper_get(url, **kwargs)

        self.limiter.wait()
        req_kwargs = dict(kwargs)
        # Existing strategy uses this session (DEFAULT_USER_AGENT or browser headers).
        resp = fetch_with_strategies(
            url,
            session=self.session,
            timeout=float(req_kwargs.pop("timeout", self.timeout) or self.timeout),
            proxies=proxies,
            logger=self.logger,
            request_kwargs=req_kwargs,
            raise_for_status=True,
        )

        if resp is None:
            raise requests.RequestException(f"GET returned None for {url}")
        if is_cloudflare_challenge(
            getattr(resp, "text", None) or "",
            status_code=getattr(resp, "status_code", None),
        ):
            return self._cloudscraper_get(url, **kwargs)
        return resp

    def get_text(self, url: str, **kwargs: Any) -> str:
        resp = self.get(url, **kwargs)
        if resp is None:
            return ""
        return str(getattr(resp, "text", None) or "")

    def get_json(self, url: str, **kwargs: Any) -> Any:
        resp = self.get(url, **kwargs)
        if resp is None:
            return None
        return resp.json()
