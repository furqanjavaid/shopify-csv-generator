"""Detect ecommerce platform from URL / HTML / probes."""

from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import urlparse

import requests

from sentivo_extractor.core.utils import (
    BROWSER_HEADERS,
    BROWSER_USER_AGENT,
    DEFAULT_USER_AGENT,
)

Platform = str  # Shopify | WooCommerce | Magento | Next.js | Custom | Unknown

logger = logging.getLogger(__name__)

# Require Magento path/token boundaries — never match bare "mage" inside "image".
_SCRIPT_LINK_MAGE_RE = re.compile(
    r"<(?:script|link)\b[^>]*(?:src|href)\s*=\s*[\"'][^\"']*"
    r"(?<![a-zA-Z])(?:mage|magento)(?![a-zA-Z])[^\"']*[\"']",
    re.I,
)
_HREF_CATALOG_PRODUCT_RE = re.compile(
    r"href\s*=\s*[\"'][^\"']*/catalog/product/[^\"']*[\"']",
    re.I,
)
_MAGE_WORD_RE = re.compile(r"(?<![a-zA-Z])mage(?![a-zA-Z])", re.I)
_MAGENTO_PATH_CUES = (
    r"(?<![a-zA-Z])/static/version",
    r"(?<![a-zA-Z])mage/",
    r"(?<![a-zA-Z])magento_",
    r"(?<![a-zA-Z])magento/",
    r"(?<![a-zA-Z])requirejs-config",
    r"(?<![a-zA-Z])requirejs/require\.js",
)
_MAGENTO_PATH_CUE_RE = re.compile("|".join(_MAGENTO_PATH_CUES), re.I)


def detect_shopify(base_url: str, session: requests.Session | None = None) -> bool:
    sess = session or requests.Session()
    probe = f"{base_url.rstrip('/')}/products.json?limit=1"
    try:
        from sentivo_extractor.core.http_client import fetch_with_strategies

        resp = fetch_with_strategies(
            probe,
            session=sess,
            timeout=12,
            request_kwargs={
                "headers": {
                    "User-Agent": DEFAULT_USER_AGENT,
                    "Accept": "application/json",
                }
            },
            raise_for_status=False,
        )
        if resp is None or getattr(resp, "status_code", 400) >= 400:
            return False
        ctype = (resp.headers.get("Content-Type") or "").lower()
        if "json" not in ctype and not (resp.text or "").strip().startswith("{"):
            return False
        data = resp.json()
        return isinstance(data, dict) and "products" in data
    except Exception:
        return False


def detect_woocommerce(html: str, base_url: str = "", session: requests.Session | None = None) -> bool:
    # URL patterns alone are strong WooCommerce signals (before Magento heuristics).
    path = (urlparse(base_url or "").path or "").lower()
    parts = [p for p in path.split("/") if p]
    if "/product-category/" in path or "/product_category/" in path:
        return True
    if (
        "/catalog/product/" not in path
        and len(parts) >= 2
        and parts[0] == "product"
    ):
        return True
    low = (html or "").lower()
    if any(
        token in low
        for token in (
            "woocommerce",
            "wp-content/plugins/woocommerce",
            "wc-block",
            "product-type-simple",
            'generator" content="woocommerce',
            "woocommerce-loop-product__link",
            "products columns-",
        )
    ):
        return True
    # Permalink structure /product/slug with WordPress assets
    if "/product/" in low and ("wp-content" in low or "wp-includes" in low):
        return True
    if base_url:
        sess = session or requests.Session()
        try:
            from sentivo_extractor.core.http_client import fetch_with_strategies

            resp = fetch_with_strategies(
                f"{base_url.rstrip('/')}/wp-json/wc/store/v1/products?per_page=1",
                session=sess,
                timeout=8,
                request_kwargs={"headers": {"User-Agent": DEFAULT_USER_AGENT}},
                raise_for_status=False,
            )
            if (
                resp is not None
                and getattr(resp, "status_code", None) == 200
                and (resp.text or "").strip().startswith("[")
            ):
                return True
        except Exception:
            pass
    return False


def detect_magento(html: str = "", url: str = "") -> bool:
    """
    Magento 1/2 (incl. Hyva) signals with word/path boundaries.
    Never treat bare \"mage\" inside words like \"image\" / \"image/png\" as Magento.
    """
    url_low = (url or "").lower()
    if "/catalog/product/" in url_low or "/catalogsearch/" in url_low:
        return True

    body = html or ""
    if not body:
        return False
    low = body.lower()

    # meta name="generator" content="Magento ..."
    if 'name="generator"' in low and "magento" in low:
        return True
    if 'content="magento' in low or "content='magento" in low:
        return True

    # script/link src/href with bounded mage|magento tokens
    if _SCRIPT_LINK_MAGE_RE.search(body):
        return True

    # Bounded "mage" or "magento" paired with Magento asset/path cues
    if ("magento" in low or _MAGE_WORD_RE.search(body)) and _MAGENTO_PATH_CUE_RE.search(
        body
    ):
        return True

    # /catalog/product/ appearing in any href on the page
    if _HREF_CATALOG_PRODUCT_RE.search(body) or "/catalog/product/" in low:
        return True

    return any(
        token in low
        for token in (
            "mage.cookies",
            "mage-data-role",
            "mage/requirejs",
            "magento_init",
            "data-mage-init",
            "mage-init",
            "catalog-product-view",
            "magento_theme",
            "hyvä",
            "hyva",
            'x-data="mage',
            "checkout/cart/add",
        )
    )


def detect_next_or_nuxt(html: str) -> str | None:
    low = (html or "").lower()
    if "__next_data__" in low or "/_next/static" in low:
        return "Next.js"
    if "__nuxt__" in low or "window.__nuxt" in low or "/_nuxt/" in low:
        return "Nuxt"
    if re.search(r'data-reactroot|id="root".*react', low):
        return "React"
    return None


_CF_ERROR_MARKERS = (
    "cf-error-details",
    "bad gateway",
    "error code 502",
    "error code 503",
    "error code 520",
    "attention required! | cloudflare",
    "checking your browser before accessing",
    "cdn-cgi/styles/main.css",
)


def _is_error_or_challenge_html(html: str) -> bool:
    """True for Cloudflare/WAF error or challenge pages (not real storefront HTML)."""
    if not html or len(html) < 200:
        return not bool(html)
    low = html.lower()
    if any(m in low for m in _CF_ERROR_MARKERS):
        return True
    # Tiny bare 5xx titles
    if re.search(r"<title>[^<]*\b(502|503|504|403|401)\b[^<]*</title>", low):
        return True
    return False


def _fetch_homepage_html(
    url: str,
    session: requests.Session | None = None,
    *,
    browser_headers: bool = False,
) -> str:
    from sentivo_extractor.core.cloudflare import (
        fetch_text_with_cloudscraper,
        is_cloudflare_challenge,
    )
    from sentivo_extractor.core.http_client import fetch_with_strategies

    sess = session or requests.Session()
    headers = dict(BROWSER_HEADERS) if browser_headers else {
        "User-Agent": DEFAULT_USER_AGENT,
        "Accept": "text/html,application/xhtml+xml",
    }
    if browser_headers:
        headers.setdefault("User-Agent", BROWSER_USER_AGENT)
    try:
        # Prefer shared strategy chain so SiteGround Chrome-UA drops fall through
        # to plain curl / chrome_tls instead of hard-failing detection.
        resp = fetch_with_strategies(
            url,
            session=sess,
            timeout=20,
            request_kwargs={"headers": headers} if browser_headers else None,
            raise_for_status=False,
        )
        if resp is None:
            text = ""
            status = None
        else:
            text = (resp.text or "")[:300_000]
            status = getattr(resp, "status_code", None)
        if is_cloudflare_challenge(text, status_code=status) or (
            status is not None and status >= 400
        ):
            try:
                text = fetch_text_with_cloudscraper(
                    url, timeout=60.0, headers=headers, logger_=logger
                )[:300_000]
            except Exception:
                return ""
        if _is_error_or_challenge_html(text):
            return ""
        return text
    except Exception:
        try:
            text = fetch_text_with_cloudscraper(
                url, timeout=60.0, headers=headers, logger_=logger
            )[:300_000]
            if _is_error_or_challenge_html(text):
                return ""
            return text
        except Exception:
            return ""


def _launch_chromium_for_cloudflare(p: Any) -> Any:
    """Launch simple headless Chromium (optional proxy)."""
    from sentivo_extractor.core.http_client import playwright_proxy

    launch_kwargs: dict[str, Any] = {"headless": True}
    proxy = playwright_proxy()
    if proxy:
        launch_kwargs["proxy"] = proxy
    return p.chromium.launch(**launch_kwargs)


def fetch_html_playwright(
    url: str,
    *,
    timeout_ms: int = 45000,
    settle_ms: int = 2500,
) -> str:
    """
    Fetch HTML via Playwright (headless Chromium).

    page.goto + networkidle + settle wait lets JS content settle.
    """
    try:
        from playwright.sync_api import sync_playwright
    except Exception:
        return ""
    try:
        with sync_playwright() as p:
            browser = _launch_chromium_for_cloudflare(p)
            try:
                # Do NOT spoof an old User-Agent — CF fingerprints that. Keep
                # Magento Accept-Language / Referer style headers only.
                extra = {
                    k: v
                    for k, v in BROWSER_HEADERS.items()
                    if k.lower() not in ("user-agent",)
                }
                ctx = browser.new_context(
                    extra_http_headers=extra,
                    viewport={"width": 1440, "height": 900},
                    locale="en-GB",
                )
                page = ctx.new_page()
                page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                try:
                    page.wait_for_load_state(
                        "networkidle", timeout=min(20000, timeout_ms)
                    )
                except Exception:
                    # Magento/Hyva often keeps sockets open — continue after settle.
                    pass
                page.wait_for_timeout(max(2000, int(settle_ms)))
                text = (page.content() or "")[:300_000]
                if _is_error_or_challenge_html(text) or "just a moment" in text.lower():
                    page.wait_for_timeout(3000)
                    try:
                        page.wait_for_load_state("networkidle", timeout=15000)
                    except Exception:
                        pass
                    text = (page.content() or "")[:300_000]
                from sentivo_extractor.core.cloudflare import (
                    fetch_text_with_cloudscraper,
                    playwright_needs_cloudscraper,
                )

                if playwright_needs_cloudscraper(text) or _is_error_or_challenge_html(
                    text
                ):
                    logger.warning(
                        "Cloudflare detected — falling back to cloudscraper"
                    )
                    try:
                        text = fetch_text_with_cloudscraper(
                            url, timeout=60.0, logger_=logger
                        )[:300_000]
                    except Exception as cf_exc:
                        logger.info(
                            "Playwright fetched error/challenge HTML for %s "
                            "(len=%s); cloudscraper failed: %s",
                            url,
                            len(text),
                            cf_exc,
                        )
                        return ""
                    if _is_error_or_challenge_html(text):
                        return ""
                return text
            finally:
                browser.close()
    except Exception as exc:
        logger.info("Playwright fetch failed for %s: %s", url, exc)
        return ""


def _fetch_homepage_playwright(url: str) -> str:
    """Back-compat alias used by Magento live re-detection."""
    return fetch_html_playwright(url)


def detect_platform(
    url: str,
    html: str = "",
    session: requests.Session | None = None,
    *,
    live_fallback: bool = True,
) -> dict[str, Any]:
    """
    Return {"platform": str, "signals": list[str], "html": optional body used}.

    When initial detection is Custom/Unknown and live_fallback is True, re-fetch the
    homepage with Playwright (not requests) so Cloudflare bot protection does not
    block Magento signal detection BEFORE discovery runs.
    """
    url = (url or "").strip()
    signals: list[str] = []
    if not url.startswith(("http://", "https://")):
        return {"platform": "Unknown", "signals": ["invalid_url"], "html": ""}

    parsed = urlparse(url)
    base = f"{parsed.scheme}://{parsed.netloc}"
    home = f"{base}/"
    sess = session or requests.Session()

    if detect_shopify(base, sess):
        signals.append("products.json")
        return {"platform": "Shopify", "signals": signals, "html": html or ""}

    # WooCommerce path patterns on the seed URL (e.g. /product-category/…, /product/…) —
    # check before Magento so category crawls use WooCommerce selectors.
    seed_path = (parsed.path or "").lower()
    path_parts = [p for p in seed_path.split("/") if p]
    if (
        "/product-category/" in seed_path
        or "/product_category/" in seed_path
        or (
            "/catalog/product/" not in seed_path
            and len(path_parts) >= 2
            and path_parts[0] == "product"
        )
    ):
        signals.append("woocommerce_url_path")
        return {"platform": "WooCommerce", "signals": signals, "html": html or ""}

    body = html or ""
    if body and _is_error_or_challenge_html(body):
        body = ""
    if not body:
        body = _fetch_homepage_html(url, sess, browser_headers=False)
        if body:
            signals.append("fetched_default")

    from sentivo_extractor.core.platform_fingerprint import (
        collect_shopify_html_signals,
        html_indicates_shopify,
    )

    if detect_woocommerce(body, url, sess) or detect_woocommerce(body, base, sess):
        signals.append("woocommerce")
        return {"platform": "WooCommerce", "signals": signals, "html": body}

    # Shopify HTML signals (shared with fingerprint) — before Magento.
    # Used when /products.json probe fails (429 / Cloudflare).
    if body and html_indicates_shopify(body, url):
        shopify_sigs = collect_shopify_html_signals(body, url)
        signals.extend(shopify_sigs)
        signals.append("shopify_html")
        logger.info("Detected platform: Shopify (HTML signals)")
        return {"platform": "Shopify", "signals": signals, "html": body}

    if body and detect_magento(body, url=url):
        signals.append("magento")
        logger.info("Detected platform: Magento")
        return {"platform": "Magento", "signals": signals, "html": body}

    spa = detect_next_or_nuxt(body) if body else None
    if spa:
        signals.append(spa.lower())
        return {"platform": spa, "signals": signals, "html": body}

    # Live re-detection: Playwright ONLY (requests/httpx get CF 502).
    if live_fallback:
        logger.info(
            "Live Magento re-detection via Playwright for %s",
            home,
        )
        pw_body = fetch_html_playwright(home)
        if not pw_body and url.rstrip("/") != home.rstrip("/"):
            pw_body = fetch_html_playwright(url)
        if pw_body:
            signals.append("live_playwright_fetch")
            body = pw_body
            if html_indicates_shopify(pw_body, url):
                shopify_sigs = collect_shopify_html_signals(pw_body, url)
                signals.extend(shopify_sigs)
                signals.append("shopify_html_playwright")
                logger.info("Detected platform: Shopify (HTML signals)")
                return {
                    "platform": "Shopify",
                    "signals": signals,
                    "html": pw_body,
                }
            if detect_magento(pw_body, url=url):
                signals.append("magento_playwright")
                logger.info("Detected platform: Magento")
                return {
                    "platform": "Magento",
                    "signals": signals,
                    "html": pw_body,
                }
            if detect_woocommerce(pw_body, base, sess):
                signals.append("woocommerce_playwright")
                return {
                    "platform": "WooCommerce",
                    "signals": signals,
                    "html": pw_body,
                }

        if body and html_indicates_shopify(body, url):
            shopify_sigs = collect_shopify_html_signals(body, url)
            signals.extend(shopify_sigs)
            signals.append("shopify_html")
            logger.info("Detected platform: Shopify (HTML signals)")
            return {"platform": "Shopify", "signals": signals, "html": body}

        if detect_magento(body, url=url):
            signals.append("magento")
            logger.info("Detected platform: Magento")
            return {"platform": "Magento", "signals": signals, "html": body}

    if body and '"@type"' in body and "Product" in body:
        signals.append("json-ld")
        return {"platform": "Custom", "signals": signals, "html": body}

    return {"platform": "Custom", "signals": signals or ["html"], "html": body}
