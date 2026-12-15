# Sentivo Universal Product Extractor

Modular pipeline: **audit → pilot QA → full extract**.

## Pilot (recommended before mass extract)

```bash
python -m sentivo_extractor extract \
  --input input/seed_urls.csv \
  --output output/pilot/ \
  --use-playwright true \
  --pilot true \
  --pilot-size-per-domain 20 \
  --check-image-urls true \
  --qa-sample-size-per-domain 20 \
  --duplicate-sku-policy warn \
  --min-coverage-percent 90
```

## Full extraction

```bash
python -m sentivo_extractor extract \
  --input input/seed_urls.csv \
  --output output/ \
  --use-playwright true \
  --max-products-per-domain 500 \
  --check-image-urls true
```

## Audit

```bash
python -m sentivo_extractor audit --input input/seed_urls.csv --output output/audit/
```

## QA outputs

| File | Purpose |
|------|---------|
| `qa/sample_review.xlsx` | Manual review + `approved` / `manual_review_notes` |
| `shopify_pre_import_validation.xlsx` | Shopify CSV structural checks |
| `production_summary.xlsx` | Overview, coverage, errors, yellow/red |
| `run_summary.json` | Machine-readable summary |

GUI path unchanged: `python main.py` (no CLI flags).

## Offline rebuild (no network)

Regenerate Shopify CSV + reports from `raw_json_backup/` without creating an HttpClient:

```bash
python -m sentivo_extractor rebuild --input path/to/domain_output \
  --merge-size-variants on \
  --duplicate-sku-policy warn

# Doorspares-style rebuild (no size merge; keep duplicate SKUs; apply rules):
python -m sentivo_extractor.scripts.reprocess --input path/to/domain_output \
  --merge-size-variants off \
  --duplicate-sku-policy keep-report \
  --rules path/to/postprocess_rules.yaml \
  --write-into-input
```

| Option | Default | Notes |
|--------|---------|-------|
| `--merge-size-variants` | `on` | `off` keeps one handle per scraped product |
| `--duplicate-sku-policy` | `warn` | New: `keep-report` never drops/changes SKUs; removes exact-repeat variant rows only; writes `duplicate_skus_report.csv` |
| `--rules` | none | Optional post-process YAML/JSON (off unless passed) |
| `--allow-network` | false | Opt-in category fetch during merge |
| `--write-into-input` | false | Write `*_shopify_import.csv` into the input folder |

## Post-process rules file (`--rules`)

Supplier-specific values live only in the rules file. Example (neutral names):

```yaml
supplier_names:
  - "Example Store"
  - "examplestore.com"
supplier_neutral_phrase: "our store"
link_rewrite:
  domains:
    - "www.example-store.com"
    - "example-store.com"
vendor_map: {}
inventory:
  tracker: ""          # empty = not tracked
  policy: continue     # deny | continue
tags: empty
price_sources:
  enabled: true
  product_js: true
  render: playwright   # or http (static HTML only)
  render_wait_ms: 2500
  variant_url_param: variant
  html:
    scope_selector: "#product-price"
    price_incl_selector: ".firstPriceValue"
    price_excl_selector: ".secondPriceValue"
  regex:
    price_incl: "£\\s*([0-9,]+(?:\\.[0-9]+)?)\\s*incl\\s*VAT"
    price_excl: "£\\s*([0-9,]+(?:\\.[0-9]+)?)\\s*excl\\s*VAT"
  cents_attributes:
    price_incl: "data-wpd-variant-price"
    compare_incl: "data-wpd-variant-compare-at-price"
```

Also accepted by `extract` via `--rules`. Default extract behaviour is unchanged when omitted.

## Scrape only missing products

```bash
python -m sentivo_extractor scrape-missing --input path/to/domain_output \
  --base-url https://www.example-store.com \
  --discover-only

python -m sentivo_extractor scrape-missing --input path/to/domain_output \
  --base-url https://www.example-store.com
```

Matches site catalog to `raw_json_backup` by product id, URL path, and variant SKU sets (not handle strings alone). Retries checkpoint `failed_urls` / `retry_queue`. Existing raw JSON files are never overwritten.

`extract --scrape-missing-only true` retries previously failed URLs and skips full merge/export after gap-fill.

## Ex-VAT prices (optional)

```bash
python -m sentivo_extractor extract-ex-vat \
  --input path/to/domain_output \
  --rules path/to/postprocess_rules.yaml
```

Writes `sku_source_prices.csv` + coverage report. Does **not** change `Variant Price` in the Shopify CSV. If excl VAT is not present in the fetched HTML/JSON, the coverage report says so — values are not calculated.

## Datasheets (optional, off by default)

```bash
python -m sentivo_extractor download-datasheets --input path/to/domain_output

# or during extract:
python -m sentivo_extractor extract ... --download-datasheets true
```

Downloads PDFs from Body HTML / `downloads` into `datasheets/`, writes `datasheet_map.csv`. Does not rewrite links in the CSV.
