"""Download product datasheet PDFs (optional; off unless invoked)."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from sentivo_extractor.core.datasheets import download_datasheets, write_datasheet_map
from sentivo_extractor.core.http_client import HttpClient
from sentivo_extractor.core.output_layout import infer_domain_key_from_dir, prefixed_filename
from sentivo_extractor.core.utils import DEFAULT_USER_AGENT, configure_stdio_utf8


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Download datasheet PDFs from product HTML")
    parser.add_argument("--input", required=True, help="Domain output folder")
    parser.add_argument("--delay", type=float, default=1.0)
    args = parser.parse_args(argv)
    configure_stdio_utf8()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    input_dir = Path(args.input).resolve()
    raw_dir = input_dir / "raw_json_backup"
    if not raw_dir.is_dir():
        print(f"Error: raw_json_backup missing under {input_dir}", file=sys.stderr)
        return 1

    products = []
    for path in sorted(raw_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except Exception:
            continue
        if isinstance(data, dict):
            products.append(data)

    http = HttpClient(
        user_agent=DEFAULT_USER_AGENT,
        delay_sec=float(args.delay),
        retries=4,
        respect_robots=False,
        timeout=60,
    )
    print(f"Scanning {len(products)} product(s) for PDF datasheets…")
    rows = download_datasheets(
        products,
        input_dir,
        http,
        delay_sec=float(args.delay),
        cache_dir=input_dir / "http_cache" / "datasheets",
    )
    domain_key = infer_domain_key_from_dir(input_dir) or "unknown"
    map_path = input_dir / prefixed_filename(domain_key, "datasheet_map.csv")
    write_datasheet_map(map_path, rows)
    ok = sum(1 for r in rows if str(r.get("status") or "").startswith("ok"))
    skipped = sum(1 for r in rows if str(r.get("status") or "").startswith("skipped"))
    failed = sum(1 for r in rows if str(r.get("status") or "").startswith("failed"))
    print(f"Wrote {map_path}")
    print(f"datasheets: ok={ok} skipped={skipped} failed={failed} total_rows={len(rows)}")
    return 0 if failed == 0 else 0  # report failures; don't hard-fail the pipeline


if __name__ == "__main__":
    raise SystemExit(main())
