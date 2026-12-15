"""Optional datasheet PDF downloader (off by default)."""

from __future__ import annotations

import csv
import logging
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

from sentivo_extractor.core.disk_cache import DiskHttpCache

log = logging.getLogger("sentivo_extractor.datasheets")

MAP_COLUMNS = ["Handle", "original_url", "local_file_name", "status"]


def find_pdf_urls(product: dict[str, Any], base_url: str = "") -> list[str]:
    urls: list[str] = []
    seen: set[str] = set()

    def add(u: str) -> None:
        u = (u or "").strip()
        if not u:
            return
        if base_url:
            u = urljoin(base_url, u)
        if not u.lower().endswith(".pdf") and ".pdf?" not in u.lower() and ".pdf#" not in u.lower():
            # still allow CDN paths that include .pdf
            if ".pdf" not in u.lower():
                return
        if u in seen:
            return
        seen.add(u)
        urls.append(u)

    body = str(product.get("description_html") or "")
    for m in re.finditer(r'href\s*=\s*["\']([^"\']+)["\']', body, re.I):
        add(m.group(1))
    for m in re.finditer(r'https?://[^\s\"\'<>]+\.pdf[^\s\"\'<>]*', body, re.I):
        add(m.group(0))

    downloads = product.get("downloads") or []
    if isinstance(downloads, list):
        for item in downloads:
            if isinstance(item, str):
                add(item)
            elif isinstance(item, dict):
                add(str(item.get("url") or item.get("href") or item.get("src") or ""))
    elif isinstance(downloads, str):
        add(downloads)
    return urls


def _is_pdf(body: bytes, content_type: str) -> bool:
    if body[:4] == b"%PDF":
        return True
    ct = (content_type or "").lower()
    if "pdf" in ct:
        return True
    return False


def download_datasheets(
    products: list[dict[str, Any]],
    output_dir: Path,
    http: Any,
    *,
    delay_sec: float = 1.0,
    max_retries: int = 4,
    cache_dir: Path | None = None,
) -> list[dict[str, str]]:
    """
    Download PDFs into output_dir/datasheets/. Skips existing files and duplicate URLs.
    Never modifies CSV links.
    """
    ds_dir = Path(output_dir) / "datasheets"
    ds_dir.mkdir(parents=True, exist_ok=True)
    cache = DiskHttpCache(cache_dir) if cache_dir else None
    rows: list[dict[str, str]] = []
    url_seen: set[str] = set()

    for product in products:
        if not isinstance(product, dict):
            continue
        handle = str(product.get("handle") or "product").strip() or "product"
        source_url = str(product.get("source_url") or "")
        base = ""
        if source_url:
            p = urlparse(source_url)
            base = f"{p.scheme}://{p.netloc}"
        pdfs = find_pdf_urls(product, base_url=base)
        file_index = 0
        for url in pdfs:
            if url in url_seen:
                rows.append(
                    {
                        "Handle": handle,
                        "original_url": url,
                        "local_file_name": "",
                        "status": "skipped_duplicate_url",
                    }
                )
                continue
            url_seen.add(url)
            file_index += 1
            local_name = f"{handle}.pdf" if file_index == 1 else f"{handle}-{file_index}.pdf"
            local_path = ds_dir / local_name
            if local_path.is_file() and local_path.stat().st_size > 0:
                rows.append(
                    {
                        "Handle": handle,
                        "original_url": url,
                        "local_file_name": local_name,
                        "status": "skipped_exists",
                    }
                )
                continue

            body: bytes | None = None
            content_type = ""
            status = "failed"
            last_err = ""
            for attempt in range(1, max_retries + 1):
                try:
                    if cache is not None:
                        hit = cache.get(url)
                        if hit is not None:
                            body, meta = hit
                            content_type = str(meta.get("content_type") or "")
                            if _is_pdf(body, content_type):
                                status = "ok_cache"
                                break
                    time.sleep(delay_sec if attempt == 1 else min(60.0, delay_sec * (2 ** (attempt - 1))))
                    resp = http.get(url)
                    code = int(getattr(resp, "status_code", 200) or 200)
                    if code == 429:
                        last_err = "HTTP 429"
                        continue
                    if code >= 400:
                        last_err = f"HTTP {code}"
                        continue
                    body = resp.content if hasattr(resp, "content") else bytes(resp.text or "", "utf-8")
                    content_type = str(resp.headers.get("Content-Type") or "")
                    if not _is_pdf(body or b"", content_type):
                        last_err = "not_a_pdf"
                        body = None
                        continue
                    if cache is not None and body is not None:
                        cache.put(url, body, status=code, content_type=content_type)
                    status = "ok"
                    break
                except Exception as exc:  # noqa: BLE001
                    last_err = str(exc)
                    if "429" in last_err.lower():
                        time.sleep(min(60.0, delay_sec * (2 ** (attempt - 1))))
                        continue
            if body and status.startswith("ok"):
                local_path.write_bytes(body)
                rows.append(
                    {
                        "Handle": handle,
                        "original_url": url,
                        "local_file_name": local_name,
                        "status": status,
                    }
                )
            else:
                rows.append(
                    {
                        "Handle": handle,
                        "original_url": url,
                        "local_file_name": "",
                        "status": f"failed:{last_err or 'unknown'}",
                    }
                )
                log.warning("Datasheet failed %s %s: %s", handle, url, last_err)
    return rows


def write_datasheet_map(path: Path, rows: list[dict[str, str]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=MAP_COLUMNS)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") for k in MAP_COLUMNS})
    return path
