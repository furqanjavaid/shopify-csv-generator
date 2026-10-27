"""Magento priceOptions custom-option → priced variants."""

from __future__ import annotations

from pathlib import Path

import pytest

from sentivo_extractor.extractors.magento_custom_options import (
    try_expand_custom_option_variants,
)
from sentivo_extractor.extractors.magento_extractor import MagentoExtractor

FIXTURES = Path(__file__).parent / "fixtures"


def _load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def _price_map(product: dict) -> dict[tuple[str, ...], str]:
    out: dict[tuple[str, ...], str] = {}
    for v in product.get("variants") or []:
        key = (
            str(v.get("option1") or ""),
            str(v.get("option2") or ""),
            str(v.get("option3") or ""),
        )
        out[key] = str(v.get("price") or "")
    return out


def test_rmbac_builds_16_variants_with_verified_prices(caplog):
    import logging

    html = _load("magento_custom_options_rmbac.html")
    url = (
        "https://www.theglazingshop.co.uk/product-range/sunwood-timber-glazing/"
        "rafter-bars/rafter-main-bar-aluminium-capped.html"
    )
    with caplog.at_level(logging.INFO):
        product = MagentoExtractor().extract(
            url, html, context={"logger": logging.getLogger("magento_opts")}
        )
    assert product is not None
    assert [o["name"] for o in product["options"]] == ["Width", "Colour", "Length"]
    assert len(product["variants"]) == 16

    prices = _price_map(product)
    assert prices[("50mm", "White", "3m")] == "53.70"
    assert prices[("50mm", "White", "5m")] == "87.50"
    assert prices[("60mm", "Brown", "6m")] == "123.76"

    skus = {v["sku"] for v in product["variants"]}
    assert "RMBAC-50MM-WHITE-3M" in skus
    assert "RMBAC-60MM-BROWN-6M" in skus
    assert len(skus) == 16

    assert any(
        "[MagentoOptions]" in r.message and "16 variants" in r.message
        for r in caplog.records
    )


def test_pvc_colour_x_length_variants():
    html = _load("magento_custom_options_pvc.html")
    product = MagentoExtractor().extract(
        "https://www.theglazingshop.co.uk/pvc-capped.html", html
    )
    assert product is not None
    assert [o["name"] for o in product["options"]] == ["Colour", "Length"]
    assert len(product["variants"]) == 6  # 2 colours × 3 lengths
    prices = _price_map(product)
    assert prices[("White", "2m", "")] == "16.04"
    assert prices[("Brown", "6m", "")] == "48.29"
    assert product["variants"][0]["sku"].startswith("SNAP-")


def test_hip_colour_x_length_with_dependency():
    html = _load("magento_custom_options_hip.html")
    product = MagentoExtractor().extract(
        "https://www.theglazingshop.co.uk/hip-rafter.html", html
    )
    assert product is not None
    assert [o["name"] for o in product["options"]] == ["Colour", "Length"]
    # Dependency: White→3 lengths, Brown→3 lengths; duplicate titles collapse to 6
    assert len(product["variants"]) == 6
    prices = _price_map(product)
    assert prices[("White", "4m", "")] == "94.15"
    assert prices[("Brown", "6m", "")] == "144.50"


def test_spconfig_still_uses_old_path(caplog):
    import logging

    html = r"""
    <html><body>
      <h1>PE1000 Black Rod</h1>
      <script>
      {
        "#product_addtocart_form": {
          "configurable": {
            "spConfig": {
              "attributes": {
                "139": {
                  "id": "139",
                  "code": "diameter",
                  "label": "Diameter",
                  "options": [
                    {"id": "13", "label": "30mm", "products": ["2588"]},
                    {"id": "16", "label": "40mm", "products": ["2589"]}
                  ],
                  "position": "0"
                }
              },
              "optionPrices": {
                "2588": {"finalPrice": {"amount": 12.5}},
                "2589": {"finalPrice": {"amount": 15}}
              },
              "index": {"2588": {"139": "13"}, "2589": {"139": "16"}},
              "sku": {"2588": "PE-30", "2589": "PE-40"},
              "images": [],
              "productId": "2658"
            }
          }
        }
      }
      </script>
    </body></html>
    """
    with caplog.at_level(logging.INFO):
        product = MagentoExtractor().extract(
            "https://www.aiplastics.com/p/rod",
            html,
            context={"logger": logging.getLogger("magento_sp")},
        )
    assert product is not None
    assert len(product["variants"]) == 2
    assert product["variants"][0]["option1"] == "30mm"
    assert product["variants"][0]["sku"] == "PE-30"
    assert not any("[MagentoOptions]" in r.message for r in caplog.records)


def test_cut_configurator_present_keeps_single_variant():
    html = _load("magento_custom_options_rmbac.html")
    html = html.replace(
        "</body>",
        "<script>window.CutConfiguratorWidget = {vm: true};</script></body>",
    )
    product = MagentoExtractor().extract(
        "https://www.theglazingshop.co.uk/rmbac.html", html
    )
    assert product is not None
    assert len(product["variants"]) == 1
    assert (product["variants"][0].get("option1") or "") in ("", "Default Title")
    assert "custom_options" not in str(product.get("extraction_method") or "")


def test_parse_failure_falls_back_to_single_variant(caplog):
    import logging

    html = _load("magento_custom_options_rmbac.html")
    # Break priceOptions JSON so expand cannot parse optionConfig → keep DOM single variant.
    html = html.replace('"priceOptions"', '"priceOptionsBroken"')
    html = html.replace("optionDependency(", "optionDependencyX(")

    with caplog.at_level(logging.WARNING):
        product = MagentoExtractor().extract(
            "https://www.theglazingshop.co.uk/rmbac.html",
            html,
            context={"logger": logging.getLogger("magento_fb")},
        )
    assert product is not None
    assert len(product["variants"]) == 1
    assert product["variants"][0].get("sku") == "RMBAC"
    assert "custom_options" not in str(product.get("extraction_method") or "")


def test_expand_helper_returns_none_on_zero_variants(caplog):
    import logging

    product = {
        "title": "X",
        "sku": "X1",
        "handle": "x",
        "source_url": "https://example.com/x",
        "variants": [{"sku": "X1", "price": "1.00", "option1": "Default Title"}],
        "price": "1.00",
        "extraction_method": "magento_product_dom",
    }
    # priceOptions present but no DOM option groups
    html = """
    <html><body><h1>X</h1>
    <script type="text/x-magento-init">
    {"#product_addtocart_form":{"priceOptions":{"optionConfig":{"1":{"2":{"prices":{"finalPrice":{"amount":1}},"title":"A"}}}}}}
    </script>
    </body></html>
    """
    with caplog.at_level(logging.WARNING):
        out = try_expand_custom_option_variants(
            product, html, logger=logging.getLogger("magento_z")
        )
    assert out is None
