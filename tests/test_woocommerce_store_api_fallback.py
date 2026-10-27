"""WooCommerce Store API fallback when sitemap yields 0 product URLs."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _resp(status: int, payload, *, total_pages: int = 1):
    r = MagicMock()
    r.status_code = status
    r.headers = {"X-WP-TotalPages": str(total_pages)}
    r.json.return_value = payload
    r.text = "[]"
    return r


def test_woocommerce_store_api_fallback_when_sitemap_empty():
    """
    Store API runs when category found URLs and sitemap found 0;
    results merge/dedupe. Skipped when sitemap found URLs or platform != WooCommerce.
    """
    from sentivo_extractor.core.product_discovery import (
        clear_sitemap_failure_cache,
        discover_domain_products,
    )

    # --- Case 1: category 3 + sitemap 0 → Store API runs, merge + dedupe ---
    clear_sitemap_failure_cache()
    seed = "https://livsupplies.co.uk/"
    cat_html = """
    <html><body>
      <a href="/product/alpha/">Alpha</a>
      <a href="/product/beta/">Beta</a>
      <a href="/product/gamma/">Gamma</a>
    </body></html>
    """

    def get_text_liv(url: str) -> str:
        if url.rstrip("/").endswith("livsupplies.co.uk") or url == seed:
            return cat_html
        if url.endswith("robots.txt"):
            return "User-agent: *\nSitemap: https://livsupplies.co.uk/sitemap.xml\n"
        if url.endswith("sitemap.xml"):
            return """<?xml version="1.0"?><urlset>
              <url><loc>https://livsupplies.co.uk/about</loc></url>
            </urlset>"""
        return "<html></html>"

    api_calls: list[str] = []

    def fake_fetch(url, **kwargs):
        api_calls.append(url)
        assert "wp-json/wc/store/v1/products" in url
        return _resp(
            200,
            [
                {"permalink": "https://livsupplies.co.uk/product/alpha/"},
                {"permalink": "https://livsupplies.co.uk/product/delta/"},
                {"permalink": "https://livsupplies.co.uk/product/epsilon/"},
            ],
            total_pages=1,
        )

    with patch(
        "sentivo_extractor.core.http_client.fetch_with_strategies",
        side_effect=fake_fetch,
    ):
        with patch(
            "sentivo_extractor.core.product_discovery.time.sleep",
            return_value=None,
        ):
            result = discover_domain_products(
                seed,
                get_text_liv,
                platform="WooCommerce",
                max_products=50,
                follow_sitemaps=True,
            )

    assert api_calls, "Store API must run when sitemap yields 0 product URLs"
    urls = result["product_urls"]
    # Discovery canonicalizes trailing slashes off product paths.
    normalized = {u.rstrip("/") for u in urls}
    for expected in (
        "https://livsupplies.co.uk/product/alpha",
        "https://livsupplies.co.uk/product/beta",
        "https://livsupplies.co.uk/product/gamma",
        "https://livsupplies.co.uk/product/delta",
        "https://livsupplies.co.uk/product/epsilon",
    ):
        assert expected in normalized
    assert sum(1 for u in urls if u.rstrip("/").endswith("/product/alpha")) == 1
    assert any("woocommerce_store_api_products:" in n for n in result["notes"])

    # --- Case 2: sitemap found products → Store API must NOT run ---
    clear_sitemap_failure_cache()

    def get_text_sitemap(url: str) -> str:
        if url.rstrip("/").endswith("woo.example") or url == "https://woo.example/":
            return """<html><body>
              <a href="/product/one/">One</a>
            </body></html>"""
        if url.endswith("robots.txt"):
            return "User-agent: *\nSitemap: https://woo.example/sitemap.xml\n"
        if url.endswith("sitemap.xml"):
            return """<?xml version="1.0"?><urlset>
              <url><loc>https://woo.example/product/from-sitemap/</loc></url>
            </urlset>"""
        return "<html></html>"

    with patch(
        "sentivo_extractor.core.http_client.fetch_with_strategies",
    ) as fetch_mock:
        result2 = discover_domain_products(
            "https://woo.example/",
            get_text_sitemap,
            platform="WooCommerce",
            max_products=20,
            follow_sitemaps=True,
        )

    fetch_mock.assert_not_called()
    assert any(
        u.rstrip("/").endswith("/product/from-sitemap")
        for u in result2["product_urls"]
    )
    assert not any(
        "woocommerce_store_api_products:" in n for n in result2["notes"]
    )

    # --- Case 3: non-WooCommerce → Store API must NOT run ---
    clear_sitemap_failure_cache()

    def get_text_custom(url: str) -> str:
        if url.endswith("robots.txt"):
            return "User-agent: *\n"
        if url.endswith("sitemap.xml"):
            return """<?xml version="1.0"?><urlset>
              <url><loc>https://custom.example/about</loc></url>
            </urlset>"""
        return "<html><body><a href='/page'>x</a></body></html>"

    with patch(
        "sentivo_extractor.core.http_client.fetch_with_strategies",
    ) as fetch_mock2:
        result3 = discover_domain_products(
            "https://custom.example/",
            get_text_custom,
            platform="Custom",
            max_products=10,
            follow_sitemaps=True,
        )

    fetch_mock2.assert_not_called()
    assert result3["platform"] == "Custom"
    assert not any("woocommerce_store_api" in n for n in result3["notes"])
