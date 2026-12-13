"""Read seed CSV with optional metadata columns."""

from __future__ import annotations

import csv
import re
from pathlib import Path
from typing import Any

OPTIONAL_FIELDS = (
    "department",
    "source_name",
    "vendor",
    "product_type",
    "tags",
    "currency",
    "expected_count",
    "priority",
)

SEED_FIELDS = ("url", "type", *OPTIONAL_FIELDS)


_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://")


def normalize_seed_url(raw: str) -> str:
    """
    Make any pasted URL usable: strip quotes/whitespace, add https:// when the
    scheme is missing, and turn protocol-relative (//host/x) into https.
    Returns "" when the value cannot be a URL.
    """
    u = (raw or "").strip().strip("\"'").strip()
    if not u or " " in u:
        return ""
    if u.startswith("//"):
        u = "https:" + u
    elif not _SCHEME_RE.match(u):
        u = "https://" + u.lstrip("/")
    host = u.split("://", 1)[1].split("/", 1)[0]
    if "." not in host and host.lower() != "localhost":
        return ""
    return u


def _finalize_rows(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    """Normalize URLs, drop invalid rows, dedupe by URL (first row wins)."""
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for row in rows:
        url = normalize_seed_url(row.get("url", ""))
        if not url:
            continue
        key = url.rstrip("/").lower()
        if key in seen:
            continue
        seen.add(key)
        row["url"] = url
        row.setdefault("type", "auto")
        if not row["type"]:
            row["type"] = "auto"
        out.append(row)
    return out


def read_seed_csv(path: Path) -> list[dict[str, str]]:
    """
    Return list of seed rows with lowercased keys.
    Required: url. Optional: type + OPTIONAL_FIELDS.
    """
    path = Path(path)
    rows: list[dict[str, str]] = []
    with path.open(newline="", encoding="utf-8-sig") as f:
        sample = f.read(4096)
        f.seek(0)
        # Headered CSV?
        has_header = "url" in sample.lower().split("\n", 1)[0]
        if has_header:
            reader = csv.DictReader(f)
            for row in reader:
                cleaned = {
                    (k or "").strip().lower(): (v or "").strip()
                    for k, v in row.items()
                    if k
                }
                if cleaned.get("url"):
                    rows.append(cleaned)
        else:
            for line in f:
                line = line.strip()
                if not line or line.lower().startswith("url"):
                    continue
                rows.append({"url": line.split(",")[0].strip(), "type": "auto"})
    return _finalize_rows(rows)


def seed_metadata(seed: dict[str, str]) -> dict[str, Any]:
    """Extract metadata to merge into normalized products."""
    meta: dict[str, Any] = {}
    for key in OPTIONAL_FIELDS:
        val = (seed.get(key) or "").strip()
        if not val:
            continue
        if key == "tags":
            meta["tags"] = [t.strip() for t in val.split(",") if t.strip()]
        elif key == "expected_count":
            try:
                meta["expected_count"] = int(float(val))
            except ValueError:
                meta["expected_count"] = val
        else:
            meta[key] = val
    return meta


def apply_seed_metadata(product: dict[str, Any], meta: dict[str, Any]) -> dict[str, Any]:
    """Fill empty product fields from seed metadata; merge tags."""
    if not meta:
        return product
    for key in ("department", "vendor", "product_type", "currency", "source_name"):
        if meta.get(key) and not product.get(key):
            product[key] = meta[key]
    if meta.get("vendor") and not product.get("brand"):
        product["brand"] = meta["vendor"]
    if meta.get("tags"):
        existing = product.get("tags") or []
        if isinstance(existing, str):
            existing = [t.strip() for t in existing.split(",") if t.strip()]
        merged = list(existing)
        for t in meta["tags"]:
            if t not in merged:
                merged.append(t)
        product["tags"] = merged
    # Cross-listed Magento category paths collected during slug dedupe.
    memberships = meta.get("category_memberships") or []
    if memberships:
        existing_m = product.get("category_memberships") or []
        if isinstance(existing_m, str):
            existing_m = [existing_m]
        merged_m = list(existing_m)
        for path in memberships:
            p = str(path or "").strip()
            if p and p not in merged_m:
                merged_m.append(p)
        product["category_memberships"] = merged_m
        tags = product.get("tags") or []
        if isinstance(tags, str):
            tags = [t.strip() for t in tags.split(",") if t.strip()]
        else:
            tags = list(tags)
        for path in merged_m:
            slug = path.rstrip("/").rsplit("/", 1)[-1]
            if slug.endswith(".html"):
                slug = slug[: -len(".html")]
            tag = f"category:{slug}"
            if tag not in tags:
                tags.append(tag)
        product["tags"] = tags
    if meta.get("priority"):
        product["priority"] = meta["priority"]
    if meta.get("expected_count") is not None:
        product["expected_count"] = meta["expected_count"]
    if meta.get("source_name"):
        product["source_name"] = meta["source_name"]
    return product
