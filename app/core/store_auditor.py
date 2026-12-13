"""
Store Auditor — Playwright-powered visual CRO audit

Two phases:
1. requests phase — fast, basic checks (meta, speed, text)
2. Playwright phase — visual, JS-rendered, behavioral checks
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from datetime import datetime
from typing import Any, Callable, Optional
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

ProgressCallback = Optional[Callable[[str], None]]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Language": "en-US,en;q=0.9",
}

CATEGORY_WEIGHTS = {
    "product_page": 0.30,
    "cart_checkout": 0.25,
    "mobile": 0.20,
    "speed": 0.15,
    "marketing": 0.10,
}

SCORE_LABEL_TO_KEY = {
    "Product Page": "product_page",
    "Cart & Checkout": "cart_checkout",
    "Mobile": "mobile",
    "Speed": "speed",
    "Marketing": "marketing",
}

TRUST_KEYWORDS = (
    "guarantee",
    "secure",
    "trustpilot",
    "money back",
    "free return",
    "ssl",
    "safe checkout",
    "protected",
)

URGENCY_KEYWORDS = (
    "low stock",
    "only left",
    "selling fast",
    "limited",
    "hurry",
    "ends soon",
    "last few",
)


# ─────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────

def _emit(progress: ProgressCallback, message: str) -> None:
    print(message)
    if progress:
        try:
            progress(message)
        except Exception:
            pass


def clean_domain(url: str) -> str:
    parsed = urlparse(url)
    domain = (parsed.netloc or parsed.path).replace("www.", "")
    return re.sub(r"[^\w\-.]", "_", domain)


def make_output_dir(base_url: str) -> str:
    domain = clean_domain(base_url)
    date_str = datetime.now().strftime("%Y-%m-%d")
    project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    output_dir = os.path.join(project_root, "outputs", f"{domain}_{date_str}")
    os.makedirs(os.path.join(output_dir, "screenshots"), exist_ok=True)
    return output_dir


def _session() -> requests.Session:
    s = requests.Session()
    s.headers.update(HEADERS)
    return s


def _finding(
    check_id: int,
    check_name: str,
    severity: str,
    category: str,
    passed: bool,
    issue: str,
    evidence: str,
    impact: str,
    fix: str,
    urls: list[str] | None = None,
    screenshot: str | None = None,
    status: str | None = None,
) -> dict[str, Any]:
    if status is None:
        status = "pass" if passed else "fail"
    return {
        "check_id": check_id,
        "check_name": check_name,
        "severity": severity,
        "category": category,
        "passed": passed,
        "status": status,
        "issue": issue,
        "evidence": evidence,
        "impact": impact,
        "fix": fix,
        "urls": urls or [],
        "screenshot": screenshot or "",
        "is_sitewide": len(urls or []) >= 3,
    }


def take_screenshot(page, name: str, screenshot_dir: str) -> str:
    """Save viewport screenshot; return basename for report embedding."""
    os.makedirs(screenshot_dir, exist_ok=True)
    # Stable names for report cover + unique timestamped copies
    stable = {
        "homepage": "homepage_desktop.png",
        "mobile": "homepage_mobile.png",
        "product": "product_desktop.png",
        "cart": "cart_after_atc.png",
        "collections": "collections_all.png",
    }.get(name)
    fname = stable or f"{name}_{int(time.time())}.png"
    path = os.path.join(screenshot_dir, fname)
    page.screenshot(path=path, full_page=False)
    # Also keep a timestamped copy for history
    if stable:
        stamp = os.path.join(screenshot_dir, f"{name}_{int(time.time())}.png")
        try:
            page.screenshot(path=stamp, full_page=False)
        except Exception:
            pass
    return fname


def _normalize_price(text: str) -> str:
    """Extract a comparable price token like 29.99 from noisy label text."""
    if not text:
        return ""
    cleaned = re.sub(r"\s+", " ", text).strip()
    matches = re.findall(r"\d[\d,]*\.?\d*", cleaned.replace(",", ""))
    if not matches:
        return cleaned.lower()[:40]
    # Prefer the last amount (often the sale price after compare-at)
    return matches[-1]


_JUNK_IMAGE_RE = re.compile(
    r"logo|icon|sprite|payment|badge|flag|avatar|emoji|spacer|1x1|pixel|"
    r"blank|placeholder|favicon|spinner|loading|cart\.svg|close\.svg",
    re.I,
)

# Shopify hosted videos and generated video poster/thumbnail frames
_VIDEO_EXT_RE = re.compile(r"\.(?:mp4|webm|mov|m4v|ogg|ogv|m3u8)(?:$|\?|#)", re.I)
_VIDEO_POSTER_RE = re.compile(
    r"(?:\.thumbnail\.\d+|/videos/|video[_-]?poster|posterframe|preview_image|"
    r"deferred-media__poster)",
    re.I,
)

# Sections that must never contribute to the audited product's gallery count
_EXCLUDE_SECTION_RE = re.compile(
    r"related|recommend|upsell|cross-?sell|complementary|recently|"
    r"you-?may|you-?might|similar|also-like|also_like|cart-drawer|"
    r"predictive|suggestions|featured-collection|product-recommendations|"
    r"shopify-section-related|shopify-section-featured",
    re.I,
)

# Shopify legacy named sizes + numeric resize tokens in the filename stem
_SHOPIFY_SIZE_SUFFIX_RE = re.compile(
    r"_(?:"
    r"\d+x\d*"
    r"|pico|icon|thumb|small|compact|medium|large|grande|original|master"
    r"|cropped"
    r")(?:@\d+x)?$",
    re.I,
)

_SHOPIFY_PATH_RE = re.compile(
    r"(?:/cdn/shop/|/s/files/\d+/\d+(?:/\d+)?/)"
    r"(files|products|articles|collections|content)/"
    r"(.+)$",
    re.I,
)

_SHOPIFY_INTERCHANGEABLE_EXT = frozenset(
    {".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif", ".pjpg"}
)

_GALLERY_ATTRS = (
    "src",
    "data-src",
    "data-original",
    "data-lazy-src",
    "data-zoom",
    "data-image",
    "data-srcset",
    "srcset",
    "data-bgset",
)


def product_handle_from_url(product_url: str | None) -> str | None:
    if not product_url:
        return None
    path = urlparse(html_unescape_url(product_url)).path or ""
    m = re.search(r"/products/([^/?#]+)", path, re.I)
    return m.group(1).strip().lower() if m else None


def normalize_product_image_url(url: str) -> str | None:
    """Return a canonical key for a logical product image asset (aliases kept)."""
    return canonical_product_image_key(url)


def canonical_product_image_key(url: str) -> str | None:
    """
    Canonicalise an image URL so responsive/lazy/transform variants collapse.

    Shopify encodes transforms in query params (?width=&crop=&format=) and in
    legacy filename suffixes (_300x, _grande). Host and /files/ vs /products/
    path forms of the same filename stem map to one key. Interchangeable
    extensions (jpg/webp/…) collapse for Shopify CDN assets.
    """
    if not url:
        return None
    u = html_unescape_url(url)
    if not u or u.startswith("data:") or u.startswith("#"):
        return None

    parsed = urlparse(
        u
        if "://" in u or u.startswith("//")
        else f"https://placeholder.local{u if u.startswith('/') else '/' + u}"
    )
    path = parsed.path or ""
    if not path or path.endswith("/"):
        return None

    directory, filename = path.rsplit("/", 1)
    stem, ext = os.path.splitext(filename)
    stem = _SHOPIFY_SIZE_SUFFIX_RE.sub("", stem)
    stem = _SHOPIFY_SIZE_SUFFIX_RE.sub("", stem)
    if not stem:
        return None
    ext_l = ext.lower()

    shopify_m = _SHOPIFY_PATH_RE.search(path)
    if shopify_m:
        rel = shopify_m.group(2)
        rel_file = rel.rsplit("/", 1)[-1]
        rel_stem, rel_ext = os.path.splitext(rel_file)
        rel_stem = _SHOPIFY_SIZE_SUFFIX_RE.sub("", rel_stem)
        rel_stem = _SHOPIFY_SIZE_SUFFIX_RE.sub("", rel_stem)
        # Stem-only identity: merges host, /files|/products, and jpg/webp variants
        if rel_ext.lower() in _SHOPIFY_INTERCHANGEABLE_EXT or not rel_ext:
            return f"shopify:{rel_stem.lower()}"
        return f"shopify:{rel_stem.lower()}{rel_ext.lower()}"

    host = (parsed.netloc or "").lower().lstrip(".")
    if host.startswith("www."):
        host = host[4:]
    return f"{host}{directory}/{stem}{ext_l}".lower()


def html_unescape_url(url: str) -> str:
    u = (url or "").strip().strip("\"'")
    u = (
        u.replace("\\u002F", "/")
        .replace("\\/", "/")
        .replace("&amp;", "&")
        .replace("&#x2F;", "/")
        .replace("&#47;", "/")
    )
    if u.startswith("//"):
        u = "https:" + u
    return u


def classify_gallery_asset(url: str) -> str:
    """
    Classify a candidate URL for gallery counting.

    Returns one of: "image", "video", "video_poster", "junk".
    """
    if not url:
        return "junk"
    raw = html_unescape_url(url)
    if not raw or raw.startswith("data:") or raw.startswith("#"):
        return "junk"
    if _JUNK_IMAGE_RE.search(raw):
        return "junk"
    low = raw.lower()
    # Shopify video CDN hosts/paths (file may still end in .jpg for posters)
    if (
        _VIDEO_EXT_RE.search(raw)
        or "/cdn/shop/videos/" in low
        or "/videos/c/" in low
        or "cdn.shopify.com/videos/" in low
    ):
        if _VIDEO_EXT_RE.search(raw):
            return "video"
        return "video_poster"
    # Shopify auto-generated video poster frames, e.g. *.thumbnail.0000000000
    if re.search(r"\.thumbnail\.\d+", raw, re.I):
        return "video_poster"
    if re.search(r"(?:video[_-]?poster|posterframe|deferred-media__poster)", raw, re.I):
        return "video_poster"
    if any(
        token in low
        for token in (
            "cdn.shopify.com",
            "/cdn/shop/",
            "/s/files/",
            "shopify.com/s/files",
        )
    ):
        # CDN path but video already handled; accept image-like / unknown files assets
        if re.search(r"\.(?:jpe?g|png|webp|gif|avif|pjpg)(?:$|\?)", raw, re.I) or "/files/" in low or "/products/" in low:
            return "image"
        return "junk"
    if re.search(r"\.(?:jpe?g|png|webp|gif|avif)(?:$|\?)", raw, re.I):
        return "image"
    return "junk"


def _is_productish_image_url(url: str) -> bool:
    """True only for countable product gallery images (not video/poster/junk)."""
    return classify_gallery_asset(url) == "image"


def _element_in_excluded_section(el) -> bool:
    """True when el sits under related/upsell/recommendation markup."""
    cur = el
    while cur is not None and getattr(cur, "name", None) is not None:
        classes = " ".join(cur.get("class") or [])
        el_id = cur.get("id") or ""
        blob = f"{classes} {el_id} {cur.name}"
        if _EXCLUDE_SECTION_RE.search(blob):
            return True
        cur = getattr(cur, "parent", None)
    return False


def _element_is_video_context(el) -> bool:
    """True for <video>/<source type=video> / deferred-media video posters."""
    if getattr(el, "name", None) == "video":
        return True
    if getattr(el, "name", None) == "source":
        typ = (el.get("type") or "").lower()
        if typ.startswith("video/"):
            return True
        parent = getattr(el, "parent", None)
        if parent is not None and getattr(parent, "name", None) == "video":
            return True
    cur = el
    while cur is not None and getattr(cur, "name", None) is not None:
        classes = " ".join(cur.get("class") or [])
        name = (getattr(cur, "name", None) or "").lower()
        if name == "video":
            return True
        if re.search(
            r"deferred-media__poster|poster-button|product__media-item--video|"
            r"media-item--video|video-section",
            classes,
            re.I,
        ):
            return True
        # Entire deferred-media block is video UI (poster button + video template)
        if re.search(r"(?:^|\s)deferred-media(?:\s|$)", classes, re.I) or name == "deferred-media":
            return True
        cur = getattr(cur, "parent", None)
    classes = " ".join(el.get("class") or []) if hasattr(el, "get") else ""
    if re.search(r"deferred-media__poster|poster-button", classes, re.I):
        return True
    return False


def _track_excluded(
    excluded: dict[str, list[str]] | None,
    kind: str,
    raw: str,
) -> None:
    if excluded is None:
        return
    bucket = {
        "video": "excluded_videos",
        "video_poster": "excluded_video_posters",
        "junk": "excluded_other",
    }.get(kind, "excluded_other")
    excluded.setdefault(bucket, []).append(str(raw)[:240])


def _add_canonical_image(
    raw: str | None,
    seen: set[str],
    found: list[str],
    by_source: dict[str, list[str]],
    source: str,
    excluded: dict[str, list[str]] | None = None,
    *,
    force_kind: str | None = None,
) -> None:
    if not raw:
        return
    parts = [p.strip().split()[0] for p in str(raw).split(",") if p.strip()]
    for part in parts or [str(raw)]:
        kind = force_kind or classify_gallery_asset(part)
        key = canonical_product_image_key(part) or part
        if kind != "image":
            _track_excluded(excluded, kind, part)
            continue
        if not key or key in seen:
            continue
        seen.add(key)
        found.append(key)
        by_source.setdefault(source, []).append(key)


def _looks_like_product_dict(node: dict) -> bool:
    has_media = any(k in node for k in ("images", "media", "featured_image", "featured_media"))
    has_identity = any(k in node for k in ("handle", "variants", "title", "id"))
    return has_media and has_identity


def _iter_shopify_product_objects(data: Any, handle: str | None) -> list[dict]:
    """Yield product dicts; when handle is set, prefer the matching product."""
    out: list[dict] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if _looks_like_product_dict(node):
                out.append(node)
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(data)
    if not handle:
        return out
    matched = [p for p in out if str(p.get("handle") or "").lower() == handle]
    if matched:
        return matched
    # Some themes omit handle on the JSON object but embed it nearby / in URLs
    soft = []
    for p in out:
        blob = json.dumps(p, ensure_ascii=False).lower()
        if handle in blob:
            soft.append(p)
    return soft


def _urls_from_shopify_product(product: dict) -> list[str]:
    """Return only genuine image media URLs (never video files or video posters)."""
    urls: list[str] = []
    images = product.get("images") or []
    if isinstance(images, list):
        for img in images:
            if isinstance(img, str):
                urls.append(img)
            elif isinstance(img, dict):
                urls.append(str(img.get("src") or img.get("url") or ""))
    featured = product.get("featured_image")
    if isinstance(featured, str):
        urls.append(featured)
    elif isinstance(featured, dict):
        urls.append(str(featured.get("src") or featured.get("url") or ""))
    media = product.get("media") or []
    if isinstance(media, list):
        for item in media:
            if not isinstance(item, dict):
                continue
            media_type = (item.get("media_type") or "image").lower()
            # Image count = images only. Skip video/external_video/model entirely
            # (including their preview_image / thumbnail posters).
            if media_type != "image":
                continue
            src = item.get("src") or ""
            if src:
                urls.append(str(src))
            preview = item.get("preview_image") or {}
            if isinstance(preview, dict) and preview.get("src"):
                urls.append(str(preview["src"]))
    return [u for u in urls if u]


def _script_looks_like_product_json(script, text: str, handle: str | None) -> bool:
    """Detect Shopify product JSON across common theme embeddings."""
    stype = (script.get("type") or "").lower()
    sid = (script.get("id") or "")
    sid_l = sid.lower()
    sclass = " ".join(script.get("class") or []).lower()
    data_attrs = " ".join(
        f"{k}={v}" for k, v in (script.attrs or {}).items() if str(k).startswith("data-")
    )
    data_l = data_attrs.lower()
    if (
        "productjson" in sid_l
        or "product-json" in sid_l
        or "product_json" in sid_l
        or re.search(r"productjson|product-json", sid, re.I)
    ):
        return True
    if "productjson" in sclass or "product-json" in sclass:
        return True
    if "data-product-json" in data_l or "data-product=" in data_l:
        return True
    # Dawn / OS2 section JSON often carries a nested product object
    if stype in ("application/json", "text/json", "text/template", ""):
        has_media_marker = (
            '"media"' in text
            or '"images"' in text
            or '"featured_image"' in text
            or '"media_type"' in text
            or '"featured_media"' in text
        )
        if not has_media_marker:
            return False
        if handle and handle in text.lower():
            return True
        # Handle-less sole product JSON blobs still accepted for parsing
        if '"variants"' in text and ('"images"' in text or '"media"' in text):
            return True
        # Section payload: {"product":{"media":[...]}} without handle string nearby
        if '"product"' in text and ('"media"' in text or '"images"' in text):
            return True
    return False


def _extract_product_json_from_data_attrs(soup, handle: str | None) -> list[dict]:
    """Collect product dicts from data-product / data-product-json attributes."""
    products: list[dict] = []
    for el in soup.find_all(True):
        if not hasattr(el, "attrs"):
            continue
        for key in ("data-product", "data-product-json", "data-product-data"):
            raw = el.get(key)
            if not raw or not isinstance(raw, str) or len(raw) < 20:
                continue
            try:
                data = json.loads(html_unescape_url(raw) if raw[:1] != "{" else raw)
            except Exception:
                try:
                    data = json.loads(raw.replace("&quot;", '"').replace("&#39;", "'"))
                except Exception:
                    continue
            products.extend(_iter_shopify_product_objects(data, handle))
    return products


def _merge_product_json_urls(
    products: list[dict],
    seen: set[str],
    found: list[str],
    by_source: dict[str, list[str]],
    excluded: dict[str, list[str]],
    source: str = "shopify_product_json",
) -> None:
    for product in products:
        for u in _urls_from_shopify_product(product):
            _add_canonical_image(u, seen, found, by_source, source, excluded)


def analyze_product_gallery_images(
    html: str,
    product_url: str | None = None,
) -> dict[str, Any]:
    """
    Collect unique logical gallery *images* for the audited product only.

    Returns count/keys/by_source plus exclusion lists for videos and posters.
    """
    empty = {
        "count": 0,
        "keys": [],
        "by_source": {},
        "excluded_videos": [],
        "excluded_video_posters": [],
        "excluded_other": [],
    }
    if not html:
        return empty

    soup = BeautifulSoup(html, "lxml")
    handle = product_handle_from_url(product_url)
    found: list[str] = []
    seen: set[str] = set()
    by_source: dict[str, list[str]] = {}
    excluded: dict[str, list[str]] = {
        "excluded_videos": [],
        "excluded_video_posters": [],
        "excluded_other": [],
    }

    # 1) Shopify Product JSON for this handle — preferred gallery source
    for script in soup.find_all("script"):
        text = script.string or script.get_text() or ""
        if not text or len(text) < 20:
            continue
        if not _script_looks_like_product_json(script, text, handle):
            continue
        try:
            data = json.loads(text.strip())
        except Exception:
            # Some themes wrap JSON in HTML comments or trailing commas — skip quietly
            continue
        products = _iter_shopify_product_objects(data, handle)
        # Sole product-like object in a handle-mentioning script
        if not products and handle and handle in text.lower():
            products = _iter_shopify_product_objects(data, handle=None)
            if len(products) > 1:
                products = []
        _merge_product_json_urls(products, seen, found, by_source, excluded)

    # 1b) data-product / data-product-json attributes (common on product-info)
    _merge_product_json_urls(
        _extract_product_json_from_data_attrs(soup, handle),
        seen,
        found,
        by_source,
        excluded,
    )

    # 2) JSON-LD Product (optionally URL/handle scoped)
    for script in soup.find_all("script", attrs={"type": re.compile(r"ld\+json", re.I)}):
        text = script.string or script.get_text() or ""
        if not text:
            continue
        try:
            data = json.loads(text)
        except Exception:
            continue
        nodes = data if isinstance(data, list) else [data]
        for node in nodes:
            if not isinstance(node, dict):
                continue
            types = node.get("@type") or node.get("type") or ""
            type_l = " ".join(types) if isinstance(types, list) else str(types)
            if "product" not in type_l.lower():
                continue
            if handle:
                node_url = str(node.get("url") or node.get("@id") or "")
                if node_url and handle not in node_url.lower():
                    continue
            images = node.get("image") or node.get("images") or []
            if isinstance(images, str):
                images = [images]
            if isinstance(images, dict):
                images = [images.get("url") or images.get("@id") or ""]
            for img in images:
                if isinstance(img, dict):
                    img = img.get("url") or img.get("@id") or ""
                _add_canonical_image(str(img), seen, found, by_source, "json_ld", excluded)

    # 3) DOM gallery — only primary product media, never related/upsell/video posters
    candidate_roots: list = []
    for sel_kwargs in (
        {"name": "media-gallery"},
        {"class_": re.compile(r"product__media-list|product-media-list|media-gallery__list", re.I)},
        {"class_": re.compile(r"product__media|product-gallery|product-images", re.I)},
        {"id": re.compile(r"^(?:ProductMedia|product-photos|MediaGallery|ProductJSON)", re.I)},
    ):
        candidate_roots.extend(soup.find_all(**sel_kwargs))

    if not candidate_roots:
        host = (
            soup.find("product-info")
            or soup.find(id=re.compile(r"ProductInfo|MainProduct|MainContent", re.I))
            or soup.find(class_=re.compile(r"product-single|product__info", re.I))
        )
        if host is not None:
            candidate_roots.append(host)

    roots = [r for r in candidate_roots if r is not None and not _element_in_excluded_section(r)]
    filtered_roots = []
    for root in roots:
        if any(root is other or (hasattr(root, "parents") and other in root.parents) for other in filtered_roots):
            continue
        if any(hasattr(root, "parents") and sel in root.parents for sel in filtered_roots):
            continue
        filtered_roots.append(root)

    for root in filtered_roots:
        for el in root.find_all(["img", "source"]):
            if _element_in_excluded_section(el):
                continue
            # Video / deferred-media poster UI is never a gallery photograph
            if _element_is_video_context(el):
                for attr in _GALLERY_ATTRS:
                    val = el.get(attr)
                    if val:
                        _add_canonical_image(
                            val,
                            seen,
                            found,
                            by_source,
                            "gallery_dom",
                            excluded,
                            force_kind="video_poster",
                        )
                continue
            for attr in _GALLERY_ATTRS:
                val = el.get(attr)
                if not val:
                    continue
                if attr in ("srcset", "data-srcset", "data-bgset"):
                    source = "srcset"
                elif attr in ("data-src", "data-lazy-src", "data-original"):
                    source = "lazy"
                elif el.name == "source":
                    source = "picture"
                else:
                    source = "gallery_dom"
                _add_canonical_image(val, seen, found, by_source, source, excluded)
        for el in root.find_all("video"):
            poster = el.get("poster")
            if poster:
                _add_canonical_image(
                    poster,
                    seen,
                    found,
                    by_source,
                    "gallery_dom",
                    excluded,
                    force_kind="video_poster",
                )
            for attr in ("src",):
                val = el.get(attr)
                if val:
                    _add_canonical_image(
                        val,
                        seen,
                        found,
                        by_source,
                        "gallery_dom",
                        excluded,
                        force_kind="video",
                    )
            for src_el in el.find_all("source"):
                val = src_el.get("src") or src_el.get("srcset")
                if val:
                    _add_canonical_image(
                        val,
                        seen,
                        found,
                        by_source,
                        "gallery_dom",
                        excluded,
                        force_kind="video",
                    )
        for el in root.find_all(style=re.compile(r"background-image", re.I)):
            if _element_in_excluded_section(el):
                continue
            force = "video_poster" if _element_is_video_context(el) else None
            style = el.get("style") or ""
            for m in re.finditer(r"url\(['\"]?([^'\")]+)['\"]?\)", style, re.I):
                _add_canonical_image(
                    m.group(1),
                    seen,
                    found,
                    by_source,
                    "background",
                    excluded,
                    force_kind=force,
                )

    return {
        "count": len(found),
        "keys": found,
        "by_source": by_source,
        "excluded_videos": excluded["excluded_videos"],
        "excluded_video_posters": excluded["excluded_video_posters"],
        "excluded_other": excluded["excluded_other"],
    }


def extract_product_gallery_image_urls(
    html: str,
    product_url: str | None = None,
) -> list[str]:
    """Parse deduplicated canonical gallery keys for the audited product."""
    return analyze_product_gallery_images(html, product_url=product_url)["keys"]


def _product_js_url(product_url: str | None) -> str | None:
    """Build the public Shopify /products/{handle}.js endpoint for a PDP URL."""
    if not product_url:
        return None
    handle = product_handle_from_url(product_url)
    if not handle:
        return None
    parsed = urlparse(html_unescape_url(product_url))
    if not parsed.netloc:
        return None
    scheme = parsed.scheme or "https"
    return f"{scheme}://{parsed.netloc}/products/{handle}.js"


def _fetch_shopify_product_js(page, product_url: str | None) -> dict | None:
    """
    Load handle-scoped product JSON via Shopify's public product.js API.

    Many modern themes omit embedded ProductJson and rely on this endpoint
    (or hydrate from it). Same-origin fetch preserves cookies/session.
    """
    js_url = _product_js_url(product_url)
    if not js_url:
        return None
    try:
        data = page.evaluate(
            """async (url) => {
                try {
                    const r = await fetch(url, {
                        credentials: 'same-origin',
                        headers: { 'Accept': 'application/json' },
                    });
                    if (!r.ok) return null;
                    return await r.json();
                } catch (e) {
                    return null;
                }
            }""",
            js_url,
        )
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def count_product_gallery_images(page, product_url: str | None = None) -> int:
    """
    Count unique logical images in the audited product's own gallery.

    Prefers handle-scoped Shopify product JSON (embedded or product.js) +
    scoped gallery DOM. Never uses bare <main> / related-product carousels.
    """
    handle = product_handle_from_url(product_url)
    analysis: dict[str, Any] = {
        "count": 0,
        "keys": [],
        "by_source": {},
        "excluded_videos": [],
        "excluded_video_posters": [],
        "excluded_other": [],
    }
    try:
        html = page.content()
        analysis = analyze_product_gallery_images(html, product_url=product_url)
    except Exception:
        pass

    urls: set[str] = set(analysis.get("keys") or [])
    by_source: dict[str, list[str]] = {
        k: list(v) for k, v in (analysis.get("by_source") or {}).items()
    }
    excluded: dict[str, list[str]] = {
        "excluded_videos": list(analysis.get("excluded_videos") or []),
        "excluded_video_posters": list(analysis.get("excluded_video_posters") or []),
        "excluded_other": list(analysis.get("excluded_other") or []),
    }

    # Prefer Shopify product.js when HTML did not expose usable product JSON
    if "shopify_product_json" not in by_source:
        product_js = _fetch_shopify_product_js(page, product_url)
        if isinstance(product_js, dict):
            products = _iter_shopify_product_objects(product_js, handle)
            if not products and _looks_like_product_dict(product_js):
                products = [product_js]
            found_list = list(urls)
            _merge_product_json_urls(
                products, urls, found_list, by_source, excluded, "shopify_product_json"
            )
            urls = set(found_list)

    # Live DOM: only primary media-gallery roots, excluding related + video UI
    try:
        live = page.evaluate(
            """() => {
                const out = [];
                const junk = /logo|icon|sprite|payment|badge|flag|avatar|emoji|spacer|1x1|pixel|blank|placeholder|favicon/i;
                const excludeRe = /related|recommend|upsell|cross-?sell|complementary|recently|you-?may|similar|also-like|product-recommendations|featured-collection|cart-drawer/i;
                const videoCtxRe = /deferred-media__poster|poster-button|product__media-item--video|media-item--video|video-section|(?:^|\\s)deferred-media(?:\\s|$)/i;
                const add = (u, source, kind) => {
                    if (!u || u.startsWith('data:')) return;
                    out.push({url: u, source, kind: kind || 'candidate'});
                };
                const inExcluded = (el) => {
                    let cur = el;
                    while (cur && cur !== document.body) {
                        const cls = (cur.className && cur.className.toString) ? cur.className.toString() : '';
                        const id = cur.id || '';
                        if (excludeRe.test(cls + ' ' + id)) return true;
                        cur = cur.parentElement;
                    }
                    return false;
                };
                const inVideoCtx = (el) => {
                    const tag = (el.tagName || '').toLowerCase();
                    if (tag === 'video') return true;
                    if (tag === 'source' && el.parentElement && el.parentElement.tagName.toLowerCase() === 'video') return true;
                    let cur = el;
                    while (cur && cur !== document.body) {
                        const cls = (cur.className && cur.className.toString) ? cur.className.toString() : '';
                        const name = (cur.tagName || '').toLowerCase();
                        if (name === 'video' || name === 'deferred-media' || videoCtxRe.test(cls)) return true;
                        cur = cur.parentElement;
                    }
                    return false;
                };
                const rootSel = [
                    'media-gallery',
                    '[class*="product__media-list"]',
                    '[class*="product-media-list"]',
                    '[class*="media-gallery"]',
                    '[class*="product__media"]',
                    '[class*="product-gallery"]',
                    '[id^="ProductMedia"]',
                    '[id^="MediaGallery"]',
                    'product-info [class*="media"]',
                    '[id*="ProductInfo"] [class*="media"]'
                ].join(',');
                let roots = Array.from(document.querySelectorAll(rootSel))
                    .filter(r => !inExcluded(r));
                const seenNodes = new Set();
                for (const root of roots) {
                    const nodes = root.querySelectorAll('img, source, video');
                    for (const el of nodes) {
                        if (seenNodes.has(el) || inExcluded(el)) continue;
                        seenNodes.add(el);
                        const tag = (el.tagName || '').toLowerCase();
                        const videoCtx = inVideoCtx(el);
                        if (tag === 'video') {
                            add(el.getAttribute('poster') || '', 'gallery_dom', 'video_poster');
                            add(el.currentSrc || el.getAttribute('src') || '', 'gallery_dom', 'video');
                            for (const s of el.querySelectorAll('source')) {
                                add(s.getAttribute('src') || '', 'gallery_dom', 'video');
                            }
                            continue;
                        }
                        const kind = videoCtx ? 'video_poster' : 'candidate';
                        add(el.currentSrc || '', tag === 'source' ? 'picture' : 'gallery_dom', kind);
                        for (const a of ['src','data-src','data-original','data-lazy-src','data-zoom','data-image','poster']) {
                            const v = el.getAttribute(a) || '';
                            let source = 'gallery_dom';
                            if (a.startsWith('data-') && a !== 'data-zoom' && a !== 'data-image') source = 'lazy';
                            if (tag === 'source') source = 'picture';
                            add(v, source, a === 'poster' ? 'video_poster' : kind);
                        }
                        for (const a of ['srcset','data-srcset','data-bgset']) {
                            const v = el.getAttribute(a) || '';
                            for (const part of v.split(',')) {
                                add((part.trim().split(/\\s+/)[0]) || '', 'srcset', kind);
                            }
                        }
                    }
                }
                return out;
            }"""
        )
        if isinstance(live, list):
            for item in live:
                if isinstance(item, dict):
                    u = item.get("url")
                    source = item.get("source") or "gallery_dom"
                    kind_hint = item.get("kind") or "candidate"
                else:
                    u, source, kind_hint = item, "gallery_dom", "candidate"
                if not u:
                    continue
                force = None
                if kind_hint in ("video", "video_poster"):
                    force = kind_hint
                kind = force or classify_gallery_asset(str(u))
                if kind != "image":
                    _track_excluded(excluded, kind, str(u))
                    continue
                key = canonical_product_image_key(str(u))
                if not key or key in urls:
                    continue
                urls.add(key)
                by_source.setdefault(f"live_{source}", []).append(key)
    except Exception:
        pass

    parts = [f"{src}={len(keys)}" for src, keys in sorted(by_source.items())]
    count_product_gallery_images.last_analysis = {  # type: ignore[attr-defined]
        "count": len(urls),
        "keys": sorted(urls),
        "accepted_unique_images": sorted(urls),
        "by_source": by_source,
        "excluded_videos": excluded["excluded_videos"],
        "excluded_video_posters": excluded["excluded_video_posters"],
        "excluded_other": excluded["excluded_other"],
        "handle": handle,
        "source_summary": ", ".join(parts) if parts else "none",
        "source_counts": {k: len(v) for k, v in by_source.items()},
        "excluded_video_count": len(excluded["excluded_videos"]),
        "excluded_video_poster_count": len(excluded["excluded_video_posters"]),
    }
    return len(urls)


def _safe_goto(page, target: str, timeout: int = 15000) -> bool:
    try:
        page.goto(target, wait_until="domcontentloaded", timeout=timeout)
        return True
    except Exception:
        try:
            page.goto(target, wait_until="load", timeout=timeout)
            return True
        except Exception:
            return False


def collect_homepage_deep_seo(page) -> dict[str, Any]:
    """
    Homepage deep SEO / technical checks (ported from lead-engine auditor).
    Covers: H1 quality, image alt, lazy loading, schema, OG tags, robots, link list.
    """
    try:
        data = page.evaluate(
            """() => {
                const h1s = Array.from(document.querySelectorAll('h1'));
                const h1Info = h1s.map(h => {
                    const text = (h.innerText || h.textContent || '').trim();
                    const hasSvg = !!h.querySelector('svg');
                    return { text, hasSvg, empty: !text };
                });

                const imgs = Array.from(document.querySelectorAll('img'));
                const totalImages = imgs.length;
                const missingAlt = imgs.filter(img => {
                    if (!img.hasAttribute('alt')) return true;
                    const alt = (img.getAttribute('alt') || '').trim();
                    return alt.length === 0;
                }).length;
                const belowFold = imgs.slice(3);
                const noLazy = belowFold.filter(img => {
                    const loading = (img.getAttribute('loading') || '').toLowerCase();
                    return loading !== 'lazy';
                }).length;

                const getOg = (prop) => {
                    const el = document.querySelector(`meta[property="${prop}"]`)
                        || document.querySelector(`meta[property="${prop.toLowerCase()}"]`);
                    return el ? (el.getAttribute('content') || '').trim() : '';
                };
                const og = {
                    title: getOg('og:title'),
                    description: getOg('og:description'),
                    image: getOg('og:image'),
                    type: getOg('og:type'),
                };
                const pageTitle = (document.title || '').trim();

                const schemaTypes = [];
                const scripts = Array.from(
                    document.querySelectorAll('script[type="application/ld+json"]')
                );
                const collectType = (node) => {
                    if (!node || typeof node !== 'object') return;
                    const t = node['@type'];
                    if (t) schemaTypes.push(t);
                    if (Array.isArray(node['@graph'])) {
                        node['@graph'].forEach(collectType);
                    }
                    ['mainEntity', 'about', 'publisher', 'brand', 'itemListElement'].forEach(k => {
                        const v = node[k];
                        if (!v) return;
                        if (Array.isArray(v)) v.forEach(collectType);
                        else collectType(v);
                    });
                };
                scripts.forEach(s => {
                    try {
                        let rawText = (s.textContent || '').trim();
                        if (!rawText) return;
                        rawText = rawText.replace(/^<!--/, '').replace(/-->$/, '').trim();
                        const raw = JSON.parse(rawText);
                        const nodes = Array.isArray(raw) ? raw : [raw];
                        nodes.forEach(collectType);
                    } catch (e) {}
                });
                const flatTypes = schemaTypes.flatMap(t => Array.isArray(t) ? t : [t])
                    .map(t => String(t));

                const robotsEl = document.querySelector('meta[name="robots" i]');
                const robotsContent = robotsEl ? (robotsEl.getAttribute('content') || '') : null;

                const host = location.hostname.replace(/^www\\./i, '');
                const seen = new Set();
                const internalLinks = [];
                document.querySelectorAll('a[href]').forEach(a => {
                    try {
                        const hrefAttr = (a.getAttribute('href') || '').trim();
                        if (!hrefAttr || hrefAttr.startsWith('#')
                            || hrefAttr.toLowerCase().startsWith('mailto:')
                            || hrefAttr.toLowerCase().startsWith('tel:')
                            || hrefAttr.toLowerCase().startsWith('javascript:')) {
                            return;
                        }
                        const u = new URL(a.href, location.href);
                        if (u.protocol !== 'http:' && u.protocol !== 'https:') return;
                        const linkHost = u.hostname.replace(/^www\\./i, '');
                        if (linkHost !== host) return;
                        let pathKey = u.pathname || '/';
                        if (pathKey.length > 1 && pathKey.endsWith('/')) pathKey = pathKey.slice(0, -1);
                        const key = u.origin + pathKey + u.search;
                        if (seen.has(key)) return;
                        seen.add(key);
                        let cur = location.pathname || '/';
                        if (cur.length > 1 && cur.endsWith('/')) cur = cur.slice(0, -1);
                        if (pathKey === cur && !u.search) return;
                        internalLinks.push(u.href);
                    } catch (e) {}
                });

                return {
                    h1Count: h1s.length,
                    h1Info,
                    totalImages,
                    missingAlt,
                    noLazy,
                    og,
                    pageTitle,
                    schemaCount: scripts.length,
                    schemaTypes: flatTypes,
                    robotsContent,
                    internalLinks,
                };
            }"""
        )
    except Exception as exc:
        return {"error": str(exc)}

    return data if isinstance(data, dict) else {"error": "no data"}


def check_broken_internal_links_get(
    session: requests.Session,
    internal_links: list[str],
    base_url: str,
    limit: int = 15,
) -> list[str]:
    """GET-check internal links (up to `limit`); return broken paths (404/410)."""
    broken: list[str] = []
    checked = 0
    base_host = urlparse(base_url).netloc.replace("www.", "").lower()
    for href in internal_links or []:
        if checked >= limit:
            break
        if not href:
            continue
        try:
            link_host = urlparse(href).netloc.replace("www.", "").lower()
            if link_host and base_host and link_host != base_host:
                continue
            checked += 1
            r = session.get(href, timeout=5, allow_redirects=True, stream=True)
            code = int(r.status_code or 0)
            try:
                r.close()
            except Exception:
                pass
            if code in (404, 410):
                broken.append(urlparse(href).path or href)
        except Exception:
            continue
    return broken


def check_dead_links(page, base_url: str) -> list[str]:
    """Find internal links that 404."""
    dead_links: list[str] = []
    seen: set[str] = set()
    session = _session()
    links = page.query_selector_all("a[href]")

    for link in links[:20]:
        href = link.get_attribute("href") or ""
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        if not (href.startswith("/") or base_url in href):
            continue
        full_url = urljoin(base_url, href).split("#")[0]
        if full_url in seen or full_url.rstrip("/") == base_url.rstrip("/"):
            continue
        seen.add(full_url)
        try:
            resp = session.head(full_url, timeout=3, allow_redirects=True)
            if resp.status_code == 404:
                dead_links.append(full_url)
            elif resp.status_code >= 400:
                # Some stores block HEAD — retry with GET
                resp = session.get(full_url, timeout=5, allow_redirects=True, stream=True)
                resp.close()
                if resp.status_code == 404:
                    dead_links.append(full_url)
        except Exception:
            pass

    return dead_links


def check_price_consistency(browser, collection_page, base_url: str) -> list[dict]:
    """Compare collection card prices vs PDP prices for a few products."""
    issues: list[dict] = []
    anchors = collection_page.query_selector_all("a[href*='/products/']")
    checked = 0
    seen_urls: set[str] = set()

    for anchor in anchors:
        if checked >= 3:
            break
        try:
            href = anchor.get_attribute("href") or ""
            if "/products/" not in href:
                continue
            product_url = urljoin(base_url, href).split("#")[0]
            if product_url in seen_urls:
                continue
            seen_urls.add(product_url)

            collection_price_raw = ""
            try:
                collection_price_raw = anchor.evaluate(
                    """el => {
                        const n = el.closest(
                          '.card, .product-card, .card-wrapper, li, article, .grid__item'
                        ) || el.parentElement;
                        if (!n) return '';
                        const p = n.querySelector(
                          "[class*='price']:not([class*='compare'])"
                        ) || n.querySelector("[class*='price']");
                        return p ? (p.innerText || '') : '';
                    }"""
                ) or ""
            except Exception:
                collection_price_raw = ""
            collection_price = _normalize_price(collection_price_raw)
            if not collection_price:
                continue

            product_page = browser.new_page(viewport={"width": 1440, "height": 900})
            try:
                if not _safe_goto(product_page, product_url, timeout=15000):
                    continue
                product_page.wait_for_timeout(800)
                pdp_el = product_page.query_selector(
                    "[class*='price']:not([class*='compare']):not([class*='compare-at'])"
                )
                if not pdp_el:
                    pdp_el = product_page.query_selector("[class*='price']")
                pdp_raw = (pdp_el.inner_text().strip() if pdp_el else "")
                pdp_price = _normalize_price(pdp_raw)
                if pdp_price and collection_price and pdp_price != collection_price:
                    issues.append({
                        "product_url": product_url,
                        "collection_price": collection_price_raw[:60] or collection_price,
                        "pdp_price": pdp_raw[:60] or pdp_price,
                    })
                checked += 1
            finally:
                product_page.close()
        except Exception:
            continue

    return issues


def check_policy_pages(browser, base_url: str) -> dict[str, Any]:
    findings: dict[str, Any] = {}
    policy_urls = [
        "/policies/refund-policy",
        "/policies/terms-of-service",
        "/policies/shipping-policy",
        "/policies/privacy-policy",
    ]

    for path in policy_urls:
        page = None
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            target = urljoin(base_url + "/", path.lstrip("/"))
            ok = _safe_goto(page, target, timeout=10000)
            if not ok:
                findings[path] = {"exists": False, "word_count": 0, "thin": True}
                continue
            # Soft 404 / missing policy pages often still return 200 with little content
            title = (page.title() or "").lower()
            body = ""
            try:
                body = page.inner_text("main, .page-content, .shopify-policy__container, body")
            except Exception:
                body = page.inner_text("body")
            word_count = len(body.split())
            missing = (
                word_count < 40
                or "page not found" in title
                or "404" in title
                or "couldn't find" in body.lower()[:400]
            )
            findings[path] = {
                "exists": not missing,
                "word_count": word_count,
                "thin": (not missing) and word_count < 200,
            }
        except Exception:
            findings[path] = {"exists": False, "word_count": 0, "thin": True}
        finally:
            if page is not None:
                try:
                    page.close()
                except Exception:
                    pass

    return findings


def crawl_extra_pages(browser, base_url: str, progress: ProgressCallback = None) -> dict[str, Any]:
    """Visit common Shopify pages; return reachable URLs + soft-fail info."""
    candidates = [
        base_url,
        urljoin(base_url + "/", "collections/all"),
        urljoin(base_url + "/", "cart"),
        urljoin(base_url + "/", "pages/about"),
        urljoin(base_url + "/", "pages/about-us"),
        urljoin(base_url + "/", "pages/contact"),
        urljoin(base_url + "/", "pages/contact-us"),
        urljoin(base_url + "/", "policies/refund-policy"),
        urljoin(base_url + "/", "policies/terms-of-service"),
        urljoin(base_url + "/", "policies/shipping-policy"),
    ]
    reachable: list[str] = []
    about_found = False
    contact_found = False
    collections_url = ""

    page = browser.new_page(viewport={"width": 1440, "height": 900})
    try:
        for target in candidates:
            try:
                if not _safe_goto(page, target, timeout=12000):
                    continue
                title = (page.title() or "").lower()
                if "404" in title or "not found" in title:
                    continue
                body_snip = ""
                try:
                    body_snip = page.inner_text("body")[:300].lower()
                except Exception:
                    pass
                if "couldn't find" in body_snip or "page not found" in body_snip:
                    continue
                final = page.url.split("#")[0]
                if final not in reachable:
                    reachable.append(final)
                path = urlparse(final).path.lower()
                if "/pages/about" in path:
                    about_found = True
                if "/pages/contact" in path:
                    contact_found = True
                if "/collections/all" in path or path.rstrip("/").endswith("/collections/all"):
                    collections_url = final
            except Exception:
                continue
    finally:
        page.close()

    return {
        "pages_crawled": reachable,
        "about_found": about_found,
        "contact_found": contact_found,
        "collections_url": collections_url,
    }


# ─────────────────────────────────────────────
# Phase 1 — requests (fast basics)
# ─────────────────────────────────────────────

def run_requests_audit(url: str, progress: ProgressCallback = None) -> dict[str, Any]:
    """Fast static checks: speed, meta, email, trust text, canonical, robots."""
    _emit(progress, "[1/2] Requests phase — meta, speed, trust text…")
    findings: dict[str, Any] = {
        "homepage_load_time": 999.0,
        "has_meta_title": False,
        "meta_title": "",
        "has_meta_description": False,
        "meta_description": "",
        "has_email_capture_static": False,
        "has_trust_text": False,
        "trust_text_match": "",
        "has_canonical": False,
        "canonical_href": "",
        "robots_meta": "",
        "has_robots_meta": False,
        "og_title": "",
        "og_description": "",
        "og_image": "",
        "og_type": "",
        "product_urls_hint": [],
        "status_code": 0,
        "requests_error": "",
    }

    session = _session()
    t0 = time.time()
    try:
        resp = session.get(url, timeout=20, allow_redirects=True)
        findings["homepage_load_time"] = round(time.time() - t0, 2)
        findings["status_code"] = resp.status_code
        html = resp.text
    except Exception as exc:
        findings["requests_error"] = str(exc)
        findings["homepage_load_time"] = round(time.time() - t0, 2)
        _emit(progress, f"      Requests error: {exc}")
        return findings

    soup = BeautifulSoup(html, "lxml")

    title = soup.find("title")
    title_text = (title.get_text(strip=True) if title else "") or ""
    findings["has_meta_title"] = bool(title_text)
    findings["meta_title"] = title_text[:120]

    desc = soup.find("meta", attrs={"name": re.compile(r"^description$", re.I)})
    if not desc:
        desc = soup.find("meta", attrs={"property": re.compile(r"og:description", re.I)})
    desc_text = (desc.get("content") or "").strip() if desc else ""
    findings["has_meta_description"] = bool(desc_text)
    findings["meta_description"] = desc_text[:160]

    if soup.find("input", attrs={"type": "email"}):
        findings["has_email_capture_static"] = True
    else:
        low = html.lower()
        for kw in ("klaviyo", "mailchimp", "omnisend", "newsletter"):
            if kw in low:
                findings["has_email_capture_static"] = True
                break

    body_text = soup.get_text(" ", strip=True).lower()
    for kw in TRUST_KEYWORDS:
        if kw in body_text:
            findings["has_trust_text"] = True
            findings["trust_text_match"] = kw
            break

    canonical = soup.find("link", rel=lambda v: v and "canonical" in str(v).lower())
    if canonical and canonical.get("href"):
        findings["has_canonical"] = True
        findings["canonical_href"] = canonical["href"]

    robots = soup.find("meta", attrs={"name": re.compile(r"^robots$", re.I)})
    if robots and robots.get("content"):
        findings["has_robots_meta"] = True
        findings["robots_meta"] = robots["content"]

    def _og(prop: str) -> str:
        tag = soup.find("meta", attrs={"property": re.compile(rf"^{re.escape(prop)}$", re.I)})
        return (tag.get("content") or "").strip() if tag else ""

    findings["og_title"] = _og("og:title")
    findings["og_description"] = _og("og:description")
    findings["og_image"] = _og("og:image")
    findings["og_type"] = _og("og:type")

    # Hint product URLs for Playwright
    product_urls: list[str] = []
    for a in soup.find_all("a", href=True):
        href = urljoin(url, a["href"]).split("#")[0]
        if "/products/" in urlparse(href).path and href not in product_urls:
            product_urls.append(href)
        if len(product_urls) >= 8:
            break
    findings["product_urls_hint"] = product_urls

    _emit(
        progress,
        f"      Load {findings['homepage_load_time']}s · "
        f"title={'yes' if findings['has_meta_title'] else 'no'} · "
        f"desc={'yes' if findings['has_meta_description'] else 'no'} · "
        f"{len(product_urls)} product link(s)",
    )
    return findings


# ─────────────────────────────────────────────
# Phase 2 — Playwright (visual / behavioral)
# ─────────────────────────────────────────────

def run_playwright_audit(
    url: str,
    screenshot_dir: str,
    progress: ProgressCallback = None,
    product_url_hint: str | None = None,
) -> dict[str, Any]:
    findings: dict[str, Any] = {
        "has_h1": False,
        "h1_text": "",
        "h1_has_content": False,
        "hero_cta_count": 0,
        "nav_links_count": 0,
        "has_visible_nav": False,
        "nav_hamburger_only": False,
        "has_announcement_bar": False,
        "trust_badge_count": 0,
        "email_capture_count": 0,
        "has_email_capture": False,
        "has_carousel": False,
        "carousel_slide_count": 0,
        "product_url": None,
        "atc_y_position": 9999,
        "atc_above_fold": False,
        "product_image_count": 0,
        "price_visible": False,
        "price_text": "",
        "product_has_reviews": False,
        "has_urgency": False,
        "has_cross_sell": False,
        "has_volume_pricing": False,
        "has_sticky_atc": False,
        "mobile_has_hamburger": False,
        "mobile_atc_above_fold": False,
        "mobile_atc_tap_target_ok": False,
        "cart_has_checkout_btn": False,
        "cart_has_trust": False,
        "cart_has_upsell": False,
        "cart_flow_error": "",
        "dead_links": [],
        "policy_pages": {},
        "price_mismatches": [],
        "about_found": False,
        "contact_found": False,
        "extra_pages_crawled": [],
        "screenshots": {},
        # Deep SEO (merged from former lead-engine auditor)
        "seo_h1_count": 0,
        "seo_h1_is_logo": False,
        "seo_total_images": 0,
        "seo_missing_alt": 0,
        "seo_no_lazy": 0,
        "seo_schema_count": 0,
        "seo_schema_types": [],
        "seo_has_org_schema": False,
        "seo_og": {},
        "seo_og_title_duplicates": False,
        "seo_robots_noindex": False,
        "seo_broken_get_links": [],
        "seo_deep_error": "",
    }

    homepage_screenshot = ""
    product_screenshot = ""
    mobile_screenshot = ""
    cart_screenshot = ""
    product_url: str | None = product_url_hint

    _emit(progress, "Crawling homepage...")

    with sync_playwright() as p:
        from sentivo_extractor.core.http_client import playwright_proxy

        _launch: dict = {"headless": True}
        _proxy = playwright_proxy()
        if _proxy:
            _launch["proxy"] = _proxy
        browser = p.chromium.launch(**_launch)

        # ── DESKTOP VIEWPORT ──
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.set_extra_http_headers({"Accept-Language": "en-US,en;q=0.9"})
        try:
            page.goto(url, wait_until="networkidle", timeout=30000)
        except Exception:
            page.goto(url, wait_until="domcontentloaded", timeout=30000)

        homepage_screenshot = take_screenshot(page, "homepage", screenshot_dir)

        h1 = page.query_selector("h1")
        findings["has_h1"] = bool(h1)
        findings["h1_text"] = h1.inner_text().strip() if h1 else ""
        findings["h1_has_content"] = bool(findings["h1_text"])

        # Deep SEO / technical checks on homepage (always — single Store Auditor)
        _emit(progress, "Running homepage deep SEO checks...")
        deep = collect_homepage_deep_seo(page)
        if deep.get("error"):
            findings["seo_deep_error"] = str(deep["error"])
            _emit(progress, f"      Deep SEO evaluate warning: {deep['error']}")
        else:
            h1_count = int(deep.get("h1Count") or 0)
            h1_info = deep.get("h1Info") or []
            findings["seo_h1_count"] = h1_count
            if h1_count == 1 and h1_info:
                h0 = h1_info[0] if isinstance(h1_info[0], dict) else {}
                findings["seo_h1_is_logo"] = bool(h0.get("hasSvg") or h0.get("empty"))
                if h0.get("text") and not findings["h1_text"]:
                    findings["h1_text"] = str(h0.get("text") or "")[:200]
                    findings["h1_has_content"] = True
                    findings["has_h1"] = True
            elif h1_count == 0:
                findings["has_h1"] = False
                findings["h1_has_content"] = False

            findings["seo_total_images"] = int(deep.get("totalImages") or 0)
            findings["seo_missing_alt"] = int(deep.get("missingAlt") or 0)
            findings["seo_no_lazy"] = int(deep.get("noLazy") or 0)
            findings["seo_schema_count"] = int(deep.get("schemaCount") or 0)
            schema_types = [str(t) for t in (deep.get("schemaTypes") or [])]
            findings["seo_schema_types"] = schema_types
            normalised = " ".join(t.split("/")[-1].strip().lower() for t in schema_types)
            findings["seo_has_org_schema"] = (
                "organization" in normalised or "localbusiness" in normalised
            )

            og = deep.get("og") or {}
            findings["seo_og"] = {
                "title": (og.get("title") or "").strip(),
                "description": (og.get("description") or "").strip(),
                "image": (og.get("image") or "").strip(),
                "type": (og.get("type") or "").strip(),
            }
            og_title = findings["seo_og"]["title"]
            page_title = (deep.get("pageTitle") or "").strip()
            findings["seo_og_title_duplicates"] = bool(
                og_title and page_title and og_title == page_title
            )

            robots = deep.get("robotsContent")
            findings["seo_robots_noindex"] = bool(
                robots is not None and "noindex" in str(robots).lower()
            )
            if robots is not None and not findings.get("robots_meta"):
                findings["has_robots_meta"] = True
                findings["robots_meta"] = str(robots)

            try:
                broken_get = check_broken_internal_links_get(
                    _session(), list(deep.get("internalLinks") or []), url, limit=15
                )
                findings["seo_broken_get_links"] = broken_get
                # Merge into dead_links later after HEAD scan
                if broken_get:
                    _emit(
                        progress,
                        f"      Deep SEO broken links (GET): {len(broken_get)}",
                    )
            except Exception as exc:
                _emit(progress, f"      Deep SEO broken-link scan failed: {exc}")

            _emit(
                progress,
                f"      SEO: H1={h1_count} · alt missing="
                f"{findings['seo_missing_alt']}/{findings['seo_total_images']} · "
                f"schema={findings['seo_schema_count']} · "
                f"noindex={'yes' if findings['seo_robots_noindex'] else 'no'}",
            )

        hero_btns = page.query_selector_all(
            "a.button, button, .btn, [class*='hero'] a, [class*='banner'] a"
        )
        findings["hero_cta_count"] = len(hero_btns)

        # Navigation depth — prefer visible nav links
        nav_links = page.query_selector_all("nav a, header nav a, header a")
        visible_nav = []
        for link in nav_links:
            try:
                if link.is_visible():
                    visible_nav.append(link)
            except Exception:
                continue
        nav_count = len(visible_nav) if visible_nav else len(nav_links)
        findings["nav_links_count"] = nav_count
        findings["has_visible_nav"] = nav_count > 3
        findings["nav_hamburger_only"] = nav_count < 3

        announcement = page.query_selector(
            ".announcement-bar, [class*='announcement'], [class*='promo-bar']"
        )
        findings["has_announcement_bar"] = bool(announcement)

        trust_elements = []
        for sel in (
            "[class*='trust']",
            "[class*='badge']",
            "[class*='review']",
            "[class*='rating']",
            ".trustpilot",
        ):
            trust_elements.extend(page.query_selector_all(sel))
        findings["trust_badge_count"] = len(trust_elements)

        email_inputs = page.query_selector_all("input[type='email']")
        findings["email_capture_count"] = len(email_inputs)
        findings["has_email_capture"] = len(email_inputs) > 0

        carousel = page.query_selector(
            "[class*='carousel'], [class*='slider'], .slick-slider, .swiper"
        )
        findings["has_carousel"] = bool(carousel)
        if carousel:
            slides = page.query_selector_all(
                "[class*='slide'], .slick-slide, .swiper-slide"
            )
            findings["carousel_slide_count"] = len(slides)

        # Dead links from homepage (HEAD) + merge GET deep-SEO breaks
        _emit(progress, "Validating internal links...")
        dead = list(check_dead_links(page, url) or [])
        for path in findings.get("seo_broken_get_links") or []:
            if path and path not in dead:
                dead.append(path)
        findings["dead_links"] = dead

        # Multi-page crawl (about/contact/collections/cart/policies soft-check)
        crawl_info = crawl_extra_pages(browser, url, progress)
        findings["extra_pages_crawled"] = crawl_info.get("pages_crawled") or []
        findings["about_found"] = bool(crawl_info.get("about_found"))
        findings["contact_found"] = bool(crawl_info.get("contact_found"))

        # Find product link
        _emit(progress, "Checking product pages...")

        if not product_url:
            product_link = page.query_selector("a[href*='/products/']")
            if product_link:
                href = product_link.get_attribute("href") or ""
                product_url = urljoin(url, href) if href else None

        findings["product_url"] = product_url

        # Price consistency via /collections/all when available
        collections_url = crawl_info.get("collections_url") or urljoin(
            url + "/", "collections/all"
        )
        try:
            if _safe_goto(page, collections_url, timeout=15000):
                take_screenshot(page, "collections", screenshot_dir)
                findings["price_mismatches"] = check_price_consistency(
                    browser, page, url
                )
        except Exception:
            findings["price_mismatches"] = []

        # ── PRODUCT PAGE ──
        if product_url:
            _emit(progress, f"      Auditing product: {product_url}")
            try:
                page.goto(product_url, wait_until="networkidle", timeout=30000)
            except Exception:
                page.goto(product_url, wait_until="domcontentloaded", timeout=30000)
            page.evaluate("window.scrollTo(0, 0)")
            page.wait_for_timeout(3000)
            try:
                page.wait_for_selector("img[src*='cdn.shopify']", timeout=5000)
            except Exception:
                pass
            product_screenshot = take_screenshot(page, "product", screenshot_dir)

            atc = page.query_selector(
                "button[name='add'], [class*='add-to-cart'], button[class*='atc'], "
                "form[action*='/cart/add'] button, .product-form__submit"
            )
            if not atc:
                for el in page.query_selector_all("button, a, input[type='submit']"):
                    try:
                        if not el.is_visible():
                            continue
                        text = (el.inner_text() or el.get_attribute("value") or "").strip()
                        if re.search(r"add to cart|buy now|add to bag", text, re.I):
                            atc = el
                            break
                    except Exception:
                        continue

            if atc:
                box = atc.bounding_box()
                findings["atc_y_position"] = box["y"] if box else 9999
                findings["atc_above_fold"] = bool(box and box["y"] < 800)
            else:
                findings["atc_above_fold"] = False
                findings["atc_y_position"] = 9999

            # Unique images from this product's gallery only (handle-scoped)
            findings["product_image_count"] = count_product_gallery_images(
                page, product_url=product_url
            )
            analysis = getattr(count_product_gallery_images, "last_analysis", None) or {}
            if analysis:
                _emit(
                    progress,
                    "      Gallery image sources: "
                    f"{analysis.get('source_summary', 'none')} "
                    f"(unique={analysis.get('count', 0)}, handle={analysis.get('handle')}, "
                    f"excluded_videos={analysis.get('excluded_video_count', 0)}, "
                    f"excluded_posters={analysis.get('excluded_video_poster_count', 0)})",
                )
                findings["product_image_keys_sample"] = (
                    analysis.get("accepted_unique_images") or analysis.get("keys") or []
                )[:20]
                findings["product_image_sources"] = dict(
                    analysis.get("source_counts")
                    or {
                        k: len(v) for k, v in (analysis.get("by_source") or {}).items()
                    }
                )
                findings["product_image_excluded_videos_sample"] = (
                    analysis.get("excluded_videos") or []
                )[:10]
                findings["product_image_excluded_video_posters_sample"] = (
                    analysis.get("excluded_video_posters") or []
                )[:10]
                findings["product_image_excluded_video_count"] = int(
                    analysis.get("excluded_video_count") or 0
                )
                findings["product_image_excluded_video_poster_count"] = int(
                    analysis.get("excluded_video_poster_count") or 0
                )

            price = page.query_selector(
                "[class*='price']:not([class*='compare']):not([class*='compare-at'])"
            )
            findings["price_visible"] = bool(price)
            findings["price_text"] = (price.inner_text().strip() if price else "")[:80]

            review_selectors = [
                ".stamped-badge",
                ".yotpo",
                ".judge-me-widget",
                "[class*='review-count']",
                "[class*='rating-count']",
                "span[class*='reviews']",
                ".spr-badge",
                "[data-rating]",
            ]
            review_found = False
            for sel in review_selectors:
                if page.query_selector(sel):
                    review_found = True
                    break
            review_count_el = page.query_selector(
                "[class*='review-count'], .stamped-badge-caption"
            )
            if review_count_el:
                count_text = review_count_el.inner_text()
                if "0" in count_text and len(count_text) < 5:
                    review_found = False
            findings["product_has_reviews"] = review_found

            page_text = page.inner_text("body").lower()
            findings["has_urgency"] = any(kw in page_text for kw in URGENCY_KEYWORDS)

            related = page.query_selector(
                "[class*='related'], [class*='upsell'], [class*='cross-sell'], "
                "[class*='recommended'], [class*='complementary']"
            )
            findings["has_cross_sell"] = bool(related)

            volume = page.query_selector(
                "[class*='volume'], [class*='tier'], [class*='bulk']"
            )
            findings["has_volume_pricing"] = bool(volume)

            sticky = page.query_selector(
                "[class*='sticky'][class*='cart'], [class*='sticky'][class*='atc'], "
                "[class*='sticky-add']"
            )
            findings["has_sticky_atc"] = bool(sticky)
        else:
            _emit(progress, "      No /products/ link found — skipping product checks")

        # ── MOBILE VIEWPORT ──
        _emit(progress, "Checking mobile experience...")
        mobile_page = browser.new_page(viewport={"width": 390, "height": 844})
        try:
            mobile_page.goto(url, wait_until="networkidle", timeout=30000)
        except Exception:
            mobile_page.goto(url, wait_until="domcontentloaded", timeout=30000)
        mobile_screenshot = take_screenshot(mobile_page, "mobile", screenshot_dir)

        hamburger = mobile_page.query_selector(
            "[class*='hamburger'], [class*='menu-toggle'], [class*='nav-toggle'], "
            "button[aria-label*='menu' i], summary.header__icon--menu"
        )
        findings["mobile_has_hamburger"] = bool(hamburger)

        if product_url:
            try:
                mobile_page.goto(product_url, wait_until="networkidle", timeout=30000)
            except Exception:
                mobile_page.goto(product_url, wait_until="domcontentloaded", timeout=30000)
            mobile_page.evaluate("window.scrollTo(0, 0)")
            mobile_page.wait_for_timeout(500)
            mobile_atc = mobile_page.query_selector(
                "button[name='add'], [class*='add-to-cart'], .product-form__submit"
            )
            if not mobile_atc:
                for el in mobile_page.query_selector_all("button"):
                    try:
                        text = (el.inner_text() or "").strip()
                        if re.search(r"add to cart|buy now", text, re.I):
                            mobile_atc = el
                            break
                    except Exception:
                        continue
            if mobile_atc:
                mobile_box = mobile_atc.bounding_box()
                findings["mobile_atc_above_fold"] = bool(
                    mobile_box and mobile_box["y"] < 844
                )
                if mobile_box:
                    findings["mobile_atc_tap_target_ok"] = (
                        mobile_box["width"] >= 44 and mobile_box["height"] >= 44
                    )

        # ── CART FLOW ──
        _emit(progress, "Testing cart flow...")
        if product_url:
            cart_page = browser.new_page(viewport={"width": 1440, "height": 900})
            try:
                cart_page.goto(product_url, wait_until="networkidle", timeout=30000)
            except Exception:
                cart_page.goto(product_url, wait_until="domcontentloaded", timeout=30000)

            atc_btn = cart_page.query_selector(
                "button[name='add'], [class*='add-to-cart'], .product-form__submit"
            )
            if not atc_btn:
                for el in cart_page.query_selector_all("button"):
                    try:
                        text = (el.inner_text() or "").strip()
                        if re.search(r"add to cart|buy now", text, re.I):
                            atc_btn = el
                            break
                    except Exception:
                        continue

            if atc_btn:
                try:
                    atc_btn.click(timeout=5000)
                    cart_page.wait_for_timeout(2000)

                    cart_drawer = cart_page.query_selector(
                        "[class*='cart-drawer'], [class*='drawer'][class*='cart'], "
                        "#CartDrawer, .cart-notification"
                    )
                    if not cart_drawer:
                        cart_page.goto(
                            urljoin(url, "/cart"),
                            wait_until="networkidle",
                            timeout=30000,
                        )

                    cart_screenshot = take_screenshot(cart_page, "cart", screenshot_dir)

                    checkout_btn = cart_page.query_selector(
                        "[name='checkout'], button[class*='checkout'], "
                        "a[href*='/checkout'], button:has-text('Checkout')"
                    )
                    findings["cart_has_checkout_btn"] = bool(checkout_btn)

                    cart_trust = cart_page.query_selector(
                        "[class*='trust'], [class*='secure'], [class*='guarantee']"
                    )
                    findings["cart_has_trust"] = bool(cart_trust)

                    cart_upsell = cart_page.query_selector(
                        "[class*='upsell'], [class*='recommend'], [class*='cross']"
                    )
                    findings["cart_has_upsell"] = bool(cart_upsell)
                except Exception as e:
                    findings["cart_flow_error"] = str(e)
                    _emit(progress, f"      Cart flow error: {e}")
            else:
                findings["cart_flow_error"] = "ATC button not found for cart flow"
                _emit(progress, "      Cart flow skipped — ATC not found")

        # Policy pages
        _emit(progress, "Checking policy pages...")
        findings["policy_pages"] = check_policy_pages(browser, url)

        browser.close()

    findings["screenshots"] = {
        "homepage": homepage_screenshot or None,
        "product": product_screenshot or None,
        "mobile": mobile_screenshot or None,
        "cart": cart_screenshot or None,
    }
    return findings


# ─────────────────────────────────────────────
# Scoring
# ─────────────────────────────────────────────

def calculate_scores(findings: dict) -> dict:
    scores_named: dict[str, float] = {}

    # Product Page (30%)
    pp = 10.0
    if not findings.get("atc_above_fold"):
        pp -= 3
    if not findings.get("product_has_reviews"):
        pp -= 2
    if findings.get("product_image_count", 0) < 3:
        pp -= 1.5
    if not findings.get("has_urgency"):
        pp -= 1
    if not findings.get("has_cross_sell"):
        pp -= 1
    if not findings.get("has_sticky_atc"):
        pp -= 0.5
    if not findings.get("price_visible"):
        pp -= 1
    scores_named["Product Page"] = max(0.0, round(pp, 1))

    # Cart (25%)
    cart = 10.0
    if not findings.get("cart_has_checkout_btn"):
        cart -= 4
    if not findings.get("cart_has_trust"):
        cart -= 3
    if not findings.get("cart_has_upsell"):
        cart -= 2
    if findings.get("cart_flow_error"):
        cart -= 1
    scores_named["Cart & Checkout"] = max(0.0, round(cart, 1))

    # Mobile (20%)
    mob = 10.0
    if not findings.get("mobile_atc_above_fold"):
        mob -= 3
    if not findings.get("mobile_atc_tap_target_ok"):
        mob -= 2
    if not findings.get("mobile_has_hamburger"):
        mob -= 1
    scores_named["Mobile"] = max(0.0, round(mob, 1))

    # Speed (15%) — even sub-1s loads get a small penalty above 0.8s
    spd = 10.0
    load = findings.get("homepage_load_time", 999)
    if load > 3:
        spd -= 5
    elif load > 2:
        spd -= 3
    elif load > 1.5:
        spd -= 2
    elif load > 1:
        spd -= 1
    elif load > 0.5:
        spd -= 0.5
    # Carousel penalty
    if findings.get("has_carousel"):
        spd -= 2
    if findings.get("carousel_slide_count", 0) > 2:
        spd -= 1
    scores_named["Speed"] = max(0.0, round(spd, 1))

    # Marketing (10%)
    mkt = 10.0
    if not findings.get("has_email_capture"):
        mkt -= 3
    if findings.get("trust_badge_count", 0) < 2:
        mkt -= 2
    if not findings.get("has_announcement_bar"):
        mkt -= 1
    if not findings.get("has_h1") or not findings.get("h1_has_content"):
        mkt -= 2
    if not findings.get("has_visible_nav") or findings.get("nav_hamburger_only"):
        mkt -= 1  # hamburger only = penalty
    if findings.get("has_carousel"):
        mkt -= 1  # carousel = CRO risk
    if findings.get("dead_links"):
        mkt -= min(2.0, 0.5 * len(findings.get("dead_links") or []))
    policies = findings.get("policy_pages") or {}
    missing_policies = sum(1 for v in policies.values() if not v.get("exists"))
    thin_policies = sum(1 for v in policies.values() if v.get("exists") and v.get("thin"))
    if missing_policies:
        mkt -= min(2.0, 0.5 * missing_policies)
    if thin_policies:
        mkt -= min(1.0, 0.25 * thin_policies)
    if findings.get("price_mismatches"):
        mkt -= min(2.0, len(findings.get("price_mismatches") or []))
    scores_named["Marketing"] = max(0.0, round(mkt, 1))

    overall = (
        scores_named["Product Page"] * 0.30
        + scores_named["Cart & Checkout"] * 0.25
        + scores_named["Mobile"] * 0.20
        + scores_named["Speed"] * 0.15
        + scores_named["Marketing"] * 0.10
    )

    categories = {
        SCORE_LABEL_TO_KEY[k]: v for k, v in scores_named.items() if k in SCORE_LABEL_TO_KEY
    }
    return {
        "categories": categories,
        "overall": round(overall, 1),
        "labels": scores_named,
    }


# ─────────────────────────────────────────────
# Map raw findings → report findings list
# ─────────────────────────────────────────────

def build_report_findings(raw: dict, base_url: str) -> list[dict]:
    findings: list[dict] = []
    product_url = raw.get("product_url") or base_url
    shots = raw.get("screenshots") or {}
    product_shot = shots.get("product") or ""
    cart_shot = shots.get("cart") or ""
    mobile_shot = shots.get("mobile") or ""
    home_shot = shots.get("homepage") or ""

    # 1 ATC above fold
    findings.append(_finding(
        1, "ATC Button Above Fold", "HIGH", "product_page",
        bool(raw.get("atc_above_fold")),
        "ATC button visible above the fold"
        if raw.get("atc_above_fold")
        else "Add to Cart button is below the fold or missing",
        f"ATC y-position: {raw.get('atc_y_position', 'n/a')}px (threshold 800px)",
        "Shoppers who don't scroll miss the buy button",
        "Move ATC above the fold or add a sticky ATC bar",
        [product_url],
        product_shot,
    ))

    # 2 Reviews
    findings.append(_finding(
        2, "Reviews Present", "HIGH", "product_page",
        bool(raw.get("product_has_reviews")),
        "Reviews / ratings present" if raw.get("product_has_reviews")
        else "No reviews or star ratings on product page",
        "Review/rating widget detected" if raw.get("product_has_reviews")
        else "No review widgets (.judge-me, .yotpo, stamped, etc.) found",
        "93% of buyers read reviews before purchasing",
        "Install Judge.me / Okendo / Loox and display stars on product pages",
        [product_url],
        product_shot,
    ))

    # 3 Trust badges
    trust_ok = raw.get("trust_badge_count", 0) >= 1 or raw.get("has_trust_text")
    findings.append(_finding(
        3, "Trust Badges", "HIGH", "product_page",
        bool(trust_ok),
        "Trust signals present" if trust_ok else "No trust badges detected",
        f"Trust elements: {raw.get('trust_badge_count', 0)}; "
        f"text match: {raw.get('trust_text_match') or 'none'}",
        "Customers hesitate without trust indicators",
        "Add trust strip: Secure Checkout, Money-Back Guarantee, Free Returns",
        [base_url, product_url],
        home_shot,
    ))

    # 4 Price
    findings.append(_finding(
        4, "Price Visibility", "HIGH", "product_page",
        bool(raw.get("price_visible")),
        "Price clearly visible" if raw.get("price_visible")
        else "No clear price element found on product page",
        raw.get("price_text") or "No price element detected",
        "Hidden or unclear pricing kills conversion",
        "Ensure .price shows currency and amount above the fold",
        [product_url],
        product_shot,
    ))

    # 5 Cart checkout
    cart_ok = bool(raw.get("cart_has_checkout_btn")) and not raw.get("cart_flow_error")
    findings.append(_finding(
        5, "Cart Checkout Working", "HIGH", "cart_checkout",
        cart_ok,
        "Checkout reachable after ATC" if cart_ok
        else "Cart/checkout flow broken or incomplete",
        raw.get("cart_flow_error")
        or (
            "Checkout button visible after ATC"
            if raw.get("cart_has_checkout_btn")
            else "Checkout button not found after ATC"
        ),
        "Broken checkout = zero revenue",
        "Fix ATC → cart drawer/page and ensure Checkout button is visible",
        [product_url],
        cart_shot,
    ))

    # 5b Cart trust / upsell (MEDIUM)
    findings.append(_finding(
        51, "Cart Trust Signals", "MEDIUM", "cart_checkout",
        bool(raw.get("cart_has_trust")),
        "Trust signals in cart" if raw.get("cart_has_trust")
        else "No trust signals in cart",
        "Secure/guarantee/trust element in cart UI"
        if raw.get("cart_has_trust") else "None found",
        "Cart is high-anxiety — reinforce trust before checkout",
        "Add secure checkout / guarantee copy near Checkout",
        [product_url],
        cart_shot,
    ))
    findings.append(_finding(
        52, "Cart Upsell", "MEDIUM", "cart_checkout",
        bool(raw.get("cart_has_upsell")),
        "Cart upsell present" if raw.get("cart_has_upsell")
        else "No upsell in cart",
        "Upsell/recommend block found" if raw.get("cart_has_upsell") else "None found",
        "Missing cart upsells reduce AOV",
        "Add cart drawer recommendations or FBT",
        [product_url],
        cart_shot,
    ))

    # 6 Mobile ATC tap (distinct from above-fold — do not conflate)
    mobile_tap_ok = bool(raw.get("mobile_atc_tap_target_ok"))
    findings.append(_finding(
        6, "Mobile ATC Tap Target", "HIGH", "mobile",
        mobile_tap_ok,
        "Mobile ATC tap target OK" if mobile_tap_ok
        else "Mobile ATC tap target too small or missing",
        f"tap target ≥44px: {raw.get('mobile_atc_tap_target_ok')}",
        "Small tap targets cause mis-taps and abandoned carts on mobile",
        "Set min-height/min-width of ATC to at least 48px on mobile",
        [product_url],
        mobile_shot,
    ))

    # 6b Mobile ATC fold (distinct from tap-target size)
    findings.append(_finding(
        61, "Mobile ATC Above Fold", "HIGH", "mobile",
        bool(raw.get("mobile_atc_above_fold")),
        "Mobile ATC above fold" if raw.get("mobile_atc_above_fold")
        else "Mobile Add to Cart Below the Fold",
        f"mobile_atc_above_fold={raw.get('mobile_atc_above_fold')}",
        "Mobile shoppers expect buy CTA without scrolling",
        "Keep ATC above the fold on mobile or use a sticky mobile ATC — "
        "this is a positioning issue, not a tap-target size fix",
        [product_url],
        mobile_shot,
    ))

    # 7 Speed
    load = raw.get("homepage_load_time", 999)
    if load < 3:
        speed_ok, speed_st = True, "pass"
        speed_issue = "Page speed healthy"
    elif load <= 5:
        speed_ok, speed_st = False, "warning"
        speed_issue = "Page load time slow (3–5s)"
    else:
        speed_ok, speed_st = False, "fail"
        speed_issue = "Page load time critical (>5s)"
    findings.append(_finding(
        7, "Page Speed", "HIGH", "speed",
        speed_ok,
        speed_issue,
        f"Homepage response {load}s"
        + ("; carousel detected" if raw.get("has_carousel") else ""),
        "53% of mobile users abandon pages taking over 3s",
        "Remove unused apps, compress images, defer non-critical JS",
        [base_url],
        home_shot,
        status=speed_st,
    ))

    # 8 Email
    email_ok = bool(raw.get("has_email_capture") or raw.get("has_email_capture_static"))
    findings.append(_finding(
        8, "Email Capture", "MEDIUM", "marketing",
        email_ok,
        "Email capture present" if email_ok else "No email capture detected",
        f"Playwright inputs: {raw.get('email_capture_count', 0)}; "
        f"static: {raw.get('has_email_capture_static')}",
        "Without capture you lose most non-buyers forever",
        "Add Klaviyo/Omnisend popup with a first-order incentive",
        [base_url],
        home_shot,
    ))

    # 9 Urgency
    findings.append(_finding(
        9, "Urgency Signals", "MEDIUM", "marketing",
        bool(raw.get("has_urgency")),
        "Urgency signals found" if raw.get("has_urgency")
        else "No urgency signals on product page",
        "low-stock / limited / selling-fast messaging"
        if raw.get("has_urgency") else "None found",
        "Without urgency, shoppers delay and often don't return",
        "Show low-stock using inventory_quantity or a promo countdown",
        [product_url],
        product_shot,
    ))

    # 10 Cross-sell
    findings.append(_finding(
        10, "Upsell / Cross-sell", "MEDIUM", "marketing",
        bool(raw.get("has_cross_sell")),
        "Upsell/cross-sell section found" if raw.get("has_cross_sell")
        else "No upsell or cross-sell section on product page",
        "Related/upsell block detected" if raw.get("has_cross_sell") else "None found",
        "Missing upsells reduce average order value",
        "Add Related Products or Frequently Bought Together below description",
        [product_url],
        product_shot,
    ))

    # 12 Images
    img_n = raw.get("product_image_count", 0)
    img_ok = img_n >= 3
    findings.append(_finding(
        12, "Image Count", "MEDIUM", "product_page",
        img_ok,
        f"Product gallery has {img_n} image(s)"
        + (" (3+)" if img_ok else " — below recommended 3"),
        f"{img_n} product image(s) detected",
        "Thin galleries reduce confidence and conversion",
        "Add at least 3 lifestyle/detail images per product",
        [product_url],
        product_shot,
        status="pass" if img_ok else ("warning" if img_n == 2 else "fail"),
    ))

    # 14 Hero / H1
    hero_ok = bool(raw.get("h1_has_content")) and raw.get("hero_cta_count", 0) > 0
    findings.append(_finding(
        14, "Homepage Hero CTA", "LOW", "marketing",
        hero_ok,
        "Homepage has H1 + CTA elements" if hero_ok
        else "Homepage missing clear H1 or hero CTA",
        f"H1={'yes' if raw.get('h1_has_content') else 'no'} "
        f"('{raw.get('h1_text', '')[:40]}'); "
        f"CTA-like elements: {raw.get('hero_cta_count', 0)}",
        "Weak hero CTAs increase bounce",
        "Add a clear H1 and primary Shop Now button in the hero",
        [base_url],
        home_shot,
    ))

    # Announcement bar
    findings.append(_finding(
        16, "Announcement Bar", "LOW", "marketing",
        bool(raw.get("has_announcement_bar")),
        "Announcement / promo bar present" if raw.get("has_announcement_bar")
        else "No announcement bar detected",
        "Promo/announcement bar element found"
        if raw.get("has_announcement_bar") else "None found",
        "Announcement bars drive promos and free-shipping thresholds",
        "Add a slim announcement bar with offer or shipping message",
        [base_url],
        home_shot,
    ))

    # Sticky ATC
    findings.append(_finding(
        17, "Sticky ATC", "LOW", "product_page",
        bool(raw.get("has_sticky_atc")),
        "Sticky ATC present" if raw.get("has_sticky_atc")
        else "No sticky ATC bar",
        "Sticky cart/ATC element found" if raw.get("has_sticky_atc") else "None found",
        "Sticky ATC recovers scrollers who miss the primary button",
        "Add a sticky add-to-cart bar on product pages",
        [product_url],
        product_shot,
    ))

    # Meta title / description (requests)
    findings.append(_finding(
        100, "Meta Title", "MEDIUM", "marketing",
        bool(raw.get("has_meta_title")),
        "Meta title present" if raw.get("has_meta_title") else "Homepage missing <title>",
        raw.get("meta_title") or "No title element",
        "Hurts SEO & CTR",
        "Add a unique title tag under 60 characters",
        [base_url],
    ))
    findings.append(_finding(
        101, "Meta Description", "MEDIUM", "marketing",
        bool(raw.get("has_meta_description")),
        "Meta description present" if raw.get("has_meta_description")
        else "Homepage missing meta description",
        raw.get("meta_description") or "No meta description",
        "Weak SERP snippets reduce click-through",
        "Add a compelling meta description under 155 characters",
        [base_url],
    ))
    findings.append(_finding(
        102, "Canonical Tag", "LOW", "marketing",
        bool(raw.get("has_canonical")),
        "Canonical tag present" if raw.get("has_canonical")
        else "No canonical tag on homepage",
        raw.get("canonical_href") or "None found",
        "Canonical tags prevent duplicate-content issues",
        "Add <link rel='canonical'> pointing to the preferred URL",
        [base_url],
    ))

    # Dead links
    dead = raw.get("dead_links") or []
    findings.append(_finding(
        200, "Dead Internal Links", "HIGH", "marketing",
        len(dead) == 0,
        "No dead internal links found" if not dead
        else f"{len(dead)} internal link(s) return 404",
        "; ".join(dead[:5]) if dead else "First 20 homepage links OK",
        "Broken links erode trust and waste crawl budget",
        "Fix or remove 404 links from header, footer, and homepage",
        dead[:5] or [base_url],
        home_shot,
        status="pass" if not dead else "fail",
    ))

    # Navigation depth
    nav_count = raw.get("nav_links_count", 0)
    hamburger_only = bool(raw.get("nav_hamburger_only"))
    findings.append(_finding(
        201, "Navigation Depth", "MEDIUM", "marketing",
        not hamburger_only,
        "Visible top-level navigation present" if not hamburger_only
        else "Navigation appears hamburger-only / very sparse",
        f"Visible nav links: {nav_count}; hamburger_only={hamburger_only}",
        "Sparse nav makes discovery harder and increases bounce",
        "Expose key collections/pages in a desktop header menu",
        [base_url],
        home_shot,
        status="pass" if not hamburger_only else "warning",
    ))

    # Policy pages
    policies = raw.get("policy_pages") or {}
    missing = [p for p, info in policies.items() if not info.get("exists")]
    thin = [
        f"{p} ({info.get('word_count', 0)} words)"
        for p, info in policies.items()
        if info.get("exists") and info.get("thin")
    ]
    policy_ok = not missing and not thin
    policy_evidence_parts = []
    for p, info in policies.items():
        if not info.get("exists"):
            policy_evidence_parts.append(f"{p}: missing")
        elif info.get("thin"):
            policy_evidence_parts.append(f"{p}: thin ({info.get('word_count')} words)")
        else:
            policy_evidence_parts.append(f"{p}: ok ({info.get('word_count')} words)")
    findings.append(_finding(
        202, "Policy Pages", "HIGH" if missing else "MEDIUM", "marketing",
        policy_ok,
        "Policy pages present with adequate content" if policy_ok
        else (
            f"Missing policies: {', '.join(missing)}"
            if missing
            else f"Thin policy content: {', '.join(thin)}"
        ),
        "; ".join(policy_evidence_parts) if policy_evidence_parts else "No policy scan data",
        "Missing/thin policies reduce trust and can cause checkout drop-off",
        "Publish refund, shipping, terms, and privacy policies with clear copy (200+ words)",
        [urljoin(base_url + "/", p.lstrip("/")) for p in (missing or list(policies.keys())[:4])],
        home_shot,
        status="pass" if policy_ok else ("fail" if missing else "warning"),
    ))

    # Price consistency
    mismatches = raw.get("price_mismatches") or []
    findings.append(_finding(
        203, "Price Consistency", "HIGH", "product_page",
        len(mismatches) == 0,
        "Collection and PDP prices match" if not mismatches
        else f"{len(mismatches)} collection vs PDP price mismatch(es)",
        "; ".join(
            f"{m.get('product_url', '')}: collection={m.get('collection_price')} "
            f"vs pdp={m.get('pdp_price')}"
            for m in mismatches[:3]
        )
        if mismatches
        else "Sampled collection cards match PDP prices",
        "Price mismatches create distrust and support tickets",
        "Ensure collection cards use the same price source as the product template",
        [m.get("product_url", base_url) for m in mismatches[:4]] or [base_url],
        product_shot,
        status="pass" if not mismatches else "fail",
    ))

    # ── Deep SEO findings (merged from former lead-engine auditor) ──
    h1_count = int(raw.get("seo_h1_count") or (1 if raw.get("has_h1") else 0))
    h1_logo = bool(raw.get("seo_h1_is_logo"))
    h1_ok = h1_count == 1 and not h1_logo and bool(raw.get("h1_has_content"))
    if h1_count == 0:
        h1_issue = "No H1 tag found on homepage"
        h1_sev = "HIGH"
    elif h1_count > 1:
        h1_issue = f"Multiple H1 tags found ({h1_count})"
        h1_sev = "MEDIUM"
    elif h1_logo:
        h1_issue = "Logo used as H1 — no text heading"
        h1_sev = "HIGH"
    else:
        h1_issue = "Single descriptive H1 present"
        h1_sev = "HIGH"
    findings.append(_finding(
        301, "H1 Quality", h1_sev, "marketing",
        h1_ok,
        h1_issue,
        f"H1 count={h1_count}; text={(raw.get('h1_text') or '')[:80] or 'n/a'}",
        "Google uses H1 as a primary topical signal",
        "Keep one descriptive text H1 in the hero; demote extras to H2",
        [base_url],
        home_shot,
        status="pass" if h1_ok else "fail",
    ))

    total_imgs = int(raw.get("seo_total_images") or 0)
    missing_alt = int(raw.get("seo_missing_alt") or 0)
    alt_pct = (missing_alt / float(total_imgs)) if total_imgs else 0.0
    alt_ok = total_imgs == 0 or alt_pct <= 0.20
    alt_sev = "HIGH" if alt_pct > 0.50 else "MEDIUM"
    findings.append(_finding(
        302, "Image Alt Text", alt_sev, "marketing",
        alt_ok,
        (
            f"Alt text coverage OK ({missing_alt}/{total_imgs} missing)"
            if alt_ok
            else f"{missing_alt} of {total_imgs} images missing alt text"
        ),
        f"Missing alt: {missing_alt}/{total_imgs} ({alt_pct:.0%})",
        "Missing alt hurts SEO and accessibility",
        "Add descriptive alt on meaningful images; empty alt only for decorative ones",
        [base_url],
        home_shot,
        status="pass" if alt_ok else ("fail" if alt_pct > 0.50 else "warning"),
    ))

    no_lazy = int(raw.get("seo_no_lazy") or 0)
    lazy_ok = no_lazy <= 5
    findings.append(_finding(
        303, "Image Lazy Loading", "MEDIUM", "speed",
        lazy_ok,
        "Below-fold images use lazy loading" if lazy_ok
        else f"{no_lazy} below-fold images missing loading=\"lazy\"",
        f"Below-fold images without lazy: {no_lazy}",
        "Eager below-fold images slow first paint",
        "Add loading=\"lazy\" to below-the-fold images (keep LCP image eager)",
        [base_url],
        home_shot,
        status="pass" if lazy_ok else "warning",
    ))

    schema_count = int(raw.get("seo_schema_count") or 0)
    schema_types = raw.get("seo_schema_types") or []
    has_org = bool(raw.get("seo_has_org_schema"))
    schema_ok = schema_count > 0 and bool(schema_types) and has_org
    if schema_count == 0 or not schema_types:
        schema_issue = "No structured data (schema.org) found"
        schema_sev = "HIGH"
    elif not has_org:
        schema_issue = "Schema present but missing Organization/LocalBusiness"
        schema_sev = "MEDIUM"
    else:
        schema_issue = "Organization/LocalBusiness schema present"
        schema_sev = "MEDIUM"
    findings.append(_finding(
        304, "Structured Data", schema_sev, "marketing",
        schema_ok,
        schema_issue,
        f"JSON-LD scripts={schema_count}; types={', '.join(schema_types[:8]) or 'none'}",
        "Missing schema reduces rich-result eligibility",
        "Add JSON-LD for Organization (and LocalBusiness/Product where relevant)",
        [base_url],
        home_shot,
        status="pass" if schema_ok else "fail",
    ))

    og = raw.get("seo_og") or {}
    if not any(og.values()):
        # Fall back to requests-phase OG fields
        og = {
            "title": raw.get("og_title") or "",
            "description": raw.get("og_description") or "",
            "image": raw.get("og_image") or "",
            "type": raw.get("og_type") or "",
        }
    missing_og = [f"og:{k}" for k in ("title", "description", "image", "type") if not (og.get(k) or "").strip()]
    og_ok = not missing_og
    findings.append(_finding(
        305, "Open Graph Tags", "MEDIUM", "marketing",
        og_ok,
        "Open Graph tags complete" if og_ok
        else f"Missing Open Graph tags: {', '.join(missing_og)}",
        f"og:title={(og.get('title') or '')[:60] or '—'}; "
        f"image={'yes' if og.get('image') else 'no'}",
        "Incomplete OG tags hurt social sharing previews",
        "Add og:title, og:description, og:image, and og:type",
        [base_url],
        home_shot,
        status="pass" if og_ok else "warning",
    ))
    if raw.get("seo_og_title_duplicates"):
        findings.append(_finding(
            306, "OG Title Distinct", "LOW", "marketing",
            False,
            "og:title duplicates page title",
            f"title={(raw.get('meta_title') or og.get('title') or '')[:80]}",
            "Duplicate OG title is a weaker social preview",
            "Write a shorter share-oriented og:title that differs from <title>",
            [base_url],
            home_shot,
            status="warning",
        ))

    noindex = bool(raw.get("seo_robots_noindex")) or (
        "noindex" in str(raw.get("robots_meta") or "").lower()
    )
    findings.append(_finding(
        307, "Robots Indexability", "CRITICAL" if noindex else "HIGH", "marketing",
        not noindex,
        "Homepage is indexable" if not noindex
        else "Page is set to noindex — search engines cannot index this store",
        raw.get("robots_meta") or "robots meta not set (default index,follow)",
        "noindex blocks organic discovery entirely",
        "Remove noindex from robots meta / Shopify search-engine listing settings",
        [base_url],
        home_shot,
        status="pass" if not noindex else "fail",
    ))

    return findings


def findings_to_legacy_results(findings: list[dict]) -> list[dict]:
    """Compatibility shape for older UI counters."""
    results = []
    for f in findings:
        if f.get("passed") and f.get("status") == "pass":
            continue
        results.append({
            "url": (f.get("urls") or [""])[0],
            "check": f"cro_{f.get('category', 'other')}",
            "issues": [{
                "issue": f.get("issue", ""),
                "severity": f.get("severity", "MEDIUM"),
                "label": "CONFIRMED",
                "cro_category": f.get("category", ""),
                "impact": f.get("impact", ""),
                "fix": f.get("fix", ""),
                "_screenshot": f.get("screenshot", ""),
            }],
        })
    return results


# ─────────────────────────────────────────────
# Main entry (async — UI calls asyncio.run)
# ─────────────────────────────────────────────

async def run_audit(
    base_url: str,
    mode: str = "cro",
    progress: ProgressCallback = None,
) -> tuple:
    if not base_url.startswith("http"):
        base_url = "https://" + base_url
    base_url = base_url.rstrip("/")

    _emit(progress, f"Starting CRO audit for {base_url}...")
    output_dir = make_output_dir(base_url)
    screenshot_dir = os.path.join(output_dir, "screenshots")

    # Phase 1
    req = await asyncio.to_thread(run_requests_audit, base_url, progress)

    # Phase 2
    hint = (req.get("product_urls_hint") or [None])[0]
    pw = await asyncio.to_thread(
        run_playwright_audit, base_url, screenshot_dir, progress, hint
    )

    # Merge raw findings
    raw = {**req, **pw}
    # Prefer Playwright email if measured
    if pw.get("has_email_capture"):
        raw["has_email_capture"] = True
    elif req.get("has_email_capture_static"):
        raw["has_email_capture"] = True

    _emit(progress, "Building scores...")
    scores = calculate_scores(raw)
    findings = build_report_findings(raw, base_url)
    # mode "cro" and "full" share the same auditor (deep SEO always included)

    product_pages = []
    if raw.get("product_url"):
        product_pages = [raw["product_url"]]
    pages_crawled = []
    for u in [base_url] + list(raw.get("extra_pages_crawled") or []) + product_pages:
        if u and u not in pages_crawled:
            pages_crawled.append(u)

    _emit(progress, f"CRO Score: {scores['overall']}/10")

    audit_data = {
        "store_url": base_url,
        "audit_date": datetime.now().isoformat(),
        "audit_mode": mode,
        "pages_crawled": pages_crawled,
        "product_pages": product_pages,
        "load_times": {"homepage": raw.get("homepage_load_time")},
        "raw_findings": raw,
        "findings": findings,
        "scores": scores,
        "results": findings_to_legacy_results(findings),
        "dead_links": raw.get("dead_links") or [],
        "policy_pages": raw.get("policy_pages") or {},
        "price_mismatches": raw.get("price_mismatches") or [],
        "nav_summary": {
            "nav_link_count": raw.get("nav_links_count", 0),
            "nav_hamburger_only": bool(raw.get("nav_hamburger_only")),
        },
    }

    json_path = os.path.join(output_dir, "audit_data.json")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(audit_data, f, indent=2, ensure_ascii=False)

    fails = sum(1 for x in findings if not x.get("passed"))
    _emit(progress, f"Done — {fails} issues · score {scores['overall']}/10")
    _emit(progress, f"Saved: {output_dir}")
    return audit_data, output_dir
