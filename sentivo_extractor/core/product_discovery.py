"""Discover product URLs from category pages, sitemaps, robots.txt, pagination."""

from __future__ import annotations

import logging
import math
import re
import time
from typing import Any, Callable, Iterable
from urllib.parse import parse_qs, urlencode, urljoin, urlparse, urlunparse

from bs4 import BeautifulSoup

# Single shared discovery implementation used by Audit / Pilot / Full / Site Health.
PRODUCT_DISCOVERY_VERSION = "Unified"

_SHOPIFY_PRODUCT_SITEMAP_RE = re.compile(r"/sitemap_products_\d+\.xml(?:$|\?)", re.I)

# Per-run cache of sitemap URLs that already failed (404 / errors). Key: normalized URL.
_SITEMAP_FAILURE_CACHE: dict[str, str] = {}


def clear_sitemap_failure_cache() -> None:
    """Reset failure cache (tests / new runs)."""
    _SITEMAP_FAILURE_CACHE.clear()


def _sitemap_cache_key(url: str) -> str:
    return (url or "").strip().lower().rstrip("/")


def is_shopify_product_sitemap_url(url: str) -> bool:
    return bool(_SHOPIFY_PRODUCT_SITEMAP_RE.search(url or ""))


def _dedupe_urls(urls: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for u in urls:
        key = _sitemap_cache_key(u)
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(u.strip())
    return out


def infer_discovery_platform(
    html: str = "",
    explicit: str | None = None,
    url: str = "",
) -> str:
    """HTML/URL platform hint for sitemap probing (no network probes)."""
    if explicit and str(explicit).strip():
        return str(explicit).strip()
    path = (urlparse(url or "").path or "").lower()
    # WooCommerce URL patterns beat Magento heuristics (avoid false Magento).
    if "/product-category/" in path or "/product_category/" in path:
        return "WooCommerce"
    low = (html or "").lower()
    if "woocommerce" in low or "wp-content/plugins/woocommerce" in low:
        return "WooCommerce"
    if any(
        t in low
        for t in ("cdn.shopify.com", "shopify-section", "myshopify.com", "shopify.theme")
    ):
        return "Shopify"
    from sentivo_extractor.core.platform_detector import detect_magento

    if detect_magento(html):
        return "Magento"
    # Soft WooCommerce hint from product permalinks in HTML
    if "/product/" in low and "/product-category/" not in (url or "").lower():
        if "wp-content" in low or "wp-includes" in low:
            return "WooCommerce"
    return "Custom"


def _strip_www(host: str) -> str:
    h = (host or "").lower().strip()
    return h[4:] if h.startswith("www.") else h


def _same_site_host(url_a: str, url_b: str) -> bool:
    """True when hosts match ignoring leading www."""
    return _strip_www(urlparse(url_a).netloc) == _strip_www(urlparse(url_b).netloc)


def _is_woocommerce_product_href(href: str) -> bool:
    """WooCommerce PDP: path contains /product/ but not /product-category/."""
    if not href:
        return False
    path = (urlparse(href).path or "").lower()
    if "/product-category/" in path or "/product_category/" in path:
        return False
    return "/product/" in path


def discover_woocommerce_store_api_products(
    origin: str,
    *,
    max_products: int = 500,
    per_page: int = 100,
    logger: logging.Logger | None = None,
) -> list[str]:
    """
    Fallback product discovery via WooCommerce Store API.

    GET /wp-json/wc/store/v1/products?per_page=100&page=N
    Paginate with X-WP-TotalPages; collect each item's permalink.
    Uses the shared fetch strategy chain (plain curl / chrome_tls / …).
    """
    import json

    log = logger or logging.getLogger("sentivo_extractor")
    base = (origin or "").rstrip("/")
    if not base:
        return []

    try:
        from sentivo_extractor.core.http_client import fetch_with_strategies
    except Exception as exc:  # pragma: no cover
        log.warning("[WooCommerce] Store API unavailable (import): %s", exc)
        return []

    out: list[str] = []
    page = 1
    total_pages = 1
    per_page = max(1, min(int(per_page or 100), 100))

    while page <= total_pages and len(out) < max_products:
        api_url = (
            f"{base}/wp-json/wc/store/v1/products"
            f"?per_page={per_page}&page={page}"
        )
        try:
            resp = fetch_with_strategies(
                api_url,
                timeout=25,
                raise_for_status=False,
                logger=log,
            )
        except Exception as exc:
            log.warning(
                "[WooCommerce] Store API page %s failed: %s", page, exc
            )
            break

        status = getattr(resp, "status_code", None)
        if status != 200:
            log.info(
                "[WooCommerce] Store API HTTP %s on page %s — stopping",
                status,
                page,
            )
            break

        headers = getattr(resp, "headers", None) or {}
        raw_pages = None
        try:
            raw_pages = headers.get("X-WP-TotalPages") or headers.get(
                "x-wp-totalpages"
            )
        except Exception:
            raw_pages = None
        if raw_pages:
            try:
                total_pages = max(1, int(raw_pages))
            except (TypeError, ValueError):
                pass

        try:
            data = resp.json() if hasattr(resp, "json") else None
        except Exception:
            try:
                data = json.loads(getattr(resp, "text", None) or "")
            except Exception:
                data = None

        if not isinstance(data, list) or not data:
            if page == 1:
                log.info("[WooCommerce] Store API returned no products")
            break

        for item in data:
            if not isinstance(item, dict):
                continue
            permalink = (
                item.get("permalink")
                or item.get("permalink_template")
                or ""
            )
            permalink = str(permalink or "").strip()
            if not permalink:
                continue
            if not permalink.startswith(("http://", "https://")):
                permalink = urljoin(base + "/", permalink.lstrip("/"))
            out.append(permalink)
            if len(out) >= max_products:
                break

        log.info(
            "[WooCommerce] Store API page %s/%s → %s product URL(s) so far",
            page,
            total_pages,
            len(out),
        )
        page += 1
        if page <= total_pages and len(out) < max_products:
            time.sleep(1.0)

    return unique_preserve(out)[:max_products]

PRODUCT_HREF_HINTS = (
    "/product/",
    "/products/",
    "/shop/",
    "/item/",
    "/p/",
    "/katalog/",
    "/catalogue/",
    "/catalog/product/view/id/",
)

# Strict /p-<digits> product paths (e.g. /p-12345) — not bare "/p-" (matches p-shape-*).
_PRODUCT_PATH_P_ID_RE = re.compile(r"/p-\d+(?:/|$|\.|\?)", re.I)

# Listing / category path markers (never treat these as a single PDP).
CATEGORY_PATH_MARKERS = (
    "/product-category/",
    "/product_category/",
    "/catalog/category/",
    "/category/",
    "/categories/",
    "/collections/",
)

# Magento range / common listing slug endings (category pages, not PDPs).
_KNOWN_CATEGORY_SLUG_RE = re.compile(
    r"(?:^|/)(?:"
    r"[^/]*-roofs|"
    r"rafter-bars|"
    r"ridges|"
    r"crestings-and-finials|"
    r"trims-accessories|"
    r"[^/]*-accessories|"
    r"[^/]*-finials|"
    r"glazing-bars"
    r")(?:\.html)?$",
    re.I,
)

# Main product grid containers (Magento + Woo).
_MAIN_LIST_CONTAINER_SELECTORS = (
    "ol.products.list.items.product-items",
    "ol.products.list.product-items",
    "ol.products.product-items",
    "ol.products.list",
    "ol.products",
    "ul.products",
    ".products.wrapper ol.products",
    ".products.wrapper ul.products",
    "#amasty-shopby-product-list ol.products",
)

_MAIN_LIST_CARD_SELECTORS = (
    "li.product-item",
    "li.item.product",
    "li.product",
    ".product-item",
)

_CHROME_STRIP_SELECTORS = (
    "header",
    "footer",
    "nav",
    ".navigation",
    ".mega-menu",
    ".page-header",
    ".page-footer",
    "#header",
    "#footer",
    ".page-bottom",
)

SKIP_PATH_FRAGMENTS = (
    "/cart",
    "/checkout",
    "/account",
    "/login",
    "/wishlist",
    "/search",
    "/blog",
    "/policy",
    "/privacy",
    "/terms",
)

_MAGENTO_CART_PRODUCT_ID_RE = re.compile(
    r"/checkout/cart/add/[^\"'\s]*/product/(\d+)", re.I
)
_MAGENTO_VIEW_ID_RE = re.compile(r"/catalog/product/view/id/(\d+)", re.I)

GetTextFn = Callable[[str], str]


def canonicalize_product_url(url: str) -> str:
    """Strip tracking params, fragments; lowercase host+path; keep clean product URL."""
    if not url:
        return ""
    parsed = urlparse(url.strip())
    qs = parse_qs(parsed.query, keep_blank_values=False)
    drop = {
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_term",
        "utm_content",
        "fbclid",
        "gclid",
        "mc_cid",
        "mc_eid",
        "variant",
        "currency",
    }
    kept = {k: v for k, v in qs.items() if k.lower() not in drop}
    path = (parsed.path or "/").lower()
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    if any(h in path for h in ("/products/", "/product/")):
        query = ""
    else:
        from urllib.parse import urlencode

        query = urlencode({k: v[0] if len(v) == 1 else v for k, v in kept.items()}, doseq=True)
    return urlunparse((parsed.scheme.lower(), parsed.netloc.lower(), path, "", query, ""))


def path_segment_count(url: str) -> int:
    """Count non-empty path segments (home=0, category/product slug=1+)."""
    path = urlparse(url or "").path or ""
    return len([seg for seg in path.split("/") if seg])


def is_homepage_url(url: str) -> bool:
    """True only for site root (/, empty path) — the only seed that triggers crawl."""
    if not (url or "").strip():
        return False
    path = (urlparse(url.strip()).path or "").strip("/")
    return path == ""


def is_category_listing_url(url: str) -> bool:
    """
    True when the seed looks like a category / listing page (not a single PDP).

    Indicators (path):
      /product-category/, /category/, /catalog/category/, /collections/,
      shallow /product-range/ trees, known category slugs, …
    """
    parsed = urlparse(url or "")
    path = (parsed.path or "").lower()
    if not path or path == "/":
        return False
    if any(m in path for m in CATEGORY_PATH_MARKERS):
        return True
    # Magento category view-by-id
    if "/catalog/category/view" in path:
        return True
    # Magento /product-range/: shallow paths are categories; deeper
    # product-range/family/category/product.html paths are PDPs.
    if "/product-range/" in path:
        segs = [s for s in path.split("/") if s]
        if len(segs) <= 3:
            return True
        slug = segs[-1].removesuffix(".html") if segs else ""
        if _KNOWN_CATEGORY_SLUG_RE.search(slug) or _KNOWN_CATEGORY_SLUG_RE.search(
            "/" + slug
        ):
            return True
    elif _KNOWN_CATEGORY_SLUG_RE.search(path):
        return True
    qs = parse_qs(parsed.query or "")
    if qs.get("category") or qs.get("cat") or qs.get("category_id"):
        # Alone not enough — only if path isn't an obvious PDP
        if not (
            any(h in path for h in PRODUCT_HREF_HINTS)
            or _PRODUCT_PATH_P_ID_RE.search(path)
        ):
            return True
    return False


def category_path_prefix(url: str) -> str:
    """Normalized path prefix used to keep pagination inside one category."""
    path = (urlparse(url or "").path or "/").rstrip("/").lower()
    return path or "/"


def pagination_stays_in_category(page_url: str, category_url: str) -> bool:
    """Allow only pagination / filter URLs under the same category path."""
    page_parsed = urlparse(page_url or "")
    if not _same_site_host(page_url or "", category_url):
        return False
    cat_prefix = category_path_prefix(category_url)
    page_path = (page_parsed.path or "/").rstrip("/").lower() or "/"
    if page_path == cat_prefix or page_path.startswith(cat_prefix + "/"):
        return True
    # Same path with ?p= / ?page= only
    if page_path == cat_prefix or page_path == (urlparse(category_url).path or "").rstrip("/").lower():
        return True
    return False


def looks_like_category_listing_html(html: str) -> bool:
    """True for product grids / listing pages (not a single Magento/Woo PDP)."""
    low = (html or "").lower()
    if not low or len(low) < 200:
        return False
    # Strong single-PDP signals → not a category
    pdp_markers = (
        'id="product_addtocart_form"',
        "id='product_addtocart_form'",
        "cutconfiguratorwidget",
        "spconfig =",
        "spconfig=",
        '"@type":"product"',
        '"@type": "product"',
    )
    if any(m in low for m in pdp_markers):
        # Still allow if page also has a large product grid (rare)
        grid_hits = (
            low.count("product-item-link")
            + low.count("product-item-info")
            + low.count("type-product")
        )
        if grid_hits < 4:
            return False
    # Listing grids
    if "products columns-" in low or "ul.products" in low:
        return True
    if low.count("product-item") >= 3 or low.count("product-card") >= 3:
        return True
    if low.count("type-product") >= 3:
        return True
    if low.count("product-item-link") >= 2:
        return True
    return False


_TOOLBAR_ITEMS_RE = re.compile(
    r"(?:toolbar-amount|pages-amount|amount)[^<]{0,160}?"
    r"(\d+)\s*(?:</span>\s*)?(?:<[^>]+>\s*)*Items?\b"
    r"|(\d+)\s*(?:</span>\s*)?(?:<[^>]+>\s*)*Items?\b",
    re.I | re.S,
)


def _seed_has_product_detail_signals(html: str) -> bool:
    """True when the HTML looks like a single Magento/Woo product detail page."""
    low = (html or "").lower()
    if not low:
        return False
    if 'id="product_addtocart_form"' in low or "id='product_addtocart_form'" in low:
        return True
    if "product-info-main" in low:
        return True
    # Product JSON-LD that includes an Offer (PDP), not a bare listing ItemList.
    has_product_type = (
        '"@type":"product"' in low
        or '"@type": "product"' in low
        or '"@type":["product"' in low
    )
    has_offer = (
        '"offers"' in low
        or '"@type":"offer"' in low
        or '"@type": "offer"' in low
        or '"@type":"aggregateoffer"' in low
    )
    if has_product_type and has_offer:
        return True
    return False


def _seed_has_listing_signals(html: str) -> bool:
    """
    Conservative listing signals (Magento + light WooCommerce).

    Requires clear grid / category markers — not a lone product-item.
    """
    low = (html or "").lower()
    if not low or len(low) < 200:
        return False
    item_count = low.count("product-item")
    has_category_body = "catalog-category-view" in low
    has_toolbar_items = bool(_TOOLBAR_ITEMS_RE.search(html or ""))
    has_products_grid = (
        item_count >= 2
        or low.count("product-item-link") >= 2
        or low.count("product-item-info") >= 2
    )
    # Magento category: body class OR (grid + toolbar Items)
    if has_category_body and (has_products_grid or has_toolbar_items):
        return True
    if has_products_grid and has_toolbar_items:
        return True
    # WooCommerce listing (same conservative bar): products grid + several cards
    woo_cards = low.count("type-product") + low.count("woocommerce-loop-product")
    if "products columns-" in low and woo_cards >= 2:
        return True
    if "ul.products" in low and woo_cards >= 2 and "single-product" not in low:
        return True
    return False


def classify_seed_page(html: str, url: str = "") -> str:
    """
    Classify a non-homepage seed as LISTING or PRODUCT.

    LISTING only when listing signals are present AND product-detail signals
    are absent. Any doubt → PRODUCT (keeps sheetplastics-style direct extract).
    """
    del url  # reserved for future same-URL JSON-LD checks
    if not (html or "").strip():
        return "PRODUCT"
    if _seed_has_product_detail_signals(html):
        return "PRODUCT"
    if _seed_has_listing_signals(html):
        return "LISTING"
    return "PRODUCT"


def parse_listing_items_count(html: str) -> int | None:
    """Parse Magento/Woo toolbar 'N Items' count when present."""
    if not html:
        return None
    m = _TOOLBAR_ITEMS_RE.search(html)
    if not m:
        return None
    raw = m.group(1) or m.group(2)
    try:
        n = int(raw)
        return n if n > 0 else None
    except (TypeError, ValueError):
        return None


def fetch_seed_html_via_strategies(
    url: str,
    *,
    timeout: float = 25.0,
    logger: logging.Logger | None = None,
) -> str:
    """One strategy-aware GET for seed classification (no Playwright)."""
    from sentivo_extractor.core.http_client import fetch_with_strategies

    log = logger or logging.getLogger("sentivo_extractor.product_discovery")
    resp = fetch_with_strategies(
        url,
        timeout=timeout,
        raise_for_status=False,
        logger=log,
    )
    if resp is None:
        return ""
    status = getattr(resp, "status_code", None)
    if isinstance(status, int) and status >= 400:
        return ""
    return str(getattr(resp, "text", None) or "")


def expand_listing_seed_product_urls(
    seed_url: str,
    *,
    initial_html: str = "",
    max_products: int = 500,
    max_pages: int = 15,
    card_selector: str | None = None,
    logger: logging.Logger | None = None,
) -> list[str]:
    """
    Expand a LISTING seed into product PDP URLs.

    Fetches via fetch_with_strategies, follows ?p= / pagination links, waits
    ≥1s between page requests, and stops around the toolbar Items count when known.
    Only collects links from the main product list container.
    """
    log = logger or logging.getLogger("sentivo_extractor.product_discovery")
    seed = (seed_url or "").strip()
    if not seed:
        return []

    from sentivo_extractor.core.http_client import fetch_with_strategies

    def _fetch(page_url: str) -> str:
        resp = fetch_with_strategies(
            page_url,
            timeout=25.0,
            raise_for_status=False,
            logger=log,
        )
        if resp is None:
            return ""
        status = getattr(resp, "status_code", None)
        if isinstance(status, int) and status >= 400:
            return ""
        return str(getattr(resp, "text", None) or "")

    product_urls: list[str] = []
    seen_pages: set[str] = set()
    queue: list[str] = [seed]
    expected_items = parse_listing_items_count(initial_html) if initial_html else None
    last_page = max_pages
    page_size = 0
    total_rejected: list[str] = []
    first = True
    idx = 0

    while idx < len(queue) and len(product_urls) < max_products:
        page_url = queue[idx]
        idx += 1
        key = canonicalize_product_url(page_url) or page_url
        if key in seen_pages:
            continue
        if len(seen_pages) >= max_pages:
            break
        if page_url != seed and not pagination_stays_in_category(page_url, seed):
            continue
        seen_pages.add(key)

        if first and initial_html and page_url == seed:
            html = initial_html
        else:
            if not first:
                time.sleep(1.0)
            try:
                html = _fetch(page_url)
            except Exception as exc:  # noqa: BLE001
                log.warning("[Seed] listing page fetch failed %s: %s", page_url, exc)
                continue
        first = False
        if not (html or "").strip():
            continue

        if expected_items is None:
            expected_items = parse_listing_items_count(html)

        cards_on_page = count_main_list_product_cards(html)
        if page_url == seed or page_size <= 0:
            page_size = cards_on_page
            last_page = _listing_last_page(expected_items, page_size, max_pages)

        # Empty main list → stop pagination (no more product cards).
        if cards_on_page == 0 and page_url != seed:
            log.debug(
                "[Seed] empty main list on %s — stopping pagination", page_url
            )
            break
        if cards_on_page == 0 and page_url == seed and expected_items:
            # Seed page with toolbar but no cards: still try extract once.
            pass
        elif cards_on_page == 0 and page_url == seed and not expected_items:
            # No grid at all on seed — extract may use stripped fallback.
            pass

        before = len(product_urls)
        found = extract_products_from_listing_html(
            html,
            page_url,
            max_links=max_products,
            card_selector=card_selector,
        )
        found = [u for u in found if not is_category_listing_url(u)]
        # Never treat the listing seed itself as a product.
        seed_key = canonicalize_product_url(seed) or seed
        found = [
            u for u in found if (canonicalize_product_url(u) or u) != seed_key
        ]

        accepted_set = set(product_urls) | set(found)
        loose = _unscoped_candidate_urls(html, page_url)
        for u in loose:
            if u not in accepted_set and u not in total_rejected:
                if is_category_listing_url(u):
                    total_rejected.append(u)
                elif (canonicalize_product_url(u) or u) == seed_key:
                    continue
                elif u not in found:
                    total_rejected.append(u)

        product_urls.extend(found)
        product_urls = unique_preserve(product_urls)[:max_products]
        new_count = len(product_urls) - before

        if expected_items is not None and len(product_urls) >= expected_items:
            break

        # No new URLs from this page → stop.
        if page_url != seed and new_count == 0:
            log.debug(
                "[Seed] no new product URLs on %s — stopping pagination", page_url
            )
            break

        for pu in discover_pagination_urls(
            html, seed, max_pages=last_page, stay_in_category=True
        ):
            pk = canonicalize_product_url(pu) or pu
            if pk not in seen_pages:
                queue.append(pu)

        # Synthetic Magento ?p= only through the computed last page.
        if page_url == seed and len(queue) == 1 and last_page > 1 and (
            expected_items is None or len(product_urls) < (expected_items or 0)
        ):
            for n in range(2, last_page + 1):
                queue.append(_category_page_url(seed, n, param="p"))

    product_urls = unique_preserve(product_urls)[:max_products]
    log.info(
        "[Seed] %s scope: toolbar_items=%s main_list_urls=%s rejected=%s",
        seed,
        expected_items,
        len(product_urls),
        len(total_rejected),
    )
    if total_rejected:
        log.debug(
            "[Seed] %s rejected sample: %s",
            seed,
            total_rejected[:15],
        )
    return product_urls


def is_magento_products_html_url(url: str) -> bool:
    """
    Magento SEO path that may be a category OR a PDP:
    contains /products/ and ends with .html.
    """
    path = (urlparse(url or "").path or "").lower()
    return "/products/" in path and path.endswith(".html")


def count_same_domain_html_product_links(html: str, base_url: str) -> int:
    """
    Count same-domain <a href> targets ending in .html (likely Magento PDPs).

    Excludes the seed URL itself, category markers, and cart/account noise.
    """
    soup = BeautifulSoup(html or "", "lxml")
    seed = canonicalize_product_url(base_url)
    seen: set[str] = set()
    for a in soup.select("a[href]"):
        href = (a.get("href") or "").strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        full = canonicalize_product_url(urljoin(base_url, href))
        if not full or not _same_site_host(full, base_url):
            continue
        path = (urlparse(full).path or "").lower()
        if not path.endswith(".html"):
            continue
        if is_category_listing_url(full):
            continue
        if any(s in path for s in SKIP_PATH_FRAGMENTS):
            continue
        if seed and full == seed:
            continue
        seen.add(full)
    return len(seen)


def looks_like_magento_products_category_page(html: str, url: str) -> bool:
    """
    Magento /products/*.html listing: same-domain .html product links > 5.
    """
    if not is_magento_products_html_url(url):
        return False
    return count_same_domain_html_product_links(html, url) > 5


def fetch_html_for_category_detect(
    url: str,
    get_text: GetTextFn,
    *,
    logger: logging.Logger | None = None,
) -> str:
    """Prefer Playwright (existing session path) then fall back to get_text."""
    log = logger or logging.getLogger("sentivo_extractor.product_discovery")
    try:
        from sentivo_extractor.core.http_client import fetch_with_playwright

        html = fetch_with_playwright(url, logger_=log, headless=True) or ""
        if (html or "").strip():
            return html
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "Category-detect Playwright failed for %s: %s — using get_text",
            url,
            exc,
        )
    return get_text(url)


def is_direct_product_page_url(url: str) -> bool:
    """
    Magento SEO PDP heuristic (sheetplastics-style storefronts).

    Product (skip category crawl) when the path matches any of:
    - contains "-cut-to-size"
    - contains "-sheet-"
    - contains "-acrylic-"
    - last slug has more than 3 hyphens (long product slug)
    - 2+ path segments (nested /category/product-slug)

    Category/home (crawl): short single slug like /clear-acrylic with no
    product keywords; explicit /product-category/ paths are never PDPs.

    Note: Magento /products/*.html may still be a category listing — callers
    should verify via looks_like_magento_products_category_page() before
    skipping crawl.
    """
    if is_category_listing_url(url):
        return False

    parsed = urlparse(url or "")
    path = (parsed.path or "").strip().lower()
    if not path or path == "/":
        return False
    segments = [seg for seg in path.split("/") if seg]
    if not segments:
        return False

    # Nested Magento SEO: /clear-acrylic/3mm-…-cut-to-size
    # But /product-category/foo is already excluded above.
    if len(segments) >= 2:
        return True

    slug = segments[-1]
    if "-cut-to-size" in slug or "-cut-to-size" in path:
        return True
    if "-sheet-" in slug or "-sheet-" in path:
        return True
    if "-acrylic-" in slug or "-acrylic-" in path:
        return True
    # Long product slug: more than 3 hyphens
    if slug.count("-") > 3:
        return True
    return False


def unique_preserve(urls: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for u in urls:
        cu = canonicalize_product_url(u) if u else ""
        if not cu or cu in seen:
            continue
        seen.add(cu)
        out.append(cu)
    return out


def product_url_slug(url: str) -> str:
    """
    Product identity key: last path segment without .html.

    Magento view/id URLs become ``view-id-{n}`` so they do not collide with
    SEO slugs that happen to be numeric.
    """
    path = (urlparse(url or "").path or "").rstrip("/")
    if not path:
        return ""
    low = path.lower()
    last = low.rsplit("/", 1)[-1]
    if last.endswith(".html"):
        last = last[: -len(".html")]
    if "/catalog/product/view/id/" in low and last.isdigit():
        return f"view-id-{last}"
    return last


def product_category_path(url: str) -> str:
    """Parent path of a product URL (listing/category membership)."""
    path = (urlparse(url or "").path or "").rstrip("/")
    if not path or "/" not in path.strip("/"):
        return ""
    parent = path.rsplit("/", 1)[0]
    return parent.lower() if parent else ""


def dedupe_urls_by_product_slug(
    urls: Iterable[str],
) -> tuple[list[str], dict[str, list[str]]]:
    """
    Keep the first-seen URL per product_url_slug.

    Returns (canonical_urls, {canonical_url: [alternate_urls...]}).
    Alternates are cross-listed category paths of the same product.
    """
    kept: list[str] = []
    slug_to_canon: dict[str, str] = {}
    alternates: dict[str, list[str]] = {}
    no_slug_seen: set[str] = set()

    for u in urls:
        cu = canonicalize_product_url(u) if u else ""
        if not cu:
            continue
        slug = product_url_slug(cu)
        if not slug:
            if cu not in no_slug_seen:
                no_slug_seen.add(cu)
                kept.append(cu)
            continue
        canon = slug_to_canon.get(slug)
        if canon is None:
            slug_to_canon[slug] = cu
            kept.append(cu)
            alternates[cu] = []
            continue
        if cu != canon and cu not in alternates[canon]:
            alternates[canon].append(cu)

    return kept, {k: v for k, v in alternates.items() if v}


def _is_product_path(path: str) -> bool:
    low = (path or "").lower()
    if any(s in low for s in SKIP_PATH_FRAGMENTS):
        return False
    if is_category_listing_url("https://example.invalid" + (low if low.startswith("/") else "/" + low)):
        return False
    if any(h in low for h in PRODUCT_HREF_HINTS):
        return True
    if _PRODUCT_PATH_P_ID_RE.search(low):
        return True
    # Shopify-style /collections/x/products/y
    if "/products/" in low:
        return True
    # Magento catalog view-by-id
    if _MAGENTO_VIEW_ID_RE.search(low):
        return True
    return False


def _main_list_root(soup: BeautifulSoup):
    """Return the main product grid element, or None."""
    for sel in _MAIN_LIST_CONTAINER_SELECTORS:
        try:
            node = soup.select_one(sel)
        except Exception:
            continue
        if node is not None:
            return node
    return None


def count_main_list_product_cards(html: str) -> int:
    """Count product cards inside the main listing grid (0 if no grid)."""
    soup = BeautifulSoup(html or "", "lxml")
    root = _main_list_root(soup)
    if root is None:
        return 0
    cards = []
    seen_ids: set[int] = set()
    for sel in _MAIN_LIST_CARD_SELECTORS:
        try:
            nodes = root.select(sel)
        except Exception:
            continue
        for n in nodes:
            i = id(n)
            if i in seen_ids:
                continue
            seen_ids.add(i)
            cards.append(n)
    return len(cards)


def _strip_chrome_regions(soup: BeautifulSoup) -> None:
    """Remove header/footer/nav/mega-menu before whole-page fallback collection."""
    for sel in _CHROME_STRIP_SELECTORS:
        try:
            for el in soup.select(sel):
                el.decompose()
        except Exception:
            continue


def _listing_last_page(
    expected_items: int | None, page_size: int, max_pages: int
) -> int:
    """Compute last pagination page from toolbar count and cards-per-page."""
    if expected_items is None or expected_items <= 0:
        return max(1, max_pages)
    if page_size <= 0:
        return 1
    return max(1, min(max_pages, math.ceil(expected_items / page_size)))


def _product_id_from_card(card) -> str:
    """Extract Magento product id from a single product card element."""
    for el in card.select(
        "[data-product-id], [data-price-box], input[name='product']"
    ):
        pid = (el.get("data-product-id") or "").strip()
        if pid.isdigit():
            return pid
        box = el.get("data-price-box") or ""
        m = re.search(r"product-id-(\d+)", box, re.I)
        if m:
            return m.group(1)
        if el.name == "input":
            val = (el.get("value") or "").strip()
            if val.isdigit():
                return val
    for form in card.select(
        "form[action], form[data-role='tocart-form'], "
        "form[action*='/checkout/cart/add']"
    ):
        action = form.get("action") or ""
        m = _MAGENTO_CART_PRODUCT_ID_RE.search(action)
        if m:
            return m.group(1)
        hidden = form.select_one("input[name='product']")
        if hidden is not None:
            val = (hidden.get("value") or "").strip()
            if val.isdigit():
                return val
    return ""


def _unscoped_candidate_urls(html: str, base_url: str, max_links: int = 200) -> list[str]:
    """
    Whole-page product-/category-looking hrefs outside the main list
    (for scope-rejection debug only).
    """
    soup = BeautifulSoup(html or "", "lxml")
    host = urlparse(base_url).netloc.lower()
    root = _main_list_root(soup)
    found: list[str] = []
    seen: set[str] = set()
    for a in soup.select("a[href]"):
        href = (a.get("href") or "").strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        inside_main = False
        if root is not None:
            parent = a.parent
            while parent is not None:
                if parent is root:
                    inside_main = True
                    break
                parent = getattr(parent, "parent", None)
        if inside_main:
            continue
        full = canonicalize_product_url(urljoin(base_url, href))
        if not full or urlparse(full).netloc.lower() != host:
            continue
        if full in seen:
            continue
        path = urlparse(full).path.lower()
        if any(s in path for s in SKIP_PATH_FRAGMENTS):
            continue
        classes = " ".join(a.get("class") or []).lower()
        if (
            "product-item-link" in classes
            or _is_woocommerce_product_href(full)
            or _is_product_path(path)
            or _MAGENTO_VIEW_ID_RE.search(path)
            or is_category_listing_url(full)
            or ("/product-range/" in path and path.endswith(".html"))
        ):
            seen.add(full)
            found.append(full)
            if len(found) >= max_links:
                break
    return found


def _origin_of(url: str) -> str:
    parsed = urlparse(url)
    return f"{parsed.scheme}://{parsed.netloc}"


def discover_magento_from_category_html(
    html: str,
    base_url: str,
    max_links: int = 500,
) -> list[str]:
    """
    Magento category/listing grids: collect product-item-link hrefs from the
    main list. When a card has no SEO href, fall back to view/id from that
    card only (never whole-HTML regex; drop view/id when SEO URL exists).
    """
    soup = BeautifulSoup(html or "", "lxml")
    origin = _origin_of(base_url)
    host = urlparse(base_url).netloc.lower()
    found: list[str] = []
    seen: set[str] = set()
    ids_with_seo: set[str] = set()

    root = _main_list_root(soup)
    scope = root if root is not None else soup

    link_sels = (
        "ol.products li.product-item a.product-item-link",
        "li.product-item a.product-item-link",
        "a.product-item-link",
        ".product-item-name a[href]",
        ".product-item a.product-item-photo",
        ".product.name a[href]",
    )

    def _add_seo(url: str) -> bool:
        cu = canonicalize_product_url(url)
        if not cu or cu in seen:
            return False
        if urlparse(cu).netloc.lower() != host:
            return False
        path = urlparse(cu).path.lower()
        if any(s in path for s in SKIP_PATH_FRAGMENTS):
            return False
        if is_category_listing_url(cu):
            return False
        # Magento SEO URLs from product cards may lack /products/ hints.
        seen.add(cu)
        found.append(cu)
        return len(found) >= max_links

    # 1) SEO / photo links inside the main list (or whole soup if no container)
    for sel in link_sels:
        try:
            nodes = scope.select(sel)
        except Exception:
            continue
        for a in nodes:
            href = (a.get("href") or "").strip()
            if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
                continue
            if _add_seo(urljoin(base_url, href)):
                return found

    # 2) Per-card view/id only when that card has no canonical SEO link
    cards: list = []
    seen_card_ids: set[int] = set()
    for sel in _MAIN_LIST_CARD_SELECTORS:
        try:
            nodes = scope.select(sel)
        except Exception:
            continue
        for n in nodes:
            i = id(n)
            if i in seen_card_ids:
                continue
            seen_card_ids.add(i)
            cards.append(n)

    for card in cards:
        seo_href = ""
        for a in card.select(
            "a.product-item-link[href], .product-item-name a[href], "
            "a.product-item-photo[href]"
        ):
            href = (a.get("href") or "").strip()
            if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
                continue
            cu = canonicalize_product_url(urljoin(base_url, href))
            if not cu or is_category_listing_url(cu):
                continue
            if any(s in urlparse(cu).path.lower() for s in SKIP_PATH_FRAGMENTS):
                continue
            seo_href = cu
            break

        pid = _product_id_from_card(card)
        if seo_href:
            if pid:
                ids_with_seo.add(pid)
            continue
        if not pid or pid in ids_with_seo:
            continue
        view_url = f"{origin}/catalog/product/view/id/{pid}"
        cu = canonicalize_product_url(view_url)
        if not cu or cu in seen:
            continue
        if urlparse(cu).netloc.lower() != host:
            continue
        seen.add(cu)
        found.append(cu)
        if len(found) >= max_links:
            break

    return found


def discover_from_html(
    html: str,
    base_url: str,
    max_links: int = 500,
    card_selector: str | None = None,
) -> list[str]:
    soup = BeautifulSoup(html or "", "lxml")
    found: list[str] = []
    seen: set[str] = set()

    def _collect(anchors) -> None:
        for a in anchors:
            href = (a.get("href") or "").strip()
            if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
                continue
            full = canonicalize_product_url(urljoin(base_url, href))
            if not full:
                continue
            if not _same_site_host(full, base_url):
                continue
            path = urlparse(full).path
            if is_category_listing_url(full):
                continue
            if not (_is_product_path(path) or _is_woocommerce_product_href(full)):
                continue
            if full in seen:
                continue
            seen.add(full)
            found.append(full)
            if len(found) >= max_links:
                return

    anchors = []
    if card_selector:
        try:
            for card in soup.select(card_selector):
                anchors.extend(card.select("a[href]"))
        except Exception:
            anchors = []

    root = _main_list_root(soup)
    if not anchors and root is not None:
        for sel in (
            "li.product-item a.product-item-link",
            "li.product-item a[href]",
            "li.product a.woocommerce-loop-product__link",
            "li.product a[href]",
            "a.product-item-link",
            "a.woocommerce-loop-product__link",
        ):
            try:
                anchors = root.select(sel)
            except Exception:
                continue
            if anchors:
                break

    if anchors:
        _collect(anchors)
        return found

    # No main list container: strip chrome, then whole-page a[href].
    _strip_chrome_regions(soup)
    try:
        anchors = soup.select("a[href]")
    except Exception:
        anchors = []
    _collect(anchors)
    return found


def discover_pagination_urls(
    html: str,
    base_url: str,
    max_pages: int = 25,
    *,
    stay_in_category: bool = False,
) -> list[str]:
    soup = BeautifulSoup(html or "", "lxml")
    pages: list[str] = []
    seen = {canonicalize_product_url(base_url)}

    for a in soup.select(
        'a[rel="next"], a[class*="next"], .pagination a[href], '
        ".pages a[href], .woocommerce-pagination a[href], "
        'a[href*="page="], a[href*="/page/"], a[href*="?p="], a[href*="&p="]'
    ):
        href = (a.get("href") or "").strip()
        if not href:
            continue
        full = urljoin(base_url, href).split("#")[0]
        if not _same_site_host(full, base_url):
            continue
        if stay_in_category and not pagination_stays_in_category(full, base_url):
            continue
        key = canonicalize_product_url(full) or full
        # Keep page query for pagination
        low_full = full.lower()
        if (
            "page=" not in low_full
            and "/page/" not in low_full
            and not re.search(r"[?&]p=\d+", low_full)
            and 'rel="next"' not in str(a).lower()
        ):
            text = (a.get_text(" ", strip=True) or "").lower()
            if text not in ("next", "›", "»", ">", "older") and not text.isdigit():
                continue
        if key in seen:
            continue
        seen.add(key)
        pages.append(full)
        if len(pages) >= max_pages:
            break
    return pages


def _category_page_url(category_url: str, page: int, *, param: str = "p") -> str:
    """Build category URL with Magento (?p=) or WooCommerce (?page=) pagination."""
    parsed = urlparse(category_url)
    qs = parse_qs(parsed.query, keep_blank_values=False)
    qs.pop("p", None)
    qs.pop("page", None)
    if page > 1:
        qs[param] = [str(page)]
    query = urlencode(
        {k: v[0] if len(v) == 1 else v for k, v in qs.items()}, doseq=True
    )
    return urlunparse(
        (parsed.scheme, parsed.netloc, parsed.path, parsed.params, query, "")
    )


def extract_products_from_listing_html(
    html: str,
    base_url: str,
    *,
    max_links: int = 500,
    card_selector: str | None = None,
) -> list[str]:
    """
    Collect product PDP URLs from a category / listing HTML page.

    Prefers the main product list container. Whole-page fallback only when no
    container exists (chrome stripped). Magento view/id URLs only from cards
    that lack an SEO link.
    """
    soup = BeautifulSoup(html or "", "lxml")
    root = _main_list_root(soup)
    found: list[str] = []

    low = (html or "").lower()
    if "product-item" in low or "product-item-link" in low:
        found.extend(
            discover_magento_from_category_html(html, base_url, max_links=max_links)
        )

    if len(found) < max_links:
        found.extend(
            discover_from_html(
                html, base_url, max_links=max_links, card_selector=card_selector
            )
        )

    found = unique_preserve(found)
    seen = set(found)

    # WooCommerce / Magento links scoped to the main list when present
    scope = root if root is not None else None
    woo_selectors = (
        "li.product-item a.product-item-link",
        "ul.products li a.woocommerce-loop-product__link",
        "ul.products li.product a.woocommerce-loop-product__link",
        "ul.products li.product a[href]",
        "li.product a.woocommerce-loop-product__link",
        "a.woocommerce-loop-product__link[href]",
        "a.woocommerce-LoopProduct-link[href]",
        "a.product-item-link[href]",
    )
    if scope is not None:
        for sel in woo_selectors:
            try:
                nodes = scope.select(sel)
            except Exception:
                continue
            for a in nodes:
                href = (a.get("href") or "").strip()
                if not href or href.startswith(
                    ("#", "mailto:", "tel:", "javascript:")
                ):
                    continue
                full = canonicalize_product_url(urljoin(base_url, href))
                if not full or not _same_site_host(full, base_url):
                    continue
                path = urlparse(full).path.lower()
                if any(s in path for s in SKIP_PATH_FRAGMENTS):
                    continue
                if is_category_listing_url(full):
                    continue
                if full in seen:
                    continue
                if canonicalize_product_url(full) == canonicalize_product_url(base_url):
                    continue
                # Inside main list: accept card links even without /product/ hint
                # (Magento SEO paths).
                if (
                    _is_woocommerce_product_href(full)
                    or _is_product_path(path)
                    or "product-item-link" in " ".join(a.get("class") or []).lower()
                    or path.count("/") >= 1
                ):
                    seen.add(full)
                    found.append(full)
                    if len(found) >= max_links:
                        return unique_preserve(found)[:max_links]
    else:
        # No container: chrome-stripped whole-page /product/ links only
        fb_soup = BeautifulSoup(html or "", "lxml")
        _strip_chrome_regions(fb_soup)
        for a in fb_soup.select("a[href]"):
            href = (a.get("href") or "").strip()
            if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
                continue
            absolute = urljoin(base_url, href)
            if not (
                _is_woocommerce_product_href(absolute)
                or _is_product_path(urlparse(absolute).path)
            ):
                continue
            full = canonicalize_product_url(absolute)
            if not full or not _same_site_host(full, base_url):
                continue
            if full in seen or is_category_listing_url(full):
                continue
            seen.add(full)
            found.append(full)
            if len(found) >= max_links:
                break

    return unique_preserve(found)[:max_links]


def discover_category_seed_products(
    category_url: str,
    get_text: GetTextFn,
    *,
    max_products: int = 500,
    max_pages: int = 40,
    card_selector: str | None = None,
    logger: logging.Logger | None = None,
) -> dict[str, Any]:
    """
    Crawl ONE category listing (seed) + its pagination only.

    Does not follow other categories / nav. Product PDPs may live outside the
    category path (e.g. /product/slug) — those are collected as results.
    """
    log = logger or logging.getLogger("sentivo_extractor")
    seed = (category_url or "").strip()
    notes: list[str] = ["category_seed_crawl"]
    product_urls: list[str] = []
    pagination_urls: list[str] = []
    if not seed:
        return {
            "product_urls": [],
            "pagination_urls": [],
            "notes": ["empty_category_seed"],
        }

    log.info("[Category] Crawling category seed (scoped): %s", seed)

    def _page_key(u: str) -> str:
        return canonicalize_product_url(u) or u.rstrip("/").lower()

    def _fetch_category_html(page_url: str) -> str:
        """
        Category pages: always Playwright first (headless Chromium).

        cloudscraper/requests (get_text) only after Playwright fails or
        returns a Cloudflare challenge/block page.
        """
        from sentivo_extractor.core.cloudflare import html_title
        from sentivo_extractor.core.http_client import (
            fetch_with_playwright,
            get_proxy,
        )

        def _is_cf_block(body: str) -> bool:
            """
            Cloudflare block only when BOTH:
            - title contains "Attention Required" or "Sorry, you have been blocked"
            - page length is under 10000 chars
            Pages of 1,000,000+ chars are never a block.
            """
            text = body or ""
            if len(text) >= 1_000_000:
                return False
            if len(text) >= 10_000:
                return False
            title = (html_title(text) or "").lower()
            return (
                "attention required" in title
                or "sorry, you have been blocked" in title
            )

        proxy = get_proxy()
        log.info(
            "[Category] Playwright first (headless=True proxy=%s): %s",
            bool(proxy),
            page_url,
        )
        html = ""
        try:
            html = fetch_with_playwright(
                page_url, logger_=log, headless=True
            ) or ""
        except Exception as exc:  # noqa: BLE001
            log.warning(
                "[Category] Playwright failed for %s: %s — falling back to get_text",
                page_url,
                exc,
            )
            html = ""

        if (html or "").strip() and not _is_cf_block(html):
            notes.append(f"category_playwright:{page_url}")
            return html

        if _is_cf_block(html or ""):
            log.warning(
                "[Category] Playwright returned Cloudflare block — "
                "falling back to cloudscraper/get_text: %s",
                page_url,
            )
            notes.append(f"category_playwright_cf_fallback:{page_url}")
        else:
            log.warning(
                "[Category] Playwright empty/failed — "
                "falling back to cloudscraper/get_text: %s",
                page_url,
            )
            notes.append(f"category_playwright_empty_fallback:{page_url}")

        return get_text(page_url)

    queue: list[str] = [seed]
    seen_pages: set[str] = set()
    linked_pagination_found = False

    idx = 0
    while idx < len(queue) and len(product_urls) < max_products:
        page_url = queue[idx]
        idx += 1
        key = _page_key(page_url)
        if key in seen_pages:
            continue
        if page_url != seed and not pagination_stays_in_category(page_url, seed):
            continue
        if len(seen_pages) >= max_pages:
            break
        seen_pages.add(key)
        try:
            html = _fetch_category_html(page_url)
        except Exception as exc:  # noqa: BLE001
            notes.append(f"category_page_failed:{page_url}:{exc}")
            continue
        if not (html or "").strip():
            continue

        # Debug: what HTML did we actually get, and which /product/ links exist?
        preview = (html or "")[:2000]
        log.info(
            "[Category] HTML preview (%s chars total) for %s:\n%s",
            len(html or ""),
            page_url,
            preview,
        )
        soup_dbg = BeautifulSoup(html or "", "lxml")
        product_hrefs: list[str] = []
        seen_href: set[str] = set()
        for a in soup_dbg.select("a[href]"):
            href = (a.get("href") or "").strip()
            if not href:
                continue
            absolute = urljoin(page_url, href)
            if "/product/" not in absolute.lower():
                continue
            if absolute in seen_href:
                continue
            seen_href.add(absolute)
            product_hrefs.append(absolute)
        log.info(
            "[Category] <a href> links containing /product/ on %s: %s",
            page_url,
            len(product_hrefs),
        )
        for ph in product_hrefs[:50]:
            log.info("[Category]   product-href: %s", ph)
        if not product_hrefs:
            low_dbg = (html or "").lower()
            if "attention required" in low_dbg or "you have been blocked" in low_dbg:
                log.warning(
                    "[Category] Page looks like a Cloudflare block — not real category HTML"
                )
            notes.append("category_no_product_hrefs_in_html")

        platform_hint = infer_discovery_platform(html, url=page_url)
        log.info("[Category] platform hint for %s: %s", page_url, platform_hint)

        found = extract_products_from_listing_html(
            html,
            page_url,
            max_links=max_products,
            card_selector=card_selector,
        )
        found = [u for u in found if not is_category_listing_url(u)]
        before = len(product_urls)
        product_urls.extend(found)
        product_urls = unique_preserve(product_urls)[:max_products]
        new_count = len(product_urls) - before
        log.info(
            "[Category] page %s → %s new product URL(s) (total %s)",
            page_url,
            new_count,
            len(product_urls),
        )
        notes.append(f"category_page:{page_url}:{new_count}")

        for pu in discover_pagination_urls(
            html, seed, max_pages=max_pages, stay_in_category=True
        ):
            linked_pagination_found = True
            pagination_urls.append(pu)
            pk = _page_key(pu)
            if pk not in seen_pages:
                queue.append(pu)

        # After seed: if HTML had no pagination links, probe ?p= / ?page=
        if page_url == seed and not linked_pagination_found:
            for n in range(2, min(max_pages, 15) + 1):
                queue.append(_category_page_url(seed, n, param="p"))
                queue.append(_category_page_url(seed, n, param="page"))
        elif page_url != seed and new_count == 0 and not linked_pagination_found:
            # Synthetic pagination ended (no new products).
            break

    product_urls = unique_preserve(product_urls)[:max_products]
    log.info(
        "[Category] Category seed complete: %s product URL(s) from %s",
        len(product_urls),
        seed,
    )
    notes.append(f"category_products_total:{len(product_urls)}")
    return {
        "product_urls": product_urls,
        "pagination_urls": unique_preserve(pagination_urls),
        "notes": notes,
    }


def is_sitemap_index(xml_text: str) -> bool:
    low = (xml_text or "").lower()
    return "<sitemapindex" in low or ("<sitemap>" in low and "<urlset" not in low)


def extract_locs(xml_text: str) -> list[str]:
    return [m.strip() for m in re.findall(r"<loc>\s*([^<]+)\s*</loc>", xml_text or "", flags=re.I)]


def extract_sitemap_url_entries(xml_text: str) -> list[dict[str, Any]]:
    """
    Parse <url> entries from a urlset, including optional <priority>.
    Magento XML sitemaps commonly use priority 1.0=product, 0.5=category, 0.2=CMS.
    """
    entries: list[dict[str, Any]] = []
    for block in re.findall(r"<url>(.*?)</url>", xml_text or "", flags=re.I | re.S):
        loc_m = re.search(r"<loc>\s*([^<]+)\s*</loc>", block, flags=re.I)
        if not loc_m:
            continue
        loc = loc_m.group(1).strip()
        if not loc:
            continue
        pr_m = re.search(r"<priority>\s*([^<]+)\s*</priority>", block, flags=re.I)
        priority: float | None = None
        if pr_m:
            try:
                priority = float(pr_m.group(1).strip())
            except ValueError:
                priority = None
        entries.append({"loc": loc, "priority": priority})
    if entries:
        return entries
    # Fallback for urlsets without discrete <url> wrappers
    return [{"loc": loc, "priority": None} for loc in extract_locs(xml_text)]


def _magento_priority_product_candidate(path: str, priority: float | None) -> bool:
    """
    Magento XML sitemaps commonly tag products with priority ≈ 1.0.
    Used only as an explicit fallback after path-hint discovery finds nothing.
    """
    low = (path or "").lower()
    if not low or low == "/":
        return False
    if any(s in low for s in SKIP_PATH_FRAGMENTS):
        return False
    if _is_product_path(low) or "/products/" in low:
        return False  # already handled by primary path rules
    if priority is None:
        return False
    return float(priority) >= 0.9


def discover_from_sitemap(
    xml_text: str,
    max_links: int = 2000,
    *,
    platform: str | None = None,
) -> list[str]:
    """Parse a urlset sitemap for product-like URLs (path-hint primary rules only)."""
    del platform  # platform-specific Magento priority is a separate fallback
    out: list[str] = []
    seen: set[str] = set()
    for entry in extract_sitemap_url_entries(xml_text):
        url = canonicalize_product_url(entry.get("loc") or "")
        if not url:
            continue
        path = urlparse(url).path
        low = url.lower()
        if not (_is_product_path(path) or "/products/" in low):
            continue
        if url not in seen:
            seen.add(url)
            out.append(url)
        if len(out) >= max_links:
            break
    return out


def discover_from_sitemap_priority_fallback(
    xml_text: str,
    max_links: int = 2000,
    *,
    logger: logging.Logger | None = None,
) -> list[str]:
    """
    Magento fallback: accept SEO locs with sitemap priority >= 0.9 when path hints
    found no products. Logs sitemap_priority_product_detection.
    """
    out: list[str] = []
    seen: set[str] = set()
    for entry in extract_sitemap_url_entries(xml_text):
        url = canonicalize_product_url(entry.get("loc") or "")
        if not url:
            continue
        path = urlparse(url).path
        if not _magento_priority_product_candidate(path, entry.get("priority")):
            continue
        if url not in seen:
            seen.add(url)
            out.append(url)
        if len(out) >= max_links:
            break
    if out:
        msg = (
            f"sitemap_priority_product_detection: accepted {len(out)} "
            "Magento SEO URL(s) via priority>=0.9 fallback"
        )
        if logger:
            logger.info(msg)
    return out


def discover_magento_category_urls_from_sitemap(
    xml_text: str,
    max_links: int = 200,
) -> list[str]:
    """Magento category locs (priority ~0.5) for optional category-HTML expansion."""
    out: list[str] = []
    seen: set[str] = set()
    for entry in extract_sitemap_url_entries(xml_text):
        url = canonicalize_product_url(entry.get("loc") or "")
        if not url:
            continue
        path = urlparse(url).path
        if not path or path == "/":
            continue
        if any(s in path.lower() for s in SKIP_PATH_FRAGMENTS):
            continue
        priority = entry.get("priority")
        # Categories typically 0.4–0.6; never treat high-priority product rows as categories.
        if priority is None or not (0.35 <= float(priority) < 0.9):
            continue
        if url in seen:
            continue
        seen.add(url)
        out.append(url)
        if len(out) >= max_links:
            break
    return out


def discover_sitemap_urls_from_robots(robots_txt: str, base_url: str) -> list[str]:
    urls: list[str] = []
    for line in (robots_txt or "").splitlines():
        if line.lower().startswith("sitemap:"):
            sm = line.split(":", 1)[1].strip()
            if sm:
                urls.append(urljoin(base_url, sm))
    return _dedupe_urls(urls)


def shopify_product_sitemap_candidates(base_url: str, max_files: int = 20) -> list[str]:
    """Shopify-only product sitemap file guesses (does not include /sitemap.xml)."""
    parsed = urlparse(base_url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    return [f"{origin}/sitemap_products_{i}.xml" for i in range(1, max_files + 1)]


def references_shopify_product_sitemaps(urls: Iterable[str]) -> bool:
    return any(is_shopify_product_sitemap_url(u) for u in urls)


def should_probe_shopify_product_sitemaps(
    platform: str | None,
    listed_sitemap_urls: Iterable[str],
) -> bool:
    """Invent sitemap_products_*.xml guesses only for confirmed Shopify stores."""
    return (platform or "").strip().lower() == "shopify"


def _fetch_sitemap_text(
    get_text: GetTextFn,
    url: str,
    *,
    logger: logging.Logger | None = None,
    allow_shopify_product_sitemaps: bool = False,
    allowlist: set[str] | None = None,
) -> str | None:
    """Fetch a sitemap URL once; cache failures per domain for the rest of the run."""
    from sentivo_extractor.core.utils import http_status_from_exception, is_permanent_http_failure

    key = _sitemap_cache_key(url)
    if not key:
        return None
    if is_shopify_product_sitemap_url(url):
        allowed = allow_shopify_product_sitemaps or (
            allowlist is not None and key in allowlist
        )
        if not allowed:
            if logger:
                logger.info(
                    "Blocked invented Shopify sitemap fetch: %s",
                    url,
                )
            return None
    if key in _SITEMAP_FAILURE_CACHE:
        if logger:
            logger.info("Skipping cached sitemap failure: %s", url)
        return None
    try:
        return get_text(url)
    except Exception as exc:  # noqa: BLE001
        status = http_status_from_exception(exc)
        marker = f"HTTP {status}" if status else str(exc)[:200]
        if is_permanent_http_failure(exc):
            marker = f"permanent:{marker}"
        _SITEMAP_FAILURE_CACHE[key] = marker
        if logger:
            logger.info("Sitemap fetch failed (cached): %s — %s", url, marker)
        return None


def _mark_remaining_shopify_product_sitemaps_unavailable(
    origin: str,
    *,
    logger: logging.Logger | None = None,
) -> None:
    for url in shopify_product_sitemap_candidates(origin):
        key = _sitemap_cache_key(url)
        _SITEMAP_FAILURE_CACHE.setdefault(key, "shopify_product_sitemap_unavailable")
    if logger:
        logger.info("Shopify product sitemap unavailable.")


def _is_sitemap_products_1(url: str) -> bool:
    return bool(re.search(r"/sitemap_products_1\.xml(?:$|\?)", url or "", flags=re.I))


def _shopify_products_1_permanent_failure(url: str) -> bool:
    if not _is_sitemap_products_1(url):
        return False
    marker = _SITEMAP_FAILURE_CACHE.get(_sitemap_cache_key(url)) or ""
    return marker.startswith("permanent:") and any(
        f"HTTP {c}" in marker for c in (400, 403, 404)
    )


def expand_sitemap_index(
    xml_text: str,
    get_text: GetTextFn,
    max_child_sitemaps: int = 30,
    max_links: int = 5000,
    *,
    logger: logging.Logger | None = None,
    allow_shopify_product_sitemaps: bool = False,
    platform: str | None = None,
) -> list[str]:
    """Follow sitemap index / child sitemaps listed in XML only."""
    collected: list[str] = []
    if is_sitemap_index(xml_text):
        children = extract_locs(xml_text)[:max_child_sitemaps]
    else:
        children = [
            loc
            for loc in extract_locs(xml_text)
            if loc.lower().endswith(".xml") or "sitemap" in loc.lower()
        ][:max_child_sitemaps]
        if not children:
            return discover_from_sitemap(
                xml_text, max_links=max_links, platform=platform
            )

    # Children appearing in the index itself are allowlisted (explicitly listed).
    child_allow = {_sitemap_cache_key(c) for c in children}

    def _get(child: str) -> str | None:
        return _fetch_sitemap_text(
            get_text,
            child,
            logger=logger,
            allow_shopify_product_sitemaps=allow_shopify_product_sitemaps,
            allowlist=child_allow,
        )

    for child in children:
        child_xml = _get(child)
        if not child_xml:
            continue
        if is_sitemap_index(child_xml):
            nested_locs = extract_locs(child_xml)[:max_child_sitemaps]
            nested_allow = {_sitemap_cache_key(n) for n in nested_locs}
            for nested in nested_locs:
                nested_xml = _fetch_sitemap_text(
                    get_text,
                    nested,
                    logger=logger,
                    allow_shopify_product_sitemaps=allow_shopify_product_sitemaps,
                    allowlist=nested_allow,
                )
                if not nested_xml:
                    continue
                collected.extend(
                    discover_from_sitemap(
                        nested_xml, max_links=max_links, platform=platform
                    )
                )
                if len(collected) >= max_links:
                    return unique_preserve(collected)[:max_links]
        else:
            collected.extend(
                discover_from_sitemap(
                    child_xml, max_links=max_links, platform=platform
                )
            )
        if len(collected) >= max_links:
            break
    return unique_preserve(collected)[:max_links]


def collect_sitemap_seed_urls(
    origin: str,
    get_text: GetTextFn,
    *,
    platform: str | None = None,
    max_shopify_files: int = 20,
    logger: logging.Logger | None = None,
) -> tuple[list[str], list[str]]:
    """
    Build sitemap seed list: robots.txt → /sitemap.xml → optional Shopify probes.
    Returns (sitemap_urls, notes).
    Invented sitemap_products_*.xml only when platform == Shopify.
    """
    notes: list[str] = []
    listed: list[str] = []
    robots_url = f"{origin}/robots.txt"
    try:
        robots = get_text(robots_url)
        listed.extend(discover_sitemap_urls_from_robots(robots, origin))
    except Exception as exc:  # noqa: BLE001
        notes.append(f"robots_txt_failed:{exc}")

    default_sitemap = f"{origin}/sitemap.xml"
    seed_urls = list(listed)
    listed_keys = {_sitemap_cache_key(u) for u in seed_urls}
    if _sitemap_cache_key(default_sitemap) not in listed_keys:
        seed_urls.append(default_sitemap)

    plat = infer_discovery_platform(explicit=platform)
    if should_probe_shopify_product_sitemaps(plat, listed):
        for cand in shopify_product_sitemap_candidates(origin, max_files=max_shopify_files):
            if _sitemap_cache_key(cand) not in {_sitemap_cache_key(u) for u in seed_urls}:
                seed_urls.append(cand)
        notes.append(f"Shopify sitemap probe enabled (platform={plat})")
        if logger:
            logger.info("Shopify sitemap probe enabled (platform=%s)", plat)
    else:
        # Strip any accidental invented Shopify product sitemaps from seed list
        seed_urls = [u for u in seed_urls if not is_shopify_product_sitemap_url(u)]
        # Keep only if robots explicitly listed them
        for u in listed:
            if is_shopify_product_sitemap_url(u) and u not in seed_urls:
                seed_urls.append(u)
        msg = f"Skipping Shopify sitemap probe (platform={plat})"
        notes.append(msg)
        if logger:
            logger.info(msg)

    return _dedupe_urls(seed_urls), notes


def discover_domain_products(
    seed_url: str,
    get_text: GetTextFn,
    *,
    max_products: int = 500,
    max_pages: int = 15,
    follow_sitemaps: bool = True,
    card_selector: str | None = None,
    platform: str | None = None,
    logger: logging.Logger | None = None,
) -> dict[str, Any]:
    """
    Full discovery for one seed URL / domain.
    Shared by Audit / Pilot / Full / Site Health.
    Returns {product_urls, pagination_urls, sitemap_urls, notes, platform, discovery_version}.
    """
    log = logger or logging.getLogger("sentivo_extractor")
    log.info("Product Discovery Version: %s", PRODUCT_DISCOVERY_VERSION)
    notes: list[str] = []
    product_urls: list[str] = []
    pagination_urls: list[str] = []
    sitemap_urls: list[str] = []
    parsed = urlparse(seed_url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    domain = (parsed.netloc or "").lower().removeprefix("www.")
    html = ""

    # Resolve platform BEFORE discovery. Prefer explicit (from live detect in crawler).
    resolved_early = ""
    if platform and str(platform).strip():
        resolved_early = str(platform).strip()
    try:
        html = get_text(seed_url)
        if not resolved_early or resolved_early in ("Custom", "Unknown"):
            resolved_early = infer_discovery_platform(html, explicit=platform)
    except Exception as exc:
        notes.append(f"seed_html_failed:{exc}")
        if not resolved_early:
            resolved_early = str(platform or "Custom")

    log.info("Detected platform: %s", resolved_early or "Custom")

    # Magento: skip ALL sitemap/robots probes (stale cache must not block nav crawl).
    # Non-homepage seeds always direct-extract (CSV URLs never crawl).
    if resolved_early == "Magento":
        from sentivo_extractor.crawlers.magento_crawler import MagentoCategoryCrawler

        notes.append("magento_skip_sitemaps")
        notes.append("magento_skip_robots_probes")

        if not is_homepage_url(seed_url):
            # Category listing → scoped crawl; PDP → direct extract.
            if is_category_listing_url(seed_url) or (
                not is_direct_product_page_url(seed_url)
                and looks_like_category_listing_html(html or "")
            ):
                log.info(
                    "[Magento] Category seed — scoped crawl (no sitewide nav): %s",
                    seed_url,
                )
                scoped = discover_category_seed_products(
                    seed_url,
                    get_text,
                    max_products=max_products,
                    max_pages=max_pages,
                    card_selector=card_selector,
                    logger=log,
                )
                notes.extend(list(scoped.get("notes") or []))
                return {
                    "product_urls": list(scoped.get("product_urls") or []),
                    "pagination_urls": list(scoped.get("pagination_urls") or []),
                    "sitemap_urls": [],
                    "notes": notes,
                    "platform": "Magento",
                    "discovery_version": PRODUCT_DISCOVERY_VERSION,
                }

            cu = canonicalize_product_url(seed_url) or seed_url.strip()
            notes.append("magento_direct_product_url")
            notes.append("magento_skip_category_crawl")
            log.info(
                "[Magento] CSV/non-homepage URL — skip category crawl/sitemap: %s",
                cu,
            )
            return {
                "product_urls": [cu] if cu else [],
                "pagination_urls": [],
                "sitemap_urls": [],
                "notes": notes,
                "platform": "Magento",
                "discovery_version": PRODUCT_DISCOVERY_VERSION,
            }

        try:
            # MagentoCategoryCrawler.discover() logs Starting / Found / Discovered.
            magento_crawler = MagentoCategoryCrawler(
                get_text,
                max_products=max_products,
                logger=log,
            )
            mag = magento_crawler.discover(seed_url)
            mag_urls = list(mag.get("product_urls") or [])
            product_urls.extend(mag_urls)
            notes.extend(list(mag.get("notes") or []))
            notes.append(f"magento_crawler_products:{len(mag_urls)}")
        except Exception as exc:  # noqa: BLE001
            notes.append(f"magento_crawler_failed:{exc}")
            log.warning("[Magento] crawler failed (%s) — HTML fallback only", exc)

        # Optional catalogsearch fallback if nav crawl found nothing.
        if not product_urls:
            catalogsearch = f"{origin.rstrip('/')}/catalogsearch/result/"
            try:
                search_html = get_text(catalogsearch)
                search_found = discover_magento_from_category_html(
                    search_html, catalogsearch, max_links=max_products
                )
                search_found.extend(
                    discover_from_html(
                        search_html, catalogsearch, max_links=max_products
                    )
                )
                search_found = unique_preserve(search_found)[:max_products]
                if search_found:
                    product_urls.extend(search_found)
                    notes.append(f"magento_catalogsearch_products:{len(search_found)}")
                    log.info(
                        "[Magento] catalogsearch product URLs found: %s",
                        len(search_found),
                    )
            except Exception as exc:
                notes.append(f"magento_catalogsearch_failed:{exc}")

        product_urls = unique_preserve(product_urls)[:max_products]
        return {
            "product_urls": product_urls,
            "pagination_urls": pagination_urls,
            "sitemap_urls": [],
            "notes": notes,
            "platform": "Magento",
            "discovery_version": PRODUCT_DISCOVERY_VERSION,
        }

    # Non-Magento: HTML category discovery + pagination (+ optional sitemaps)
    category_urls: list[str] = []
    try:
        if not html:
            html = get_text(seed_url)

        if len(product_urls) < max_products:
            category_urls.extend(
                discover_from_html(
                    html, seed_url, max_links=max_products, card_selector=card_selector
                )
            )
            if "product-item" in (html or "").lower():
                category_urls.extend(
                    discover_magento_from_category_html(
                        html, seed_url, max_links=max_products
                    )
                )
                category_urls = unique_preserve(category_urls)[:max_products]

            log.info(
                "Category page product URLs found: %s on %s",
                len(category_urls),
                seed_url,
            )
            notes.append(f"category_html_products:{len(category_urls)}")
            product_urls.extend(category_urls)

            pagination_urls = discover_pagination_urls(
                html, seed_url, max_pages=max_pages
            )

            for page_url in pagination_urls:
                if len(product_urls) >= max_products:
                    break
                try:
                    page_html = get_text(page_url)
                    page_found = discover_from_html(
                        page_html,
                        page_url,
                        max_links=max_products,
                        card_selector=card_selector,
                    )
                    if "product-item" in (page_html or "").lower():
                        page_found.extend(
                            discover_magento_from_category_html(
                                page_html, page_url, max_links=max_products
                            )
                        )
                    page_found = unique_preserve(page_found)
                    product_urls.extend(page_found)
                    log.info(
                        "Category page product URLs found: %s on %s",
                        len(page_found),
                        page_url,
                    )
                except Exception as exc:
                    notes.append(f"pagination_failed:{page_url}:{exc}")
    except Exception as exc:
        notes.append(f"seed_html_failed:{exc}")

    resolved_platform = infer_discovery_platform(html, explicit=resolved_early or platform)

    # Product URLs gathered from category/pagination HTML before sitemap probes.
    category_product_count = len(unique_preserve(product_urls))
    sitemap_product_count = 0

    if follow_sitemaps:
        allow_shopify = should_probe_shopify_product_sitemaps(resolved_platform, [])
        sitemap_urls, sm_notes = collect_sitemap_seed_urls(
            origin,
            get_text,
            platform=resolved_platform,
            logger=log,
        )
        notes.extend(sm_notes)
        seed_allow = {_sitemap_cache_key(u) for u in sitemap_urls}
        shopify_sitemaps_unavailable = False
        sitemap_product_before = len(product_urls)
        fetched_sitemap_bodies: list[str] = []

        for sm_url in sitemap_urls:
            if len(product_urls) >= max_products:
                break
            if shopify_sitemaps_unavailable and is_shopify_product_sitemap_url(sm_url):
                continue
            xml = _fetch_sitemap_text(
                get_text,
                sm_url,
                logger=log,
                allow_shopify_product_sitemaps=allow_shopify,
                allowlist=seed_allow,
            )
            if not xml:
                if _shopify_products_1_permanent_failure(sm_url):
                    shopify_sitemaps_unavailable = True
                    _mark_remaining_shopify_product_sitemaps_unavailable(origin, logger=log)
                    notes.append("Shopify product sitemap unavailable.")
                continue
            fetched_sitemap_bodies.append(xml)
            if is_sitemap_index(xml) or (
                "<urlset" not in xml.lower()
                and any(loc.lower().endswith(".xml") for loc in extract_locs(xml)[:8])
            ):
                found = expand_sitemap_index(
                    xml,
                    get_text,
                    max_links=max_products - len(product_urls),
                    logger=log,
                    allow_shopify_product_sitemaps=allow_shopify,
                    platform=resolved_platform,
                )
            else:
                found = discover_from_sitemap(
                    xml,
                    max_links=max_products - len(product_urls),
                    platform=resolved_platform,
                )
            product_urls.extend(found)
            sitemap_product_count += len(found)
            log.info(
                "Sitemap product URLs found: %s from %s (platform=%s)",
                len(found),
                sm_url,
                resolved_platform,
            )
            notes.append(f"sitemap_products:{sm_url}:{len(found)}")

            # Magento: path-hint miss → priority>=0.9 SEO fallback (explicit, logged).
            if (
                resolved_platform == "Magento"
                and not found
                and len(product_urls) < max_products
                and not is_sitemap_index(xml)
            ):
                prio_found = discover_from_sitemap_priority_fallback(
                    xml,
                    max_links=max_products - len(product_urls),
                    logger=log,
                )
                if prio_found:
                    product_urls.extend(prio_found)
                    notes.append(
                        f"sitemap_priority_product_detection:{sm_url}:{len(prio_found)}"
                    )

        # Magento last resort: expand category locs via HTML when sitemap still empty.
        if (
            resolved_platform == "Magento"
            and len(product_urls) == sitemap_product_before
            and fetched_sitemap_bodies
        ):
            cat_urls: list[str] = []
            for xml in fetched_sitemap_bodies:
                cat_urls.extend(
                    discover_magento_category_urls_from_sitemap(xml, max_links=50)
                )
            cat_urls = unique_preserve(cat_urls)[:50]
            notes.append(f"magento_sitemap_categories:{len(cat_urls)}")
            log.info(
                "Magento sitemap yielded 0 product URLs — expanding %s category URL(s)",
                len(cat_urls),
            )
            for cat_url in cat_urls:
                if len(product_urls) >= max_products:
                    break
                try:
                    cat_html = get_text(cat_url)
                    cat_found = discover_magento_from_category_html(
                        cat_html, cat_url, max_links=max_products - len(product_urls)
                    )
                    cat_found.extend(
                        discover_from_html(
                            cat_html,
                            cat_url,
                            max_links=max_products - len(product_urls),
                        )
                    )
                    cat_found = unique_preserve(cat_found)
                    product_urls.extend(cat_found)
                    log.info(
                        "Category page product URLs found: %s on %s",
                        len(cat_found),
                        cat_url,
                    )
                except Exception as exc:  # noqa: BLE001
                    notes.append(f"magento_category_expand_failed:{cat_url}:{exc}")

    # WooCommerce: when sitemap yields 0 product URLs, use Store API
    # (even if category pages already found some URLs).
    store_api_count = 0
    if resolved_platform == "WooCommerce" and sitemap_product_count == 0:
        try:
            if max_products > 0:
                api_cap = max(0, int(max_products) - len(unique_preserve(product_urls)))
            else:
                api_cap = 500_000
            api_found: list[str] = []
            if api_cap > 0:
                api_found = discover_woocommerce_store_api_products(
                    origin,
                    max_products=api_cap,
                    logger=log,
                )
            store_api_count = len(api_found)
            if api_found:
                product_urls.extend(api_found)
                notes.append(f"woocommerce_store_api_products:{store_api_count}")
            else:
                notes.append("woocommerce_store_api_products:0")
            log.info(
                "[WooCommerce] Discovery sources — category: %s, sitemap: %s, "
                "store_api: %s",
                category_product_count,
                sitemap_product_count,
                store_api_count,
            )
        except Exception as exc:  # noqa: BLE001
            notes.append(f"woocommerce_store_api_failed:{exc}")
            log.warning("[WooCommerce] Store API fallback failed: %s", exc)

    product_urls = unique_preserve(product_urls)[:max_products]
    return {
        "product_urls": product_urls,
        "pagination_urls": pagination_urls,
        "sitemap_urls": sitemap_urls,
        "notes": notes,
        "platform": resolved_platform,
        "discovery_version": PRODUCT_DISCOVERY_VERSION,
    }
