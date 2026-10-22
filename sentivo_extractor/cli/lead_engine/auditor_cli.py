"""
Lead Engine — Store Auditor CLI
Runs Lighthouse + Playwright deep crawl, screenshots, and PDF report.
Reads JSON config from stdin, streams log lines to stdout.
Emits <<<AUDIT_RESULT>>>{json} when finished.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

try:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.pdfgen import canvas as pdf_canvas
    from reportlab.platypus import (
        Flowable,
        HRFlowable,
        Image,
        KeepTogether,
        PageBreak,
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    HAS_REPORTLAB = True
except ImportError:
    HAS_REPORTLAB = False

import sys
sys.stdout.reconfigure(encoding='utf-8', errors='replace')


# ─── Brand ───────────────────────────────────────────────────────
COLOR_DARK = "#0D1B2A"
COLOR_RED = "#8B1A2E"

APP_PRICING = {
    "Klaviyo": 45,
    "Yotpo": 59,
    "Judge.me": 15,
    "Gorgias": 60,
    "Appstle": 20,
    "ReCharge": 99,
    "LoyaltyLion": 50,
    "Privy": 30,
    "Omnisend": 16,
    "Tidio": 29,
    "Stamped": 23,
}

APP_SIGNALS = {
    "Klaviyo": ["klaviyo", "static.klaviyo.com"],
    "Yotpo": ["yotpo", "staticw2.yotpo.com"],
    "Judge.me": ["judge.me", "judgeme"],
    "Gorgias": ["gorgias"],
    "Appstle": ["appstle"],
    "ReCharge": ["rechargecdn", "rechargeapps"],
    "LoyaltyLion": ["loyaltylion"],
    "Privy": ["privy"],
    "Omnisend": ["omnisend"],
    "Tidio": ["tidio"],
    "Stamped": ["stamped.io", "stamped"],
}

DUMMY_PHRASES = [
    "lorem ipsum",
    "coming soon",
    "test product",
    "sample product",
    "your text here",
    "insert text",
]


def log(msg: str) -> None:
    print(msg, flush=True)


def safe_domain(url: str) -> str:
    host = urlparse(url).netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    return re.sub(r"[^\w.\-]+", "_", host) or "store"


def page_slug(path: str) -> str:
    slug = path.strip("/").replace("/", "_") or "homepage"
    return re.sub(r"[^\w\-]+", "_", slug)[:60]


def normalize_url(base: str, href: str) -> str:
    if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
        return ""
    return urljoin(base, href)


def url_exists(session: requests.Session, url: str) -> bool:
    try:
        r = session.head(url, timeout=8, allow_redirects=True)
        if r.status_code < 400:
            return True
        r = session.get(url, timeout=8, allow_redirects=True)
        return r.status_code < 400
    except Exception:
        return False


def add_issue(issues: list, title: str, severity: str, page: str, description: str, fix: str, screenshot: str = "") -> None:
    issues.append(
        {
            "title": title,
            "severity": severity,
            "page": page,
            "description": description,
            "fix": fix,
            "screenshot": screenshot or "",
        }
    )


# ─── Lighthouse ──────────────────────────────────────────────────
def find_lighthouse() -> str | None:
    for candidate in (
        shutil.which("lighthouse"),
        shutil.which("lighthouse.cmd"),
    ):
        if candidate:
            return candidate
    npm = os.environ.get("APPDATA", "")
    win = os.path.join(npm, "npm", "lighthouse.cmd")
    if os.path.isfile(win):
        return win
    return None


def run_lighthouse(url: str) -> dict:
    failed_scores = {
        "performance": None,
        "seo": None,
        "accessibility": None,
        "best_practices": None,
    }
    scores = {
        "performance": 0,
        "seo": 0,
        "accessibility": 0,
        "best_practices": 0,
    }
    metrics = {}
    lh = find_lighthouse()
    if not lh:
        log("[WARNING] Lighthouse not found — skipping performance audit")
        return {"scores": failed_scores, "metrics": metrics, "ok": False}

    out_path = os.path.join(tempfile.gettempdir(), f"lh_{int(time.time())}.json")
    cmd = [
        lh,
        url,
        "--output=json",
        f"--output-path={out_path}",
        "--quiet",
        '--chrome-flags=--headless',
        "--only-categories=performance,accessibility,seo,best-practices",
    ]
    log("[INFO] Running Lighthouse audit…")
    try:
        subprocess.run(cmd, capture_output=True, text=True, timeout=180, check=False)
        if not os.path.isfile(out_path):
            log("[WARNING] Lighthouse produced no output — continuing without scores")
            return {"scores": failed_scores, "metrics": metrics, "ok": False}
        with open(out_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        cats = data.get("categories") or {}
        for key, dest in (
            ("performance", "performance"),
            ("seo", "seo"),
            ("accessibility", "accessibility"),
            ("best-practices", "best_practices"),
        ):
            score = cats.get(key, {}).get("score")
            if score is not None:
                scores[dest] = int(round(float(score) * 100))
        audits = data.get("audits") or {}
        for key in ("largest-contentful-paint", "cumulative-layout-shift", "total-blocking-time", "speed-index"):
            a = audits.get(key) or {}
            metrics[key] = a.get("displayValue") or a.get("numericValue")
        log(
            f"[INFO] Lighthouse scores — Performance: {scores['performance']}, "
            f"SEO: {scores['seo']}, Accessibility: {scores['accessibility']}, "
            f"Best Practices: {scores['best_practices']}"
        )
        return {"scores": scores, "metrics": metrics, "ok": True}
    except Exception as e:
        log(f"[WARNING] Lighthouse failed: {e}")
        return {"scores": failed_scores, "metrics": metrics, "ok": False}
    finally:
        try:
            if os.path.isfile(out_path):
                os.remove(out_path)
        except Exception:
            pass


# ─── Page discovery ──────────────────────────────────────────────
def discover_pages(base_url: str, session: requests.Session) -> list[tuple[str, str]]:
    """Return list of (name, url) to crawl."""
    base = base_url.rstrip("/")
    pages: list[tuple[str, str]] = [("homepage", base + "/")]

    contact_paths = [
        "/contact",
        "/contact-us",
        "/pages/contact",
        "/pages/contact-us",
        "/pages/get-in-touch",
        "/pages/reach-us",
        "/pages/reach-out",
        "/support",
        "/help",
        "/pages/help",
        "/pages/support",
    ]
    candidates = [
        ("cart", base + "/cart"),
        *[("contact", base + path) for path in contact_paths],
        ("about", base + "/pages/about"),
        ("about", base + "/about"),
        ("refund_policy", base + "/policies/refund-policy"),
        ("privacy_policy", base + "/policies/privacy-policy"),
    ]

    html = ""
    try:
        r = session.get(base + "/", timeout=15)
        if r.status_code == 200:
            html = r.text
    except Exception:
        pass

    soup = BeautifulSoup(html, "html.parser") if html else None
    collection_url = ""
    product_url = ""
    footer_contact_url = ""
    if soup:
        for a in soup.find_all("a", href=True):
            href = a["href"]
            full = normalize_url(base + "/", href)
            if not full:
                continue
            path = urlparse(full).path.lower()
            link_text = (a.get_text(" ") or "").strip().lower()
            if not collection_url and ("/collections/" in path) and "/products/" not in path:
                collection_url = full
            if not product_url and "/products/" in path:
                product_url = full
            if not footer_contact_url and (
                "contact" in path or "contact" in link_text or "get in touch" in link_text
            ):
                # Prefer footer-ish links; accept any on-domain contact link as fallback
                footer_contact_url = full
            if collection_url and product_url and footer_contact_url:
                break
    if footer_contact_url:
        candidates.insert(1, ("contact", footer_contact_url))

    if collection_url:
        pages.append(("collection", collection_url))
        if not product_url:
            try:
                cr = session.get(collection_url, timeout=12)
                if cr.status_code == 200:
                    csoup = BeautifulSoup(cr.text, "html.parser")
                    for a in csoup.find_all("a", href=True):
                        full = normalize_url(collection_url, a["href"])
                        if full and "/products/" in urlparse(full).path:
                            product_url = full
                            break
            except Exception:
                pass

    if product_url:
        pages.append(("product", product_url))

    seen_names = {n for n, _ in pages}
    for name, url in candidates:
        if name in seen_names:
            continue
        if url_exists(session, url):
            pages.append((name, url))
            seen_names.add(name)

    return pages


# ─── Checks ──────────────────────────────────────────────────────
def check_links(page, session: requests.Session, page_name: str, issues: list, base_url: str) -> None:
    try:
        hrefs = page.eval_on_selector_all(
            "a[href]",
            "els => els.map(e => e.href).filter(Boolean)",
        )
    except Exception:
        return
    checked = set()
    for href in hrefs[:40]:
        if href in checked:
            continue
        checked.add(href)
        if not href.startswith("http"):
            continue
        # Stay on same host mostly
        if urlparse(href).netloc and urlparse(href).netloc != urlparse(base_url).netloc:
            continue
        try:
            r = session.head(href, timeout=6, allow_redirects=True)
            code = r.status_code
            if code == 404:
                log(f"[WARNING] Broken link: {href} → 404")
                add_issue(
                    issues,
                    "Broken link",
                    "HIGH",
                    page_name,
                    f"Link returns 404: {href}",
                    "Update or remove the broken link.",
                )
        except Exception:
            pass


def check_images(page, session: requests.Session, page_name: str, issues: list) -> None:
    try:
        srcs = page.eval_on_selector_all(
            "img[src]",
            "els => els.map(e => e.src).filter(Boolean)",
        )
    except Exception:
        return
    for src in srcs[:30]:
        if not src.startswith("http"):
            continue
        try:
            r = session.head(src, timeout=6, allow_redirects=True)
            if r.status_code == 404:
                log(f"[WARNING] Missing image: {src}")
                add_issue(
                    issues,
                    "Missing image",
                    "MEDIUM",
                    page_name,
                    f"Image URL returns 404: {src}",
                    "Fix or replace the broken image source.",
                )
        except Exception:
            pass


def check_dummy_text(html: str, page_name: str, issues: list) -> None:
    """Search visible page text only (not HTML attributes/classes)."""
    try:
        soup = BeautifulSoup(html, "html.parser")
        for tag in soup(["script", "style", "noscript"]):
            tag.decompose()
        visible = soup.get_text(separator=" ", strip=True).lower()
    except Exception:
        visible = ""
    for phrase in DUMMY_PHRASES:
        if phrase in visible:
            log(f'[WARNING] Dummy text found on {page_name}: "{phrase}"')
            add_issue(
                issues,
                "Dummy / placeholder text",
                "MEDIUM",
                page_name,
                f'Found placeholder text: "{phrase}"',
                "Replace placeholder copy with real store content.",
            )
            break


def detect_apps(html: str) -> list[str]:
    lower = html.lower()
    found = []
    for name, signals in APP_SIGNALS.items():
        if any(s in lower for s in signals):
            found.append(name)
            log(f"[INFO] Trust/app signal: {name} detected")
    return found


def clean_theme_name(raw_name: str) -> str:
    """Extract meaningful theme name."""
    if not raw_name:
        return "Unknown"

    cleaned = re.sub(r"\d{4}\s*[-–|]\s*\w+\s*[|]?\s*", "", raw_name)
    cleaned = re.sub(r"AW\d+\s*[|]\s*", "", cleaned)
    cleaned = re.sub(r"SS\d+\s*[|]\s*", "", cleaned)

    promo_words = [
        "Promo Theme",
        "Promo",
        "- Oct 2026",
        "New Design",
        "Site Enhancements & Reviews",
        "Enhancements",
    ]
    for word in promo_words:
        cleaned = cleaned.replace(word, "")

    cleaned = cleaned.strip(" -|&")

    is_os2 = "OS 2.0" in raw_name or "2.0" in raw_name

    if cleaned:
        return f"{cleaned} {'(OS 2.0)' if is_os2 else ''}".strip()
    return raw_name  # fallback to original


def detect_theme(html: str) -> str:
    theme = "Unknown"
    m = re.search(r'Shopify\.theme\s*=\s*\{[^}]*"name"\s*:\s*"([^"]+)"', html)
    if not m:
        m = re.search(r'"theme_name"\s*:\s*"([^"]+)"', html, re.I)
    if m:
        theme = m.group(1)
    os20 = "shopify-section" in html or "shopify:section" in html.lower()
    label = f"{theme} (OS 2.0)" if os20 else theme
    label = clean_theme_name(label)
    log(f"[INFO] Theme: {label}")
    return label


def check_seo(html: str, issues: list) -> None:
    """Meta title / description length checks. H1, OG, schema, robots handled by check_homepage_deep."""
    soup = BeautifulSoup(html, "html.parser")
    title = (soup.title.string or "").strip() if soup.title else ""
    if not title:
        add_issue(issues, "Missing meta title", "HIGH", "homepage", "No <title> tag found.", "Add a unique title of 30–60 characters.")
        log("[WARNING] SEO: meta title missing")
    elif not (30 <= len(title) <= 60):
        add_issue(
            issues,
            "Meta title length",
            "LOW",
            "homepage",
            f"Title length is {len(title)} (ideal 30–60).",
            "Adjust title length to 30–60 characters.",
        )
        log(f"[WARNING] SEO: meta title length {len(title)}")
    else:
        log("[INFO] SEO: meta title [OK]")

    desc = ""
    meta = soup.find("meta", attrs={"name": re.compile("^description$", re.I)})
    if meta:
        desc = (meta.get("content") or "").strip()
    if not desc:
        add_issue(issues, "Missing meta description", "HIGH", "homepage", "No meta description.", "Add a description of 120–160 characters.")
        log("[WARNING] SEO: meta description missing")
    elif not (120 <= len(desc) <= 160):
        add_issue(
            issues,
            "Meta description length",
            "LOW",
            "homepage",
            f"Description length is {len(desc)} (ideal 120–160).",
            "Adjust description to 120–160 characters.",
        )
        log(f"[WARNING] SEO: meta description length {len(desc)}")
    else:
        log("[INFO] SEO: meta description [OK]")


def _strip_www(host: str) -> str:
    host = (host or "").lower().split(":")[0].strip()
    if host.startswith("www."):
        host = host[4:]
    return host


def _same_host(url_a: str, url_b: str) -> bool:
    a = _strip_www(urlparse(url_a).netloc)
    b = _strip_www(urlparse(url_b).netloc)
    return bool(a) and a == b


def check_homepage_deep(page, session: requests.Session, base_url: str, issues: list) -> None:
    """
    Playwright page.evaluate checks + GET requests for broken internal links.
    Covers: H1 quality, image alt, lazy loading, schema, OG tags, robots, broken links.
    """
    log("[INFO] Running homepage deep SEO / technical checks…")
    try:
        data = page.evaluate(
            """() => {
                const h1s = Array.from(document.querySelectorAll('h1'));
                const h1Info = h1s.map(h => {
                    const text = (h.innerText || h.textContent || '').trim();
                    const hasSvg = !!h.querySelector('svg');
                    return { text, hasSvg, empty: !text };
                });

                const imgs = Array.from(document.querySelectorAll('img'));
                const totalImages = imgs.length;
                // Missing = no alt attribute OR empty/whitespace alt (common Shopify gap)
                const missingAlt = imgs.filter(img => {
                    if (!img.hasAttribute('alt')) return true;
                    const alt = (img.getAttribute('alt') || '').trim();
                    return alt.length === 0;
                }).length;
                // Below-fold = skip first 3 (above the fold)
                const belowFold = imgs.slice(3);
                const noLazy = belowFold.filter(img => {
                    const loading = (img.getAttribute('loading') || '').toLowerCase();
                    return loading !== 'lazy';
                }).length;

                const getOg = (prop) => {
                    const el = document.querySelector(`meta[property="${prop}"]`)
                        || document.querySelector(`meta[property="${prop.toLowerCase()}"]`);
                    return el ? (el.getAttribute('content') || '').trim() : '';
                };
                const og = {
                    title: getOg('og:title'),
                    description: getOg('og:description'),
                    image: getOg('og:image'),
                    type: getOg('og:type'),
                };
                const pageTitle = (document.title || '').trim();

                const schemaTypes = [];
                const scripts = Array.from(
                    document.querySelectorAll('script[type="application/ld+json"]')
                );
                const collectType = (node) => {
                    if (!node || typeof node !== 'object') return;
                    const t = node['@type'];
                    if (t) schemaTypes.push(t);
                    if (Array.isArray(node['@graph'])) {
                        node['@graph'].forEach(collectType);
                    }
                    // Nested mainEntity / about / publisher
                    ['mainEntity', 'about', 'publisher', 'brand', 'itemListElement'].forEach(k => {
                        const v = node[k];
                        if (!v) return;
                        if (Array.isArray(v)) v.forEach(collectType);
                        else collectType(v);
                    });
                };
                scripts.forEach(s => {
                    try {
                        let rawText = (s.textContent || '').trim();
                        if (!rawText) return;
                        // Strip HTML comments some themes wrap around JSON-LD
                        rawText = rawText.replace(/^<!--/, '').replace(/-->$/, '').trim();
                        const raw = JSON.parse(rawText);
                        const nodes = Array.isArray(raw) ? raw : [raw];
                        nodes.forEach(collectType);
                    } catch (e) {}
                });
                const flatTypes = schemaTypes.flatMap(t => Array.isArray(t) ? t : [t])
                    .map(t => String(t));

                const robotsEl = document.querySelector('meta[name="robots" i]');
                const robotsContent = robotsEl ? (robotsEl.getAttribute('content') || '') : null;

                const host = location.hostname.replace(/^www\\./i, '');
                const seen = new Set();
                const internalLinks = [];
                document.querySelectorAll('a[href]').forEach(a => {
                    try {
                        const hrefAttr = (a.getAttribute('href') || '').trim();
                        if (!hrefAttr || hrefAttr.startsWith('#') || hrefAttr.toLowerCase().startsWith('mailto:')
                            || hrefAttr.toLowerCase().startsWith('tel:') || hrefAttr.toLowerCase().startsWith('javascript:')) {
                            return;
                        }
                        const u = new URL(a.href, location.href);
                        if (u.protocol !== 'http:' && u.protocol !== 'https:') return;
                        const linkHost = u.hostname.replace(/^www\\./i, '');
                        if (linkHost !== host) return;
                        // Normalise trailing slash for dedupe
                        let pathKey = u.pathname || '/';
                        if (pathKey.length > 1 && pathKey.endsWith('/')) pathKey = pathKey.slice(0, -1);
                        const key = u.origin + pathKey + u.search;
                        if (seen.has(key)) return;
                        seen.add(key);
                        // Skip current page
                        let cur = location.pathname || '/';
                        if (cur.length > 1 && cur.endsWith('/')) cur = cur.slice(0, -1);
                        if (pathKey === cur && !u.search) return;
                        internalLinks.push(u.href);
                    } catch (e) {}
                });

                return {
                    h1Count: h1s.length,
                    h1Info,
                    totalImages,
                    missingAlt,
                    noLazy,
                    og,
                    pageTitle,
                    schemaCount: scripts.length,
                    schemaTypes: flatTypes,
                    robotsContent,
                    internalLinks,
                };
            }"""
        )
    except Exception as e:
        log(f"[WARNING] Homepage deep evaluate failed: {e}")
        return

    if not isinstance(data, dict):
        log("[WARNING] Homepage deep evaluate returned no data")
        return

    # ── 1. H1 quality ──
    h1_count = int(data.get("h1Count") or 0)
    h1_info = data.get("h1Info") or []
    if h1_count == 0:
        add_issue(
            issues,
            "No H1 tag found on homepage",
            "HIGH",
            "homepage",
            "No H1 tag found on homepage.",
            "Add a single descriptive H1 heading in the homepage hero (theme editor).",
        )
        log("[WARNING] H1: missing")
    elif h1_count > 1:
        add_issue(
            issues,
            "Multiple H1 tags",
            "MEDIUM",
            "homepage",
            f"Multiple H1 tags found ({h1_count}). Only one H1 recommended per page.",
            "Keep a single H1 for the primary page topic; demote extras to H2.",
        )
        log(f"[WARNING] H1: multiple ({h1_count})")
    else:
        h1 = h1_info[0] if h1_info else {}
        if h1.get("hasSvg") or h1.get("empty"):
            add_issue(
                issues,
                "Logo used as H1",
                "HIGH",
                "homepage",
                "Logo used as H1 — no text heading found. Google cannot read SVG as page heading.",
                "Replace the logo-only H1 with a text heading (keep the logo in an <img> or decorative element).",
            )
            log("[WARNING] H1: SVG/empty logo heading")
        else:
            log(f"[INFO] H1: OK — \"{(h1.get('text') or '')[:80]}\"")

    # ── 2. Image alt text ──
    total_imgs = int(data.get("totalImages") or 0)
    missing_alt = int(data.get("missingAlt") or 0)
    if total_imgs > 0:
        pct = missing_alt / float(total_imgs)
        log(f"[INFO] Alt text scan: {missing_alt}/{total_imgs} missing ({pct:.0%})")
        if pct > 0.50:
            add_issue(
                issues,
                "Images missing alt text",
                "HIGH",
                "homepage",
                f"{missing_alt} of {total_imgs} images missing alt text. Affects SEO and accessibility.",
                "Add descriptive alt attributes to all meaningful images; use empty alt only for purely decorative images.",
            )
            log(f"[WARNING] Alt text: {missing_alt}/{total_imgs} missing (HIGH) — added to issues")
        elif pct > 0.20:
            add_issue(
                issues,
                "Images missing alt text",
                "MEDIUM",
                "homepage",
                f"{missing_alt} of {total_imgs} images missing alt text. Affects SEO and accessibility.",
                "Add descriptive alt attributes to all meaningful images; use empty alt only for purely decorative images.",
            )
            log(f"[WARNING] Alt text: {missing_alt}/{total_imgs} missing (MEDIUM) — added to issues")
        else:
            log(f"[INFO] Alt text: {missing_alt}/{total_imgs} missing [OK]")
    else:
        log("[INFO] Alt text: no images found")

    # ── 3. Lazy loading ──
    no_lazy = int(data.get("noLazy") or 0)
    if no_lazy > 5:
        add_issue(
            issues,
            "Images missing lazy loading",
            "MEDIUM",
            "homepage",
            f"{no_lazy} images missing lazy loading. Increases initial page load time.",
            "Add loading=\"lazy\" to below-the-fold images (keep the first few eager for LCP).",
        )
        log(f"[WARNING] Lazy loading: {no_lazy} below-fold images without lazy")
    else:
        log(f"[INFO] Lazy loading: {no_lazy} below-fold without lazy [OK]")

    # ── 5. Schema markup ──
    schema_count = int(data.get("schemaCount") or 0)
    schema_types = [str(t) for t in (data.get("schemaTypes") or [])]
    # Normalise schema.org URLs → short type names
    normalised = []
    for t in schema_types:
        short = t.split("/")[-1].strip()
        normalised.append(short.lower())
    types_blob = " ".join(normalised)
    wanted = ("product", "localbusiness", "organization")
    has_wanted = any(w in types_blob for w in wanted)
    # Also require Org/LocalBusiness specifically for store identity (Product alone is incomplete on homepage)
    has_org_or_local = ("organization" in types_blob) or ("localbusiness" in types_blob)
    if schema_count == 0 or not schema_types:
        add_issue(
            issues,
            "No structured data",
            "HIGH",
            "homepage",
            "No structured data (schema.org) found. Missing rich snippet opportunities.",
            "Add JSON-LD for Organization (and Product / LocalBusiness where relevant).",
        )
        log("[WARNING] Schema: none found — added to issues")
    elif not has_wanted or not has_org_or_local:
        add_issue(
            issues,
            "Incomplete schema markup",
            "MEDIUM",
            "homepage",
            "Basic schema present but missing LocalBusiness or Organization markup.",
            "Extend JSON-LD to include Organization and/or LocalBusiness (and Product on PDPs).",
        )
        log(
            f"[WARNING] Schema: present ({schema_types[:5]}) but missing Org/LocalBusiness — added to issues"
        )
    else:
        log(f"[INFO] Schema: OK — types include {', '.join(schema_types[:8])}")

    # ── 6. OG tags ──
    og = data.get("og") or {}
    required_og = ("title", "description", "image", "type")
    missing_og = [f"og:{k}" for k in required_og if not (og.get(k) or "").strip()]
    if missing_og:
        add_issue(
            issues,
            "Incomplete Open Graph tags",
            "MEDIUM",
            "homepage",
            f"Missing Open Graph tags: {', '.join(missing_og)}.",
            "Add og:title, og:description, og:image, and og:type for better social sharing.",
        )
        log(f"[WARNING] OG tags missing: {', '.join(missing_og)}")
    else:
        log("[INFO] OG tags: complete [OK]")

    og_title = (og.get("title") or "").strip()
    page_title = (data.get("pageTitle") or "").strip()
    if og_title and page_title and og_title == page_title:
        add_issue(
            issues,
            "og:title duplicates page title",
            "LOW",
            "homepage",
            "og:title duplicates page title. Consider a more social-friendly version.",
            "Write a shorter, share-oriented og:title that differs from the SEO <title>.",
        )
        log("[WARNING] OG: og:title duplicates page title")

    # ── 7. Robots meta ──
    robots = data.get("robotsContent")
    if robots is None:
        log("[INFO] Robots meta: not set (default index,follow) [OK]")
    elif "noindex" in str(robots).lower():
        add_issue(
            issues,
            "Page set to noindex",
            "CRITICAL",
            "homepage",
            "Page is set to noindex — search engines cannot index this store.",
            "Remove noindex from the robots meta tag (or Shopify search-engine listing settings).",
        )
        log("[WARNING] Robots: noindex detected — CRITICAL")
    else:
        log(f"[INFO] Robots meta: {robots} [OK]")

    # ── 4. Broken internal links (up to 15 GET requests, one issue card) ──
    internal = list(data.get("internalLinks") or [])
    broken: list[str] = []
    checked = 0
    log(f"[INFO] Broken links: testing up to 15 of {len(internal)} internal link(s)")
    for href in internal:
        if checked >= 15:
            break
        if not href or not _same_host(href, base_url):
            continue
        checked += 1
        try:
            # Prefer GET — many Shopify/CDN setups reject or mis-handle HEAD
            r = session.get(href, timeout=5, allow_redirects=True, stream=True)
            code = int(r.status_code or 0)
            try:
                r.close()
            except Exception:
                pass
            if code in (404, 410):
                path = urlparse(href).path or href
                broken.append(path)
                log(f"[WARNING] Broken internal link: {path} → {code}")
        except Exception as e:
            log(f"[WARNING] Broken link check failed for {href[:80]}: {e}")

    if broken:
        paths = ", ".join(broken[:10])
        more = f" (+{len(broken) - 10} more)" if len(broken) > 10 else ""
        if len(broken) == 1:
            desc = f"Broken link found: {paths}{more} returns 404."
        else:
            desc = f"Broken links found: {paths}{more} return 404."
        add_issue(
            issues,
            "Broken internal links",
            "HIGH",
            "homepage",
            desc,
            "Update or remove the broken internal links from the homepage navigation/content.",
        )
        log(f"[WARNING] Broken links: {len(broken)} of {checked} checked — added to issues")
    else:
        log(f"[INFO] Broken links: 0 of {checked} checked [OK]")


def apply_issue_score_impact(scores: dict, issues: list) -> dict:
    """
    Deduct points from Lighthouse SEO (and accessibility for alt issues) by severity:
    CRITICAL -25, HIGH -15, MEDIUM -8, LOW -3.
    """
    penalties = {"CRITICAL": 25, "HIGH": 15, "MEDIUM": 8, "LOW": 3}
    out = dict(scores or {})
    seo_deduction = 0
    a11y_deduction = 0
    for iss in issues:
        sev = str(iss.get("severity") or "LOW").upper()
        pts = penalties.get(sev, 0)
        seo_deduction += pts
        title = str(iss.get("title") or "").lower()
        if "alt text" in title or "accessibility" in title:
            a11y_deduction += pts

    for key, deduction in (("seo", seo_deduction), ("accessibility", a11y_deduction)):
        val = out.get(key)
        if isinstance(val, (int, float)) and deduction:
            out[key] = max(0, int(val) - deduction)
            log(f"[INFO] Score impact: {key} {int(val)} → {out[key]} (−{deduction})")
    return out


def check_trust(html: str, issues: list) -> None:
    lower = html.lower()
    reviews = any(s in lower for s in ("yotpo", "judge.me", "judgeme", "stamped.io"))
    if reviews:
        log("[INFO] Trust signal: reviews [OK]")
    else:
        log("[WARNING] Trust signal: reviews [FAIL]")
        add_issue(
            issues,
            "No reviews app detected",
            "MEDIUM",
            "homepage",
            "No product-level reviews application was detected (Judge.me, Yotpo, Stamped.io). Customer reviews are among the most powerful conversion tools — stores with reviews convert up to 3.5x better than those without. Social proof at the product page level is critical for purchase confidence.",
            "1. Install Judge.me (free plan available)\n2. Configure automated post-purchase review request emails\n3. Display star ratings on collection pages\n4. Enable Google Shopping review integration",
        )

    security = any(s in lower for s in ("norton", "mcafee", "ssl", "secure checkout", "shopify-secure"))
    if security:
        log("[INFO] Trust signal: security badge [OK]")
    else:
        log("[WARNING] Trust signal: security badge [FAIL]")

    returns = "refund" in lower or "return policy" in lower or "/policies/refund" in lower
    if returns:
        log("[INFO] Trust signal: return policy [OK]")
    else:
        log("[WARNING] Trust signal: return policy [FAIL]")
        add_issue(
            issues,
            "Return policy not linked",
            "MEDIUM",
            "homepage",
            "No clear refund/return policy link found.",
            "Add refund policy to footer navigation.",
        )


def dismiss_popups(page):
    """
    Dismiss cookie banners, email popups, GDPR notices,
    newsletter overlays — anything blocking the page.
    Runs silently — no crash if nothing found.
    """
    # Common cookie/consent button selectors
    consent_selectors = [
        # Accept buttons
        'button:has-text("Accept")',
        'button:has-text("Accept All")',
        'button:has-text("Accept Cookies")',
        'button:has-text("I Accept")',
        'button:has-text("Allow All")',
        'button:has-text("Allow Cookies")',
        'button:has-text("Got it")',
        'button:has-text("OK")',
        'button:has-text("Agree")',
        'button:has-text("I Agree")',
        'button:has-text("Continue")',
        # Close buttons for popups/modals
        'button[aria-label="Close"]',
        'button[aria-label="close"]',
        'button[aria-label="Dismiss"]',
        'button.close',
        'button.modal-close',
        '[class*="close"]:has-text("×")',
        '[class*="popup-close"]',
        '[class*="modal-close"]',
        '[class*="newsletter-close"]',
        # Common cookie bar IDs/classes
        '#cookie-accept',
        '#accept-cookies',
        '.cookie-accept',
        '.cookie-banner button',
        '.cookie-consent button',
        '#CybotCookiebotDialogBodyButtonAccept',
        '#onetrust-accept-btn-handler',
        '.cc-accept',
        '.cc-btn',
        # Shopify specific
        '[data-testid="cookie-banner-accept"]',
        'button[name="accept"]',
    ]

    dismissed = []

    for selector in consent_selectors:
        try:
            el = page.locator(selector).first
            if el.count() > 0 and el.is_visible(timeout=1000):
                el.click(timeout=2000)
                dismissed.append(selector)
                time.sleep(0.5)
                break  # One click usually enough
        except Exception:
            continue

    # Also try pressing Escape to close any modal
    try:
        page.keyboard.press("Escape")
        time.sleep(0.3)
    except Exception:
        pass

    if dismissed:
        log(f"[INFO] Popup dismissed: {dismissed[0]}")


# ─── PDF ─────────────────────────────────────────────────────────
def severity_hex(sev: str) -> str:
    return {
        "CRITICAL": "#C62828",
        "HIGH": "#E65100",
        "MEDIUM": "#F57F17",
        "LOW": "#2E7D32",
    }.get(str(sev).upper(), "#6B7280")


def generate_pdf(result: dict, output_path: str, include_screenshots: bool = True) -> str:
    if not HAS_REPORTLAB:
        log("[WARNING] reportlab not installed — skipping PDF")
        return ""

    try:
        os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)

        page_w, page_h = A4
        page_width = page_w
        margin = 40
        content_w = page_w - (margin * 2)
        output_folder = os.path.dirname(os.path.abspath(output_path)) or "."

        url = result.get("url", "")
        domain = result.get("domain", "") or safe_domain(str(url or "store"))
        scores = result.get("scores") or {}
        issues = result.get("issues") or []
        apps = result.get("apps_detected") or []
        monthly = result.get("monthly_app_cost", 0)
        audit_date = datetime.now().strftime("%d %B %Y")

        # ── Screenshot index from {outputFolder}/screenshots/ ──
        screenshots: dict[str, str] = {}
        if include_screenshots:
            ss_dir = os.path.join(output_folder, "screenshots")
            if os.path.exists(ss_dir):
                for f in os.listdir(ss_dir):
                    if f.lower().endswith((".png", ".jpg", ".jpeg")):
                        parts = f.replace(".png", "").replace(".jpg", "").replace(".jpeg", "")
                        if "_" in parts:
                            key = "_".join(parts.split("_")[1:])
                        else:
                            key = parts
                        screenshots[key.lower()] = os.path.join(ss_dir, f)
            log(f"[INFO] Screenshots found for PDF: {list(screenshots.keys())}")
        else:
            log("[INFO] PDF batch mode — screenshots skipped")

        page_key_map = {
            "homepage": ["homepage", "home"],
            "home": ["homepage", "home"],
            "collection": ["collection", "new-in", "new_in"],
            "product": ["product"],
            "cart": ["cart", "cart_test"],
            "contact": ["contact", "contact_us", "contact-us"],
            "refund_policy": ["refund_policy", "refund"],
            "refund policy": ["refund_policy", "refund"],
            "privacy_policy": ["privacy_policy", "privacy"],
            "privacy policy": ["privacy_policy", "privacy"],
            "mobile": ["mobile"],
        }

        def _find_shot_for_page(page_name: str) -> str:
            raw = str(page_name or "").strip()
            if not raw:
                return ""
            # Direct issue screenshot path
            norm = raw.lower().replace(" ", "_").replace("-", "_")
            candidates = list(page_key_map.get(raw.lower(), []))
            candidates += list(page_key_map.get(norm, []))
            candidates.append(norm)
            candidates.append(raw.lower())
            for c in candidates:
                c_norm = str(c).lower().replace("-", "_")
                if c_norm in screenshots:
                    return screenshots[c_norm]
                # fuzzy: key contains or equals candidate
                for sk, path in screenshots.items():
                    if sk == c_norm or sk.endswith("_" + c_norm) or c_norm in sk:
                        return path
            return ""

        def score_colors(score: int) -> tuple[str, str]:
            s = int(score or 0)
            if s <= 49:
                return "#FFEBEE", "#C62828"
            if s <= 74:
                return "#FFF8E1", "#F57F17"
            if s <= 89:
                return "#E8F5E9", "#2E7D32"
            return "#E3F2FD", "#1565C0"

        class ScoreCard(Flowable):
            def __init__(self, score: int, label: str, width: float, height: float = 78):
                Flowable.__init__(self)
                self.score = int(score or 0)
                self.label = label
                self.width = width
                self.height = height

            def wrap(self, availWidth, availHeight):
                return self.width, self.height

            def draw(self):
                bg, fg = score_colors(self.score)
                self.canv.setFillColor(colors.HexColor(bg))
                self.canv.roundRect(0, 0, self.width, self.height, 8, fill=1, stroke=0)
                self.canv.setFillColor(colors.HexColor(fg))
                self.canv.setFont("Helvetica-Bold", 26)
                self.canv.drawCentredString(self.width / 2, self.height / 2 + 6, str(self.score))
                self.canv.setFont("Helvetica", 8)
                self.canv.drawCentredString(self.width / 2, 14, self.label)

        from reportlab.lib.colors import HexColor
        from reportlab.platypus import (
            BaseDocTemplate,
            Frame,
            NextPageTemplate,
            PageTemplate,
            Image as RLImage,
        )

        def _cover_page_template(canvas, doc):
            """Premium cover — matches _generate_cover_pdf design (drawn on PageTemplate canvas)."""
            from reportlab.lib.colors import white

            c = canvas
            pw, ph = A4  # 595 x 842

            DARK = HexColor("#0D1B2A")
            DARKER = HexColor("#0A1520")
            RED = HexColor("#8B1A2E")
            SLATE = HexColor("#475569")
            GRAY = HexColor("#64748B")
            LGRAY = HexColor("#94A3B8")
            DGRAY = HexColor("#334155")
            NAVY = HexColor("#1E3A5F")

            c.saveState()

            # ── Full background
            c.setFillColor(DARK)
            c.rect(0, 0, pw, ph, fill=1, stroke=0)

            # ── Subtle grid lines
            c.setStrokeColor(HexColor("#1a3a5c"))
            c.setLineWidth(0.4)
            try:
                c.setStrokeAlpha(0.25)
            except Exception:
                pass
            for y in range(0, int(ph), 85):
                c.line(0, y, pw, y)
            for x in range(0, int(pw), 85):
                c.line(x, 0, x, ph)
            try:
                c.setStrokeAlpha(1.0)
            except Exception:
                pass

            # ── Large diagonal red triangle top right
            c.setFillColor(RED)
            try:
                c.setFillAlpha(0.13)
            except Exception:
                pass
            p = c.beginPath()
            p.moveTo(pw, ph)
            p.lineTo(pw, ph * 0.55)
            p.lineTo(pw * 0.40, ph)
            p.close()
            c.drawPath(p, fill=1, stroke=0)

            try:
                c.setFillAlpha(0.17)
            except Exception:
                pass
            p2 = c.beginPath()
            p2.moveTo(pw, ph)
            p2.lineTo(pw, ph * 0.75)
            p2.lineTo(pw * 0.65, ph)
            p2.close()
            c.drawPath(p2, fill=1, stroke=0)

            # ── Bottom left triangle
            c.setFillColor(RED)
            try:
                c.setFillAlpha(0.10)
            except Exception:
                pass
            p3 = c.beginPath()
            p3.moveTo(0, 0)
            p3.lineTo(pw * 0.35, 0)
            p3.lineTo(0, ph * 0.28)
            p3.close()
            c.drawPath(p3, fill=1, stroke=0)
            try:
                c.setFillAlpha(1.0)
            except Exception:
                pass

            # ── Diagonal accent lines top right
            c.setStrokeColor(RED)
            c.setLineWidth(0.8)
            try:
                c.setStrokeAlpha(0.35)
            except Exception:
                pass
            c.line(pw * 0.75, ph, pw, ph * 0.78)
            c.line(pw * 0.82, ph, pw, ph * 0.86)
            try:
                c.setStrokeAlpha(0.2)
            except Exception:
                pass
            c.setLineWidth(0.4)
            c.line(pw * 0.68, ph, pw, ph * 0.70)
            try:
                c.setStrokeAlpha(1.0)
            except Exception:
                pass

            # ── Top red bar
            c.setFillColor(RED)
            try:
                c.setFillAlpha(1.0)
            except Exception:
                pass
            c.rect(0, ph - 5, pw, 5, fill=1, stroke=0)

            # ── Dot grid top right decoration
            c.setFillColor(RED)
            try:
                c.setFillAlpha(0.35)
            except Exception:
                pass
            dot_x_start = pw * 0.72
            dot_y_start = ph - 80
            for row in range(4):
                for col in range(5):
                    c.circle(
                        dot_x_start + col * 16,
                        dot_y_start - row * 16,
                        1.8,
                        fill=1,
                        stroke=0,
                    )
            try:
                c.setFillAlpha(1.0)
            except Exception:
                pass

            # ── Logo top left
            logo_path = r"D:\Sentivo Tools\assets\sentivo-logo-light.png"
            if os.path.exists(logo_path):
                try:
                    logo_w = 130
                    logo_h = 40
                    c.drawImage(
                        logo_path,
                        36,
                        ph - 72,
                        width=logo_w,
                        height=logo_h,
                        mask="auto",
                        preserveAspectRatio=True,
                    )
                except Exception:
                    c.setFillColor(RED)
                    c.rect(36, ph - 68, 26, 26, fill=1, stroke=0)
                    c.setFillColor(white)
                    c.setFont("Helvetica-Bold", 14)
                    c.drawCentredString(49, ph - 48, "S")
                    c.setFillColor(white)
                    c.setFont("Helvetica-Bold", 13)
                    c.drawString(70, ph - 52, "SENTIVO")
                    c.setFillColor(GRAY)
                    c.setFont("Helvetica", 8)
                    c.drawString(70, ph - 63, "LIMITED")
            else:
                c.setFillColor(RED)
                c.rect(36, ph - 68, 26, 26, fill=1, stroke=0)
                c.setFillColor(white)
                c.setFont("Helvetica-Bold", 14)
                c.drawCentredString(49, ph - 48, "S")
                c.setFillColor(white)
                c.setFont("Helvetica-Bold", 13)
                c.drawString(70, ph - 52, "SENTIVO")
                c.setFillColor(GRAY)
                c.setFont("Helvetica", 8)
                c.drawString(70, ph - 63, "LIMITED")

            # ── Top right label
            c.setFillColor(DGRAY)
            c.setFont("Helvetica", 7)
            c.drawRightString(pw - 36, ph - 48, "SHOPIFY SPECIALISTS")

            # ── Header divider line
            c.setStrokeColor(NAVY)
            c.setLineWidth(0.5)
            c.line(36, ph - 82, pw - 36, ph - 82)

            # ── Main title — large left-aligned
            title_y = ph * 0.62
            c.setFillColor(white)
            c.setFont("Helvetica-Bold", 58)
            c.drawString(36, title_y + 120, "STORE")
            c.drawString(36, title_y + 54, "AUDIT")
            c.setFillColor(RED)
            c.drawString(36, title_y - 12, "REPORT")

            # ── Subtitle with letter spacing effect
            c.setFillColor(SLATE)
            c.setFont("Helvetica", 9)
            subtitle = "COMPREHENSIVE  SHOPIFY  STORE  ANALYSIS"
            c.drawString(38, title_y - 36, subtitle)

            # ── Red accent line under subtitle
            c.setFillColor(RED)
            c.rect(36, title_y - 44, 70, 2.5, fill=1, stroke=0)
            try:
                c.setFillAlpha(0.4)
            except Exception:
                pass
            c.rect(110, title_y - 43.5, 35, 1, fill=1, stroke=0)
            try:
                c.setFillAlpha(1.0)
            except Exception:
                pass

            # ── Store domain
            domain_y = ph * 0.40
            c.setFillColor(RED)
            c.setFont("Helvetica-Bold", 22)
            c.drawString(36, domain_y + 28, str(domain)[:48])
            c.setFillColor(GRAY)
            c.setFont("Helvetica", 9)
            c.drawString(36, domain_y + 10, str(url)[:90])

            # ── Audit date
            c.setFillColor(SLATE)
            c.setFont("Helvetica", 7)
            c.drawString(36, domain_y - 22, "AUDIT DATE")
            c.setFillColor(LGRAY)
            c.setFont("Helvetica-Bold", 13)
            c.drawString(36, domain_y - 38, audit_date)

            # ── Info box with left red border
            box_y = 90
            box_h = 64
            c.setFillColor(DARKER)
            c.rect(36, box_y, pw - 72, box_h, fill=1, stroke=0)
            c.setStrokeColor(NAVY)
            c.setLineWidth(0.5)
            c.rect(36, box_y, pw - 72, box_h, fill=0, stroke=1)
            c.setFillColor(RED)
            c.rect(36, box_y, 3, box_h, fill=1, stroke=0)
            c.setFillColor(SLATE)
            c.setFont("Helvetica", 7)
            c.drawString(50, box_y + box_h - 16, "AUDITED BY")
            c.setFillColor(white)
            c.setFont("Helvetica-Bold", 12)
            c.drawString(50, box_y + box_h - 32, "Sentivo Limited")
            c.setFillColor(SLATE)
            c.setFont("Helvetica", 9)
            c.drawString(165, box_y + box_h - 32, "|  sentivo.co.uk  |  hello@sentivo.co.uk")

            # ── Confidential
            c.setStrokeColor(NAVY)
            c.setLineWidth(0.5)
            c.line(pw * 0.28, 58, pw * 0.72, 58)
            c.setFillColor(DGRAY)
            c.setFont("Helvetica", 7)
            c.drawCentredString(pw / 2, 46, "C O N F I D E N T I A L")
            c.setFillColor(RED)
            c.rect(pw / 2 - 30, 36, 60, 1.5, fill=1, stroke=0)

            # ── Dot grid bottom right decoration
            c.setFillColor(NAVY)
            try:
                c.setFillAlpha(0.6)
            except Exception:
                pass
            for row in range(3):
                for col in range(5):
                    c.circle(
                        pw - 80 + col * 16,
                        110 + row * 16,
                        1.5,
                        fill=1,
                        stroke=0,
                    )
            try:
                c.setFillAlpha(1.0)
            except Exception:
                pass

            # ── Bottom red bar
            c.setFillColor(RED)
            c.rect(0, 0, pw, 6, fill=1, stroke=0)

            # ── Page indicator
            c.setFillColor(NAVY)
            c.setFont("Helvetica", 7)
            c.drawCentredString(pw / 2, 10, "01")

            c.restoreState()

        class NumberedCanvas(pdf_canvas.Canvas):
            """Two-pass canvas so footer can show Page X of Y (cover excluded)."""

            def __init__(self, *args, **kwargs):
                pdf_canvas.Canvas.__init__(self, *args, **kwargs)
                self._saved_page_states = []

            def showPage(self):
                state = dict(self.__dict__)
                state["_code"] = list(self._code)
                self._saved_page_states.append(state)
                self._startPage()

            def save(self):
                num_pages = len(self._saved_page_states)
                for state in self._saved_page_states:
                    self.__dict__.update(state)
                    page = self._pageNumber
                    if page > 1:
                        self.saveState()
                        pw, ph = A4
                        self.setStrokeColor(HexColor("#6B7280"))
                        self.setLineWidth(0.5)
                        self.line(40, 28, pw - 40, 28)
                        self.setFont("Helvetica", 7)
                        self.setFillColor(HexColor("#6B7280"))
                        self.drawString(40, 18, "Prepared by Sentivo Limited | sentivo.co.uk")
                        # Cover not counted: Page {doc.page-1} of {doc._pageCount-1}
                        self.drawRightString(
                            pw - 40,
                            18,
                            f"Page {page - 1} of {max(num_pages - 1, 1)}",
                        )
                        self.restoreState()
                    pdf_canvas.Canvas.showPage(self)
                pdf_canvas.Canvas.save(self)

        def _section_title(text: str, styles_map) -> list:
            bar = Table([[""]], colWidths=[content_w], rowHeights=[3])
            bar.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#8B1A2E")),
                        ("LEFTPADDING", (0, 0), (-1, -1), 0),
                        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                        ("TOPPADDING", (0, 0), (-1, -1), 0),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
                    ]
                )
            )
            return [
                Paragraph(text, styles_map["SectionHead"]),
                Spacer(1, 4),
                bar,
                Spacer(1, 12),
            ]

        def _severity_badge(sev: str) -> Table:
            label = str(sev or "LOW").upper()
            hex_c = severity_hex(label)
            t = Table(
                [[Paragraph(
                    f'<font color="white"><b>{label}</b></font>',
                    ParagraphStyle(
                        name=f"badge_{label}_{id(sev)}",
                        fontName="Helvetica-Bold",
                        fontSize=8,
                        textColor=colors.white,
                        alignment=TA_CENTER,
                        leading=10,
                    ),
                )]],
                colWidths=[62],
                rowHeights=[16],
            )
            t.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor(hex_c)),
                        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                        ("LEFTPADDING", (0, 0), (-1, -1), 4),
                        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                        ("TOPPADDING", (0, 0), (-1, -1), 2),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
                    ]
                )
            )
            return t

        def _esc(text: str) -> str:
            return str(text or "").replace("&", "&amp;").replace("<", "&lt;")

        def _embed_shot_path(shot_path: str, caption: str) -> list:
            items = []
            if not include_screenshots:
                return items
            if not shot_path or not os.path.isfile(shot_path):
                return items
            try:
                log(f"[DEBUG] Embedding screenshot: {shot_path} — exists: {os.path.exists(shot_path)}")
                img = RLImage(shot_path)
                log(f"[DEBUG] Screenshot embedded successfully: {shot_path}")
                img_w = float(getattr(img, "imageWidth", 0) or 0)
                img_h = float(getattr(img, "imageHeight", 0) or 0)
                if img_w <= 0 or img_h <= 0:
                    return items
                # Use FULL available width — larger, centered
                max_w = page_width - 80
                max_h = 200
                ratio = min(max_w / img_w, max_h / img_h)
                img.drawWidth = img_w * ratio
                img.drawHeight = img_h * ratio
                img_table = Table(
                    [[img]],
                    colWidths=[page_width - 80],
                )
                img_table.setStyle(
                    TableStyle(
                        [
                            ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                            ("TOPPADDING", (0, 0), (-1, -1), 4),
                            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                            ("LEFTPADDING", (0, 0), (-1, -1), 0),
                            ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                            ("BOX", (0, 0), (-1, -1), 0.5, HexColor("#E5E7EB")),
                        ]
                    )
                )
                items.append(Spacer(1, 8))
                items.append(
                    Paragraph(
                        _esc(caption),
                        ParagraphStyle(
                            name=f"ShotCap_{id(shot_path)}",
                            fontName="Helvetica",
                            fontSize=8,
                            textColor=HexColor("#6B7280"),
                            alignment=TA_LEFT,
                        ),
                    )
                )
                items.append(img_table)
            except Exception as e:
                log(f"[WARNING] Could not embed screenshot {shot_path}: {e}")
            return items

        def _embed_page_shot(page_name: str, label: str | None = None) -> list:
            shot_path = _find_shot_for_page(page_name)
            if not shot_path:
                return []
            caption = label or f"Screenshot — {page_name}"
            return _embed_shot_path(shot_path, caption)

        doc = BaseDocTemplate(
            output_path,
            pagesize=A4,
            leftMargin=margin,
            rightMargin=margin,
            topMargin=margin,
            bottomMargin=margin,
        )
        cover_frame = Frame(
            0,
            0,
            page_w,
            page_h,
            id="cover",
            leftPadding=0,
            bottomPadding=0,
            rightPadding=0,
            topPadding=0,
            showBoundary=0,
        )
        normal_frame = Frame(
            margin,
            margin,
            page_w - 2 * margin,
            page_h - 2 * margin,
            id="normal",
            leftPadding=0,
            bottomPadding=0,
            rightPadding=0,
            topPadding=0,
            showBoundary=0,
        )
        doc.addPageTemplates(
            [
                PageTemplate(id="cover", frames=[cover_frame], onPage=_cover_page_template),
                PageTemplate(id="normal", frames=[normal_frame], onPage=lambda c, d: None),
            ]
        )
        styles = getSampleStyleSheet()
        styles.add(
            ParagraphStyle(
                name="SectionHead",
                fontName="Helvetica-Bold",
                fontSize=18,
                textColor=colors.HexColor("#0D1B2A"),
                spaceBefore=0,
                spaceAfter=0,
                leading=22,
            )
        )
        styles.add(
            ParagraphStyle(
                name="BodyText2",
                fontName="Helvetica",
                fontSize=10,
                textColor=colors.HexColor("#1F2937"),
                alignment=TA_LEFT,
                leading=14,
            )
        )
        styles.add(
            ParagraphStyle(
                name="IssueTitle",
                fontName="Helvetica-Bold",
                fontSize=13,
                textColor=colors.HexColor("#0D1B2A"),
                leading=16,
                spaceAfter=4,
            )
        )
        styles.add(
            ParagraphStyle(
                name="FixLabel",
                fontName="Helvetica-Bold",
                fontSize=9,
                textColor=colors.HexColor("#374151"),
                spaceBefore=2,
                spaceAfter=4,
            )
        )
        styles.add(
            ParagraphStyle(
                name="FixBody",
                fontName="Helvetica",
                fontSize=9,
                textColor=colors.HexColor("#1F2937"),
                leading=13,
            )
        )
        styles.add(
            ParagraphStyle(
                name="NoteMuted",
                fontName="Helvetica-Oblique",
                fontSize=9,
                textColor=colors.HexColor("#6B7280"),
                alignment=TA_LEFT,
                leading=12,
                spaceBefore=10,
            )
        )

        story: list = []

        # ── Cover (PageTemplate "cover") then switch to "normal" ──
        try:
            story.append(NextPageTemplate("normal"))
            story.append(PageBreak())
        except Exception as e:
            log(f"[WARNING] Cover page: {e}")
            story.append(PageBreak())

        # ── Executive Summary ──
        try:
            story.extend(_section_title("Executive Summary", styles))

            card_gap = 8
            card_w = (content_w - (card_gap * 3)) / 4
            score_table = Table(
                [[
                    ScoreCard(scores.get("performance", 0), "Performance", card_w),
                    ScoreCard(scores.get("seo", 0), "SEO", card_w),
                    ScoreCard(scores.get("accessibility", 0), "Accessibility", card_w),
                    ScoreCard(scores.get("best_practices", 0), "Best Practices", card_w),
                ]],
                colWidths=[card_w + card_gap] * 3 + [card_w],
            )
            score_table.setStyle(
                TableStyle(
                    [
                        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                        ("LEFTPADDING", (0, 0), (-1, -1), 0),
                        ("RIGHTPADDING", (0, 0), (-2, -1), card_gap),
                        ("RIGHTPADDING", (-1, 0), (-1, -1), 0),
                        ("TOPPADDING", (0, 0), (-1, -1), 0),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
                    ]
                )
            )
            story.append(score_table)
            story.append(Spacer(1, 18))

            counts = {"CRITICAL": 0, "HIGH": 0, "MEDIUM": 0, "LOW": 0}
            for iss in issues:
                sev = str(iss.get("severity", "LOW")).upper()
                counts[sev] = counts.get(sev, 0) + 1

            badge_specs = [
                ("CRITICAL", counts.get("CRITICAL", 0), "#C62828"),
                ("HIGH", counts.get("HIGH", 0), "#E65100"),
                ("MEDIUM", counts.get("MEDIUM", 0), "#F57F17"),
                ("LOW", counts.get("LOW", 0), "#2E7D32"),
            ]
            count_cells = []
            for label, n, hex_c in badge_specs:
                cell = Table(
                    [[Paragraph(
                        f'<font color="white"><b>{n} {label.title()}</b></font>',
                        ParagraphStyle(
                            name=f"count_{label}",
                            fontName="Helvetica-Bold",
                            fontSize=8,
                            alignment=TA_CENTER,
                            textColor=colors.white,
                            leading=10,
                        ),
                    )]],
                    colWidths=[content_w / 4 - 6],
                )
                cell.setStyle(
                    TableStyle(
                        [
                            ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor(hex_c)),
                            ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                            ("TOPPADDING", (0, 0), (-1, -1), 6),
                            ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                            ("LEFTPADDING", (0, 0), (-1, -1), 4),
                            ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                        ]
                    )
                )
                count_cells.append(cell)
            counts_row = Table([count_cells], colWidths=[content_w / 4] * 4)
            counts_row.setStyle(
                TableStyle(
                    [
                        ("LEFTPADDING", (0, 0), (-1, -1), 3),
                        ("RIGHTPADDING", (0, 0), (-1, -1), 3),
                        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ]
                )
            )
            story.append(counts_row)
            story.append(Spacer(1, 16))

            story.append(Paragraph("<b>Top priority fixes</b>", styles["BodyText2"]))
            story.append(Spacer(1, 8))
            priority = sorted(
                issues,
                key=lambda x: {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3}.get(
                    str(x.get("severity", "LOW")).upper(), 4
                ),
            )[:3]
            if not priority:
                story.append(Paragraph("No major issues detected.", styles["BodyText2"]))
            else:
                for i, iss in enumerate(priority, 1):
                    sev = str(iss.get("severity", "LOW")).upper()
                    row = Table(
                        [[
                            _severity_badge(sev),
                            Paragraph(
                                f"<b>{i}. {_esc(iss.get('title', ''))}</b> — {_esc(iss.get('fix', ''))}",
                                styles["BodyText2"],
                            ),
                        ]],
                        colWidths=[70, content_w - 70],
                    )
                    row.setStyle(
                        TableStyle(
                            [
                                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                                ("RIGHTPADDING", (0, 0), (0, 0), 8),
                                ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
                            ]
                        )
                    )
                    story.append(row)
            story.append(PageBreak())
        except Exception as e:
            log(f"[WARNING] Executive Summary: {e}")
            story.append(PageBreak())

        # ── What Is Working Well ──
        if include_screenshots:
            try:
                story.extend(_section_title("What Is Working Well", styles))
                story.append(
                    Paragraph(
                        "Key storefront surfaces captured during the audit:",
                        styles["BodyText2"],
                    )
                )
                for pname in ("homepage", "collection", "product"):
                    for item in _embed_page_shot(pname, f"Screenshot — {pname}"):
                        story.append(item)
                story.append(PageBreak())
            except Exception as e:
                log(f"[WARNING] What Is Working Well: {e}")
                story.append(PageBreak())

        # ── Issues ──
        try:
            story.extend(_section_title("Issues", styles))
            if not issues:
                story.append(Paragraph("No issues recorded.", styles["BodyText2"]))
            for iss in issues:
                try:
                    sev = str(iss.get("severity", "LOW")).upper()
                    border = severity_hex(sev)
                    page_name = str(iss.get("page") or "")
                    desc = _esc(iss.get("description"))
                    fix = _esc(iss.get("fix")).replace("\n", "<br/>")
                    title = _esc(iss.get("title"))

                    header = Table(
                        [[
                            _severity_badge(sev),
                            Paragraph(title, styles["IssueTitle"]),
                        ]],
                        colWidths=[70, content_w - 90],
                    )
                    header.setStyle(
                        TableStyle(
                            [
                                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                                ("RIGHTPADDING", (0, 0), (0, 0), 8),
                                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                            ]
                        )
                    )

                    fix_box = Table(
                        [
                            [Paragraph("HOW TO FIX", styles["FixLabel"])],
                            [Paragraph(fix, styles["FixBody"])],
                        ],
                        colWidths=[content_w - 36],
                    )
                    fix_box.setStyle(
                        TableStyle(
                            [
                                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F3F4F6")),
                                ("LEFTPADDING", (0, 0), (-1, -1), 10),
                                ("RIGHTPADDING", (0, 0), (-1, -1), 10),
                                ("TOPPADDING", (0, 0), (-1, 0), 8),
                                ("BOTTOMPADDING", (0, -1), (-1, -1), 8),
                                ("TOPPADDING", (0, 1), (-1, 1), 0),
                                ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#E5E7EB")),
                            ]
                        )
                    )

                    card = Table(
                        [
                            [header],
                            [Paragraph(f"Page: {_esc(page_name)}", styles["BodyText2"])],
                            [Paragraph(desc, styles["BodyText2"])],
                            [fix_box],
                        ],
                        colWidths=[content_w - 8],
                    )
                    card.setStyle(
                        TableStyle(
                            [
                                ("LEFTPADDING", (0, 0), (-1, -1), 12),
                                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                                ("TOPPADDING", (0, 0), (0, 0), 10),
                                ("TOPPADDING", (0, 1), (-1, -1), 4),
                                ("BOTTOMPADDING", (0, 0), (-1, -2), 4),
                                ("BOTTOMPADDING", (0, -1), (-1, -1), 10),
                                ("LINEBEFORE", (0, 0), (0, -1), 4, colors.HexColor(border)),
                                ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#E5E7EB")),
                                ("BACKGROUND", (0, 0), (-1, -1), colors.white),
                                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                            ]
                        )
                    )
                    story.append(card)

                    # Prefer explicit path on issue, else map from screenshots folder
                    shot_path = (iss.get("screenshot") or "").strip()
                    if shot_path and os.path.isfile(shot_path):
                        for item in _embed_shot_path(shot_path, f"Screenshot — {page_name}"):
                            story.append(item)
                    else:
                        for item in _embed_page_shot(page_name, f"Screenshot — {page_name}"):
                            story.append(item)
                    story.append(Spacer(1, 12))
                except Exception as e:
                    log(f"[WARNING] Issues: {e}")
                    continue
            story.append(PageBreak())
        except Exception as e:
            log(f"[WARNING] Issues: {e}")
            story.append(PageBreak())

        if not story:
            story.append(Paragraph("Store Audit Report", styles["Normal"]))
            story.append(Paragraph(_esc(domain or url), styles["Normal"]))

        doc.build(story, canvasmaker=NumberedCanvas)
        log(f"[INFO] PDF report saved: {output_path}")
        return output_path
    except Exception as e:
        log(f"[WARNING] PDF generation: {e}")
        try:
            os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
            fallback = SimpleDocTemplate(
                output_path,
                pagesize=A4,
                leftMargin=40,
                rightMargin=40,
                topMargin=40,
                bottomMargin=40,
            )
            styles = getSampleStyleSheet()
            domain_txt = str(result.get("domain") or result.get("url") or "")
            domain_txt = domain_txt.replace("&", "&amp;").replace("<", "&lt;")
            fallback.build(
                [
                    Paragraph("Store Audit Report", styles["Title"]),
                    Spacer(1, 12),
                    Paragraph(domain_txt, styles["Normal"]),
                    Spacer(1, 8),
                    Paragraph(f"Issues: {len(result.get('issues') or [])}", styles["Normal"]),
                ]
            )
            log(f"[INFO] PDF report saved: {output_path}")
            return output_path
        except Exception as e2:
            log(f"[WARNING] PDF generation failed: {e2}")
            return ""


NOISE_PATTERNS = [
    "monorail",
    "MonorailRequest",
    "shopify_pay",
    "shopify.com/manual",
    "pixel-migration",
    "Failed to fetch. Schemas:",
    "TypeError: Failed to fetch",
    "ERR_NAME_NOT_RESOLVED",  # DNS lookup — not store's fault
    "NotSameOriginAfterDefaultedToSameOriginByCoep",
    "CORS",  # Third party CORS — not store's fault
]


def is_noise_error(error_msg) -> bool:
    return any(p.lower() in str(error_msg).lower() for p in NOISE_PATTERNS)


# ─── Playwright audit ────────────────────────────────────────────
def run_playwright_audit(base_url: str, mode: str, output_folder: str, session: requests.Session, issues: list) -> dict:
    domain = safe_domain(base_url)
    shots_dir = os.path.join(output_folder, "screenshots")
    os.makedirs(shots_dir, exist_ok=True)
    take_shots = mode != "batch"

    apps_detected: list[str] = []
    theme = "Unknown"
    homepage_html = ""
    console_errors: list[str] = []

    pages = discover_pages(base_url, session)
    log(f"[INFO] Crawl plan: {', '.join(n for n, _ in pages)}")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False, args=["--start-maximized"])
        context = browser.new_context(
            viewport={"width": 1280, "height": 800},
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            ignore_https_errors=True,
        )
        page = context.new_page()

        def on_console(msg):
            if msg.type == "error":
                text = msg.text
                console_errors.append(text)
                if not is_noise_error(text):
                    log(f"[WARNING] Console error: {text[:200]}")

        page.on("console", on_console)

        def on_request_failed(request):
            try:
                failure = request.failure or ""
                text = f"{failure} {request.url}"
                if any(
                    x in text.upper()
                    for x in (
                        "ERR_CERT",
                        "SSL",
                        "CERTIFICATE",
                        "CERT_DATE_INVALID",
                        "NET::ERR_CERT",
                    )
                ):
                    console_errors.append(text)
            except Exception:
                pass

        page.on("requestfailed", on_request_failed)

        product_url = ""
        contact_url = ""

        for name, url in pages:
            try:
                log(f"[INFO] Crawling {name}: {url}")
                page.goto(url, wait_until="domcontentloaded", timeout=45000)
                if name in ("homepage", "product"):
                    time.sleep(2)
                    dismiss_popups(page)
                    time.sleep(2)
                    dismiss_popups(page)  # second pass for delayed popups
                else:
                    time.sleep(1.5)
                    dismiss_popups(page)
                html = page.content()
                if name == "homepage":
                    homepage_html = html
                    apps_detected = detect_apps(html)
                    theme = detect_theme(html)
                    check_seo(html, issues)
                    check_trust(html, issues)
                    check_homepage_deep(page, session, base_url, issues)
                if name == "product":
                    product_url = url
                if name == "contact":
                    contact_url = url

                shot_path = ""
                if take_shots:
                    shot_path = os.path.join(shots_dir, f"{domain}_{name}.png")
                    try:
                        clip_map = {
                            "homepage": {"x": 0, "y": 0, "width": 1280, "height": 600},
                            "collection": {"x": 0, "y": 0, "width": 1280, "height": 700},
                            "product": {"x": 0, "y": 0, "width": 1280, "height": 700},
                            "cart": {"x": 0, "y": 0, "width": 1280, "height": 600},
                            "contact": {"x": 0, "y": 0, "width": 1280, "height": 600},
                        }
                        clip = clip_map.get(name)
                        if clip:
                            page.screenshot(path=shot_path, clip=clip)
                        else:
                            page.screenshot(path=shot_path, full_page=True)
                        log(f"[INFO] Screenshot: {os.path.basename(shot_path)}")
                    except Exception as e:
                        log(f"[WARNING] Screenshot failed on {name}: {e}")
                        shot_path = ""

                check_dummy_text(html, name, issues)
                # Homepage broken links handled by check_homepage_deep (one card, ≤15)
                if name != "homepage":
                    check_links(page, session, name, issues, base_url)
                check_images(page, session, name, issues)

                if name == "homepage":
                    # Check for SSL/cert errors in console
                    ssl_errors = [
                        e
                        for e in console_errors
                        if any(
                            x in str(e).upper()
                            for x in [
                                "ERR_CERT",
                                "SSL",
                                "CERTIFICATE",
                                "CERT_DATE_INVALID",
                                "NET::ERR_CERT",
                            ]
                        )
                    ]
                    if ssl_errors:
                        add_issue(
                            issues,
                            "SSL Certificate Issue",
                            "CRITICAL",
                            "sitewide",
                            "SSL certificate errors detected on the store. This means the site may show security warnings to visitors in some browsers, which severely damages trust and can block purchases entirely.",
                            "Renew the SSL certificate immediately through your hosting provider or Shopify admin. Shopify-hosted stores get free SSL automatically — check if a custom domain SSL has expired.",
                            shot_path,
                        )
                        log("[WARNING] SSL certificate issue detected")

                    real_errors = [e for e in console_errors if not is_noise_error(e)]
                    # Exclude SSL rows from generic console-error issue (already covered)
                    real_errors = [
                        e
                        for e in real_errors
                        if not any(
                            x in str(e).upper()
                            for x in [
                                "ERR_CERT",
                                "SSL",
                                "CERTIFICATE",
                                "CERT_DATE_INVALID",
                                "NET::ERR_CERT",
                            ]
                        )
                    ]
                    if real_errors:
                        add_issue(
                            issues,
                            "Browser console errors",
                            "MEDIUM",
                            name,
                            f"{len(real_errors)} console error(s) on load.",
                            "Fix JS errors shown in browser console.",
                            shot_path,
                        )
            except Exception as e:
                log(f"[WARNING] Failed to crawl {name}: {e}")

        # Cart test
        try:
            if product_url:
                page.goto(product_url, wait_until="domcontentloaded", timeout=40000)
                time.sleep(2)
                dismiss_popups(page)
                time.sleep(2)
                dismiss_popups(page)  # second pass for delayed popups
                added = False
                for sel in (
                    'button[name="add"]',
                    'button:has-text("Add to cart")',
                    'button:has-text("Add to bag")',
                    'input[name="add"]',
                    '[data-testid*="add-to-cart"]',
                ):
                    try:
                        btn = page.locator(sel).first
                        if btn.count() and btn.is_visible():
                            btn.click(timeout=5000)
                            added = True
                            time.sleep(2)
                            break
                    except Exception:
                        continue
                cart_shot = ""
                if take_shots:
                    cart_shot = os.path.join(shots_dir, f"{domain}_cart_test.png")
                    try:
                        page.screenshot(path=cart_shot, full_page=True)
                        log(f"[INFO] Screenshot: {os.path.basename(cart_shot)}")
                    except Exception:
                        cart_shot = ""
                if added:
                    log("[INFO] Cart test: passed — item added")
                else:
                    log("[WARNING] Cart test: add button not found — manual check needed")
            else:
                log("[WARNING] Cart test skipped — no product URL found")
        except Exception as e:
            log(f"[WARNING] Cart test error: {e}")

        # Contact form
        try:
            if contact_url:
                page.goto(contact_url, wait_until="domcontentloaded", timeout=30000)
                time.sleep(1)
                dismiss_popups(page)
                for sel, value in (
                    ('input[name*="name" i], input[id*="name" i], input[type="text"]', "Test User"),
                    ('input[type="email"], input[name*="email" i]', "test@test.com"),
                    ('textarea, input[name*="message" i]', "Test"),
                ):
                    try:
                        el = page.locator(sel).first
                        if el.count():
                            el.fill(value, timeout=3000)
                    except Exception:
                        pass
                if take_shots:
                    cshot = os.path.join(shots_dir, f"{domain}_contact_form.png")
                    page.screenshot(
                        path=cshot,
                        clip={"x": 0, "y": 0, "width": 1280, "height": 600},
                    )
                    log(f"[INFO] Screenshot: {os.path.basename(cshot)}")
                log("[INFO] Contact form: found and screenshotted")
            else:
                log("[WARNING] Contact form: page not found")
        except Exception as e:
            log(f"[WARNING] Contact form error: {e}")

        # Mobile
        try:
            mobile = browser.new_context(
                viewport={"width": 390, "height": 844},
                user_agent="Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X)",
                is_mobile=True,
            )
            mp = mobile.new_page()
            mp.goto(base_url.rstrip("/") + "/", wait_until="domcontentloaded", timeout=40000)
            time.sleep(1.5)
            dismiss_popups(mp)
            mhtml = mp.content()
            if 'name="viewport"' not in mhtml.lower() and "name='viewport'" not in mhtml.lower():
                add_issue(
                    issues,
                    "Missing mobile viewport meta",
                    "HIGH",
                    "homepage",
                    "No viewport meta tag detected.",
                    "Add <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">.",
                )
                log("[WARNING] Mobile viewport meta missing")
            else:
                log("[INFO] Mobile viewport meta [OK]")
            if take_shots:
                mshot = os.path.join(shots_dir, f"{domain}_mobile.png")
                mp.screenshot(
                    path=mshot,
                    clip={"x": 0, "y": 0, "width": 390, "height": 700},
                )
                log(f"[INFO] Mobile screenshot saved")
            mobile.close()
        except Exception as e:
            log(f"[WARNING] Mobile check error: {e}")

        browser.close()

    if apps_detected:
        log(f"[INFO] Apps detected: {', '.join(apps_detected)}")
    else:
        log("[INFO] Apps detected: none")

    monthly = sum(APP_PRICING.get(a, 0) for a in apps_detected)
    return {
        "apps_detected": apps_detected,
        "theme": theme,
        "monthly_app_cost": monthly,
        "screenshots_folder": shots_dir,
        "homepage_html": homepage_html,
    }


# ─── Main ────────────────────────────────────────────────────────
def main() -> None:
    try:
        config = json.loads(sys.stdin.read() or "{}")
    except Exception as e:
        log(f"[ERROR] Failed to read config: {e}")
        sys.exit(1)

    url = str(config.get("url") or "").strip()
    mode = str(config.get("mode") or "deep").strip().lower() or "deep"
    output_folder = str(config.get("outputFolder") or "").strip()

    if not url:
        log("[ERROR] Store URL is required.")
        sys.exit(1)
    if not url.startswith("http"):
        url = "https://" + url

    def clean_audit_url(url):
        """Strip UTM params and use only base URL for auditing."""
        if not url:
            return url
        try:
            from urllib.parse import urlparse, urlunparse
            parsed = urlparse(url)
            # Keep only scheme + netloc + path
            clean = urlunparse((
                parsed.scheme, parsed.netloc,
                parsed.path.rstrip('/') + '/',
                '', '', ''
            ))
            return clean
        except Exception:
            return url

    url = clean_audit_url(url)
    domain = safe_domain(url)

    try:
        from sentivo_extractor.config import leads_folder, ensure_master_structure
        ensure_master_structure()
        if not output_folder:
            output_folder = leads_folder(domain)
    except Exception:
        if not output_folder:
            output_folder = os.path.join(os.path.expanduser("~"), "Desktop", "store-audits")
    os.makedirs(output_folder, exist_ok=True)
    os.makedirs(os.path.join(output_folder, "screenshots"), exist_ok=True)

    log(f"[INFO] Starting Store Auditor — {url}")
    log(f"[INFO] Mode: {mode}")
    log(f"[INFO] Output: {output_folder}")

    session = requests.Session()
    session.headers.update(
        {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    )

    issues: list = []

    # A) Lighthouse
    lh = run_lighthouse(url)
    scores = lh["scores"]
    lighthouse_failed = not bool(lh.get("ok"))
    perf_score = scores.get("performance")
    if (
        not lighthouse_failed
        and isinstance(perf_score, (int, float))
        and perf_score < 50
    ):
        add_issue(
            issues,
            "Low PageSpeed / Performance",
            "HIGH",
            "homepage",
            f"Performance score is {perf_score}/100 — well below the recommended threshold of 50+. Google uses Core Web Vitals as a direct ranking signal, meaning this store is actively losing organic search positions to faster competitors. A 1-second delay in load time reduces conversions by approximately 7%.",
            "1. Convert hero images to WebP format\n2. Lazy load all below-fold images\n3. Defer non-critical scripts (Gorgias, LoyaltyLion)\n4. Remove unused CSS\n5. Enable Shopify CDN for all assets",
        )

    # B/C) Playwright crawl
    try:
        pw = run_playwright_audit(url, mode, output_folder, session, issues)
    except Exception as e:
        log(f"[ERROR] Playwright audit failed: {e}")
        pw = {
            "apps_detected": [],
            "theme": "Unknown",
            "monthly_app_cost": 0,
            "screenshots_folder": os.path.join(output_folder, "screenshots"),
        }

    # Apply severity-based score impact after all issues collected
    scores = apply_issue_score_impact(scores, issues)

    # Ensure deep-check findings are present before PDF (debug visibility)
    for iss in issues:
        log(
            f"[INFO] PDF issue: [{iss.get('severity')}] {iss.get('title')} "
            f"— {str(iss.get('description') or '')[:100]}"
        )

    pdf_path = ""
    pdf_path = os.path.join(output_folder, f"audit_{domain}.pdf")
    try:
        result_preview = {
            "url": url,
            "domain": domain,
            "scores": scores,
            "issues": list(issues),
            "apps_detected": pw.get("apps_detected", []),
            "theme": pw.get("theme", "Unknown"),
            "monthly_app_cost": pw.get("monthly_app_cost", 0),
        }
        include_shots = mode != "batch"
        generate_pdf(result_preview, pdf_path, include_screenshots=include_shots)
        if not os.path.isfile(pdf_path):
            pdf_path = ""
    except Exception as e:
        log(f"[WARNING] PDF generation failed: {e}")
        pdf_path = ""

    result = {
        "url": url,
        "domain": domain,
        "scores": scores,
        "issues": issues,
        "apps_detected": pw.get("apps_detected", []),
        "theme": pw.get("theme", "Unknown"),
        "monthly_app_cost": pw.get("monthly_app_cost", 0),
        "pdf_path": pdf_path,
        "screenshots_folder": pw.get("screenshots_folder", os.path.join(output_folder, "screenshots")),
        "lighthouse_failed": lighthouse_failed,
    }

    log(f"[INFO] Issues found: {len(issues)}")
    log(f"[INFO] Done.")
    print(f"<<<AUDIT_RESULT>>>{json.dumps(result)}", flush=True)


if __name__ == "__main__":
    main()
