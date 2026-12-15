"""
Find products on the live Shopify catalog that are missing from raw_json_backup,
then scrape only those (resume / overwrite=false) plus retry-queue / failed URLs.

Does not overwrite existing raw_json_backup files.
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import sys
from pathlib import Path

from sentivo_extractor.core.disk_cache import DiskHttpCache
from sentivo_extractor.core.http_client import HttpClient
from sentivo_extractor.core.missing_products import (
    fetch_shopify_catalog,
    find_missing_products,
    urls_from_checkpoint_failed,
    urls_from_retry_queue,
)
from sentivo_extractor.core.output_layout import infer_domain_key_from_dir, prefixed_filename
from sentivo_extractor.core.utils import DEFAULT_USER_AGENT, configure_stdio_utf8


def _base_url_from_raw(raw_dir: Path) -> str:
    for path in sorted(raw_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except Exception:
            continue
        src = str((data or {}).get("source_url") or "")
        if src.startswith("http"):
            from urllib.parse import urlparse

            p = urlparse(src)
            return f"{p.scheme}://{p.netloc}"
    return ""


def discover_missing(
    input_dir: Path,
    *,
    base_url: str = "",
    delay: float = 1.5,
    include_failed: bool = True,
) -> tuple[list[dict], list[str]]:
    input_dir = input_dir.resolve()
    raw_dir = input_dir / "raw_json_backup"
    if not raw_dir.is_dir():
        raise FileNotFoundError(f"raw_json_backup not found under {input_dir}")

    base = (base_url or _base_url_from_raw(raw_dir)).rstrip("/")
    if not base:
        raise RuntimeError("Could not determine base URL; pass --base-url")

    domain_key = infer_domain_key_from_dir(input_dir) or "unknown"
    cache = DiskHttpCache(input_dir / "http_cache" / "products_json")
    log = logging.getLogger("scrape_missing")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    http = HttpClient(
        user_agent=DEFAULT_USER_AGENT,
        delay_sec=delay,
        retries=3,
        respect_robots=False,
        timeout=40,
        logger=log,
    )
    print(f"Fetching catalog from {base}/products.json …")
    catalog = fetch_shopify_catalog(
        base, http, cache=cache, delay_sec=delay, max_retries=8
    )
    print(f"  catalog size: {len(catalog)}")
    missing = find_missing_products(catalog, raw_dir, base_url=base)
    print(f"  missing vs raw_json_backup: {len(missing)}")

    report_path = input_dir / prefixed_filename(domain_key, "missing_products_report.csv")
    with report_path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(
            f, fieldnames=["id", "handle", "title", "source_url", "skus", "variant_count"]
        )
        writer.writeheader()
        for row in missing:
            writer.writerow(
                {
                    **row,
                    "skus": "|".join(row.get("skus") or []),
                }
            )
    print(f"  report → {report_path}")

    urls = [str(m.get("source_url") or "") for m in missing if m.get("source_url")]
    extra: list[str] = []
    if include_failed:
        cp = input_dir / prefixed_filename(domain_key, "checkpoint.json")
        if not cp.is_file():
            # also try unprefixed / common name
            for cand in (
                input_dir / f"{domain_key}_checkpoint.json",
                input_dir / "checkpoint.json",
            ):
                if cand.is_file():
                    cp = cand
                    break
        extra.extend(urls_from_checkpoint_failed(cp))
        rq = input_dir / prefixed_filename(domain_key, "retry_queue.json")
        if not rq.is_file():
            rq = input_dir / f"{domain_key}_retry_queue.json"
        extra.extend(urls_from_retry_queue(rq))

    # Dedupe preserving order
    seen: set[str] = set()
    all_urls: list[str] = []
    for u in urls + extra:
        u = u.strip()
        if not u or u in seen:
            continue
        seen.add(u)
        all_urls.append(u)

    if extra:
        print(f"  plus retry/failed URLs considered: {len(extra)} (deduped total {len(all_urls)})")

    return missing, all_urls


def scrape_urls(
    urls: list[str],
    *,
    output_dir: Path,
    delay: float = 1.5,
    max_products: int = 50,
) -> int:
    if not urls:
        print("Nothing to scrape.")
        return 0

    seeds_path = output_dir / "_missing_seed_urls.csv"
    output_dir.mkdir(parents=True, exist_ok=True)
    with seeds_path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=["url", "type"])
        writer.writeheader()
        for u in urls[: max(0, max_products) if max_products > 0 else len(urls)]:
            writer.writerow({"url": u, "type": "product"})

    from sentivo_extractor.core.crawler import UniversalCrawler

    # Parent of domain folder: crawler writes base/<domain>/...
    # When output_dir is already the domain folder (…/doorspares), use its parent
    # and rely on seed URLs to place artifacts back into the same domain folder.
    options = {
        "output": str(output_dir.parent if output_dir.name else output_dir),
        "download_images": False,
        "delay": delay,
        "timeout": 40,
        "retries": 4,
        "respect_robots": False,
        "user_agent": DEFAULT_USER_AGENT,
        "max_products_per_domain": max(len(urls), max_products, 50),
        "overwrite": False,
        "duplicate_sku_policy": "warn",
        "merge_size_variants": "on",  # default; rebuild will re-merge as needed
        "scrape_missing_only": True,
        "verify_product_images": False,
        "production_validation": False,
        "check_image_urls": False,
    }
    print(f"Scraping {len(urls)} URL(s) into {options['output']} (overwrite=false)…")
    crawler = UniversalCrawler(options)
    summary = crawler.run(seeds_path)
    print(f"Scrape summary: {summary}")
    return 0 if summary else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Find and scrape products missing from raw_json_backup"
    )
    parser.add_argument(
        "--input",
        required=True,
        help="Domain output folder containing raw_json_backup/",
    )
    parser.add_argument("--base-url", default="", help="e.g. https://www.doorspares.com")
    parser.add_argument("--delay", type=float, default=1.5)
    parser.add_argument(
        "--discover-only",
        action="store_true",
        help="Only list missing products; do not scrape",
    )
    parser.add_argument(
        "--max-products",
        type=int,
        default=50,
        help="Cap scrape count (default 50)",
    )
    parser.add_argument(
        "--skip-failed-retry",
        action="store_true",
        help="Do not also retry checkpoint failed_urls / retry_queue",
    )
    args = parser.parse_args(argv)
    configure_stdio_utf8()

    input_dir = Path(args.input)
    try:
        missing, urls = discover_missing(
            input_dir,
            base_url=args.base_url,
            delay=float(args.delay),
            include_failed=not args.skip_failed_retry,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    for m in missing:
        print(f"  MISSING id={m.get('id')} handle={m.get('handle')} skus={m.get('skus')}")

    if args.discover_only:
        return 0

    return scrape_urls(
        urls,
        output_dir=input_dir,
        delay=float(args.delay),
        max_products=int(args.max_products),
    )


if __name__ == "__main__":
    raise SystemExit(main())
