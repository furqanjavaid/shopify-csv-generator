"""
Config-driven extraction of incl/excl VAT prices from product pages.

Selectors / regex / keys come from rules['price_sources'] — never hardcoded
supplier values. Does not modify Variant Price in the Shopify CSV.
"""

from __future__ import annotations

import csv
import json
import logging
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

from sentivo_extractor.core.disk_cache import DiskHttpCache
from sentivo_extractor.core.utils import normalize_price

log = logging.getLogger("sentivo_extractor.price_sources")

PRICE_COLUMNS = [
    "Handle",
    "Variant SKU",
    "Price incl VAT",
    "Price excl VAT",
    "Compare-at incl VAT",
    "Compare-at excl VAT",
]


def _money(text: str) -> str:
    if text is None:
        return ""
    # Strip currency symbols / labels; keep digits
    m = re.search(r"(\d{1,3}(?:,\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?)", str(text))
    if not m:
        return normalize_price(text) or ""
    return normalize_price(m.group(1).replace(",", "")) or ""


def _cents_to_price(raw: Any) -> str:
    if raw is None or str(raw).strip() == "":
        return ""
    text = str(raw).strip()
    if re.fullmatch(r"\d+\.\d+", text):
        return normalize_price(text) or ""
    try:
        cents = int(float(text))
        return f"{cents / 100.0:.2f}"
    except (TypeError, ValueError):
        return normalize_price(text) or ""


def _select_text(html: str, selector: str) -> str:
    """Minimal CSS-ish extraction for simple class/id selectors."""
    if not html or not selector:
        return ""
    sel = selector.strip()
    # Support ".class", "#id", "tag.class", and space-descendant ".a .b" (last wins)
    parts = [p for p in sel.split() if p]
    target = parts[-1] if parts else sel
    if target.startswith("."):
        cls = re.escape(target[1:])
        pat = rf'class\s*=\s*["\'][^"\']*\b{cls}\b[^"\']*["\'][^>]*>(.*?)</'
    elif target.startswith("#"):
        iid = re.escape(target[1:])
        pat = rf'id\s*=\s*["\']{iid}["\'][^>]*>(.*?)</'
    else:
        # tag or tag.class
        if "." in target:
            tag, cls = target.split(".", 1)
            pat = (
                rf'<{re.escape(tag)}\b[^>]*class\s*=\s*["\'][^"\']*\b{re.escape(cls)}\b'
                rf'[^"\']*["\'][^>]*>(.*?)</{re.escape(tag)}>'
            )
        else:
            pat = rf'<{re.escape(target)}\b[^>]*>(.*?)</{re.escape(target)}>'
    m = re.search(pat, html, re.I | re.S)
    if not m:
        return ""
    inner = re.sub(r"<[^>]+>", " ", m.group(1))
    return re.sub(r"\s+", " ", inner).strip()


def _attr(html: str, attr: str) -> str:
    if not html or not attr:
        return ""
    m = re.search(rf'{re.escape(attr)}\s*=\s*["\']([^"\']*)["\']', html, re.I)
    return m.group(1) if m else ""


def _regex_first(html: str, pattern: str) -> str:
    if not html or not pattern:
        return ""
    m = re.search(pattern, html, re.I | re.S)
    if not m:
        return ""
    return m.group(1) if m.lastindex else m.group(0)


def with_variant_param(url: str, variant_id: Any, param: str = "variant") -> str:
    if not url or variant_id is None or str(variant_id).strip() == "":
        return url
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    qs[param] = [str(variant_id)]
    return urlunparse(parsed._replace(query=urlencode(qs, doseq=True)))


def is_challenge_or_blocked_html(html: str) -> bool:
    """True for Cloudflare / bot interstitial pages that are not real PDPs."""
    if not html:
        return True
    low = html.lower()
    if re.search(r"<title>\s*just a moment", low):
        return True
    if "cf-browser-verification" in low or "cf-challenge" in low:
        return True
    if "cdn-cgi/challenge-platform" in low:
        return True
    if "attention required" in low and "cloudflare" in low:
        return True
    return False


def html_looks_like_product_price_page(html: str) -> bool:
    """Heuristic: real PDP HTML after dual-price (or at least Shopify product shell)."""
    if not html or is_challenge_or_blocked_html(html):
        return False
    low = html.lower()
    if "secondpricevalue" in low:
        return True
    if "data-wpd-variant-price" in low or "product-price" in low:
        return True
    if '"variants"' in low and "shopify" in low:
        return True
    return False


class _PlaywrightSession:
    """Reuse one Chromium instance across many PDP renders."""

    def __init__(self) -> None:
        self._pw = None
        self._browser = None
        self._page = None

    def start(self) -> None:
        if self._browser is not None:
            return
        from playwright.sync_api import sync_playwright

        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(headless=True)
        self._page = self._browser.new_page()

    def fetch(
        self,
        url: str,
        *,
        wait_ms: int = 2500,
        ready_selector: str = ".dualPrice.dp_detail .secondPriceValue, .secondPriceValue",
    ) -> str:
        self.start()
        assert self._page is not None
        self._page.goto(url, wait_until="domcontentloaded", timeout=60000)
        # Allow CF / dual-price app scripts to finish.
        try:
            self._page.wait_for_load_state("networkidle", timeout=max(5000, int(wait_ms)))
        except Exception:
            pass
        self._page.wait_for_timeout(max(400, int(wait_ms)))
        if ready_selector:
            try:
                self._page.wait_for_selector(ready_selector, timeout=max(8000, int(wait_ms) * 2))
            except Exception:
                pass
        html = self._page.content() or ""
        if is_challenge_or_blocked_html(html):
            # One more wait — CF sometimes clears after a delay.
            self._page.wait_for_timeout(max(2000, int(wait_ms)))
            try:
                self._page.wait_for_selector(ready_selector or "body", timeout=10000)
            except Exception:
                pass
            html = self._page.content() or ""
        if is_challenge_or_blocked_html(html):
            raise RuntimeError("challenge_page: Cloudflare interstitial (Just a moment)")
        return html

    def close(self) -> None:
        try:
            if self._browser is not None:
                self._browser.close()
        finally:
            self._browser = None
            self._page = None
            if self._pw is not None:
                try:
                    self._pw.stop()
                except Exception:
                    pass
                self._pw = None


_PW_SESSION: _PlaywrightSession | None = None


def _fetch_with_playwright(
    url: str,
    *,
    wait_ms: int = 2500,
    ready_selector: str = "",
) -> str:
    """Render page so dual-price JS can inject .secondPriceValue."""
    global _PW_SESSION
    try:
        if _PW_SESSION is None:
            _PW_SESSION = _PlaywrightSession()
        return _PW_SESSION.fetch(
            url,
            wait_ms=wait_ms,
            ready_selector=ready_selector
            or ".dualPrice.dp_detail .secondPriceValue, .secondPriceValue",
        )
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"playwright fetch failed: {exc}") from exc


def close_playwright_session() -> None:
    global _PW_SESSION
    if _PW_SESSION is not None:
        _PW_SESSION.close()
        _PW_SESSION = None


def fetch_text_cached(
    url: str,
    http: Any,
    cache: DiskHttpCache | None,
    *,
    delay_sec: float = 1.25,
    max_retries: int = 5,
    render: str = "http",
    wait_ms: int = 2500,
    cache_key_suffix: str = "",
    ready_selector: str = "",
    force_refresh: bool = False,
    require_product_html: bool = False,
) -> tuple[str, str]:
    """Return (text, source) where source is cache|http|playwright|error:…"""
    cache_url = f"{url}#render={render}{cache_key_suffix}"
    if cache is not None and not force_refresh:
        hit = cache.get(cache_url)
        if hit is not None:
            body, meta = hit
            text = body.decode("utf-8", errors="replace")
            if int(meta.get("status") or 200) == 200 and not is_challenge_or_blocked_html(
                text
            ):
                if (not require_product_html) or html_looks_like_product_price_page(text):
                    return text, "cache"
            # Stale challenge / empty interstitial — ignore and refetch.
            log.warning("Ignoring bad cache entry for %s", url)

    last_exc: BaseException | None = None
    for attempt in range(1, max_retries + 1):
        try:
            if attempt > 1:
                time.sleep(min(60.0, delay_sec * (2 ** (attempt - 2))))
            if str(render).lower() in {"playwright", "browser", "js"}:
                text = _fetch_with_playwright(
                    url, wait_ms=wait_ms, ready_selector=ready_selector
                )
                source = "playwright"
                status = 200
            else:
                resp = http.get(url)
                status = int(getattr(resp, "status_code", 200) or 200)
                text = str(getattr(resp, "text", "") or "")
                source = "http"
                if status == 429:
                    last_exc = RuntimeError("HTTP 429")
                    log.warning("429 %s attempt %s", url, attempt)
                    continue
                if status >= 400:
                    raise RuntimeError(f"HTTP {status}")
            if is_challenge_or_blocked_html(text):
                raise RuntimeError("challenge_page")
            if require_product_html and not html_looks_like_product_price_page(text):
                raise RuntimeError("incomplete_product_html")
            if cache is not None and text:
                cache.put(
                    cache_url,
                    text.encode("utf-8"),
                    status=status,
                    content_type="text/html",
                    extra={"render": render, "source_url": url},
                )
            return text, source
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            msg = str(exc).lower()
            if "429" in msg or "challenge" in msg:
                time.sleep(min(60.0, delay_sec * (2 ** (attempt - 1))))
                continue
            if attempt < max_retries:
                time.sleep(delay_sec * attempt)
                continue
            break
    return "", f"error:{last_exc}"


def parse_prices_from_html(html: str, cfg: dict[str, Any]) -> dict[str, str]:
    """Extract incl/excl (+ compare) using rules price_sources section."""
    html_cfg = cfg.get("html") or {}
    regex_cfg = cfg.get("regex") or {}
    cents_cfg = cfg.get("cents_attributes") or {}

    out = {
        "price_incl": "",
        "price_excl": "",
        "compare_incl": "",
        "compare_excl": "",
        "notes": "",
    }

    if is_challenge_or_blocked_html(html):
        out["notes"] = "challenge_page"
        return out
    if re.search(r"<title>\s*404\b", html or "", re.I) or re.search(
        r"<title>[^<]*not found", html or "", re.I
    ):
        out["notes"] = "product_page_404"
        return out

    # Prefer scoped product price block when configured
    scope_sel = str(html_cfg.get("scope_selector") or "").strip()
    scope_html = html
    if scope_sel:
        # crude: take first match of opening tag through a large window
        m = re.search(
            rf'(<(?:div|section|form)[^>]*(?:id|class)=["\'][^"\']*{re.escape(scope_sel.lstrip(".#"))}[^"\']*["\'][^>]*>)',
            html,
            re.I,
        )
        if m:
            scope_html = html[m.start() : m.start() + 12000]

    # Prefer detail dual-price block when present (avoid catalog recommendation cards).
    detail = re.search(
        r'(<span[^>]*class=["\'][^"\']*\bdualPrice\b[^"\']*\bdp_detail\b[^"\']*["\'][^>]*>.*?</span>\s*</span>\s*</span>)',
        scope_html,
        re.I | re.S,
    )
    detail_html = detail.group(1) if detail else scope_html

    incl_sel = str(html_cfg.get("price_incl_selector") or ".firstPriceValue")
    excl_sel = str(html_cfg.get("price_excl_selector") or ".secondPriceValue")
    # Support "a b" descendant: use last class token for regex extract within detail/scope
    out["price_incl"] = _money(_select_text(detail_html, incl_sel.split()[-1]))
    out["price_excl"] = _money(_select_text(detail_html, excl_sel.split()[-1]))
    if not out["price_excl"]:
        out["price_excl"] = _money(_select_text(scope_html, excl_sel.split()[-1]))
    if not out["price_incl"]:
        out["price_incl"] = _money(_select_text(scope_html, incl_sel.split()[-1]))

    if not out["price_incl"] and regex_cfg.get("price_incl"):
        out["price_incl"] = _money(_regex_first(detail_html or scope_html, str(regex_cfg["price_incl"])))
        if not out["price_incl"]:
            out["price_incl"] = _money(_regex_first(scope_html, str(regex_cfg["price_incl"])))
    if not out["price_excl"] and regex_cfg.get("price_excl"):
        out["price_excl"] = _money(_regex_first(detail_html or scope_html, str(regex_cfg["price_excl"])))
        if not out["price_excl"]:
            out["price_excl"] = _money(_regex_first(scope_html, str(regex_cfg["price_excl"])))

    # Cents attributes (Shopify dual-price apps often expose incl only)
    if not out["price_incl"] and cents_cfg.get("price_incl"):
        out["price_incl"] = _cents_to_price(_attr(scope_html, str(cents_cfg["price_incl"])))
    compare_attr = str(cents_cfg.get("compare_incl") or "")
    if compare_attr:
        out["compare_incl"] = _cents_to_price(_attr(scope_html, compare_attr))

    compare_incl_sel = str(html_cfg.get("compare_incl_selector") or "").strip()
    compare_excl_sel = str(html_cfg.get("compare_excl_selector") or "").strip()
    if compare_incl_sel and not out["compare_incl"]:
        out["compare_incl"] = _money(_select_text(scope_html, compare_incl_sel))
    if compare_excl_sel:
        out["compare_excl"] = _money(_select_text(scope_html, compare_excl_sel))

    if regex_cfg.get("compare_incl") and not out["compare_incl"]:
        out["compare_incl"] = _money(_regex_first(scope_html, str(regex_cfg["compare_incl"])))
    if regex_cfg.get("compare_excl") and not out["compare_excl"]:
        out["compare_excl"] = _money(_regex_first(scope_html, str(regex_cfg["compare_excl"])))

    notes = []
    if not out["price_excl"]:
        notes.append("excl_vat_not_found_in_html")
    if out["compare_incl"] and not out["compare_excl"]:
        notes.append("compare_excl_not_exposed_on_page")
    out["notes"] = ";".join(notes)
    return out


def load_product_js_variants(
    product_url: str,
    http: Any,
    cache: DiskHttpCache | None,
    *,
    delay_sec: float = 1.25,
) -> list[dict[str, Any]]:
    parsed = urlparse(product_url)
    m = re.search(r"/products/([^/?#]+)", parsed.path or "", re.I)
    if not m:
        return []
    handle = m.group(1)
    js_url = f"{parsed.scheme}://{parsed.netloc}/products/{handle}.js"
    text, src = fetch_text_cached(js_url, http, cache, delay_sec=delay_sec)
    if not text:
        log.warning("product.js miss %s (%s)", js_url, src)
        return []
    try:
        data = json.loads(text)
    except Exception as exc:  # noqa: BLE001
        log.warning("product.js parse fail %s: %s", js_url, exc)
        return []
    variants = []
    for v in data.get("variants") or []:
        if not isinstance(v, dict):
            continue
        variants.append(
            {
                "id": v.get("id"),
                "sku": str(v.get("sku") or "").strip(),
                "price": _cents_to_price(v.get("price")),
                "compare_at_price": _cents_to_price(v.get("compare_at_price"))
                if v.get("compare_at_price") not in (None, "", 0, "0")
                else "",
                "option1": v.get("option1"),
                "option2": v.get("option2"),
                "option3": v.get("option3"),
            }
        )
    return variants


def extract_sku_source_prices(
    products: list[dict[str, Any]],
    rules: dict[str, Any],
    http: Any,
    *,
    cache_dir: Path,
    delay_sec: float = 1.25,
    resume_path: Path | None = None,
    retry_missing_excl: bool = False,
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """
    Returns (rows, coverage_issues).

    retry_missing_excl: re-fetch rows that already exist but lack Price excl VAT
    (also skips challenge-page cache entries).
    """
    cfg = rules.get("price_sources") or {}
    if not cfg or not cfg.get("enabled", True):
        return [], [{"reason": "price_sources disabled or missing in rules"}]

    cache = DiskHttpCache(cache_dir)
    variant_param = str(cfg.get("variant_url_param") or "variant")
    use_product_js = bool(cfg.get("product_js", True))
    # http = static HTML only; playwright = render dual-price JS (opt-in via rules)
    render = str(cfg.get("render") or "http").strip().lower() or "http"
    wait_ms = int(cfg.get("render_wait_ms") or 2500)
    ready_selector = str(
        cfg.get("ready_selector")
        or ".dualPrice.dp_detail .secondPriceValue, .secondPriceValue"
    ).strip()
    require_product_html = bool(cfg.get("require_product_html", render != "http"))

    done: set[str] = set()
    rows_by_key: dict[str, dict[str, str]] = {}
    if resume_path and resume_path.is_file():
        try:
            with resume_path.open(newline="", encoding="utf-8-sig") as f:
                for row in csv.DictReader(f):
                    key = f"{row.get('Handle')}|{row.get('Variant SKU')}"
                    rows_by_key[key] = row
                    has_excl = bool(str(row.get("Price excl VAT") or "").strip())
                    if retry_missing_excl and not has_excl:
                        continue  # force re-fetch
                    done.add(key)
            log.info(
                "Resumed %s price rows from %s (retry_missing_excl=%s, pending=%s)",
                len(rows_by_key),
                resume_path,
                retry_missing_excl,
                len(rows_by_key) - len(done),
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("Resume load failed: %s", exc)

    coverage: list[dict[str, str]] = []
    excl_fail_reasons: dict[str, str] = {}
    total_variants = 0
    attempted = 0

    for product in products:
        if not isinstance(product, dict):
            continue
        handle = str(product.get("handle") or "").strip()
        source_url = str(product.get("source_url") or "").strip()
        if not source_url and handle:
            # cannot invent domain — skip
            coverage.append(
                {
                    "Handle": handle,
                    "Variant SKU": "",
                    "reason": "missing_source_url",
                }
            )
            continue

        # Fast path: when resuming, skip products whose resume keys are already done
        # (avoids product.js + delay for every complete product).
        raw_skus = [
            str(v.get("sku") or "").strip()
            for v in (product.get("variants") or [])
            if isinstance(v, dict)
        ]
        if not raw_skus:
            raw_skus = [""]
        pending_for_product = [
            sku for sku in raw_skus if f"{handle}|{sku}" not in done
        ]
        # Also catch resume rows for this handle that lack excl (SKU may differ from raw)
        if not pending_for_product and rows_by_key:
            pending_for_product = [
                str(row.get("Variant SKU") or "")
                for key, row in rows_by_key.items()
                if key.startswith(f"{handle}|") and key not in done
            ]
        if rows_by_key and not pending_for_product:
            for sku in raw_skus:
                total_variants += 1
                key = f"{handle}|{sku}"
                existing = rows_by_key.get(key) or {}
                if (
                    (existing.get("Compare-at incl VAT") or "").strip()
                    and not (existing.get("Compare-at excl VAT") or "").strip()
                ):
                    coverage.append(
                        {
                            "Handle": handle,
                            "Variant SKU": sku,
                            "reason": "compare_excl_not_exposed_on_page",
                        }
                    )
            continue

        variants: list[dict[str, Any]] = []
        if use_product_js:
            variants = load_product_js_variants(
                source_url, http, cache, delay_sec=delay_sec
            )
            # product.js uses plain HTTP regardless of HTML render mode
            time.sleep(delay_sec)
        if not variants:
            # Fall back to raw variants (no id → single page fetch)
            for v in product.get("variants") or []:
                if isinstance(v, dict):
                    variants.append(
                        {
                            "id": v.get("id"),
                            "sku": str(v.get("sku") or "").strip(),
                            "price": normalize_price(v.get("price") or "") or "",
                            "compare_at_price": normalize_price(
                                v.get("compare_at_price") or ""
                            )
                            or "",
                        }
                    )

        if not variants:
            coverage.append(
                {"Handle": handle, "Variant SKU": "", "reason": "no_variants"}
            )
            continue

        for variant in variants:
            total_variants += 1
            sku = str(variant.get("sku") or "").strip()
            key = f"{handle}|{sku}"
            if key in done:
                # Keep prior coverage for already-complete rows with compare gaps
                existing = rows_by_key.get(key) or {}
                if (
                    (existing.get("Compare-at incl VAT") or "").strip()
                    and not (existing.get("Compare-at excl VAT") or "").strip()
                ):
                    coverage.append(
                        {
                            "Handle": handle,
                            "Variant SKU": sku,
                            "reason": "compare_excl_not_exposed_on_page",
                        }
                    )
                continue

            attempted += 1
            vid = variant.get("id")
            page_url = (
                with_variant_param(source_url, vid, variant_param)
                if vid is not None
                else source_url
            )
            html, src = fetch_text_cached(
                page_url,
                http,
                cache,
                delay_sec=delay_sec,
                render=render,
                wait_ms=wait_ms,
                ready_selector=ready_selector,
                force_refresh=bool(retry_missing_excl),
                require_product_html=require_product_html,
            )
            time.sleep(delay_sec)

            if not html:
                parsed = {
                    "price_incl": "",
                    "price_excl": "",
                    "compare_incl": "",
                    "compare_excl": "",
                    "notes": f"fetch_failed:{src}",
                }
            else:
                parsed = parse_prices_from_html(html, cfg)

            # Prefer page values; fall back to product.js incl / compare incl only
            price_incl = parsed["price_incl"] or str(variant.get("price") or "")
            compare_incl = parsed["compare_incl"] or str(
                variant.get("compare_at_price") or ""
            )
            price_excl = parsed["price_excl"]
            compare_excl = parsed["compare_excl"]

            row = {
                "Handle": handle,
                "Variant SKU": sku,
                "Price incl VAT": price_incl,
                "Price excl VAT": price_excl,
                "Compare-at incl VAT": compare_incl,
                "Compare-at excl VAT": compare_excl,
            }
            rows_by_key[key] = row
            done.add(key)

            if not price_excl:
                reason = parsed.get("notes") or "excl_vat_not_found_programmatically"
                if "challenge" in reason:
                    reason = "challenge_page_cached_or_blocked"
                elif reason == "product_page_404":
                    reason = "product_page_404"
                elif "fetch_failed" in reason:
                    reason = reason
                elif not html:
                    reason = f"fetch_failed:{src}"
                else:
                    reason = "excl_vat_not_found_in_html"
                excl_fail_reasons[key] = reason
                coverage.append(
                    {
                        "Handle": handle,
                        "Variant SKU": sku,
                        "reason": reason,
                    }
                )
            elif compare_incl and not compare_excl:
                coverage.append(
                    {
                        "Handle": handle,
                        "Variant SKU": sku,
                        "reason": "compare_excl_not_exposed_on_page",
                    }
                )

            # Periodic resume flush
            if resume_path and attempted % 10 == 0:
                _write_prices_csv(resume_path, list(rows_by_key.values()))

    # Rebuild coverage for all rows lacking excl (including untouched resume rows)
    if retry_missing_excl:
        coverage = []
        for key, row in rows_by_key.items():
            if not (row.get("Price excl VAT") or "").strip():
                coverage.append(
                    {
                        "Handle": row.get("Handle") or "",
                        "Variant SKU": row.get("Variant SKU") or "",
                        "reason": excl_fail_reasons.get(key, "excl_vat_not_found_in_html"),
                    }
                )
            elif (row.get("Compare-at incl VAT") or "").strip() and not (
                row.get("Compare-at excl VAT") or ""
            ).strip():
                coverage.append(
                    {
                        "Handle": row.get("Handle") or "",
                        "Variant SKU": row.get("Variant SKU") or "",
                        "reason": "compare_excl_not_exposed_on_page",
                    }
                )

    rows = list(rows_by_key.values())
    if resume_path:
        _write_prices_csv(resume_path, rows)
    if render in {"playwright", "browser", "js"}:
        close_playwright_session()
    log.info(
        "Price extract: %s variant rows (%s coverage issues); attempted=%s of ~%s",
        len(rows),
        len(coverage),
        attempted,
        total_variants,
    )
    return rows, coverage


def _write_prices_csv(path: Path, rows: list[dict[str, str]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=PRICE_COLUMNS)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") for k in PRICE_COLUMNS})
    return path


def write_coverage_report(path: Path, issues: list[dict[str, str]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = ["Handle", "Variant SKU", "reason"]
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for row in issues:
            writer.writerow({k: row.get(k, "") for k in fields})
    return path
