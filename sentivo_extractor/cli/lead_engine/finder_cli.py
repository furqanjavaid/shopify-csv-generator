"""
Lead Engine — Lead Finder CLI
Uses Playwright to scrape Google Maps for businesses,
detects Shopify stores, extracts emails.
Supports CAPTCHA pause — sends special signal to Electron
so user can solve manually, then continues.
"""
import json
import sys
import time
import re
import csv
import os
import requests
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeout


# ─── Signals to Electron ─────────────────────────────────────────
def log(msg):
    print(msg, flush=True)

def signal_captcha():
    """Tell Electron to show CAPTCHA pause UI"""
    print("<<<CAPTCHA>>>", flush=True)

def signal_continue():
    """Tell Electron CAPTCHA is done"""
    print("<<<CAPTCHA_DONE>>>", flush=True)


# ─── Shopify Detection ───────────────────────────────────────────
def is_shopify(html_text):
    signals = [
        "cdn.shopify.com",
        "Shopify.theme",
        "shopify-section",
        "myshopify.com",
        "/cdn/shop/",
        "shopify-payment-button",
    ]
    return any(s in html_text for s in signals)


# ─── Email Extraction ────────────────────────────────────────────
EMAIL_REGEX = re.compile(
    r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}"
)

# Contact / about paths tried in order (at least 5 before giving up)
CONTACT_PAGE_PATHS = [
    "/pages/contact-us",
    "/pages/contact",
    "/contact",
    "/contact-us",
    "/pages/about-us",
    "/about",
    "/about-us",
    "/pages/about",
    "/pages/team",
    "/pages/faq",
    "/pages/help",
    "/pages/support",
    "/pages/reach-us",
    "/pages/get-in-touch",
    # Shopify policy pages often hold the merchant email
    "/policies/contact-information",
    "/policies/privacy-policy",
]

PAGE_FETCH_TIMEOUT = 8  # seconds
MIN_CONTACT_PATHS = 5

SKIP_DOMAINS = {
    "mpthemes.net",
    "shopify.com",
    "myshopify.com",
    "klaviyo.com",
    "mailchimp.com",
    "omnisend.com",
    "gorgias.com",
    "zendesk.com",
    "freshdesk.com",
    "tidio.com",
    "privy.com",
    "yotpo.com",
    "stamped.io",
    "recharge.com",
    "bold.co",
    "pagefly.io",
    "sentry.io",
    "example.com",
    "schema.org",
    "w3.org",
    "jquery.com",
    "google.com",
    "googletagmanager.com",
    "facebook.com",
    "apple.com",
    "amazon.com",
    "cloudflare.com",
}

GENERIC_EMAIL_DOMAINS = {
    "gmail.com",
    "googlemail.com",
    "yahoo.com",
    "yahoo.co.uk",
    "hotmail.com",
    "hotmail.co.uk",
    "outlook.com",
    "live.com",
    "icloud.com",
    "me.com",
    "aol.com",
    "protonmail.com",
    "proton.me",
    "gmx.com",
    "mail.com",
}

# B2B outreach preference within own-domain emails
OWN_DOMAIN_LOCAL_PRIORITY = (
    "partnerships",
    "partnership",
    "marketing",
    "pr",
    "bd",
    "business",
    "collab",
    "collaborations",
    "hello",
    "contact",
    "info",
    "enquiries",
    "enquiry",
    "support",
    "sales",
)


def store_base_domain(store_url: str) -> str:
    """Extract registrable-ish host from store URL (e.g. glamtouch.co.uk)."""
    if not store_url:
        return ""
    raw = str(store_url).strip().lower()
    if "://" not in raw:
        raw = "https://" + raw
    try:
        from urllib.parse import urlparse

        host = urlparse(raw).netloc or ""
    except Exception:
        host = raw.split("/")[0]
    host = host.split("@")[-1].split(":")[0].strip().lstrip("www.")
    return host


def email_domain(email: str) -> str:
    if not email or "@" not in email:
        return ""
    return email.rsplit("@", 1)[-1].strip().lower()


def _is_skip_domain(domain: str) -> bool:
    domain = (domain or "").lower().lstrip(".")
    if not domain:
        return True
    for skip in SKIP_DOMAINS:
        if domain == skip or domain.endswith("." + skip):
            return True
    return False


def _matches_store_domain(email_dom: str, store_dom: str) -> bool:
    """True if email is on the store's own domain (incl. subdomains)."""
    email_dom = (email_dom or "").lower()
    store_dom = (store_dom or "").lower()
    if not email_dom or not store_dom:
        return False
    return email_dom == store_dom or email_dom.endswith("." + store_dom)


def _local_part_rank(email: str) -> int:
    local = email.split("@", 1)[0].lower().split("+", 1)[0]
    try:
        return OWN_DOMAIN_LOCAL_PRIORITY.index(local)
    except ValueError:
        return 100


def pick_best_email(candidates, store_url: str = "") -> str:
    """
    Priority:
      1) Own-domain emails (partnerships/marketing/pr > hello/contact/info > other)
      2) Generic freemail (gmail/yahoo/…) only if no own-domain found
      3) Never platform / tool domains in SKIP_DOMAINS
    """
    store_dom = store_base_domain(store_url)
    seen = set()
    cleaned = []
    for raw in candidates or []:
        e = str(raw or "").strip().lower()
        if not e or e in seen:
            continue
        if (
            e.endswith((".png", ".jpg", ".jpeg", ".gif", ".css", ".js", ".svg", ".webp"))
            or "%" in e
            or len(e) >= 80
            or "@" not in e
        ):
            continue
        dom = email_domain(e)
        if _is_skip_domain(dom):
            continue
        seen.add(e)
        cleaned.append(e)

    if not cleaned:
        return ""

    own = [e for e in cleaned if _matches_store_domain(email_domain(e), store_dom)]
    if own:
        own.sort(key=_local_part_rank)
        return own[0]

    # No own-domain → freemail fallback only (never leftover platform-adjacent hosts)
    generic = [e for e in cleaned if email_domain(e) in GENERIC_EMAIL_DOMAINS]
    if generic:
        return generic[0]

    return ""


def collect_emails_from_html(html_text) -> list:
    """
    Collect ALL candidate emails from HTML:
    mailto: links, JSON-LD, visible text, and raw HTML regex.
    """
    import json as _json

    found = []

    def _add(e):
        if e:
            found.append(str(e).strip())

    html_text = html_text or ""

    # Method 1: mailto: href links
    try:
        soup = BeautifulSoup(html_text, "html.parser")
        for a in soup.find_all("a", href=True):
            href = (a.get("href") or "").strip()
            if href.lower().startswith("mailto:"):
                _add(href[7:].split("?")[0].strip())
    except Exception:
        pass

    # Method 2: JSON-LD structured data
    try:
        soup = BeautifulSoup(html_text, "html.parser")
        for script in soup.find_all("script", type="application/ld+json"):
            try:
                data = _json.loads(script.string or "")
                items = data if isinstance(data, list) else [data]
                for item in items:
                    if isinstance(item, dict):
                        _add(item.get("email", ""))
                        cp = item.get("contactPoint", {})
                        if isinstance(cp, dict):
                            _add(cp.get("email", ""))
                        elif isinstance(cp, list):
                            for point in cp:
                                if isinstance(point, dict):
                                    _add(point.get("email", ""))
            except Exception:
                continue
    except Exception:
        pass

    # Method 3: All visible text content
    try:
        soup = BeautifulSoup(html_text, "html.parser")
        for tag in soup(["script", "style", "noscript"]):
            tag.decompose()
        plain_text = soup.get_text(separator=" ")
        found.extend(EMAIL_REGEX.findall(plain_text))
    except Exception:
        pass

    # Method 4: Raw HTML regex
    found.extend(EMAIL_REGEX.findall(html_text))

    return found


def extract_email(html_text, store_url: str = ""):
    """Extract best email from HTML — own-domain first, skip third-party tools."""
    return pick_best_email(collect_emails_from_html(html_text), store_url=store_url)


def extract_footer_emails(html_text, store_url: str = "") -> str:
    """
    Scrape homepage footer for mailto: links and email-pattern text.
    (Equivalent to scrolling to the bottom — footer markup in HTML.)
    """
    if not html_text:
        return ""
    try:
        soup = BeautifulSoup(html_text, "html.parser")
    except Exception:
        return ""

    footer_chunks = []
    for footer in soup.find_all("footer"):
        footer_chunks.append(str(footer))
    for el in soup.find_all(True, id=re.compile(r"footer", re.I)):
        footer_chunks.append(str(el))
    for el in soup.find_all(True, class_=re.compile(r"footer", re.I)):
        footer_chunks.append(str(el))

    # Fallback: last ~20% of the document (bottom of page)
    if not footer_chunks:
        cut = max(0, int(len(html_text) * 0.8))
        footer_chunks.append(html_text[cut:])

    found = []
    for chunk in footer_chunks:
        found.extend(collect_emails_from_html(chunk))

    return pick_best_email(found, store_url=store_url)


def scrape_contact_pages_for_email(base_url, session, homepage_html: str = "") -> str:
    """
    Try contact/about/team/policy paths in order (8s timeout each).
    Tries at least MIN_CONTACT_PATHS paths before giving up.
    Also checks homepage footer.
    """
    base = (base_url or "").rstrip("/")
    candidates = []

    # Homepage footer first (cheap — already have HTML often)
    if homepage_html:
        footer_email = extract_footer_emails(homepage_html, store_url=base_url)
        if footer_email:
            candidates.append(footer_email)

    tried = 0
    best = ""
    for path in CONTACT_PAGE_PATHS:
        tried += 1
        try:
            r = session.get(base + path, timeout=PAGE_FETCH_TIMEOUT, allow_redirects=True)
            if r.status_code != 200:
                # Keep going until we've attempted enough paths
                if tried >= MIN_CONTACT_PATHS and best:
                    break
                continue
            email = extract_email(r.text, store_url=base_url)
            if email:
                candidates.append(email)
                best = pick_best_email(candidates, store_url=base_url)
                # Own-domain hit — still honour "try at least 5 paths" for better B2B local-part
                store_dom = store_base_domain(base_url)
                if (
                    tried >= MIN_CONTACT_PATHS
                    and best
                    and _matches_store_domain(email_domain(best), store_dom)
                ):
                    break
        except Exception:
            if tried >= MIN_CONTACT_PATHS and best:
                break
            continue

    return pick_best_email(candidates, store_url=base_url)


def get_contact_email(base_url, session, homepage_html: str = ""):
    return scrape_contact_pages_for_email(base_url, session, homepage_html=homepage_html)


def extract_phone_from_html(html_text):
    """Extract phone number from website HTML."""
    # Look for tel: links first (most reliable)
    tel_links = re.findall(r'tel:([\+\d\s\-\(\)]{7,20})', html_text)
    if tel_links:
        return tel_links[0].strip()

    # Look for common UK/international phone patterns
    phones = re.findall(
        r'(?:(?:\+44|0044|0)[\s\-]?(?:\d[\s\-]?){9,10}|'
        r'\+1[\s\-]?\(?\d{3}\)?[\s\-]?\d{3}[\s\-]?\d{4}|'
        r'\+\d{1,3}[\s\-]?\d{6,14})',
        html_text
    )
    blocked_patterns = ['0000000', '1234567', '9999999']
    clean = [
        p.strip() for p in phones
        if not any(b in p for b in blocked_patterns)
        and len(p.strip()) >= 7
    ]
    return clean[0] if clean else ""


def extract_socials_from_html(html_text):
    """Extract social media links from website HTML."""
    socials = {}

    patterns = {
        "instagram": r'instagram\.com/([A-Za-z0-9_.]+)',
        "facebook":  r'facebook\.com/([A-Za-z0-9_.]+)',
        "twitter":   r'(?:twitter|x)\.com/([A-Za-z0-9_]+)',
        "tiktok":    r'tiktok\.com/@([A-Za-z0-9_.]+)',
        "linkedin":  r'linkedin\.com/(?:company|in)/([A-Za-z0-9_\-]+)',
    }

    blocked = ['sharer', 'share', 'intent', 'dialog', 'login',
               'home', 'platform', 'plugins', 'widgets']

    for platform, pattern in patterns.items():
        matches = re.findall(pattern, html_text, re.IGNORECASE)
        clean = [m for m in matches if not any(b in m.lower() for b in blocked)]
        if clean:
            socials[platform] = clean[0]

    return socials


def deep_scrape_contact(base_url, session, homepage_html: str = ""):
    """
    Pass 3 — scrape contact/about/team/policy pages for missing data.
    Returns dict with email, phone, whatsapp, socials.
    """
    result = {"email": "", "phone": "", "whatsapp": "", "socials": {}}
    base = (base_url or "").rstrip("/")

    # Email via shared discovery (footer + full path list, ≥5 tries, 8s timeout)
    result["email"] = scrape_contact_pages_for_email(
        base_url, session, homepage_html=homepage_html
    )

    if homepage_html:
        if not result["phone"]:
            result["phone"] = extract_phone_from_html(homepage_html)
        if not result["socials"]:
            result["socials"] = extract_socials_from_html(homepage_html)

    tried = 0
    for path in CONTACT_PAGE_PATHS:
        # Email already handled; keep scanning for phone / socials / whatsapp
        if result["email"] and result["phone"] and result["socials"] and result["whatsapp"]:
            break
        tried += 1
        try:
            r = session.get(
                base + path,
                timeout=PAGE_FETCH_TIMEOUT,
                allow_redirects=True,
            )
            if r.status_code != 200:
                continue

            html = r.text

            if not result["phone"]:
                result["phone"] = extract_phone_from_html(html)

            if not result["whatsapp"]:
                wa_matches = re.findall(
                    r"wa\.me/(\d{7,15})|"
                    r"whatsapp.*?(\+?[\d\s\-]{7,15})",
                    html,
                    re.IGNORECASE,
                )
                for match in wa_matches:
                    wa_num = match[0] or match[1]
                    if wa_num:
                        result["whatsapp"] = wa_num.strip()
                        break

            if not result["socials"]:
                result["socials"] = extract_socials_from_html(html)

            if result["email"] and result["phone"] and tried >= MIN_CONTACT_PATHS:
                break

        except Exception:
            continue

    return result


# ─── Lead Scoring ────────────────────────────────────────────────
def score_lead(has_shopify, has_email, has_phone, has_website, rating, reviews):
    score = 0
    if has_shopify:             score += 50
    if has_email:               score += 20
    if has_phone:               score += 10
    if has_website:             score += 10
    if rating and rating >= 4:  score += 5
    if reviews and reviews > 10: score += 5
    return score


def clean_google_url(raw_url):
    """Extract real URL from Google redirect wrapper."""
    if not raw_url:
        return ""
    # Handle /url?q=... format
    if "/url?q=" in raw_url or "/url?q=" in raw_url:
        from urllib.parse import urlparse, parse_qs, unquote
        # Get the q parameter
        if "?q=" in raw_url:
            q_part = raw_url.split("?q=")[1]
            real_url = q_part.split("&")[0]
            return unquote(real_url)
    # Handle full google.com/url?q= format
    if "google.com/url" in raw_url:
        from urllib.parse import urlparse, parse_qs
        parsed = urlparse(raw_url)
        params = parse_qs(parsed.query)
        if "q" in params:
            return params["q"][0]
    return raw_url


def clean_utm(url):
    """Remove UTM parameters and other tracking params from URL."""
    if not url:
        return url
    try:
        from urllib.parse import urlparse, urlencode, parse_qs, urlunparse
        parsed = urlparse(url)
        # Remove tracking params
        blocked_params = {
            'utm_source', 'utm_medium', 'utm_campaign', 'utm_content',
            'utm_term', 'utm_id', 'fbclid', 'gclid', 'msclkid',
            'opi', 'sa', 'ved', 'usg', 'rclk', 'y_source',
            'extid', 'g_ep'
        }
        params = parse_qs(parsed.query, keep_blank_values=True)
        clean_params = {k: v for k, v in params.items()
                       if k.lower() not in blocked_params}
        clean_query = urlencode(clean_params, doseq=True)
        clean = urlunparse((
            parsed.scheme, parsed.netloc, parsed.path,
            parsed.params, clean_query, ''
        ))
        # Remove trailing ? if no params left
        return clean.rstrip('?').rstrip('/') + '/'
    except Exception:
        return url


# ─── Google Maps Scraper ─────────────────────────────────────────
def _click_maps_card(element, label: str = "card") -> bool:
    """
    Click a Google Maps listing card.
    Image overlays often intercept pointer events — use force=True,
    then fall back to a JS click. 5s timeout; skip card on failure.
    """
    try:
        element.click(force=True, timeout=5000)
        return True
    except Exception:
        try:
            element.evaluate("el => el.click()")
            return True
        except Exception:
            log(f"[WARNING] Skipping {label} — click intercepted / timed out")
            return False


def scrape_google_maps(industry, location, max_results, page):
    """
    Uses Playwright (headless=False) to scrape Google Maps.
    Returns list of business dicts.
    Sends <<<CAPTCHA>>> signal if CAPTCHA detected.
    """
    businesses = []

    # First arg is the full search query (Smart Mode passes complete query strings)
    search_query = industry
    maps_url = f"https://www.google.com/maps/search/{requests.utils.quote(search_query)}"

    log(f"[INFO] Opening Google Maps: {search_query}")
    page.goto(maps_url, wait_until="domcontentloaded", timeout=30000)
    time.sleep(3)

    # ── CAPTCHA check
    if _is_captcha(page):
        log("[WARNING] CAPTCHA detected — waiting for user to solve...")
        signal_captcha()
        # Wait up to 3 minutes for user to solve
        for _ in range(180):
            time.sleep(1)
            if not _is_captcha(page):
                break
        signal_continue()
        log("[INFO] CAPTCHA solved — continuing...")
        time.sleep(2)

    log("[INFO] Loading results (deep scroll)...")
    try:
        # Wait for feed to appear
        page.wait_for_selector('div[role="feed"]', timeout=10000)

        for i in range(20):
            # Scroll the feed panel
            page.evaluate('''
                const feed = document.querySelector('div[role="feed"]');
                if (feed) feed.scrollTop += 1500;
            ''')
            time.sleep(1.5)

            # Check if "You've reached the end" message appeared
            end_text = page.locator('span:has-text("You\'ve reached the end")').count()
            if end_text > 0:
                log(f"[INFO] Reached end of results after {i+1} scrolls")
                break
    except Exception as e:
        log(f"[WARNING] Scroll error: {e}")

    # ── Extract business cards
    cards = page.locator(
        'a[href*="/maps/place/"]'
    ).all()

    log(f"[INFO] Found {len(cards)} business cards on map")

    seen = set()
    for idx, card in enumerate(cards, start=1):
        try:
            name = card.get_attribute("aria-label") or ""
            href = card.get_attribute("href") or ""
            if not name or name in seen:
                continue
            seen.add(name)

            # Click to get details (force + JS fallback; skip on failure)
            if not _click_maps_card(card, label=f"card {idx} ({name[:40]})"):
                continue
            time.sleep(3)

            # Wait for detail panel
            try:
                page.wait_for_selector('div[role="main"]', timeout=5000)
            except Exception:
                pass

            # Get website — try selectors in order
            website = ""
            website_selectors = [
                'a[data-item-id="authority"]',
                'a[aria-label*="website" i]',
                'a[href*="http"]:not([href*="google"]):not([href*="maps"])',
            ]
            for sel in website_selectors:
                try:
                    website_el = page.locator(sel).first
                    if website_el.count() == 0:
                        continue
                    href_val = website_el.get_attribute("href") or ""
                    if not href_val:
                        continue
                    href_lower = href_val.lower()
                    # Keep Google /url?q= redirects so clean_google_url can unwrap them
                    is_redirect = "/url?q=" in href_val or "google.com/url" in href_lower
                    if ("google.com" in href_lower or "maps.google" in href_lower) and not is_redirect:
                        continue
                    website = href_val
                    break
                except Exception:
                    continue

            website = clean_google_url(website)
            website = clean_utm(website)

            # Get phone
            phone = ""
            try:
                phone_el = page.locator(
                    'button[data-item-id*="phone"] div.fontBodyMedium'
                ).first
                phone = phone_el.inner_text() or ""
            except Exception:
                pass

            # Get rating
            rating = 0.0
            reviews = 0
            try:
                rating_el = page.locator(
                    'span.ceNzKf, span[aria-label*="stars"]'
                ).first
                rating_text = rating_el.get_attribute("aria-label") or ""
                r_match = re.search(r"([\d.]+)", rating_text)
                if r_match:
                    rating = float(r_match.group(1))
                rev_el = page.locator(
                    'span[aria-label*="review"]'
                ).first
                rev_text = rev_el.get_attribute("aria-label") or ""
                rv_match = re.search(r"([\d,]+)", rev_text)
                if rv_match:
                    reviews = int(rv_match.group(1).replace(",", ""))
            except Exception:
                pass

            businesses.append({
                "name":    name.strip(),
                "website": website.strip(),
                "phone":   phone.strip(),
                "rating":  rating,
                "reviews": reviews,
            })

            log(
                f"[INFO] Card {idx}: name={name.strip()}, "
                f"website={website.strip() or '(empty)'}, phone={phone.strip() or '(empty)'}"
            )
            log(f"[INFO] [{len(businesses)}/{max_results}] {name.strip()}")

            if len(businesses) >= max_results:
                break

        except Exception as e:
            log(f"[WARNING] Card {idx} failed: {e}")
            continue

    return businesses


def _is_captcha(page):
    try:
        url = page.url.lower()
        title = page.title().lower()
        return (
            "sorry" in title
            or "captcha" in url
            or "recaptcha" in url
            or "/sorry/" in url
        )
    except Exception:
        return False


def _normalize_domain(url_or_domain: str) -> str:
    raw = (url_or_domain or "").strip().lower()
    if not raw:
        return ""
    if "://" not in raw:
        raw = "https://" + raw
    try:
        from urllib.parse import urlparse

        host = urlparse(raw).netloc or raw
    except Exception:
        host = raw
    host = host.split("@")[-1].split(":")[0].strip().lstrip("www.")
    return host


def _save_lead_to_campaign(lead: dict, campaign_id: int, region: str) -> dict:
    """
    Insert lead into CRM if domain is new. Returns
    {saved: bool, skipped: bool, lead_id: int|None}.
    """
    from datetime import datetime

    from sentivo_extractor.cli.lead_engine.campaign_cli import (
        ensure_schema,
        find_domain_campaign,
        get_campaign,
    )
    from sentivo_extractor.config import db_path
    import sqlite3

    ensure_schema()
    domain = _normalize_domain(lead.get("website") or "")
    if not domain:
        return {"saved": False, "skipped": True, "reason": "no_domain"}

    existing = find_domain_campaign(domain)
    if existing:
        camp_name = existing.get("campaign_name") or "Uncategorized"
        log(
            f"[WARN] Domain {domain} already exists in campaign '{camp_name}' — skipped"
        )
        return {
            "saved": False,
            "skipped": True,
            "reason": "duplicate",
            "existing_campaign": camp_name,
            "existing_lead_id": existing.get("lead_id"),
        }

    camp = get_campaign(int(campaign_id))
    if not camp:
        raise RuntimeError(f"Campaign id={campaign_id} not found.")

    socials = {
        k: lead.get(k, "")
        for k in ("instagram", "facebook", "tiktok", "whatsapp")
        if lead.get(k)
    }
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = sqlite3.connect(db_path("crm.db"))
    try:
        cur = conn.execute(
            """
            INSERT INTO leads (
                brand_name, domain, email, region, score, phone, socials,
                status, campaign_id, created_at, last_activity_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'new', ?, ?, ?)
            """,
            (
                (lead.get("name") or domain).strip(),
                domain,
                (lead.get("email") or "").strip(),
                (region or "").strip(),
                float(lead.get("score") or 0),
                (lead.get("phone") or "").strip(),
                json.dumps(socials, ensure_ascii=False),
                int(campaign_id),
                now,
                now,
            ),
        )
        lead_id = int(cur.lastrowid)
        conn.execute(
            """
            INSERT INTO activity_log (lead_id, activity_type, description, created_at)
            VALUES (?, 'found', ?, ?)
            """,
            (
                lead_id,
                f"Found via Lead Finder — campaign '{camp.get('name')}'",
                now,
            ),
        )
        conn.commit()
    finally:
        conn.close()

    # Also copy into campaign leads folder as a JSON sidecar if possible
    try:
        from sentivo_extractor.config import campaign_folder

        folder = campaign_folder(camp["slug"])
        leads_dir = os.path.join(folder, "leads")
        os.makedirs(leads_dir, exist_ok=True)
        safe = re.sub(r"[^\w.\-]+", "_", domain) or "lead"
        with open(
            os.path.join(leads_dir, f"{safe}.json"), "w", encoding="utf-8"
        ) as f:
            json.dump(
                {**lead, "domain": domain, "campaign_id": campaign_id, "crm_id": lead_id},
                f,
                indent=2,
                ensure_ascii=False,
            )
    except Exception:
        pass

    return {"saved": True, "skipped": False, "lead_id": lead_id, "domain": domain}


# ─── Main ────────────────────────────────────────────────────────
def main():
    import argparse

    parser = argparse.ArgumentParser(description="Sentivo Lead Finder")
    parser.add_argument(
        "--campaign-id",
        type=int,
        default=None,
        help="Required campaign id (also accepted via stdin JSON campaignId)",
    )
    args, _unknown = parser.parse_known_args()

    raw_stdin = sys.stdin.read() if not sys.stdin.isatty() else ""
    try:
        config = json.loads(raw_stdin) if raw_stdin.strip() else {}
    except Exception as e:
        log(f"[ERROR] Failed to read config: {e}")
        sys.exit(1)

    industry = str(config.get("industry", "")).strip()
    location = str(config.get("location", "")).strip()
    max_leads = int(config.get("maxLeads", 50))
    campaign_id = args.campaign_id or config.get("campaignId") or config.get(
        "campaign_id"
    )
    try:
        campaign_id = int(campaign_id) if campaign_id not in (None, "", 0, "0") else None
    except Exception:
        campaign_id = None

    if not campaign_id:
        log("[ERROR] campaign_id is required. Select or create a campaign first.")
        sys.exit(1)

    if not industry or not location:
        log("[ERROR] Industry and location are required.")
        sys.exit(1)

    try:
        from sentivo_extractor.config import (
            leads_run_folder,
            ensure_master_structure,
            campaign_folder,
        )
        from sentivo_extractor.cli.lead_engine.campaign_cli import (
            ensure_schema,
            get_campaign,
        )
    except Exception:
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))
        from sentivo_extractor.config import (
            leads_run_folder,
            ensure_master_structure,
            campaign_folder,
        )
        from sentivo_extractor.cli.lead_engine.campaign_cli import (
            ensure_schema,
            get_campaign,
        )

    ensure_master_structure()
    ensure_schema()
    camp = get_campaign(int(campaign_id))
    if not camp:
        log(f"[ERROR] Campaign id={campaign_id} not found.")
        sys.exit(1)

    safe_industry = re.sub(r"[^\w]", "_", industry)
    safe_location = re.sub(r"[^\w]", "_", location)
    output_folder = leads_run_folder(f"{safe_industry}_{safe_location}")
    camp_root = campaign_folder(camp["slug"])

    log(f"[INFO] Starting Lead Finder — {industry} in {location}")
    log(f"[INFO] Campaign: #{campaign_id} {camp['name']} ({camp['slug']})")
    log(f"[INFO] Max leads: {max_leads}")
    log(f"[INFO] Output: {output_folder}")
    log(f"[INFO] Campaign folder: {camp_root}")

    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
    })

    leads = []
    shopify_count = 0

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=False,
            args=["--start-maximized"]
        )
        context = browser.new_context(
            viewport={"width": 1280, "height": 800},
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        )
        page = context.new_page()

        try:
            log("[INFO] Smart Mode: running 4 query variations for better coverage")

            # Common big chains to exclude
            big_chains = ["Zara", "H&M", "Primark", "Next", "Marks Spencer",
                          "ASOS", "Topshop", "River Island", "New Look", "Uniqlo"]
            exclude_str = " ".join([f"-{b}" for b in big_chains[:5]])

            queries = [
                f"{industry} in {location}",                          # Base
                f"independent {industry} in {location}",              # Independent
                f'"{industry}" "online store" {location}',            # Online focused
                f"{industry} boutique {location} {exclude_str}",      # Exclude big chains
            ]

            all_businesses = []
            seen_names = set()

            for i, query in enumerate(queries):
                log(f"[INFO] Smart search {i+1}/4: {query}")
                try:
                    results = scrape_google_maps(query, location, max_leads * 3, page)
                    new = [b for b in results if b["name"] not in seen_names]
                    seen_names.update(b["name"] for b in new)
                    all_businesses.extend(new)
                    log(f"[INFO] Found {len(new)} new businesses (total: {len(all_businesses)})")
                except Exception as e:
                    log(f"[WARNING] Query {i+1} failed: {e}")
                    continue
        except Exception as e:
            log(f"[ERROR] Google Maps scraping failed: {e}")
            browser.close()
            sys.exit(1)

        browser.close()

    log(f"[INFO] Collected {len(all_businesses)} businesses — searching until {max_leads} Shopify stores found...")

    checked = 0
    for biz in all_businesses:
        if shopify_count >= max_leads:
            break

        name    = biz["name"]
        website = biz["website"]
        phone   = biz["phone"]
        rating  = biz.get("rating", 0)
        reviews = biz.get("reviews", 0)
        checked += 1

        shopify  = False
        email    = ""
        has_site = False

        log(f"[INFO] Checking [{checked}/{len(all_businesses)}]: {name}")

        if website:
            if not website.startswith("http"):
                website = "https://" + website
            try:
                r = session.get(website, timeout=10)
                if r.status_code == 200:
                    has_site = True
                    shopify  = is_shopify(r.text)
                    homepage_html = r.text
                    # Homepage + footer + contact/about/team/policy pages
                    email = pick_best_email(
                        [
                            extract_email(homepage_html, store_url=website),
                            extract_footer_emails(homepage_html, store_url=website),
                            get_contact_email(website, session, homepage_html=homepage_html),
                        ],
                        store_url=website,
                    )
                    if shopify:
                        shopify_count += 1
                        log(f"[INFO] ✓ Shopify found ({shopify_count}/{max_leads}): {name}")

                        deep = {"whatsapp": "", "socials": {}}
                        socials = {}

                        # Pass 2 — extract phone from homepage if missing
                        if not phone and has_site:
                            try:
                                phone_from_site = extract_phone_from_html(homepage_html)
                                if phone_from_site:
                                    phone = phone_from_site
                                    log(f"[INFO]   → Phone from site: {phone}")
                            except Exception:
                                pass

                        # Extract socials from homepage
                        if has_site:
                            try:
                                socials = extract_socials_from_html(homepage_html)
                                if socials:
                                    log(f"[INFO]   → Socials: {list(socials.keys())}")
                            except Exception:
                                pass

                        # Pass 3 — deep contact scrape if phone/email still missing
                        if not email or not phone:
                            log(f"[INFO]   → Running deep contact scrape...")
                            deep = deep_scrape_contact(
                                website, session, homepage_html=homepage_html
                            )
                            upgraded = pick_best_email(
                                [email, deep.get("email", "")],
                                store_url=website,
                            )
                            if upgraded and upgraded != email:
                                email = upgraded
                                log(f"[INFO]   → Email from contact page: {email}")
                            elif not email and deep.get("email"):
                                email = deep["email"]
                                log(f"[INFO]   → Email from contact page: {email}")
                            if not phone and deep["phone"]:
                                phone = deep["phone"]
                                log(f"[INFO]   → Phone from contact page: {phone}")
                            if deep["whatsapp"]:
                                log(f"[INFO]   → WhatsApp: {deep['whatsapp']}")
                            if not socials and deep["socials"]:
                                socials = deep["socials"]

                        leads.append({
                            "name":      name,
                            "website":   website,
                            "shopify":   "Yes",
                            "email":     email,
                            "phone":     phone,
                            "whatsapp":  deep.get("whatsapp", ""),
                            "instagram": socials.get("instagram", ""),
                            "facebook":  socials.get("facebook", ""),
                            "tiktok":    socials.get("tiktok", ""),
                            "rating":    rating,
                            "reviews":   reviews,
                            "score":     score_lead(
                                True, bool(email), bool(phone),
                                has_site, rating, reviews
                            ),
                        })
            except Exception:
                pass

        time.sleep(0.3)

    if shopify_count < max_leads:
        log(f"[WARNING] Only found {shopify_count}/{max_leads} Shopify stores from this search pool.")

    # Sort by score
    leads.sort(key=lambda x: x["score"], reverse=True)

    # Domain dedupe + save into CRM under this campaign
    saved_leads = []
    skipped = 0
    for lead in leads:
        try:
            res = _save_lead_to_campaign(lead, int(campaign_id), location)
            if res.get("saved"):
                lead["crm_id"] = res.get("lead_id")
                lead["domain"] = res.get("domain") or _normalize_domain(
                    lead.get("website") or ""
                )
                lead["campaign_id"] = int(campaign_id)
                saved_leads.append(lead)
            else:
                skipped += 1
        except Exception as e:
            log(f"[WARNING] Failed to save lead {lead.get('name')}: {e}")
            skipped += 1

    # Save CSV into this run's leads folder + campaign leads folder
    fieldnames = [
        "name", "website", "shopify", "email",
        "phone", "whatsapp", "instagram", "facebook",
        "tiktok", "rating", "reviews", "score"
    ]
    csv_path = os.path.join(output_folder, "leads.csv")
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(saved_leads or leads)

    try:
        camp_csv = os.path.join(camp_root, "leads", "leads.csv")
        with open(camp_csv, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(saved_leads)
    except Exception as e:
        log(f"[WARNING] Could not write campaign CSV: {e}")

    log(f"[INFO] Total Shopify found: {len(leads)}")
    log(f"[INFO] Saved to campaign: {len(saved_leads)} (skipped duplicates: {skipped})")
    log(f"[INFO] Shopify detected: {shopify_count}")
    log(f"[INFO] CSV saved: {csv_path}")
    log(f"[INFO] Done.")

    result = {
        "leads":         saved_leads or leads,
        "shopify_count": shopify_count,
        "csv_path":      csv_path,
        "campaign_id":   int(campaign_id),
        "campaign_name": camp.get("name"),
        "saved_count":   len(saved_leads),
        "skipped_count": skipped,
    }
    print(f"<<<RESULT>>>{json.dumps(result)}", flush=True)


if __name__ == "__main__":
    main()
