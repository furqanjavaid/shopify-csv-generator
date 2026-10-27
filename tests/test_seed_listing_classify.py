"""Seed LISTING vs PRODUCT classification and listing expansion."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
FIXTURES = Path(__file__).parent / "fixtures"


def test_magento_listing_fixture_classifies_and_expands_three_products():
    from sentivo_extractor.core.product_discovery import (
        classify_seed_page,
        expand_listing_seed_product_urls,
    )

    html = (FIXTURES / "magento_listing_3_items.html").read_text(encoding="utf-8")
    seed = (
        "https://www.theglazingshop.co.uk/product-range/"
        "sunwood-timber-glazing/rafter-bars.html"
    )
    assert classify_seed_page(html, seed) == "LISTING"

    with patch(
        "sentivo_extractor.core.product_discovery.time.sleep",
        return_value=None,
    ):
        found = expand_listing_seed_product_urls(
            seed,
            initial_html=html,
            max_products=50,
            max_pages=1,
        )

    assert len(found) == 3
    assert seed not in found
    assert all("rafter-" in u and u.endswith(".html") for u in found)
    assert any("rafter-main-bar-aluminium-capped" in u for u in found)


def test_magento_product_fixture_stays_product():
    from sentivo_extractor.core.product_discovery import classify_seed_page

    html = (FIXTURES / "magento_product_pdp.html").read_text(encoding="utf-8")
    url = "https://www.sheetplastics.co.uk/clear-acrylic/3mm-clear-acrylic-cut-to-size"
    assert classify_seed_page(html, url) == "PRODUCT"


def test_fetch_failure_falls_back_to_direct_extract_product():
    """Classify/fetch failure → PRODUCT (direct extract path)."""
    from sentivo_extractor.core.product_discovery import (
        classify_seed_page,
        fetch_seed_html_via_strategies,
    )

    assert classify_seed_page("", "https://example.com/x.html") == "PRODUCT"
    assert classify_seed_page("short", "https://example.com/x.html") == "PRODUCT"

    with patch(
        "sentivo_extractor.core.http_client.fetch_with_strategies",
        side_effect=ConnectionError("RemoteDisconnected"),
    ):
        try:
            html = fetch_seed_html_via_strategies(
                "https://example.com/maybe-listing.html"
            )
        except ConnectionError:
            html = ""
    # On failure callers treat as PRODUCT; empty HTML classifies as PRODUCT.
    assert classify_seed_page(html, "https://example.com/maybe-listing.html") == (
        "PRODUCT"
    )


def test_discover_all_listing_seed_expands_not_direct_extract():
    """Crawler seed routing: LISTING expands; does not enqueue the listing URL."""
    from sentivo_extractor.core.crawler import UniversalCrawler

    listing_html = (FIXTURES / "magento_listing_3_items.html").read_text(
        encoding="utf-8"
    )
    seed = (
        "https://www.theglazingshop.co.uk/product-range/"
        "sunwood-timber-glazing/rafter-bars.html"
    )

    crawler = UniversalCrawler(
        options={
            "output": str(ROOT / "tests" / "_tmp_seed_out"),
            "max_products_per_domain": 50,
            "respect_robots": False,
            "delay": 0,
        }
    )

    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.text = listing_html

    with patch(
        "sentivo_extractor.core.http_client.fetch_with_strategies",
        return_value=fake_resp,
    ):
        with patch.object(
            crawler,
            "_detect_seed_platform",
            return_value="Magento",
        ):
            with patch(
                "sentivo_extractor.core.product_discovery.time.sleep",
                return_value=None,
            ):
                urls = crawler._discover_all(
                    [{"url": seed, "type": "auto"}]
                )

    assert seed not in urls
    assert canonicalize_not_listing(urls, seed)
    assert len(urls) == 3


def canonicalize_not_listing(urls, seed):
    from sentivo_extractor.core.product_discovery import canonicalize_product_url

    seed_c = canonicalize_product_url(seed)
    return all(canonicalize_product_url(u) != seed_c for u in urls)
