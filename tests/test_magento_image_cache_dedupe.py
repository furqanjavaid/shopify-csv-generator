"""Magento /cache/<hash>/ image URL dedupe."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def test_magento_cache_sizes_collapse_to_one():
    from sentivo_extractor.core.image_engine import (
        ProductionImageEngine,
        dedupe_key,
    )

    base = "https://www.theglazingshop.co.uk"
    a = (
        f"{base}/media/catalog/product/cache/c68e9bbb2d73eded5f4972f8e568886c/"
        "s/u/sunwood_hip_rafter_copy_1.jpg"
    )
    b = (
        f"{base}/media/catalog/product/cache/dd4850ad4231b6306bceadf38a0bbeed/"
        "s/u/sunwood_hip_rafter_copy_1.jpg"
    )
    c = (
        f"{base}/media/catalog/product/cache/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/"
        "s/u/sunwood_hip_rafter_copy_1.jpg?width=200"
    )
    assert dedupe_key(a) == dedupe_key(b) == dedupe_key(c)

    engine = ProductionImageEngine(verify=False)
    product = {
        "source_url": f"{base}/product",
        "platform": "Magento",
        "images": [
            {"src": a, "alt": "1"},
            {"src": b, "alt": "2"},
            {"src": c, "alt": "3"},
        ],
        "variants": [],
    }
    result = engine.process(url=f"{base}/product", product=product, html="")
    srcs = [i["src"] for i in result.images]
    assert len(srcs) == 1
    assert srcs[0] == a  # first occurrence kept
    assert result.images[0]["position"] == 1


def test_different_magento_images_stay_separate():
    from sentivo_extractor.core.image_engine import ProductionImageEngine, dedupe_key

    base = "https://www.theglazingshop.co.uk/media/catalog/product"
    img1 = f"{base}/cache/c68e9bbb2d73eded5f4972f8e568886c/s/u/sunwood_a.jpg"
    img1b = f"{base}/cache/dd4850ad4231b6306bceadf38a0bbeed/s/u/sunwood_a.jpg"
    img2 = f"{base}/cache/c68e9bbb2d73eded5f4972f8e568886c/s/u/sunwood_b.jpg"
    assert dedupe_key(img1) == dedupe_key(img1b)
    assert dedupe_key(img1) != dedupe_key(img2)

    engine = ProductionImageEngine(verify=False)
    product = {
        "source_url": "https://www.theglazingshop.co.uk/p",
        "images": [
            {"src": img1},
            {"src": img1b},
            {"src": img2},
        ],
        "variants": [],
    }
    result = engine.process(
        url="https://www.theglazingshop.co.uk/p", product=product, html=""
    )
    srcs = [i["src"] for i in result.images]
    assert len(srcs) == 2
    assert srcs[0] == img1
    assert srcs[1] == img2
    assert [i["position"] for i in result.images] == [1, 2]


def test_non_magento_urls_untouched_by_cache_strip():
    from sentivo_extractor.core.image_engine import ProductionImageEngine, dedupe_key

    # Same filename under different /cache/ hashes but NOT Magento catalog path
    # (e.g. CDN or unrelated) — keys must stay distinct if path differs only by
    # a non-catalog cache segment without /media/catalog/product/.
    woo_a = "https://cdn.example.com/wp-content/uploads/2024/cache/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/photo.jpg"
    woo_b = "https://cdn.example.com/wp-content/uploads/2024/cache/bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb/photo.jpg"
    # Without Magento catalog marker, 32-hex cache strip does not apply.
    assert dedupe_key(woo_a) != dedupe_key(woo_b)

    engine = ProductionImageEngine(verify=False)
    product = {
        "source_url": "https://shop.example.com/mug",
        "images": [{"src": woo_a}, {"src": woo_b}],
        "variants": [],
    }
    result = engine.process(
        url="https://shop.example.com/mug", product=product, html=""
    )
    assert len(result.images) == 2
    assert [i["position"] for i in result.images] == [1, 2]


def test_magento_positions_renumbered_after_dedupe():
    from sentivo_extractor.core.image_engine import ProductionImageEngine

    base = "https://www.theglazingshop.co.uk/media/catalog/product"
    product = {
        "source_url": "https://www.theglazingshop.co.uk/p",
        "images": [
            {
                "src": f"{base}/cache/c68e9bbb2d73eded5f4972f8e568886c/a/a/one.jpg",
                "position": 5,
            },
            {
                "src": f"{base}/cache/dd4850ad4231b6306bceadf38a0bbeed/a/a/one.jpg",
                "position": 6,
            },
            {
                "src": f"{base}/cache/c68e9bbb2d73eded5f4972f8e568886c/b/b/two.jpg",
                "position": 9,
            },
            {
                "src": f"{base}/cache/ffffffffffffffffffffffffffffffff/b/b/two.jpg",
                "position": 10,
            },
            {
                "src": f"{base}/cache/c68e9bbb2d73eded5f4972f8e568886c/c/c/three.jpg",
                "position": 11,
            },
        ],
        "variants": [],
    }
    result = ProductionImageEngine(verify=False).process(
        url="https://www.theglazingshop.co.uk/p",
        product=product,
        html="",
    )
    assert len(result.images) == 3
    assert [i["position"] for i in result.images] == [1, 2, 3]
    assert result.images[0]["src"].endswith("/a/a/one.jpg") or "/a/a/one.jpg" in (
        result.images[0]["src"]
    )
