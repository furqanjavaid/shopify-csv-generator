"""Unit tests for postprocess rules engine and keep-report SKU policy."""

from __future__ import annotations

from sentivo_extractor.core.postprocess import (
    apply_postprocess,
    inventory_settings,
)
from sentivo_extractor.core.shopify_preimport import (
    apply_duplicate_sku_policy,
    build_duplicate_skus_report,
    remove_exact_repeat_variants,
)


def test_supplier_name_stripping_and_neutral_phrase():
    products = [
        {
            "handle": "a",
            "title": "Hinge from Example Store",
            "description_html": "<p>Buy at Example Store today.</p>",
            "vendor": "Acme",
            "brand": "Acme",
            "images": [{"src": "https://cdn.example/x.jpg", "alt": "Example Store hinge"}],
            "variants": [{"sku": "1", "option1": "Default Title", "price": "1.00"}],
        }
    ]
    rules = {
        "supplier_names": ["Example Store"],
        "supplier_neutral_phrase": "our store",
    }
    out, report = apply_postprocess(products, rules)
    assert "Example Store" not in out[0]["title"]
    assert "our store" in out[0]["title"].lower() or "from our store" in out[0]["title"].lower()
    assert "Example Store" not in out[0]["description_html"]
    assert "Example Store" not in (out[0]["images"][0].get("alt") or "")
    assert report["replacements"]


def test_link_rewrite_product_and_non_product():
    products = [
        {
            "handle": "a",
            "title": "A",
            "description_html": (
                '<p><a href="https://www.example-store.com/products/other-hinge">Other</a> '
                '<a href="https://www.example-store.com/collections/all">All</a> '
                '<a href="https://cdn.example/file.pdf">PDF</a></p>'
            ),
            "vendor": "Acme",
            "variants": [{"sku": "1", "price": "1.00"}],
            "images": [],
        }
    ]
    rules = {"link_rewrite": {"domains": ["www.example-store.com", "example-store.com"]}}
    out, _ = apply_postprocess(products, rules)
    html = out[0]["description_html"]
    assert 'href="/products/other-hinge"' in html
    assert "collections/all" not in html  # unwrapped
    assert "All" in html
    assert "https://cdn.example/file.pdf" in html  # PDF untouched


def test_inventory_and_tags_from_rules():
    assert inventory_settings({}) == {"tracker": "shopify", "policy": "deny"}
    assert inventory_settings({"inventory": {"tracker": "", "policy": "continue"}}) == {
        "tracker": "",
        "policy": "continue",
    }
    products = [
        {
            "handle": "a",
            "title": "A",
            "description_html": "<p>Enough description text here.</p>",
            "vendor": "Acme",
            "tags": ["x", "y"],
            "variants": [{"sku": "1", "price": "1.00"}],
            "images": [{"src": "https://cdn.example/x.jpg"}],
        }
    ]
    out, report = apply_postprocess(products, {"tags": "empty"})
    assert out[0]["tags"] == []
    assert report["blank_tags"] is True


def test_exact_repeat_variant_removal():
    products = [
        {
            "handle": "a",
            "variants": [
                {"sku": "S1", "option1": "Red", "option2": "", "option3": ""},
                {"sku": "S1", "option1": "Red", "option2": "", "option3": ""},
                {"sku": "S1", "option1": "Blue", "option2": "", "option3": ""},
            ],
        }
    ]
    out, removed = remove_exact_repeat_variants(products)
    assert removed == 1
    assert len(out[0]["variants"]) == 2


def test_challenge_html_detection():
    from sentivo_extractor.core.price_sources import (
        html_looks_like_product_price_page,
        is_challenge_or_blocked_html,
        parse_prices_from_html,
    )

    challenge = "<html><head><title>Just a moment...</title></head><body></body></html>"
    assert is_challenge_or_blocked_html(challenge)
    assert not html_looks_like_product_price_page(challenge)
    parsed = parse_prices_from_html(challenge, {"html": {}, "regex": {}})
    assert parsed["notes"] == "challenge_page"
    good = (
        '<div class="#product-price"><span class="dualPrice dp_detail">'
        '<span class="firstPriceValue">£12.00</span>'
        '<span class="secondPriceValue">£10.00</span></span></div>'
    )
    assert html_looks_like_product_price_page(good)
    got = parse_prices_from_html(
        good,
        {
            "html": {
                "scope_selector": "#product-price",
                "price_incl_selector": ".firstPriceValue",
                "price_excl_selector": ".secondPriceValue",
            },
            "regex": {},
        },
    )
    assert got["price_incl"] == "12.00"
    assert got["price_excl"] == "10.00"
    not_found = "<html><head><title>404 Not Found – Door Spares</title></head></html>"
    assert parse_prices_from_html(not_found, {"html": {}, "regex": {}})[
        "notes"
    ] == "product_page_404"


def test_keep_report_never_drops_or_changes_sku():
    products = [
        {
            "handle": "a",
            "title": "A",
            "variants": [
                {"sku": "DUP", "option1": "1", "option2": "", "option3": ""},
                {"sku": "DUP", "option1": "1", "option2": "", "option3": ""},  # exact repeat
            ],
        },
        {
            "handle": "b",
            "title": "B",
            "variants": [{"sku": "DUP", "option1": "1", "option2": "", "option3": ""}],
        },
    ]
    kept, failed, warnings = apply_duplicate_sku_policy(products, "keep-report")
    assert failed == []
    assert len(kept) == 2
    assert kept[0]["variants"][0]["sku"] == "DUP"
    assert all(v.get("sku") == "DUP" for p in kept for v in p["variants"])
    # exact repeat removed inside product a
    assert len(kept[0]["variants"]) == 1
    report = build_duplicate_skus_report(kept)
    assert any(r["SKU"] == "DUP" for r in report)
