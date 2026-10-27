"""
Magento custom-option (priceOptions.optionConfig) → Shopify variants.

Handles MageWorx-dependent custom options on simple Magento PDPs that have
no spConfig/jsonConfig and no CutConfiguratorWidget.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from bs4 import BeautifulSoup

from sentivo_extractor.core.schema import empty_variant
from sentivo_extractor.core.utils import (
    is_blank_price,
    normalize_price,
    sanitize_sku,
    slugify,
    stable_handle,
)

logger = logging.getLogger(__name__)

MAX_CUSTOM_OPTION_VARIANTS = 100
# Cap for synthetic priceOptions script injected into Playwright HTML.
MAX_OPTION_CONFIG_INJECT_BYTES = 2 * 1024 * 1024

_OPTIONS_NAME_RE = re.compile(r"options\[(\d+)\]", re.I)
_CUT_CONFIG_RE = re.compile(r"CutConfiguratorWidget|cutconfiguratorwidget", re.I)
_SP_CONFIG_RE = re.compile(r"""['"]?(?:spConfig|jsonConfig)['"]?\s*:""", re.I)


def has_cut_configurator(html: str) -> bool:
    return bool(_CUT_CONFIG_RE.search(html or ""))


def has_sp_or_json_config(html: str) -> bool:
    return bool(_SP_CONFIG_RE.search(html or ""))


def _balanced_json_object(text: str, start: int) -> str | None:
    if start < 0 or start >= len(text) or text[start] != "{":
        return None
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    return None


def build_price_options_init_script(option_config: dict[str, Any]) -> str | None:
    """
    Build a synthetic text/x-magento-init script containing priceOptions.optionConfig
    in the shape extract_price_options_config already parses. Returns None when the
    payload is empty, not a dict, or larger than MAX_OPTION_CONFIG_INJECT_BYTES.
    """
    if not isinstance(option_config, dict) or not option_config:
        return None
    payload = {
        "#product_addtocart_form": {
            "priceOptions": {
                "optionConfig": option_config,
            }
        }
    }
    try:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError):
        return None
    if len(body.encode("utf-8")) > MAX_OPTION_CONFIG_INJECT_BYTES:
        return None
    return f'<script type="text/x-magento-init">{body}</script>'


def inject_option_config_into_html(
    html: str, option_config: dict[str, Any] | None
) -> str:
    """
    Append a synthetic priceOptions init script to HTML (string only).
    Inserts before </body> when present; otherwise appends. Unchanged on skip.
    """
    if not html or not isinstance(option_config, dict) or not option_config:
        return html
    script = build_price_options_init_script(option_config)
    if not script:
        return html
    lower = html.lower()
    idx = lower.rfind("</body>")
    if idx >= 0:
        return html[:idx] + script + html[idx:]
    return html + script


def extract_price_options_config(html: str) -> dict[str, Any] | None:
    """Return optionConfig dict from priceOptions or optionBase, or None."""
    if not html:
        return None
    # Prefer text/x-magento-init blocks
    for m in re.finditer(
        r'<script[^>]*type=["\']text/x-magento-init["\'][^>]*>(.*?)</script>',
        html,
        re.I | re.S,
    ):
        raw = (m.group(1) or "").strip()
        if "optionConfig" not in raw:
            continue
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(data, dict):
            continue
        form = data.get("#product_addtocart_form")
        if not isinstance(form, dict):
            continue
        for key in ("priceOptions", "optionBase"):
            block = form.get(key)
            if isinstance(block, dict) and isinstance(block.get("optionConfig"), dict):
                oc = block["optionConfig"]
                if oc:
                    return oc
    # Fallback: loose search for "priceOptions" then optionConfig
    for key in ("priceOptions", "optionBase"):
        for m in re.finditer(rf'["\']?{key}["\']?\s*:\s*\{{', html):
            raw = _balanced_json_object(html, m.end() - 1)
            if not raw:
                continue
            try:
                block = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if isinstance(block, dict) and isinstance(block.get("optionConfig"), dict):
                oc = block["optionConfig"]
                if oc:
                    return oc
    return None


def extract_dependency_enabled_by(html: str) -> dict[str, set[str]]:
    """
    MageWorx optionDependency: rules of the form
      if option X !eq value V → hide child values Y
    imply Y are enabled only when X equals V.
    Returns parent_value_id → set(child_value_ids).
    """
    enabled_by: dict[str, set[str]] = {}
    if not html or "optionDependency" not in html:
        return enabled_by

    idx = html.find("optionDependency(")
    while idx >= 0:
        start = idx + len("optionDependency(")
        # skip whitespace
        while start < len(html) and html[start].isspace():
            start += 1
        raw = _balanced_json_object(html, start)
        if raw:
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                data = None
            if isinstance(data, dict):
                rules_raw = data.get("dependencyRulesJson") or data.get("dependencyRules")
                rules: list[Any] = []
                if isinstance(rules_raw, str):
                    try:
                        parsed = json.loads(rules_raw)
                        if isinstance(parsed, list):
                            rules = parsed
                    except json.JSONDecodeError:
                        rules = []
                elif isinstance(rules_raw, list):
                    rules = rules_raw
                for rule in rules:
                    if not isinstance(rule, dict):
                        continue
                    hide = ((rule.get("actions") or {}) if isinstance(rule.get("actions"), dict) else {}).get(
                        "hide"
                    ) or {}
                    if not isinstance(hide, dict):
                        continue
                    child_ids: list[str] = []
                    for hide_spec in hide.values():
                        if not isinstance(hide_spec, dict):
                            continue
                        vals = hide_spec.get("values") or {}
                        if isinstance(vals, dict):
                            child_ids.extend(str(k) for k in vals.keys())
                        elif isinstance(vals, list):
                            child_ids.extend(str(v) for v in vals)
                    for cond in rule.get("conditions") or []:
                        if not isinstance(cond, dict):
                            continue
                        if str(cond.get("type") or "") != "!eq":
                            continue
                        for pv in cond.get("values") or []:
                            key = str(pv)
                            enabled_by.setdefault(key, set()).update(child_ids)
                if enabled_by:
                    return enabled_by
        idx = html.find("optionDependency(", idx + 1)
    return enabled_by


def _clean_option_label(text: str) -> str:
    t = re.sub(r"\s+", " ", (text or "").strip())
    t = re.sub(r"\s*[-–—:]\s*please select\s*$", "", t, flags=re.I).strip()
    t = re.sub(r"\*$", "", t).strip()
    return t


def _option_group_name(text: str) -> str:
    """Title-case option group names while preserving page spelling (Colour vs Color)."""
    cleaned = _clean_option_label(text)
    if not cleaned:
        return "Option"
    return cleaned[:1].upper() + cleaned[1:]


def _value_label_from_dom(text: str) -> str:
    """Strip Magento '+ £price' clutter from radio label text."""
    t = re.sub(r"\s+", " ", (text or "").strip())
    t = re.sub(r"\+\s*[£$€]\s*[\d,]+(?:\.\d+)?.*$", "", t).strip()
    t = re.sub(r"[£$€]\s*[\d,]+(?:\.\d+)?", "", t).strip()
    return t


def parse_dom_option_groups(html: str) -> list[dict[str, Any]]:
    """
    Ordered custom-option groups from radios/selects.
    Each: {option_id, name, value_ids: [str, ...], labels: {vid: label}}
    """
    try:
        soup = BeautifulSoup(html or "", "lxml")
    except Exception:
        return []

    # option_id → {name, order, value_ids, labels}
    groups: dict[str, dict[str, Any]] = {}
    order_counter = 0

    def _ensure(oid: str, name_hint: str = "") -> dict[str, Any]:
        nonlocal order_counter
        g = groups.get(oid)
        if g is None:
            g = {
                "option_id": oid,
                "name": _option_group_name(name_hint) if name_hint else "Option",
                "order": order_counter,
                "value_ids": [],
                "labels": {},
            }
            order_counter += 1
            groups[oid] = g
        elif name_hint and (g["name"] == "Option" or not g["name"]):
            cleaned = _option_group_name(name_hint)
            if cleaned:
                g["name"] = cleaned
        return g

    # Prefer field wrappers that label the option group
    for field in soup.select(
        ".product-options-wrapper .field, #product-options-wrapper .field, "
        ".fieldset .field, form#product_addtocart_form .field, div.field"
    ):
        inputs = field.select(
            "input.product-custom-option, select.product-custom-option, "
            "input[name*='options['], select[name*='options[']"
        )
        if not inputs:
            continue
        label_el = field.select_one(
            ":scope > label, :scope > .label, legend, span.label, label.admin__field-label"
        )
        group_label = ""
        if label_el is not None:
            group_label = label_el.get_text(" ", strip=True)
        # Skip per-value label wrappers (single input whose label is the value itself)
        first_name = str(inputs[0].get("name") or "")
        m = _OPTIONS_NAME_RE.search(first_name)
        if not m:
            continue
        oid = m.group(1)
        # Heuristic: group header contains "please select" or multiple inputs
        is_group_header = bool(
            re.search(r"please select", group_label or "", re.I)
        ) or len(inputs) > 1
        if not is_group_header and group_label:
            # Might still be the option title on a compact layout (e.g. "Colour")
            if re.search(
                r"^(width|colour|color|length|size|thickness|finish|material)\b",
                group_label,
                re.I,
            ):
                is_group_header = True
        if is_group_header:
            g = _ensure(oid, group_label)
        else:
            g = _ensure(oid)

        for el in inputs:
            name = str(el.get("name") or "")
            mm = _OPTIONS_NAME_RE.search(name)
            if not mm or mm.group(1) != oid:
                continue
            if el.name == "select":
                for opt in el.select("option"):
                    vid = str(opt.get("value") or "").strip()
                    if not vid or vid in ("", "0"):
                        continue
                    lab = _value_label_from_dom(opt.get_text(" ", strip=True))
                    if vid not in g["value_ids"]:
                        g["value_ids"].append(vid)
                    if lab:
                        g["labels"][vid] = lab
            else:
                vid = str(el.get("value") or "").strip()
                if not vid:
                    continue
                lab_el = el.find_parent("label")
                if lab_el is None:
                    eid = el.get("id")
                    if eid:
                        lab_el = soup.find("label", attrs={"for": eid})
                lab = _value_label_from_dom(
                    lab_el.get_text(" ", strip=True) if lab_el is not None else ""
                )
                if vid not in g["value_ids"]:
                    g["value_ids"].append(vid)
                if lab and vid not in g["labels"]:
                    g["labels"][vid] = lab

    # Fallback: any remaining custom-option inputs not captured
    for el in soup.select(
        "input.product-custom-option, select.product-custom-option, "
        "input[name*='options['], select[name*='options[']"
    ):
        name = str(el.get("name") or "")
        mm = _OPTIONS_NAME_RE.search(name)
        if not mm:
            continue
        oid = mm.group(1)
        g = _ensure(oid)
        if el.name == "select":
            for opt in el.select("option"):
                vid = str(opt.get("value") or "").strip()
                if not vid or vid in ("", "0"):
                    continue
                if vid not in g["value_ids"]:
                    g["value_ids"].append(vid)
                lab = _value_label_from_dom(opt.get_text(" ", strip=True))
                if lab and vid not in g["labels"]:
                    g["labels"][vid] = lab
        else:
            vid = str(el.get("value") or "").strip()
            if not vid:
                continue
            if vid not in g["value_ids"]:
                g["value_ids"].append(vid)

    ordered = sorted(groups.values(), key=lambda g: g["order"])
    return [g for g in ordered if g["value_ids"]]


def _final_price_amount(node: dict[str, Any]) -> str:
    prices = node.get("prices") if isinstance(node.get("prices"), dict) else {}
    final = prices.get("finalPrice") if isinstance(prices.get("finalPrice"), dict) else {}
    amount = final.get("amount")
    if amount is None:
        return ""
    return normalize_price(amount)


def _node_title(node: dict[str, Any], fallback: str = "") -> str:
    for key in ("title", "name"):
        val = str(node.get(key) or "").strip()
        if val:
            return val
    return fallback


def _sku_token(label: str) -> str:
    slug = slugify(label) or re.sub(r"[^a-z0-9]+", "", (label or "").lower())
    return slug.upper().replace("-", "") if slug else ""


def _build_variant_sku(base_sku: str, labels: list[str]) -> str:
    tokens = [_sku_token(x) for x in labels if x]
    tokens = [t for t in tokens if t]
    base = sanitize_sku(base_sku) or "SKU"
    if not tokens:
        return base
    return sanitize_sku(f"{base}-{'-'.join(tokens)}") or base


def _value_allowed(
    vid: str,
    selected_parent_vids: list[str],
    enabled_by: dict[str, set[str]],
    group_vids: set[str],
) -> bool:
    if not enabled_by or not selected_parent_vids:
        return True
    # Union of children enabled by any selected parent
    allowed: set[str] = set()
    for pv in selected_parent_vids:
        allowed |= enabled_by.get(pv, set())
    if not (allowed & group_vids):
        # No dependency targets this group → leave unconstrained
        return True
    return vid in allowed


def build_custom_option_variants(
    *,
    option_config: dict[str, Any],
    groups: list[dict[str, Any]],
    enabled_by: dict[str, set[str]],
    base_sku: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """
    Returns (options, variants). Price = finalPrice of the last group value
    that carries a non-blank finalPrice (typically Length).
    """
    if not groups or not option_config:
        return [], []

    # Enrich labels/titles from optionConfig
    enriched: list[dict[str, Any]] = []
    for g in groups:
        oid = str(g["option_id"])
        cfg = option_config.get(oid) or option_config.get(int(oid) if oid.isdigit() else oid)
        if not isinstance(cfg, dict):
            cfg = {}
        values: list[dict[str, Any]] = []
        for vid in g["value_ids"]:
            node = cfg.get(vid) or cfg.get(int(vid) if str(vid).isdigit() else vid)
            if not isinstance(node, dict):
                node = {}
            title = _node_title(node, g.get("labels", {}).get(vid, "") or str(vid))
            price = _final_price_amount(node) if node else ""
            values.append({"id": str(vid), "title": title, "price": price})
        if not values:
            continue
        enriched.append(
            {
                "option_id": oid,
                "name": g.get("name") or "Option",
                "values": values,
            }
        )

    if not enriched:
        return [], []

    options_out: list[dict[str, Any]] = []
    for g in enriched:
        titles: list[str] = []
        for v in g["values"]:
            t = v["title"]
            if t and t not in titles:
                titles.append(t)
        options_out.append({"name": g["name"], "values": titles})

    variants: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, ...]] = set()

    def recurse(idx: int, selected_ids: list[str], selected_labels: list[str]) -> None:
        if len(variants) >= MAX_CUSTOM_OPTION_VARIANTS:
            return
        if idx >= len(enriched):
            labels = list(selected_labels) + [""] * 3
            # Price from last selected value that has a price, walking backwards
            price = ""
            for i in range(len(selected_ids) - 1, -1, -1):
                group = enriched[i]
                vid = selected_ids[i]
                for v in group["values"]:
                    if v["id"] == vid and not is_blank_price(v.get("price")):
                        price = v["price"]
                        break
                if price:
                    break
            key = tuple(labels[:3])
            if key in seen_keys:
                return
            seen_keys.add(key)
            v = empty_variant()
            v["option1"] = labels[0] or "Default Title"
            v["option2"] = labels[1] if len(enriched) > 1 else ""
            v["option3"] = labels[2] if len(enriched) > 2 else ""
            v["price"] = price
            v["sku"] = _build_variant_sku(base_sku, selected_labels)
            v["available"] = True
            variants.append(v)
            return

        group = enriched[idx]
        group_vids = {v["id"] for v in group["values"]}
        for val in group["values"]:
            if not _value_allowed(val["id"], selected_ids, enabled_by, group_vids):
                continue
            recurse(
                idx + 1,
                selected_ids + [val["id"]],
                selected_labels + [val["title"]],
            )

    recurse(0, [], [])
    return options_out, variants


def try_expand_custom_option_variants(
    product: dict[str, Any],
    html: str,
    *,
    logger: logging.Logger | None = None,
) -> dict[str, Any] | None:
    """
    If eligible, return a copy of product with options/variants from priceOptions.
    On any failure or zero variants return None (caller keeps original).
    """
    log = logger or logging.getLogger(__name__)
    if not product or not html:
        return None
    try:
        if has_cut_configurator(html):
            return None
        if has_sp_or_json_config(html):
            return None
        option_config = extract_price_options_config(html)
        if not option_config:
            return None
        groups = parse_dom_option_groups(html)
        if not groups:
            return None
        if len(groups) > 3:
            log.warning(
                "[MagentoOptions] %s has %s option groups (>3); skipping custom-option expand",
                product.get("handle")
                or stable_handle(str(product.get("title") or ""), str(product.get("source_url") or "")),
                len(groups),
            )
            return None

        enabled_by = extract_dependency_enabled_by(html)
        base_sku = str(
            product.get("sku")
            or ((product.get("variants") or [{}])[0] or {}).get("sku")
            or ""
        )
        options, variants = build_custom_option_variants(
            option_config=option_config,
            groups=groups,
            enabled_by=enabled_by,
            base_sku=base_sku,
        )
        if not variants:
            log.warning(
                "[MagentoOptions] parse produced 0 variants; falling back to single variant"
            )
            return None

        out = dict(product)
        out["options"] = options
        out["variants"] = variants[:MAX_CUSTOM_OPTION_VARIANTS]
        # Keep product-level price from DOM path when already set; else first variant.
        if is_blank_price(out.get("price")) and variants:
            out["price"] = variants[0].get("price") or ""
        out["extraction_method"] = (
            str(out.get("extraction_method") or "magento_product_dom")
            + "+custom_options"
        )
        out["variant_engine_source"] = "Magento Custom Options"

        handle = str(out.get("handle") or "").strip() or stable_handle(
            str(out.get("title") or ""), str(out.get("source_url") or "")
        )
        opt_names = "/".join(o.get("name") or "Option" for o in options)
        log.info(
            "[MagentoOptions] %s -> %s variants (options: %s)",
            handle,
            len(out["variants"]),
            opt_names,
        )
        return out
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "[MagentoOptions] custom-option expand failed (%s); falling back to single variant",
            exc,
        )
        return None
