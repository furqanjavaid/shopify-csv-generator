"""Unit tests for Magento platform detection boundaries."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def test_detect_magento_false_on_shopify_image_png():
    from sentivo_extractor.core.platform_detector import detect_magento

    shopify_like = """
    <html><head>
      <meta name="generator" content="Shopify">
      <script>window.Shopify = {shop: "doorspares"};</script>
      <link rel="preload" as="image" href="https://cdn.shopify.com/s/files/1/x/image/png">
    </head>
    <body>
      <div class="shopify-section">
        <img src="https://cdn.shopify.com/s/files/1/product/image/png" alt="hinge">
      </div>
    </body></html>
    """
    assert detect_magento(shopify_like) is False
    assert detect_magento(shopify_like, url="https://www.doorspares.com/") is False


def test_detect_magento_true_on_real_magento_html():
    from sentivo_extractor.core.platform_detector import detect_magento

    magento_html = """
    <html><head>
      <meta name="generator" content="Magento">
      <script src="/static/version1234/frontend/Magento/luma/en_US/requirejs/require.js"></script>
      <script type="text/x-magento-init">{"*":{"Magento_Ui/js/core/app":{}}}</script>
    </head>
    <body class="catalog-product-view">
      <div data-mage-init='{"Mage.Cookies":{}}'></div>
      <script>Mage.Cookies = {};</script>
    </body></html>
    """
    assert detect_magento(magento_html) is True


def test_html_indicates_shopify_reuses_fingerprint_signals():
    from sentivo_extractor.core.platform_fingerprint import (
        collect_shopify_html_signals,
        html_indicates_shopify,
    )

    html = (
        '<html><script>window.Shopify = {}; Shopify.theme = {};</script>'
        '<link href="https://cdn.shopify.com/s/files/1/x.css">'
        '<div class="shopify-section"></div></html>'
    )
    signals = collect_shopify_html_signals(html)
    assert "window.Shopify" in signals
    assert "cdn.shopify.com" in signals
    assert "shopify-section" in signals
    assert html_indicates_shopify(html) is True
