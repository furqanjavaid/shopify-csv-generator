"""Extract per-variant incl/excl VAT prices into sku_source_prices.csv (rules-driven)."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from sentivo_extractor.core.http_client import HttpClient
from sentivo_extractor.core.output_layout import infer_domain_key_from_dir, prefixed_filename
from sentivo_extractor.core.postprocess import load_rules
from sentivo_extractor.core.price_sources import (
    extract_sku_source_prices,
    write_coverage_report,
    _write_prices_csv,
)
from sentivo_extractor.core.utils import DEFAULT_USER_AGENT, configure_stdio_utf8


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Extract sku_source_prices.csv using price_sources from --rules"
    )
    parser.add_argument("--input", required=True, help="Domain output folder")
    parser.add_argument("--rules", required=True, help="postprocess_rules.yaml with price_sources")
    parser.add_argument("--delay", type=float, default=1.25)
    parser.add_argument(
        "--max-products",
        type=int,
        default=0,
        help="Optional cap for testing (0 = all)",
    )
    parser.add_argument(
        "--retry-missing-excl",
        action="store_true",
        help=(
            "Re-fetch rows that already exist but lack Price excl VAT "
            "(ignores challenge-page cache entries)"
        ),
    )
    args = parser.parse_args(argv)
    configure_stdio_utf8()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    input_dir = Path(args.input).resolve()
    raw_dir = input_dir / "raw_json_backup"
    if not raw_dir.is_dir():
        print(f"Error: raw_json_backup missing under {input_dir}", file=sys.stderr)
        return 1

    rules = load_rules(args.rules)
    if not (rules.get("price_sources") or {}).get("enabled", True):
        print("price_sources disabled in rules — nothing to do")
        return 0

    products = []
    for path in sorted(raw_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except Exception as exc:  # noqa: BLE001
            print(f"skip {path.name}: {exc}")
            continue
        if isinstance(data, dict):
            products.append(data)
    if args.max_products and args.max_products > 0:
        products = products[: int(args.max_products)]

    domain_key = infer_domain_key_from_dir(input_dir) or "unknown"
    out_csv = input_dir / prefixed_filename(domain_key, "sku_source_prices.csv")
    coverage_csv = input_dir / prefixed_filename(
        domain_key, "sku_source_prices_coverage.csv"
    )
    cache_dir = input_dir / "http_cache" / "prices"

    http = HttpClient(
        user_agent=DEFAULT_USER_AGENT,
        delay_sec=float(args.delay),
        retries=4,
        respect_robots=False,
        timeout=40,
        logger=logging.getLogger("extract_ex_vat"),
    )

    print(
        f"Extracting prices for {len(products)} product(s)…"
        f"{' (retry-missing-excl)' if args.retry_missing_excl else ''}"
    )
    rows, issues = extract_sku_source_prices(
        products,
        rules,
        http,
        cache_dir=cache_dir,
        delay_sec=float(args.delay),
        resume_path=out_csv,
        retry_missing_excl=bool(args.retry_missing_excl),
    )
    _write_prices_csv(out_csv, rows)
    write_coverage_report(coverage_csv, issues)
    missing_excl = sum(1 for i in issues if "excl" in (i.get("reason") or ""))
    print(f"Wrote {out_csv} ({len(rows)} rows)")
    print(f"Coverage {coverage_csv} ({len(issues)} issues, excl-related={missing_excl})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
