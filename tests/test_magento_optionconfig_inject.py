"""MageWorx optionConfig injection into Magento Playwright HTML."""

from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path
from unittest.mock import AsyncMock

from sentivo_extractor.decision_engine.magento_browser import MagentoBrowserPool
from sentivo_extractor.extractors.magento_custom_options import (
    MAX_OPTION_CONFIG_INJECT_BYTES,
    build_price_options_init_script,
    extract_price_options_config,
    inject_option_config_into_html,
)
from sentivo_extractor.extractors.magento_extractor import MagentoExtractor

FIXTURES = Path(__file__).parent / "fixtures"


def _rmbac_option_config() -> dict:
    html = (FIXTURES / "magento_custom_options_rmbac.html").read_text(encoding="utf-8")
    oc = extract_price_options_config(html)
    assert oc is not None
    return oc


def test_inject_builds_parseable_price_options_shape():
    oc = {"198": {"735": {"title": "50mm", "prices": {"finalPrice": {"amount": 0}}}}}
    html = "<html><body><div id='product_addtocart_form'>x</div></body></html>"
    out = inject_option_config_into_html(html, oc)
    assert out != html
    assert 'type="text/x-magento-init"' in out
    assert out.index("text/x-magento-init") < out.index("</body>")
    parsed = extract_price_options_config(out)
    assert parsed is not None
    assert "198" in parsed
    assert parsed["198"]["735"]["title"] == "50mm"


def test_inject_skipped_when_config_empty_or_oversized():
    html = "<html><body>hi</body></html>"
    assert inject_option_config_into_html(html, None) == html
    assert inject_option_config_into_html(html, {}) == html
    huge = {"k": "x" * (MAX_OPTION_CONFIG_INJECT_BYTES + 100)}
    assert build_price_options_init_script(huge) is None
    assert inject_option_config_into_html(html, huge) == html


def test_injected_rmbac_config_yields_16_variants():
    """Strip fixture priceOptions, re-inject via helper → MagentoExtractor gets 16."""
    raw = (FIXTURES / "magento_custom_options_rmbac.html").read_text(encoding="utf-8")
    oc = extract_price_options_config(raw)
    assert oc is not None
    stripped = re.sub(
        r'<script[^>]*type=["\']text/x-magento-init["\'][^>]*>.*?</script>',
        "",
        raw,
        flags=re.I | re.S,
    )
    assert extract_price_options_config(stripped) is None
    restored = inject_option_config_into_html(stripped, oc)
    assert extract_price_options_config(restored) is not None

    product = MagentoExtractor().extract(
        "https://www.theglazingshop.co.uk/rmbac.html",
        restored,
        context={"logger": logging.getLogger("inject_test")},
    )
    assert product is not None
    assert len(product["variants"]) == 16
    prices = {
        (v["option1"], v["option2"], v["option3"]): v["price"]
        for v in product["variants"]
    }
    assert prices[("50mm", "White", "3m")] == "53.70"
    assert prices[("50mm", "White", "5m")] == "87.50"
    assert prices[("60mm", "Brown", "6m")] == "123.76"


def test_maybe_read_calls_registry_only_when_gate_true():
    async def _run() -> None:
        pool = MagentoBrowserPool(logger=logging.getLogger("inject_gate"))
        page = AsyncMock()
        page.evaluate = AsyncMock(
            side_effect=[True, {"198": {"735": {"title": "50mm"}}}]
        )
        pool._page = page
        cfg = await pool._maybe_read_mageworx_option_config()
        assert cfg == {"198": {"735": {"title": "50mm"}}}
        assert page.evaluate.await_count == 2

    asyncio.run(_run())


def test_maybe_read_skips_registry_when_cutconfigurator_gate_false():
    async def _run() -> None:
        pool = MagentoBrowserPool(logger=logging.getLogger("inject_cut"))
        page = AsyncMock()
        page.evaluate = AsyncMock(return_value=False)
        pool._page = page
        cfg = await pool._maybe_read_mageworx_option_config()
        assert cfg is None
        assert page.evaluate.await_count == 1

    asyncio.run(_run())


def test_maybe_read_no_inject_path_when_registry_missing_or_throws():
    async def _run() -> None:
        pool = MagentoBrowserPool(logger=logging.getLogger("inject_miss"))
        page = AsyncMock()
        page.evaluate = AsyncMock(side_effect=[True, None])
        pool._page = page
        assert await pool._maybe_read_mageworx_option_config() is None

        page2 = AsyncMock()
        page2.evaluate = AsyncMock(side_effect=[True, RuntimeError("boom")])
        pool._page = page2
        assert await pool._maybe_read_mageworx_option_config() is None

    asyncio.run(_run())


def test_fetch_page_injects_when_eligible(caplog):
    async def _run() -> None:
        pool = MagentoBrowserPool(logger=logging.getLogger("inject_fetch"))
        page = AsyncMock()
        base_html = (
            "<html><body>"
            "<form id='product_addtocart_form'>"
            "<input class='product-custom-option' name='options[198]' value='735'/>"
            "</form>"
            "</body></html>"
        )
        oc = _rmbac_option_config()

        async def _evaluate(script, *args, **kwargs):
            del args, kwargs
            s = str(script)
            if "CutConfiguratorWidget" in s and "product-custom-option" in s:
                return True
            if "mageworxOptionBase" in s or "uiRegistry" in s:
                return oc
            return None

        page.goto = AsyncMock()
        page.wait_for_load_state = AsyncMock()
        page.wait_for_timeout = AsyncMock()
        page.wait_for_function = AsyncMock(side_effect=Exception("no cut configurator"))
        page.evaluate = AsyncMock(side_effect=_evaluate)
        page.content = AsyncMock(return_value=base_html)
        pool._page = page
        pool._warmed = True
        pool._read_cut_configurator_pricing = AsyncMock(return_value=None)  # type: ignore[method-assign]

        with caplog.at_level(logging.INFO):
            result = await pool._fetch_page(
                "https://www.theglazingshop.co.uk/rmbac.html", timeout_ms=5000
            )
        html = result["html"]
        assert extract_price_options_config(html) is not None
        assert "priceOptions" in html
        assert any(
            "[MagentoOptions] injected optionConfig" in r.message
            for r in caplog.records
        )

    asyncio.run(_run())


def test_fetch_page_unchanged_when_gate_false():
    async def _run() -> None:
        pool = MagentoBrowserPool(logger=logging.getLogger("inject_fetch_skip"))
        page = AsyncMock()
        base_html = "<html><body><p>no options</p></body></html>"

        async def _evaluate(script, *args, **kwargs):
            del args, kwargs
            s = str(script)
            if "product-custom-option" in s:
                return False
            raise AssertionError("registry evaluate must not run when gate is false")

        page.goto = AsyncMock()
        page.wait_for_load_state = AsyncMock()
        page.wait_for_timeout = AsyncMock()
        page.wait_for_function = AsyncMock(side_effect=Exception("skip"))
        page.evaluate = AsyncMock(side_effect=_evaluate)
        page.content = AsyncMock(return_value=base_html)
        pool._page = page
        pool._warmed = True
        pool._read_cut_configurator_pricing = AsyncMock(return_value=None)  # type: ignore[method-assign]

        result = await pool._fetch_page("https://example.com/p", timeout_ms=5000)
        assert result["html"] == base_html
        assert page.content.await_count == 1

    asyncio.run(_run())
