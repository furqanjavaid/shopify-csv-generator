"""
Optional post-processing rules applied after extraction / during offline rebuild.

Rules are loaded from a YAML/JSON file only when explicitly passed (--rules).
No supplier-specific values live in this module.
"""

from __future__ import annotations

import csv
import json
import re
from collections import Counter, defaultdict
from copy import deepcopy
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

try:
    import yaml  # type: ignore
except Exception:  # noqa: BLE001
    yaml = None  # type: ignore


DEFAULT_INVENTORY = {
    "tracker": "shopify",
    "policy": "deny",
}


def load_rules(path: Path | str | None) -> dict[str, Any]:
    if not path:
        return {}
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"Rules file not found: {p}")
    text = p.read_text(encoding="utf-8-sig")
    suffix = p.suffix.lower()
    if suffix in {".yaml", ".yml"}:
        if yaml is None:
            raise RuntimeError(
                "PyYAML is required to load .yaml rules files. "
                "Install pyyaml or pass a .json rules file."
            )
        data = yaml.safe_load(text) or {}
    else:
        data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("Rules file must contain a mapping/object at the top level")
    return data


def inventory_settings(rules: dict[str, Any] | None) -> dict[str, str]:
    """Return inventory tracker/policy; defaults match today's hardcoded exporter."""
    rules = rules or {}
    inv = rules.get("inventory")
    if not isinstance(inv, dict):
        return dict(DEFAULT_INVENTORY)
    tracker = inv.get("tracker", DEFAULT_INVENTORY["tracker"])
    policy = inv.get("policy", DEFAULT_INVENTORY["policy"])
    # Explicit empty string means "not tracked".
    if tracker is None:
        tracker = DEFAULT_INVENTORY["tracker"]
    if policy is None or str(policy).strip() == "":
        policy = DEFAULT_INVENTORY["policy"]
    return {
        "tracker": str(tracker),
        "policy": str(policy).strip().lower() or "deny",
    }


def blank_tags(rules: dict[str, Any] | None) -> bool:
    tags = (rules or {}).get("tags")
    if tags is None:
        return False
    if isinstance(tags, str):
        return tags.strip().lower() in {"empty", "blank", "clear"}
    if isinstance(tags, dict):
        return str(tags.get("mode") or tags.get("value") or "").strip().lower() in {
            "empty",
            "blank",
            "clear",
        }
    return False


def _tidy_whitespace(text: str) -> str:
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r" ?([,.;:!?])", r"\1", text)
    text = re.sub(r"\(\s+\)", "", text)
    text = re.sub(r"\s+\n", "\n", text)
    return text.strip()


def _apply_regex_to_text(
    text: str,
    pattern: str,
    replacement: str,
    *,
    flags: int = re.I,
) -> tuple[str, int]:
    if not text or not pattern:
        return text, 0
    rx = re.compile(pattern, flags)
    new_text, n = rx.subn(replacement, text)
    if n:
        new_text = _tidy_whitespace(new_text) if "<" not in new_text else new_text
    return new_text, n


def _strip_supplier_from_prose(text: str, name: str, neutral: str) -> tuple[str, int]:
    if not text or not name:
        return text, 0
    esc = re.escape(name)
    total = 0
    # Prefer preserving preposition: "at Door Spares" → "at our store"
    for pat, repl in (
        (rf"\b(at|from|by)\s+{esc}\b", rf"\1 {neutral}"),
        (rf"\b{esc}\b", ""),
    ):
        text, n = _apply_regex_to_text(text, pat, repl)
        total += n
    if total:
        # Tidy orphaned punctuation / double spaces (plain text and HTML text nodes)
        text = re.sub(r" {2,}", " ", text)
        text = re.sub(r"\s+([,.;:!?])", r"\1", text)
        text = re.sub(r"\(\s*\)", "", text)
        text = re.sub(r">\s+<", "><", text)
        if "<" not in text:
            text = text.strip()
    return text, total


def _rewrite_links(html: str, domains: list[str]) -> tuple[str, int]:
    if not html or not domains:
        return html, 0
    domain_set = {d.lower().lstrip(".") for d in domains if d}
    if not domain_set:
        return html, 0
    count = 0

    def repl(match: re.Match[str]) -> str:
        nonlocal count
        full = match.group(0)
        href = match.group(1) or ""
        inner = match.group(2) if match.lastindex and match.lastindex >= 2 else ""
        try:
            parsed = urlparse(href)
        except Exception:
            return full
        host = (parsed.netloc or "").lower()
        if host.startswith("www."):
            host_bare = host[4:]
        else:
            host_bare = host
        if host_bare not in domain_set and host not in domain_set:
            return full
        path = parsed.path or ""
        # Never touch PDFs / datasheets
        if ".pdf" in path.lower() or ".pdf" in href.lower():
            return full
        m_prod = re.search(r"/products/([^/?#]+)", path, re.I)
        if m_prod:
            count += 1
            return f'<a href="/products/{m_prod.group(1)}">{inner}</a>'
        # Non-product source-domain link: unwrap, keep text
        count += 1
        return inner

    # Simple <a href="...">...</a> (non-greedy inner)
    new_html = re.sub(
        r'<a\b[^>]*\bhref\s*=\s*["\']([^"\']+)["\'][^>]*>(.*?)</a>',
        repl,
        html,
        flags=re.I | re.S,
    )
    return new_html, count


def _brand_from_title(title: str, known_brands: list[str]) -> str:
    title = (title or "").strip()
    if not title or not known_brands:
        return ""
    best = ""
    for brand in known_brands:
        b = brand.strip()
        if not b:
            continue
        if title.lower().startswith(b.lower()) and len(b) > len(best):
            best = b
    return best


def apply_postprocess(
    products: list[dict[str, Any]],
    rules: dict[str, Any] | None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """
    Apply rules to a deep copy of products.
    Returns (products, report_payload).
    """
    rules = rules or {}
    out = [deepcopy(p) for p in products if isinstance(p, dict)]
    replacements: list[dict[str, Any]] = []
    vendor_before = Counter(
        str(p.get("vendor") or p.get("brand") or "").strip() for p in out
    )

    # Collect known brands for vendor derivation (all current vendors + brands)
    known_brands = sorted(
        {
            str(p.get("vendor") or "").strip()
            for p in out
            if str(p.get("vendor") or "").strip()
        }
        | {
            str(p.get("brand") or "").strip()
            for p in out
            if str(p.get("brand") or "").strip()
        },
        key=len,
        reverse=True,
    )

    field_map = {
        "Title": "title",
        "Body (HTML)": "description_html",
        "Image Alt Text": "_image_alts",
        "Vendor": "vendor",
    }

    def record(field: str, before: str, after: str, n: int = 1) -> None:
        if n <= 0 or before == after:
            return
        key = (field, before[:120], after[:120])
        for row in replacements:
            if (row["field"], row["before"], row["after"]) == key:
                row["count"] += n
                return
        replacements.append(
            {
                "field": field,
                "before": before[:120],
                "after": after[:120],
                "count": n,
            }
        )

    # text_replacements
    for rule in rules.get("text_replacements") or []:
        if not isinstance(rule, dict):
            continue
        pattern = str(rule.get("pattern") or "")
        replacement = str(rule.get("replacement") if rule.get("replacement") is not None else "")
        fields = rule.get("fields") or ["Title", "Body (HTML)", "Image Alt Text", "Vendor"]
        for product in out:
            for field in fields:
                key = field_map.get(field)
                if not key:
                    continue
                if key == "_image_alts":
                    for img in product.get("images") or []:
                        if not isinstance(img, dict):
                            continue
                        before = str(img.get("alt") or "")
                        after, n = _apply_regex_to_text(before, pattern, replacement)
                        if n:
                            img["alt"] = after
                            record(field, before, after, n)
                else:
                    before = str(product.get(key) or "")
                    after, n = _apply_regex_to_text(before, pattern, replacement)
                    if n:
                        product[key] = after
                        if key == "vendor":
                            product["brand"] = after
                        record(field, before, after, n)

    # supplier_names strip
    supplier_names = [
        str(x).strip()
        for x in (rules.get("supplier_names") or [])
        if str(x).strip()
    ]
    neutral = str(
        (rules.get("supplier_neutral_phrase") or rules.get("neutral_phrase") or "our store")
    ).strip() or "our store"
    # Strip supplier names from prose fields only — Vendor is handled below.
    for name in supplier_names:
        for product in out:
            for field, key in (
                ("Title", "title"),
                ("Body (HTML)", "description_html"),
            ):
                before = str(product.get(key) or "")
                after, n = _strip_supplier_from_prose(before, name, neutral)
                if n:
                    product[key] = after
                    record(field, before, after, n)
            for img in product.get("images") or []:
                if not isinstance(img, dict):
                    continue
                before = str(img.get("alt") or "")
                after, n = _strip_supplier_from_prose(before, name, neutral)
                if n:
                    img["alt"] = after
                    record("Image Alt Text", before, after, n)

    # link_rewrite
    link_cfg = rules.get("link_rewrite") or {}
    domains: list[str] = []
    if isinstance(link_cfg, dict):
        domains = [
            str(d).strip()
            for d in (link_cfg.get("domains") or link_cfg.get("source_domains") or [])
            if str(d).strip()
        ]
    elif isinstance(link_cfg, list):
        domains = [str(d).strip() for d in link_cfg if str(d).strip()]
    if domains:
        for product in out:
            before = str(product.get("description_html") or "")
            after, n = _rewrite_links(before, domains)
            if n:
                product["description_html"] = after
                record("Body (HTML) link_rewrite", before[:80], after[:80], n)

    # vendor_map + derive (before blanking supplier vendors)
    vendor_map = rules.get("vendor_map") or {}
    if not isinstance(vendor_map, dict):
        vendor_map = {}
    unresolved: list[str] = []
    supplier_lower = {n.lower() for n in supplier_names}
    # Brands usable for title-prefix matching — exclude supplier names
    derive_brands = [
        b for b in known_brands if b.lower() not in supplier_lower and len(b) >= 2
    ]
    for product in out:
        vendor = str(product.get("vendor") or product.get("brand") or "").strip()
        mapped = None
        for src, dst in vendor_map.items():
            if vendor.lower() == str(src).lower():
                mapped = str(dst)
                break
        if mapped is not None:
            if vendor != mapped:
                record("Vendor", vendor, mapped, 1)
            product["vendor"] = mapped
            product["brand"] = mapped
            continue
        # If vendor contains/equals a supplier name, derive real brand
        vendor_is_supplier = any(
            s and (vendor.lower() == s or s in vendor.lower()) for s in supplier_lower
        )
        if vendor_is_supplier:
            brand = str(product.get("brand") or "").strip()
            if brand and brand.lower() not in supplier_lower:
                product["vendor"] = brand
                record("Vendor", vendor, brand, 1)
            else:
                derived = _brand_from_title(
                    str(product.get("title") or ""), derive_brands
                )
                if derived and derived.lower() not in supplier_lower:
                    product["vendor"] = derived
                    product["brand"] = derived
                    record("Vendor", vendor, derived, 1)
                else:
                    product["vendor"] = ""
                    product["brand"] = ""
                    record("Vendor", vendor, "", 1)
                    unresolved.append(str(product.get("handle") or ""))
        elif supplier_names:
            # Also strip accidental supplier substrings left in non-supplier vendors
            before = vendor
            after = before
            n_total = 0
            for name in supplier_names:
                after, n = _strip_supplier_from_prose(after, name, neutral)
                n_total += n
            if n_total and after != before:
                product["vendor"] = after
                record("Vendor", before, after, n_total)

    if blank_tags(rules):
        for product in out:
            before = product.get("tags")
            if before:
                record("Tags", str(before)[:80], "", 1)
            product["tags"] = []

    vendor_after = Counter(
        str(p.get("vendor") or p.get("brand") or "").strip() for p in out
    )
    report = {
        "replacements": replacements,
        "vendor_before": dict(vendor_before),
        "vendor_after": dict(vendor_after),
        "unresolved_vendor_handles": sorted(set(unresolved)),
        "inventory": inventory_settings(rules),
        "blank_tags": blank_tags(rules),
    }
    return out, report


def write_postprocess_report(report: dict[str, Any], path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = report.get("replacements") or []
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(
            f, fieldnames=["field", "before", "after", "count"]
        )
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
        # Vendor summary section as extra rows with field marker
        writer.writerow(
            {
                "field": "# vendor_before",
                "before": json.dumps(report.get("vendor_before") or {}, ensure_ascii=False),
                "after": "",
                "count": "",
            }
        )
        writer.writerow(
            {
                "field": "# vendor_after",
                "before": json.dumps(report.get("vendor_after") or {}, ensure_ascii=False),
                "after": "",
                "count": "",
            }
        )
        unresolved = report.get("unresolved_vendor_handles") or []
        if unresolved:
            writer.writerow(
                {
                    "field": "# unresolved_vendor_handles",
                    "before": ", ".join(unresolved),
                    "after": "",
                    "count": len(unresolved),
                }
            )
    return path
