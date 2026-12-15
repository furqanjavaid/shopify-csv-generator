"""
Offline rebuild / reprocess from raw_json_backup/.

Regenerates Shopify CSV and reports with NO network by default (no HttpClient).
Optional --allow-network restores the legacy category-description fetch during merge.
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import sys
from pathlib import Path
from typing import Any

from sentivo_extractor.core.output_layout import (
    domain_folder_name,
    infer_domain_key_from_dir,
    prefixed_filename,
)
from sentivo_extractor.core.postprocess import (
    apply_postprocess,
    inventory_settings,
    load_rules,
    write_postprocess_report,
)
from sentivo_extractor.core.shopify_csv_exporter import (
    export_failed_csv,
    export_shopify_csv,
    export_validation_report,
)
from sentivo_extractor.core.shopify_preimport import (
    apply_duplicate_sku_policy,
    validate_shopify_csv,
    write_duplicate_skus_report,
    write_preimport_validation_report,
)
from sentivo_extractor.core.utils import (
    DEFAULT_USER_AGENT,
    configure_stdio_utf8,
    normalize_price,
)
from sentivo_extractor.core.validator import validate_products
from sentivo_extractor.core.woocommerce_images import (
    apply_woocommerce_image_cap,
    resolve_woocommerce_product_images,
)
from sentivo_extractor.core.woocommerce_title import apply_woocommerce_title_and_handle
from sentivo_extractor.post_processors.variant_merger import merge_products_by_base_title

# Ignore top-level "price" (£0.00 per cm² quirk). Prefer cached sqm rates.
_PLACEHOLDER_PRICE = "0.01"


def _parse_on_off(value: str) -> bool:
    v = str(value or "").strip().lower()
    if v in {"1", "true", "yes", "y", "on"}:
        return True
    if v in {"0", "false", "no", "n", "off"}:
        return False
    raise argparse.ArgumentTypeError(f"Expected on|off, got {value!r}")


def _resolve_price_per_sqm(data: dict[str, Any]) -> str:
    cp = data.get("configurator_pricing")
    if isinstance(cp, dict) and cp.get("pricePerSqm") is not None:
        amount = normalize_price(cp.get("pricePerSqm"))
        if amount and float(amount) > 0:
            return amount

    pps = data.get("price_per_sqm")
    if pps is not None and str(pps).strip():
        amount = normalize_price(pps)
        if amount and float(amount) > 0:
            return amount

    specs = data.get("specifications")
    if isinstance(specs, dict) and specs.get("pricePerSqm") is not None:
        amount = normalize_price(specs.get("pricePerSqm"))
        if amount and float(amount) > 0:
            return amount

    return _PLACEHOLDER_PRICE


def _is_cts_product(data: dict[str, Any]) -> bool:
    tags = data.get("tags") or []
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(",") if t.strip()]
    if "cut-to-size-pricing" in tags:
        return True
    cp = data.get("configurator_pricing")
    if isinstance(cp, dict) and cp.get("pricePerSqm") is not None:
        return True
    if data.get("price_per_sqm"):
        return True
    return False


def _price_needs_sqm_fix(value: Any) -> bool:
    import re

    text = str(value or "").strip()
    if not text:
        return True
    if re.search(r"per\s*cm", text, re.I):
        return True
    amount = normalize_price(text)
    if not amount:
        return True
    try:
        return float(amount) <= 0
    except ValueError:
        return True


def _hydrate_cts_prices(
    products: list[dict[str, Any]], *, only_blank: bool = False
) -> int:
    fixed = 0
    for product in products:
        if not isinstance(product, dict) or not _is_cts_product(product):
            continue
        amount = _resolve_price_per_sqm(product)
        if not only_blank or _price_needs_sqm_fix(product.get("price")):
            product["price"] = amount
        variants = list(product.get("variants") or [])
        if not variants:
            variants = [{}]
        changed = False
        for variant in variants:
            if not isinstance(variant, dict):
                continue
            if only_blank and not _price_needs_sqm_fix(variant.get("price")):
                continue
            variant["price"] = amount
            changed = True
        product["variants"] = variants
        if changed or not only_blank:
            fixed += 1
    return fixed


def _load_products(raw_dir: Path) -> list[dict[str, Any]]:
    files = sorted(raw_dir.glob("*.json"))
    products: list[dict[str, Any]] = []
    for path in files:
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except Exception as exc:  # noqa: BLE001
            print(f"  skip {path.name}: {exc}")
            continue
        if isinstance(data, dict):
            products.append(data)
        else:
            print(f"  skip {path.name}: expected JSON object")
    return products


def _resolve_domain_key(input_dir: Path, products: list[dict[str, Any]]) -> str:
    key = infer_domain_key_from_dir(input_dir)
    if key and key != "unknown":
        return key
    for product in products:
        src = str(product.get("source_url") or "")
        if src:
            return domain_folder_name(src)
    return key or "unknown"


def _count_csv_stats(csv_path: Path) -> dict[str, int]:
    if not csv_path.is_file():
        return {"products": 0, "variants": 0, "image_rows": 0, "rows": 0}
    handles: set[str] = set()
    variants = 0
    image_rows = 0
    rows = 0
    with csv_path.open(newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            rows += 1
            handle = (row.get("Handle") or "").strip()
            if handle:
                handles.add(handle)
            sku = (row.get("Variant SKU") or "").strip()
            opt1 = (row.get("Option1 Value") or "").strip()
            title = (row.get("Title") or "").strip()
            # Variant row: has option value or SKU, or first row with Title
            if sku or opt1 or title:
                variants += 1
            img = (row.get("Image Src") or "").strip()
            if img:
                image_rows += 1
    return {
        "products": len(handles),
        "variants": variants,
        "image_rows": image_rows,
        "rows": rows,
    }


def rebuild(
    input_dir: Path,
    *,
    merge_size_variants: bool = True,
    duplicate_sku_policy: str = "warn",
    rules_path: Path | str | None = None,
    allow_network: bool = False,
    delay: float = 0.5,
    write_into_input: bool = False,
) -> Path:
    """
    Rebuild Shopify CSV from raw_json_backup.

    By default writes under <input>/reprocessed/. When write_into_input=True,
    also refreshes the main <domain>_shopify_import.csv in the input folder
    (used for doorspares regeneration; never touches raw_json_backup).
    """
    input_dir = input_dir.resolve()
    raw_dir = input_dir / "raw_json_backup"
    if not raw_dir.is_dir():
        raise FileNotFoundError(f"raw_json_backup/ not found under {input_dir}")

    out_dir = input_dir if write_into_input else (input_dir / "reprocessed")
    out_dir.mkdir(parents=True, exist_ok=True)

    rules = load_rules(rules_path) if rules_path else {}
    inv = inventory_settings(rules)

    print(f"Input:  {input_dir}")
    print(f"Backup: {raw_dir}")
    print(f"Output: {out_dir}")
    print(f"Network: {'allowed' if allow_network else 'OFF (offline rebuild)'}")
    print(f"merge-size-variants: {'on' if merge_size_variants else 'off'}")
    print(f"duplicate-sku-policy: {duplicate_sku_policy}")
    print(f"rules: {rules_path or '(none)'}")

    print("Loading raw JSON products…")
    products = _load_products(raw_dir)
    raw_file_count = len(list(raw_dir.glob("*.json")))
    print(f"  loaded {len(products)} product(s) from {raw_file_count} file(s)")
    if not products:
        raise RuntimeError("No valid products found in raw_json_backup/")

    # WooCommerce title/handle + gallery-first image cleanup (no re-scrape).
    woo_fixed = 0
    woo_img_fixed = 0
    domain_key_hint = infer_domain_key_from_dir(input_dir)
    force_woo = domain_key_hint in {
        "thepolycarbonatestore",
        "www.thepolycarbonatestore",
    }
    for product in products:
        before_title = str(product.get("title") or "")
        before_handle = str(product.get("handle") or "")
        before_imgs = len(product.get("images") or [])
        html = str(
            product.get("page_html")
            or product.get("html")
            or product.get("debug_html")
            or ""
        )
        method = str(product.get("extraction_method") or "").lower()
        platform = str(product.get("platform") or "")
        force = (
            force_woo
            or platform == "WooCommerce"
            or "woocommerce" in method
        )
        if force:
            resolve_woocommerce_product_images(product, html, force=True)
            apply_woocommerce_image_cap(product)
        apply_woocommerce_title_and_handle(product, html, force=force)
        if product.get("title") != before_title or product.get("handle") != before_handle:
            woo_fixed += 1
        if len(product.get("images") or []) != before_imgs:
            woo_img_fixed += 1
    print(f"  WooCommerce title/handle cleaned: {woo_fixed} product(s)")
    print(f"  WooCommerce images filtered: {woo_img_fixed} product(s)")

    hydrated = _hydrate_cts_prices(products)
    print(f"  CTS pricePerSqm hydrated: {hydrated} product(s)")

    domain_key = _resolve_domain_key(input_dir, products)
    print(f"Domain prefix: {domain_key}_*")

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    log = logging.getLogger("rebuild")

    http = None
    if allow_network:
        from sentivo_extractor.core.http_client import HttpClient

        http = HttpClient(
            user_agent=DEFAULT_USER_AGENT,
            delay_sec=delay,
            retries=2,
            respect_robots=False,
            logger=log,
        )
        print("Running variant merger (with category description fetch)…")
    else:
        print("Running variant merger (offline, http=None)…")

    before = len(products)
    if merge_size_variants:
        products = merge_products_by_base_title(products, log=log, http=http)
        print(f"  merge: {before} → {len(products)} product(s)")
    else:
        print(f"  merge skipped (--merge-size-variants off); {before} product(s)")

    # Re-apply Woo image cap after merge.
    if merge_size_variants and (
        force_woo
        or any(
            str(p.get("platform") or "") == "WooCommerce"
            or "woocommerce" in str(p.get("extraction_method") or "").lower()
            for p in products
        )
    ):
        for product in products:
            html = str(
                product.get("page_html")
                or product.get("html")
                or product.get("debug_html")
                or ""
            )
            resolve_woocommerce_product_images(product, html, force=True)
            apply_woocommerce_image_cap(product)

    if merge_size_variants:
        hydrated = _hydrate_cts_prices(products, only_blank=True)
        print(f"  CTS blank prices filled after merge: {hydrated} product(s)")

    # Post-process rules (optional)
    if rules:
        print("Applying post-process rules…")
        products, pp_report = apply_postprocess(products, rules)
        pp_path = out_dir / prefixed_filename(domain_key, "postprocess_report.csv")
        write_postprocess_report(pp_report, pp_path)
        print(f"  postprocess report → {pp_path}")
        unresolved = pp_report.get("unresolved_vendor_handles") or []
        if unresolved:
            print(f"  unresolved vendors: {len(unresolved)}")

    print(f"Applying duplicate-sku-policy={duplicate_sku_policy}…")
    products, sku_failed, sku_warnings = apply_duplicate_sku_policy(
        products, duplicate_sku_policy
    )
    for w in sku_warnings[:20]:
        print(f"  SKU: {w}")
    if len(sku_warnings) > 20:
        print(f"  … {len(sku_warnings) - 20} more SKU warning(s)")

    allow_dup = duplicate_sku_policy in ("warn", "suffix", "blank", "keep-report")
    # keep-report: never drop for duplicate_sku; warn still uses today's validator
    # (duplicate_sku is blocking) unless keep-report.
    allow_dup_in_validator = duplicate_sku_policy == "keep-report"

    print("Validating products…")
    report = validate_products(products, allow_duplicate_sku=allow_dup_in_validator)
    passed = report["passed"]
    failed = list(report["failed"]) + list(sku_failed)
    summary = report.get("summary") or {}
    print(
        f"  passed={len(passed)} failed={len(failed)} "
        f"errors={summary.get('errors', '?')} warnings={summary.get('warnings', '?')}"
    )

    csv_name = prefixed_filename(domain_key, "shopify_import.csv")
    csv_path = out_dir / csv_name
    print(f"Exporting {csv_path} (utf-8-sig)…")
    export_shopify_csv(
        passed,
        csv_path,
        inventory_tracker=inv["tracker"],
        inventory_policy=inv["policy"],
    )

    final_path = out_dir / prefixed_filename(domain_key, "shopify_import_final.csv")
    if not write_into_input:
        print(f"Exporting {final_path} (utf-8-sig)…")
        export_shopify_csv(
            passed,
            final_path,
            inventory_tracker=inv["tracker"],
            inventory_policy=inv["policy"],
        )
    else:
        final_path = csv_path

    failed_path = out_dir / prefixed_filename(domain_key, "failed_products.csv")
    export_failed_csv(failed, failed_path)
    if failed:
        print(f"  failed products → {failed_path}")
    else:
        print(f"  failed products cleared → {failed_path}")

    # Validation / preimport reports
    try:
        export_validation_report(
            report.get("issues") or [],
            out_dir / prefixed_filename(domain_key, "validation_report.xlsx"),
        )
    except Exception as exc:  # noqa: BLE001
        print(f"  validation report skipped: {exc}")

    preimport = validate_shopify_csv(csv_path, allow_duplicate_sku=allow_dup)
    try:
        write_preimport_validation_report(
            preimport,
            out_dir / prefixed_filename(domain_key, "shopify_pre_import_validation.xlsx"),
        )
    except Exception as exc:  # noqa: BLE001
        print(f"  preimport report skipped: {exc}")

    if duplicate_sku_policy == "keep-report":
        dup_path = out_dir / prefixed_filename(domain_key, "duplicate_skus_report.csv")
        write_duplicate_skus_report(passed, dup_path)
        print(f"  duplicate SKUs report → {dup_path}")

    stats = _count_csv_stats(csv_path)
    print("Done.")
    print(
        f"CSV stats: products={stats['products']} variants={stats['variants']} "
        f"image_rows={stats['image_rows']} (source raw={raw_file_count})"
    )
    print(f"CSV: {csv_path}")
    if final_path != csv_path:
        print(f"Final: {final_path}")
    return final_path if not write_into_input else csv_path


def reprocess(input_dir: Path, *, delay: float = 0.5) -> Path:
    """Back-compat entry: offline rebuild with today's merge/SKU defaults."""
    return rebuild(
        input_dir,
        merge_size_variants=True,
        duplicate_sku_policy="warn",
        rules_path=None,
        allow_network=False,
        delay=delay,
        write_into_input=False,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Offline rebuild from raw_json_backup/ → Shopify CSV + reports. "
            "No network unless --allow-network."
        )
    )
    parser.add_argument(
        "--input",
        required=True,
        help="Path to a domain output folder containing raw_json_backup/",
    )
    parser.add_argument(
        "--merge-size-variants",
        type=_parse_on_off,
        default=True,
        metavar="on|off",
        help="Merge same-base-title PDPs into Size variants (default: on)",
    )
    parser.add_argument(
        "--duplicate-sku-policy",
        default="warn",
        choices=["warn", "suffix", "blank", "fail", "keep-report"],
        help="Duplicate SKU policy (default: warn)",
    )
    parser.add_argument(
        "--rules",
        default="",
        help="Optional postprocess_rules.yaml/json (off unless provided)",
    )
    parser.add_argument(
        "--allow-network",
        action="store_true",
        help="Allow HttpClient for category description fetch during merge",
    )
    parser.add_argument(
        "--write-into-input",
        action="store_true",
        help="Write shopify_import.csv into the input folder (not reprocessed/)",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=0.5,
        help="Seconds between HTTP requests when --allow-network (default: 0.5)",
    )
    args = parser.parse_args(argv)
    configure_stdio_utf8()

    try:
        rebuild(
            Path(args.input),
            merge_size_variants=bool(args.merge_size_variants),
            duplicate_sku_policy=str(args.duplicate_sku_policy),
            rules_path=args.rules or None,
            allow_network=bool(args.allow_network),
            delay=float(args.delay),
            write_into_input=bool(args.write_into_input),
        )
    except Exception as exc:  # noqa: BLE001
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
