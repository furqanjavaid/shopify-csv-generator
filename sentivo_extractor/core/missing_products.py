"""
Find products present on a Shopify catalog but missing from raw_json_backup.

Matching uses product ID, URL path, and variant SKU sets — not handle strings alone
(handles can differ between products.json and sitemap).
"""

from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from sentivo_extractor.core.disk_cache import DiskHttpCache

log = logging.getLogger("sentivo_extractor.missing")


def normalize_product_path(url_or_path: str) -> str:
    text = (url_or_path or "").strip()
    if not text:
        return ""
    try:
        parsed = urlparse(text if "://" in text else f"https://x{text if text.startswith('/') else '/' + text}")
        path = parsed.path or ""
    except Exception:
        path = text
    path = path.rstrip("/").lower()
    m = re.search(r"/products/([^/?#]+)", path, re.I)
    if m:
        return f"/products/{m.group(1).lower()}"
    return path


def sku_set(product: dict[str, Any]) -> frozenset[str]:
    out: set[str] = set()
    for v in product.get("variants") or []:
        if not isinstance(v, dict):
            continue
        sku = str(v.get("sku") or "").strip()
        if sku:
            out.add(sku)
    return frozenset(out)


def product_ids(product: dict[str, Any]) -> set[str]:
    ids: set[str] = set()
    for key in ("id", "product_id", "external_id", "shopify_id"):
        val = product.get(key)
        if val is not None and str(val).strip():
            ids.add(str(val).strip())
    return ids


def index_raw_backup(raw_dir: Path) -> dict[str, Any]:
    """Build lookup indexes from raw_json_backup/*.json."""
    by_path: dict[str, dict[str, Any]] = {}
    by_id: dict[str, dict[str, Any]] = {}
    by_sku_key: dict[frozenset[str], dict[str, Any]] = {}
    products: list[dict[str, Any]] = []
    for path in sorted(Path(raw_dir).glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except Exception as exc:  # noqa: BLE001
            log.warning("skip raw %s: %s", path.name, exc)
            continue
        if not isinstance(data, dict):
            continue
        products.append(data)
        npath = normalize_product_path(str(data.get("source_url") or data.get("handle") or ""))
        if not npath and data.get("handle"):
            npath = f"/products/{str(data.get('handle')).lower()}"
        if npath:
            by_path[npath] = data
        for pid in product_ids(data):
            by_id[pid] = data
        skus = sku_set(data)
        if skus:
            by_sku_key[skus] = data
    return {
        "products": products,
        "by_path": by_path,
        "by_id": by_id,
        "by_sku_key": by_sku_key,
        "all_skus": {s for p in products for s in sku_set(p)},
    }


def match_site_product(
    site_product: dict[str, Any],
    index: dict[str, Any],
) -> dict[str, Any] | None:
    """Return the raw product that matches a site catalog entry, or None."""
    for pid in product_ids(site_product):
        hit = index["by_id"].get(pid)
        if hit:
            return hit
    handle = str(site_product.get("handle") or "").strip()
    path = normalize_product_path(
        str(site_product.get("source_url") or "")
        or (f"/products/{handle}" if handle else "")
    )
    if path and path in index["by_path"]:
        return index["by_path"][path]
    skus = sku_set(site_product)
    if skus and skus in index["by_sku_key"]:
        return index["by_sku_key"][skus]
    # Partial SKU overlap: if every site SKU is present in one raw product's set
    # and the sets are equal size, treat as match; else if all site SKUs ⊆ raw
    # and raw ⊆ site (same), already covered. Also match when site SKU set equals
    # any raw product's SKU set (done). When handles differ but SKUs identical:
    if skus:
        for raw_skus, raw in index["by_sku_key"].items():
            if skus == raw_skus:
                return raw
            if skus and skus <= raw_skus and len(skus) >= 1 and len(skus) == len(raw_skus):
                return raw
    return None


def fetch_shopify_catalog(
    base_url: str,
    http: Any,
    *,
    cache: DiskHttpCache | None = None,
    delay_sec: float = 1.5,
    max_retries: int = 6,
    page_limit: int = 250,
) -> list[dict[str, Any]]:
    """
    Paginate /products.json with backoff + optional disk cache.
    Returns list of raw Shopify product dicts (with id, handle, variants…).
    """
    base = base_url.rstrip("/")
    products: list[dict[str, Any]] = []
    page = 1
    while True:
        url = f"{base}/products.json?limit={page_limit}&page={page}"
        payload = _get_json_cached(
            url,
            http,
            cache=cache,
            delay_sec=delay_sec,
            max_retries=max_retries,
        )
        if not isinstance(payload, dict):
            raise RuntimeError(f"Unexpected products.json response for page {page}")
        batch = list(payload.get("products") or [])
        if not batch:
            break
        products.extend(batch)
        log.info("products.json page %s → %s product(s) (total %s)", page, len(batch), len(products))
        if len(batch) < page_limit:
            break
        page += 1
        time.sleep(max(0.0, delay_sec))
    return products


def _get_json_cached(
    url: str,
    http: Any,
    *,
    cache: DiskHttpCache | None,
    delay_sec: float,
    max_retries: int,
) -> Any:
    if cache is not None:
        hit = cache.get(url)
        if hit is not None:
            body, meta = hit
            if int(meta.get("status") or 200) == 200:
                try:
                    return json.loads(body.decode("utf-8"))
                except Exception:
                    pass

    last_exc: BaseException | None = None
    for attempt in range(1, max_retries + 1):
        try:
            time.sleep(max(0.0, delay_sec if attempt > 1 else 0.0))
            if hasattr(http, "limiter"):
                # still polite when first attempt uses client's own limiter via get()
                pass
            resp = http.get(url)
            status = int(getattr(resp, "status_code", 200) or 200)
            text = str(getattr(resp, "text", "") or "")
            if status == 429:
                wait = min(60.0, delay_sec * (2 ** (attempt - 1)))
                log.warning("429 for %s — backoff %.1fs (attempt %s/%s)", url, wait, attempt, max_retries)
                time.sleep(wait)
                last_exc = RuntimeError(f"HTTP 429 for {url}")
                continue
            if status >= 400:
                raise RuntimeError(f"HTTP {status} for {url}")
            data = resp.json()
            if cache is not None:
                cache.put(
                    url,
                    text.encode("utf-8"),
                    status=status,
                    content_type=str(resp.headers.get("Content-Type") or ""),
                )
            return data
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            msg = str(exc).lower()
            if "429" in msg or "too many" in msg:
                wait = min(60.0, delay_sec * (2 ** (attempt - 1)))
                log.warning("429/error for %s — backoff %.1fs: %s", url, wait, exc)
                time.sleep(wait)
                continue
            if attempt < max_retries:
                wait = min(30.0, delay_sec * attempt)
                log.warning("fetch failed %s (attempt %s): %s — retry in %.1fs", url, attempt, exc, wait)
                time.sleep(wait)
                continue
            break
    raise RuntimeError(f"Failed to fetch {url} after {max_retries} attempts: {last_exc}")


def find_missing_products(
    site_products: list[dict[str, Any]],
    raw_dir: Path,
    *,
    base_url: str = "",
) -> list[dict[str, Any]]:
    """
    Return site catalog products that have no match in raw_json_backup.
    Each item includes: id, handle, title, source_url, skus, match_reason (missing).
    """
    index = index_raw_backup(raw_dir)
    base = base_url.rstrip("/")
    missing: list[dict[str, Any]] = []
    for sp in site_products:
        if not isinstance(sp, dict):
            continue
        if match_site_product(sp, index) is not None:
            continue
        handle = str(sp.get("handle") or "").strip()
        pid = sp.get("id")
        url = f"{base}/products/{handle}" if base and handle else handle
        missing.append(
            {
                "id": pid,
                "handle": handle,
                "title": sp.get("title") or "",
                "source_url": url,
                "skus": sorted(sku_set(sp)),
                "variant_count": len(sp.get("variants") or []),
            }
        )
    return missing


def urls_from_retry_queue(path: Path) -> list[str]:
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return []
    items = data.get("retry_queue") if isinstance(data, dict) else data
    urls: list[str] = []
    for item in items or []:
        if isinstance(item, dict):
            u = str(item.get("url") or "").strip()
        else:
            u = str(item).strip()
        if u:
            urls.append(u)
    return urls


def urls_from_checkpoint_failed(checkpoint_path: Path) -> list[str]:
    if not checkpoint_path.is_file():
        return []
    try:
        data = json.loads(checkpoint_path.read_text(encoding="utf-8-sig"))
    except Exception:
        return []
    urls: list[str] = []
    for item in data.get("failed_urls") or []:
        if isinstance(item, dict):
            u = str(item.get("url") or "").strip()
        else:
            u = str(item).strip()
        if u:
            urls.append(u)
    return urls
