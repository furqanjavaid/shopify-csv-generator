"""Regression: Shopify .js prices are cents; products.json dollar strings are not."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def test_shopify_js_prices_are_cents():
    from sentivo_extractor.extractors.shopify_extractor import ShopifyExtractor

    js_payload = {
        "title": "Door Closer",
        "handle": "door-closer",
        "body_html": "<p>Heavy duty</p>",
        "vendor": "DoorSpares",
        "product_type": "Hardware",
        "tags": [],
        "options": [{"name": "Title", "values": ["Default"]}],
        "images": [{"src": "https://cdn.example.com/closer.jpg", "alt": ""}],
        "variants": [
            {
                "sku": "DC-1",
                "barcode": "",
                "option1": "Default",
                "option2": None,
                "option3": None,
                "price": 60101,
                "compare_at_price": 65000,
                "inventory_quantity": 3,
                "available": True,
                "grams": 500,
            }
        ],
    }
    raw = ShopifyExtractor().extract(
        "https://shop.example.com/products/door-closer",
        context={"shopify_json": js_payload, "shopify_prices_in_cents": True},
    )
    assert raw is not None
    assert raw["variants"][0]["price"] == "601.01"
    assert raw["variants"][0]["compare_at_price"] == "650.00"


def test_shopify_products_json_prices_untouched():
    from sentivo_extractor.extractors.shopify_extractor import ShopifyExtractor

    products_json_payload = {
        "title": "Door Closer",
        "handle": "door-closer",
        "body_html": "<p>Heavy duty</p>",
        "vendor": "DoorSpares",
        "product_type": "Hardware",
        "tags": [],
        "options": [{"name": "Title", "values": ["Default"]}],
        "images": [{"src": "https://cdn.example.com/closer.jpg", "alt": ""}],
        "variants": [
            {
                "sku": "DC-1",
                "price": "601.01",
                "compare_at_price": "650.00",
                "available": True,
            }
        ],
    }
    raw = ShopifyExtractor().extract(
        "https://shop.example.com/products/door-closer",
        context={"shopify_json": products_json_payload},
    )
    assert raw is not None
    assert raw["variants"][0]["price"] == "601.01"
    assert raw["variants"][0]["compare_at_price"] == "650.00"
