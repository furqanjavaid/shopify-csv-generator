"""
Lead Engine — Proposal Generator CLI
Builds a region-aware outreach proposal + PDF from lead + audit data.
Reads JSON from stdin, streams logs to stdout.
Emits <<<PROPOSAL_RESULT>>>{json} when finished.
"""
from __future__ import annotations

import json
import os
import random
import re
import sys
from datetime import datetime

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

LOGO_PATH = r"D:\Sentivo Tools\assets\sentivo-logo-transparent.png"

PORTFOLIO = [
    {
        "name": "Pairre",
        "niche": "Fashion / Accessories",
        "services": "Shopify App Dev, Custom Functions, Full Store Build",
        "url": "https://pairre.com.au",
        "year": 2026,
    },
    {
        "name": "Lumehra",
        "niche": "Beauty / Skincare",
        "services": "PageSpeed Optimization, CRO",
        "url": "https://lumehra.com",
        "year": 2026,
    },
    {
        "name": "EE Collective",
        "niche": "Home Fragrance / Lifestyle",
        "services": "Multi-brand Setup, Appstle Subscriptions",
        "url": "https://figandfern.co.nz",
        "year": 2026,
    },
    {
        "name": "WTx3D",
        "niche": "Art / 3D Prints",
        "services": "Custom Theme, Product Configurator, Metaobjects",
        "url": "https://wtx3d.com",
        "year": 2026,
    },
    {
        "name": "Professional Hair Labs",
        "niche": "B2B / Wholesale",
        "services": "Shopify Plus, EU Expansion, Wholesale Infrastructure",
        "url": "https://business.prohairlabs.com/pages/welcome",
        "year": 2026,
    },
    {
        "name": "Forge Finishes",
        "niche": "B2B / Commercial Hardware",
        "services": "Full Store Build, Trade Account Setup",
        "url": "https://forge-finishes.co.uk",
        "year": 2026,
    },
    {
        "name": "Viva Fashion",
        "niche": "Fashion / Clothing",
        "services": "CRO, Speed Optimization",
        "url": "https://vivafashion.nl",
        "year": 2026,
    },
    {
        "name": "GoBuildIt",
        "niche": "Tools / Construction",
        "services": "Full Store Redesign, Shrine Pro Theme",
        "url": "https://gobuildit.co",
        "year": 2026,
    },
    {
        "name": "Highridge Landscapes",
        "niche": "Garden / Nursery",
        "services": "Full Store Build, Local Delivery Setup",
        "url": "https://highridgelandscapes.com",
        "year": 2026,
    },
    {
        "name": "Doctor Skin Collagen",
        "niche": "Health / Supplements",
        "services": "CRO, Speed Optimization, ReCharge, Klaviyo",
        "url": "https://doctorskincollagen.com",
        "year": 2026,
    },
    {
        "name": "Wildhaven",
        "niche": "Home Decor",
        "services": "Full Store Build, Prestige Theme, Google Merchant Center",
        "url": "https://wildhavenco.com",
        "year": 2026,
    },
    {
        "name": "MD Dermatics",
        "niche": "Skincare / Medical Beauty",
        "services": "Figma to Shopify, Full Store Build",
        "url": "https://md-dermatics-2026.myshopify.com",
        "year": 2026,
    },
]


def log(msg: str) -> None:
    print(msg, flush=True)


def detect_region(location, website_url):
    loc = (location or "").upper()
    url = (website_url or "").lower()

    if any(
        x in loc
        for x in [
            "UK",
            "ENGLAND",
            "LONDON",
            "MANCHESTER",
            "BIRMINGHAM",
            "EDINBURGH",
            "GLASGOW",
        ]
    ) or url.endswith(".co.uk") or ".co.uk/" in url:
        return "UK"

    if any(
        x in loc for x in ["AUSTRALIA", "SYDNEY", "MELBOURNE", "BRISBANE", "PERTH"]
    ) or url.endswith(".com.au") or ".com.au/" in url:
        return "AU"

    if any(
        x in loc
        for x in [
            "USA",
            "UNITED STATES",
            "NEW YORK",
            "LOS ANGELES",
            "CHICAGO",
            "HOUSTON",
        ]
    ):
        return "US"

    if any(x in loc for x in ["CANADA", "TORONTO", "VANCOUVER"]) or url.endswith(".ca"):
        return "CA"

    if any(
        x in loc for x in ["UAE", "DUBAI", "ABU DHABI", "SAUDI", "QATAR", "KUWAIT"]
    ):
        return "ME"

    if any(
        x in loc
        for x in [
            "NETHERLANDS",
            "GERMANY",
            "FRANCE",
            "BELGIUM",
            "SPAIN",
            "ITALY",
            "SWEDEN",
            "DENMARK",
            "NORWAY",
            "FINLAND",
        ]
    ) or any(url.endswith(x) for x in [".nl", ".de", ".fr", ".be", ".es", ".it", ".se"]):
        return "EU"

    return "INTL"


def match_portfolio(store_niche_hint, audit_issues, max_results=3):
    """
    Match portfolio projects by:
    1. Niche similarity (keyword match)
    2. Service relevance (based on audit issues)
    Returns top 3 most relevant projects.
    """
    scored = []
    for p in PORTFOLIO:
        score = 0
        niche_lower = p["niche"].lower()
        services_lower = p["services"].lower()
        hint_lower = (store_niche_hint or "").lower()

        for word in hint_lower.split():
            if len(word) > 2 and word in niche_lower:
                score += 3

        for issue in audit_issues or []:
            title = issue.get("title", "").lower()
            if "speed" in title or "performance" in title:
                if "speed" in services_lower or "cro" in services_lower:
                    score += 2
            if "seo" in title or "h1" in title:
                if "seo" in services_lower or "build" in services_lower:
                    score += 1
            if "review" in title:
                if "klaviyo" in services_lower or "build" in services_lower:
                    score += 1

        scored.append((score, p))

    scored.sort(key=lambda x: x[0], reverse=True)
    return [p for _, p in scored[:max_results]]


def issue_to_prose(title: str, kind: str = "problem") -> str:
    """
    Convert raw audit issue titles into natural English for proposal body text.
    kind='problem' → finding phrasing; kind='solution' → fix phrasing.
    """
    t = str(title or "").strip().lower()

    problems = [
        (
            ("pagespeed", "performance", "speed", "low pagespeed"),
            "page load performance is holding the store back in search and conversion",
        ),
        (
            ("logo used as h1", "no h1", "multiple h1", "h1"),
            "the heading structure needs attention for search engine visibility",
        ),
        (
            ("lazy loading",),
            "below-the-fold images are loading eagerly, adding unnecessary weight to the initial page load",
        ),
        (
            ("alt text", "missing alt"),
            "a number of product and content images are missing descriptive alt text, affecting both accessibility and image search indexing",
        ),
        (
            ("open graph", "og:title", "og tags", "incomplete open graph"),
            "social sharing metadata is incomplete, which affects how the store appears when shared on social platforms",
        ),
        (
            ("broken internal", "broken link"),
            "there are broken internal links that return 404 errors, creating dead ends for both visitors and search engine crawlers",
        ),
        (
            ("no structured data", "incomplete schema", "schema markup", "structured data"),
            "the store is missing structured data markup, which limits eligibility for rich results in Google Search",
        ),
        (
            ("noindex", "robots"),
            "the homepage is blocked from indexing, which prevents the store from appearing in search results",
        ),
        (
            ("review",),
            "the store is missing a clear reviews system, which reduces trust signals at key decision points",
        ),
        (
            ("meta title", "title length"),
            "the page title falls outside the recommended length range, which reduces visibility and click-through rates in search results",
        ),
        (
            ("meta description", "description length"),
            "the meta description is outside the recommended character range, meaning Google may truncate or devalue it in search results",
        ),
        (
            ("console", "browser", "javascript"),
            "JavaScript errors are present on page load — these can silently interfere with checkout flows and third-party app functionality",
        ),
        (
            ("ssl", "certificate"),
            "SSL certificate problems are undermining visitor trust and can block purchases in some browsers",
        ),
        (
            ("viewport", "mobile"),
            "mobile viewport configuration needs attention so the storefront renders reliably on phones",
        ),
        (
            ("return policy", "refund"),
            "the return policy is not clearly linked, which reduces purchase confidence at checkout",
        ),
        (
            ("dummy", "placeholder"),
            "placeholder or dummy copy is still visible on the storefront, which damages professionalism",
        ),
    ]

    solutions = [
        (
            ("pagespeed", "performance", "speed", "low pagespeed"),
            "optimising images, deferring non-critical scripts, and tightening Core Web Vitals",
        ),
        (
            ("logo used as h1", "no h1", "multiple h1", "h1"),
            "correcting heading hierarchy so search engines receive a clear, text-based page topic signal",
        ),
        (
            ("lazy loading",),
            "adding lazy loading to below-the-fold images so the initial page load stays light",
        ),
        (
            ("alt text", "missing alt"),
            "writing descriptive alt text for product and content images to improve accessibility and image search",
        ),
        (
            ("open graph", "og:title", "og tags", "incomplete open graph"),
            "completing Open Graph tags so shared links display a polished title, description, and image",
        ),
        (
            ("broken internal", "broken link"),
            "fixing broken internal links so visitors and crawlers no longer hit dead ends",
        ),
        (
            ("no structured data", "incomplete schema", "schema markup", "structured data"),
            "implementing Organization and product structured data to unlock rich result eligibility",
        ),
        (
            ("noindex", "robots"),
            "removing the noindex directive so search engines can index the storefront",
        ),
        (
            ("review",),
            "installing and configuring a reviews platform with automated request sequences",
        ),
        (
            ("meta title", "title length"),
            "rewriting the page title to fall within the 30 to 60 character range for optimal search display",
        ),
        (
            ("meta description", "description length"),
            "condensing the meta description to between 120 and 160 characters so it displays fully in search results",
        ),
        (
            ("console", "browser", "javascript"),
            "identifying and resolving the JavaScript errors flagged in the browser console",
        ),
        (
            ("ssl", "certificate"),
            "renewing and correctly configuring the SSL certificate for the custom domain",
        ),
        (
            ("viewport", "mobile"),
            "adding a correct mobile viewport meta tag so layouts scale properly on phones",
        ),
        (
            ("return policy", "refund"),
            "linking a clear refund and returns policy from the footer and checkout path",
        ),
        (
            ("dummy", "placeholder"),
            "replacing placeholder copy with real store content throughout the theme",
        ),
    ]

    table = solutions if kind == "solution" else problems
    for keys, prose in table:
        if any(k in t for k in keys):
            return prose

    clean = t.replace("_", " ").replace("-", " ").strip() or "technical issue"
    if kind == "solution":
        return f"resolving the {clean} finding identified during the audit"
    return f"a {clean} finding that is limiting store performance"


def _issues_prose(issues, region="UK"):
    items = list(issues or [])[:5]
    if not items:
        if region in ("UK", "AU"):
            return (
                "There are a handful of technical and conversion-related opportunities "
                "on the homepage and key templates that are worth addressing."
            )
        return (
            "There are several technical and conversion-related opportunities "
            "on the homepage and key templates that are worth addressing."
        )

    parts = []
    for issue in items:
        title = str(issue.get("title") or "Issue").strip()
        parts.append(issue_to_prose(title, kind="problem"))

    # Deduplicate identical prose when multiple issues map to the same sentence
    deduped = []
    seen = set()
    for p in parts:
        if p in seen:
            continue
        seen.add(p)
        deduped.append(p)
    parts = deduped

    if len(parts) == 1:
        return parts[0][0].upper() + parts[0][1:] + "."
    if len(parts) == 2:
        return f"{parts[0][0].upper() + parts[0][1:]}; and {parts[1]}."
    return (
        parts[0][0].upper()
        + parts[0][1:]
        + "; "
        + "; ".join(parts[1:-1])
        + f"; and {parts[-1]}."
    )


def _solutions_prose(issues, region="UK"):
    items = list(issues or [])[:4]
    fix_sentences = []
    for issue in items:
        title = str(issue.get("title") or "").strip()
        fix_sentences.append(issue_to_prose(title, kind="solution"))

    # Deduplicate
    deduped = []
    seen = set()
    for s in fix_sentences:
        if s in seen:
            continue
        seen.add(s)
        deduped.append(s)
    fix_sentences = deduped

    if not fix_sentences:
        if region == "UK":
            return (
                "These are not complex problems. Image optimisation, deferred scripts, "
                "clear heading structure, and a tighter conversion path typically deliver "
                "measurable gains within a short engagement."
            )
        if region == "US":
            return (
                "These are not complex problems. Image optimization, deferred scripts, "
                "clear heading structure, and a tighter conversion path usually pay for "
                "themselves quickly."
            )
        return (
            "These are not complex problems. Image optimisation, deferred scripts, "
            "clear heading structure, and a tighter conversion path typically deliver "
            "measurable gains within a short engagement."
        )

    if len(fix_sentences) == 1:
        joined = fix_sentences[0]
    elif len(fix_sentences) == 2:
        joined = f"{fix_sentences[0]}; and {fix_sentences[1]}"
    else:
        joined = "; ".join(fix_sentences[:-1]) + f"; and {fix_sentences[-1]}"
    if region == "US":
        return f"These are not complex problems. Practical next steps include: {joined}."
    return f"These are not complex problems. Practical next steps include: {joined}."


def _portfolio_prose(matches, region="UK"):
    if not matches:
        return (
            "At Sentivo Limited, we specialise in Shopify performance and conversion work "
            "for brands across fashion, beauty, and specialty retail. You can review examples "
            "of our work at https://sentivo.co.uk."
            if region in ("UK", "AU", "EU", "ME", "INTL", "CA")
            else
            "At Sentivo Limited, we specialize in Shopify performance and conversion work "
            "for brands across fashion, beauty, and specialty retail. You can review examples "
            "of our work at https://sentivo.co.uk."
        )

    names = []
    urls = []
    for p in matches[:3]:
        names.append(f"{p['name']} ({p['niche']})")
        urls.append(p["url"])
    if len(names) == 1:
        names_str = names[0]
    elif len(names) == 2:
        names_str = f"{names[0]} and {names[1]}"
    else:
        names_str = ", ".join(names[:-1]) + f", and {names[-1]}"
    urls_str = ", ".join(urls)
    return (
        f"At Sentivo Limited, we have delivered similar improvements for {names_str}. "
        f"You can review our work at {urls_str}."
    )


def get_skills_section(issues, region):
    """Build a skills paragraph based on audit findings."""

    # Core skills always mentioned
    core = (
        "Sentivo Limited specialises exclusively in Shopify — "
        "from theme development and performance engineering to "
        "conversion rate optimisation and custom app integrations. "
        "Every project we take on is built on Shopify Online Store 2.0 "
        "architecture, which means clean code, maintainable structure, "
        "and no legacy technical debt."
    )

    # Issue-specific skills
    skill_lines = []
    for issue in issues or []:
        title = issue.get("title", "").lower()
        if "pagespeed" in title or "performance" in title:
            skill_lines.append(
                "Our performance work covers Core Web Vitals optimisation, "
                "image compression pipelines, script deferral, and Shopify "
                "CDN configuration — the full stack of what moves a "
                "PageSpeed score from poor to strong."
            )
        elif "review" in title:
            skill_lines.append(
                "We have integrated Judge.me, Yotpo, and Stamped across "
                "multiple stores, including automated review request "
                "sequences that consistently lift review volume within "
                "the first 30 days."
            )
        elif "h1" in title or "seo" in title or "meta" in title:
            skill_lines.append(
                "Our on-page SEO work spans meta architecture, heading "
                "hierarchy, structured data, and canonical tag management — "
                "the foundational layer that search engines rely on to "
                "rank and index product and collection pages correctly."
            )
        elif "console" in title or "error" in title:
            skill_lines.append(
                "We regularly audit and resolve JavaScript conflicts "
                "introduced by third-party app scripts — one of the most "
                "common and overlooked sources of checkout friction."
            )

    # Remove duplicates
    seen = set()
    unique_skills = []
    for s in skill_lines:
        key = s[:40]
        if key not in seen:
            seen.add(key)
            unique_skills.append(s)

    if unique_skills:
        return core + " " + " ".join(unique_skills[:2])
    return core


def extract_brand_name(full_name):
    """Extract clean brand name from Google Maps business name."""
    if not full_name:
        return "team"

    # Remove common location suffixes
    location_words = [
        "Westfield",
        "Shopping",
        "Centre",
        "Center",
        "Mall",
        "Sydney",
        "Melbourne",
        "London",
        "New York",
        "LA",
        "Covent Garden",
        "Camden",
        "Soho",
        "Notting Hill",
        "Flagship",
        "Store",
        "Boutique",
        "Shop",
        "Studio",
        "Australia",
        "UK",
        "USA",
        "Ltd",
        "Limited",
        "Pty",
        "- ",
        "| ",
    ]

    name = full_name
    for word in location_words:
        name = name.replace(word, "").strip()

    # Clean up extra spaces and dashes
    name = re.sub(r"\s+", " ", name).strip(" -|")

    # If still too long (>3 words), take first 2 words
    words = name.split()
    if len(words) > 3:
        name = " ".join(words[:2])

    return name if name else full_name


def _issue_bucket(title: str, severity: str) -> str:
    """Classify an issue into performance / seo / trust / general."""
    t = str(title or "").strip().lower()
    sev = str(severity or "").strip().upper()
    if any(
        k in t
        for k in (
            "pagespeed",
            "performance",
            "page speed",
            "lazy loading",
            "core web vitals",
            "load speed",
        )
    ):
        return "performance"
    if any(
        k in t
        for k in (
            "h1",
            "seo",
            "meta title",
            "meta description",
            "schema",
            "structured data",
            "open graph",
            "og:",
            "alt text",
            "noindex",
            "robots",
            "broken",
        )
    ):
        return "seo"
    if any(
        k in t
        for k in (
            "review",
            "trust",
            "return policy",
            "refund",
            "conversion",
            "cart",
            "checkout",
        )
    ):
        return "trust"
    # Severity alone does not change bucket for unknown titles
    _ = sev
    return "general"


def generate_subject_line(brand_name, issues, region="UK") -> str:
    """
    Pick one subject line from a pool matching the top audit finding.
    Seeded by brand_name so regenerating for the same brand stays stable
    across a single process, while different brands get different lines.
    """
    brand = str(brand_name or "").strip() or "your store"
    # Stable-but-varied: brand seed + lightly vary with issue count
    issue_list = list(issues or [])
    seed_material = f"{brand.lower()}|{len(issue_list)}|{region}"
    rng = random.Random(seed_material)

    perf_pool = [
        f"{brand} — your store's load speed is costing you sales",
        f"A quick look at {brand}'s PageSpeed score",
        f"{brand} — page speed is holding back your Google rankings",
    ]
    seo_pool = [
        f"{brand} — a few SEO fundamentals worth addressing",
        f"Some on-page SEO observations for {brand}",
        f"{brand} — your store's search visibility could be stronger",
    ]
    trust_pool = [
        f"{brand} — a few conversion observations from your store",
        f"Some notes on {brand}'s customer journey",
    ]
    general_pool = [
        f"{brand} — a few things worth fixing on your Shopify store",
        f"Your Shopify Store — a few observations worth sharing",
        f"{brand} — some quick wins for your store",
        f"A few things I noticed on {brand}'s store",
    ]

    sev_rank = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3}
    ranked = sorted(
        issue_list,
        key=lambda i: sev_rank.get(str(i.get("severity") or "LOW").upper(), 4),
    )

    has_crit_high_perf = False
    has_crit_high_seo = False
    has_crit_high_trust = False
    has_medium_only = True

    for iss in ranked:
        sev = str(iss.get("severity") or "LOW").upper()
        bucket = _issue_bucket(iss.get("title") or "", sev)
        if sev in ("CRITICAL", "HIGH"):
            has_medium_only = False
            if bucket == "performance":
                has_crit_high_perf = True
            elif bucket == "seo":
                has_crit_high_seo = True
            elif bucket == "trust":
                has_crit_high_trust = True
        elif sev not in ("MEDIUM", "LOW"):
            has_medium_only = False

    if has_crit_high_perf:
        pool = perf_pool
    elif has_crit_high_seo:
        pool = seo_pool
    elif has_crit_high_trust:
        pool = trust_pool
    elif has_medium_only and issue_list:
        pool = general_pool
    else:
        # Mixed / low-only / no issues → general
        pool = general_pool

    return rng.choice(pool)


def generate_proposal_text(lead, audit, region, portfolio_matches, location=""):
    store_name = str((lead or {}).get("name") or "Store").strip() or "Store"
    brand = extract_brand_name(store_name)
    domain = str((audit or {}).get("domain") or "").strip()
    website = str((lead or {}).get("website") or "").strip()
    if not domain and website:
        domain = re.sub(r"^https?://(www\.)?", "", website).split("/")[0]
    domain = domain or "your store"
    location = (location or "").strip() or "your market"
    scores = (audit or {}).get("scores") or {}
    perf = scores.get("performance")
    issues = (audit or {}).get("issues") or []
    issues_text = _issues_prose(issues, region)
    solutions_text = _solutions_prose(issues, region)
    portfolio_text = _portfolio_prose(portfolio_matches, region)
    skills_section = get_skills_section(issues, region)
    subject = generate_subject_line(brand, issues, region)

    mention_speed = isinstance(perf, (int, float)) and perf > 0
    if region == "UK" and mention_speed:
        findings_line = (
            f"Your store currently scores {perf}/100 on Google PageSpeed — a metric that "
            f"directly influences your rankings on Google Search. {issues_text}"
        )
    elif region == "US" and mention_speed:
        findings_line = (
            f"Your store currently scores {perf}/100 on Google PageSpeed. That alone can "
            f"drag rankings and checkout completion. {issues_text}"
        )
    elif mention_speed:
        findings_line = (
            f"Your store currently scores {perf}/100 on Google PageSpeed. {issues_text}"
        )
    else:
        findings_line = issues_text

    if region == "UK":
        body = f"""Subject: {subject}

Dear {brand} Team,

I spent some time looking at {domain} earlier this week and wanted to share a few observations — the kind of things that are straightforward to fix but tend to get missed when you are close to the store day-to-day.

{findings_line}

None of this reflects poorly on the store — these are common patterns we see across well-run Shopify businesses, and they are all fixable without a full rebuild.

{solutions_text}

{portfolio_text}

{skills_section}

I would welcome a brief 15-minute call to walk you through what we found and what we can do. No obligation — just a conversation.

Best regards,
Sentivo Limited
sentivo.co.uk | hello@sentivo.co.uk
"""
        return body.strip() + "\n"

    if region == "US":
        body = f"""Subject: {subject}

Hi {brand} team,

I've been looking at a number of Shopify stores this week and {domain} caught my attention. A few things stood out that are likely holding back your conversion rate right now.

{findings_line}

These are solvable problems. We have fixed the same issues across a number of stores and the results show up quickly.

{solutions_text}

{portfolio_text}

{skills_section}

If useful, I can walk you through the findings on a quick 15-minute call — no obligation.

Best regards,
Sentivo Limited
sentivo.co.uk | hello@sentivo.co.uk
"""
        return body.strip() + "\n"

    if region == "AU":
        body = f"""Subject: {subject}

Hi {brand} team,

I spent some time looking at {domain} earlier this week and wanted to share a few observations — the kind of things that are straightforward to fix but tend to get missed when you are close to the store day-to-day.

{findings_line}

The good news is that none of this requires starting from scratch — these are targeted fixes with measurable impact.

{solutions_text}

{portfolio_text}

{skills_section}

Would you be open to a brief 15-minute chat?

Best regards,
Sentivo Limited
sentivo.co.uk | hello@sentivo.co.uk
"""
        return body.strip() + "\n"

    if region == "EU":
        body = f"""Subject: {subject}

Dear {brand} Team,

I spent some time looking at {domain} earlier this week and wanted to share a few clear observations regarding search visibility and conversion performance.

{findings_line}

None of this reflects poorly on the store — these are common patterns across well-run Shopify businesses, and they are all fixable without a full rebuild.

{solutions_text}

{portfolio_text}

{skills_section}

I would welcome a brief 15-minute call to present the findings and recommended next steps.

Best regards,
Sentivo Limited
sentivo.co.uk | hello@sentivo.co.uk
"""
        return body.strip() + "\n"

    # ME / CA / INTL — respectful, relationship-focused
    body = f"""Subject: {subject}

Dear {brand} Team,

I spent some time looking at {domain} earlier this week and wanted to share a few observations that may support stronger search visibility and conversion performance for your store in {location}.

{findings_line}

None of this reflects poorly on the store — these are common patterns we see across well-run Shopify businesses, and they are all fixable without a full rebuild.

{solutions_text}

{portfolio_text}

{skills_section}

I would welcome a brief 15-minute conversation to walk through the findings at your convenience.

Best regards,
Sentivo Limited
sentivo.co.uk | hello@sentivo.co.uk
"""
    return body.strip() + "\n"


def rate_proposal(text, region, lead, audit):
    score = 0
    feedback = []

    domain = audit.get("domain", "")
    perf = audit.get("scores", {}).get("performance", 0)

    # 1. Domain mentioned in opening (2pts)
    if domain and domain.lower() in text[:500].lower():
        score += 2
    else:
        feedback.append("Add the store domain in the opening paragraph.")

    # 2. PageSpeed score mentioned (1pt)
    if str(perf) in text:
        score += 1
    else:
        feedback.append(f"Mention the actual PageSpeed score ({perf}/100).")

    # 3. At least 2 issues mentioned (2pts)
    issues_mentioned = sum(
        1
        for issue in audit.get("issues", [])
        if issue.get("title", "").lower()[:10] in text.lower()
    )
    if issues_mentioned >= 2:
        score += 2
    elif issues_mentioned == 1:
        score += 1
        feedback.append("Mention at least 2 specific issues found.")
    else:
        feedback.append("No specific issues mentioned — add audit findings.")

    # 4. Portfolio mentioned (2pts)
    if "sentivo" in text.lower() and ("http" in text.lower() or ".com" in text.lower()):
        score += 2
    else:
        feedback.append("Add portfolio project references with URLs.")

    # 5. Call to action (1pt)
    if any(
        x in text.lower()
        for x in ["15-minute", "15 minute", "call", "chat", "conversation"]
    ):
        score += 1
    else:
        feedback.append("Add a clear call to action (15-minute call).")

    # 6. Region-appropriate language (1pt)
    if region == "UK":
        uk_words = ["whilst", "optimisation", "colour", "favour", "recognised"]
        if any(w in text.lower() for w in uk_words):
            score += 1
        else:
            feedback.append("Use British English spelling (optimisation, whilst).")
    else:
        score += 1  # Other regions pass automatically

    # 7. No generic filler (1pt)
    filler = [
        "i hope this email finds you",
        "i am writing to",
        "please find attached",
        "as per my last email",
    ]
    if not any(f in text.lower() for f in filler):
        score += 1
    else:
        feedback.append("Remove generic filler phrases.")

    if score >= 8:
        label = "Strong — Ready to send"
    elif score >= 6:
        label = "Good — Minor improvements suggested"
    elif score >= 4:
        label = "Moderate — Needs improvement"
    else:
        label = "Weak — Regenerate recommended"

    return {
        "score": score,
        "max": 10,
        "label": label,
        "feedback": feedback,
    }


def _draw_letterhead(c, pw, ph):
    from reportlab.lib.colors import HexColor, white

    DARK = HexColor("#0D1B2A")
    RED = HexColor("#8B1A2E")
    LGRAY = HexColor("#94A3B8")

    c.setFillColor(DARK)
    c.rect(0, ph - 90, pw, 90, fill=1, stroke=0)
    c.setFillColor(RED)
    c.rect(0, ph - 3, pw, 3, fill=1, stroke=0)
    try:
        if os.path.exists(LOGO_PATH):
            c.drawImage(
                LOGO_PATH,
                30,
                ph - 75,
                width=130,
                height=42,
                mask="auto",
                preserveAspectRatio=True,
            )
    except Exception:
        pass
    c.setStrokeColor(HexColor("#334155"))
    c.setLineWidth(0.8)
    c.line(pw * 0.55, ph - 75, pw * 0.55, ph - 18)
    c.setFillColor(white)
    c.setFont("Helvetica-Bold", 9)
    c.drawString(pw * 0.57, ph - 30, "Sentivo Limited")
    c.setFillColor(LGRAY)
    c.setFont("Helvetica", 8)
    c.drawString(pw * 0.57, ph - 43, "sentivo.co.uk")
    c.drawString(pw * 0.57, ph - 55, "hello@sentivo.co.uk")
    c.drawString(pw * 0.57, ph - 67, "Registered in England & Wales")
    c.setStrokeColor(DARK)
    c.setLineWidth(3)
    c.line(0, ph - 93, pw, ph - 93)
    c.setStrokeColor(RED)
    c.setLineWidth(1.5)
    c.line(0, ph - 96, pw, ph - 96)

    c.setStrokeColor(RED)
    c.setLineWidth(1.5)
    c.line(0, 52, pw, 52)
    c.setStrokeColor(DARK)
    c.setLineWidth(3)
    c.line(0, 50, pw, 50)
    c.setFillColor(DARK)
    c.rect(0, 0, pw, 50, fill=1, stroke=0)
    c.setFillColor(white)
    c.setFont("Helvetica-Bold", 8)
    c.drawString(30, 32, "Sentivo Limited")
    c.setFillColor(LGRAY)
    c.setFont("Helvetica", 7.5)
    c.drawString(30, 20, "Registered in England & Wales  |  Company No. 17388623")
    c.drawRightString(pw - 30, 32, "sentivo.co.uk")
    c.drawRightString(pw - 30, 20, "hello@sentivo.co.uk")


def _wrap_line(text, font_name, font_size, max_width, c):
    words = text.split(" ")
    lines = []
    current = ""
    for word in words:
        trial = word if not current else current + " " + word
        if c.stringWidth(trial, font_name, font_size) <= max_width:
            current = trial
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines or [""]


def generate_proposal_pdf(proposal_text, pdf_path):
    from reportlab.lib.colors import HexColor, black
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas as pdf_canvas

    pw, ph = A4
    c = pdf_canvas.Canvas(pdf_path, pagesize=A4)
    margin = 40
    max_width = pw - margin * 2
    y = ph - 120
    line_height = 13
    font_name = "Helvetica"
    font_size = 9.5

    def new_page():
        nonlocal y
        c.showPage()
        _draw_letterhead(c, pw, ph)
        y = ph - 120

    _draw_letterhead(c, pw, ph)
    c.setFillColor(black)
    c.setFont(font_name, font_size)

    for raw in proposal_text.split("\n"):
        line = raw.rstrip()
        if not line:
            y -= line_height * 0.7
            if y < 70:
                new_page()
                c.setFillColor(black)
                c.setFont(font_name, font_size)
            continue
        is_subject = line.lower().startswith("subject:")
        use_font = "Helvetica-Bold" if is_subject else font_name
        use_size = 10.5 if is_subject else font_size
        wrapped = _wrap_line(line, use_font, use_size, max_width, c)
        for wline in wrapped:
            if y < 70:
                new_page()
            c.setFillColor(HexColor("#0D1B2A") if is_subject else black)
            c.setFont(use_font, use_size)
            c.drawString(margin, y, wline)
            y -= line_height + (2 if is_subject else 0)

    c.save()
    return pdf_path


def _safe_name(name: str) -> str:
    return re.sub(r"[^\w\-]+", "_", (name or "store").strip())[:60] or "store"


def _niche_hint(lead, audit):
    parts = [
        str((lead or {}).get("name") or ""),
        str((audit or {}).get("theme") or ""),
        str((audit or {}).get("domain") or ""),
        " ".join(str(a) for a in ((audit or {}).get("apps_detected") or [])),
    ]
    return " ".join(parts)


def main() -> None:
    try:
        config = json.loads(sys.stdin.read() or "{}")
    except Exception as e:
        log(f"[ERROR] Failed to read config: {e}")
        sys.exit(1)

    lead = config.get("lead") or {}
    audit = config.get("audit") or {}
    location = str(config.get("location") or "").strip()
    output_folder = str(config.get("outputFolder") or "").strip()

    website = str(lead.get("website") or "").strip()
    domain = str(audit.get("domain") or "").strip()
    if not domain and website:
        domain = re.sub(r"^https?://(www\.)?", "", website).split("/")[0]
        audit = {**audit, "domain": domain}

    try:
        from sentivo_extractor.config import leads_folder, ensure_master_structure
        ensure_master_structure()
        if not output_folder:
            output_folder = leads_folder(domain or website or "store")
    except Exception:
        if not output_folder:
            output_folder = os.path.join(os.path.expanduser("~"), "Desktop", "proposals")
    os.makedirs(output_folder, exist_ok=True)

    store_name = str(lead.get("name") or domain or "store").strip()
    log(f"[INFO] Generating proposal for {store_name} ({domain or website})")
    log(f"[INFO] Output: {output_folder}")

    region = detect_region(location, website or domain)
    log(f"[INFO] Detected region: {region}")

    niche_hint = _niche_hint(lead, audit)
    portfolio_matches = match_portfolio(niche_hint, audit.get("issues") or [], 3)
    log(
        "[INFO] Portfolio matches: "
        + (", ".join(p["name"] for p in portfolio_matches) or "none")
    )

    proposal_text = generate_proposal_text(
        lead, audit, region, portfolio_matches, location=location
    )
    rating = rate_proposal(proposal_text, region, lead, audit)
    log(f"[INFO] Proposal rating: {rating['score']}/{rating['max']} — {rating['label']}")

    pdf_name = f"proposal_{_safe_name(domain or store_name)}.pdf"
    pdf_path = os.path.join(output_folder, pdf_name)
    try:
        generate_proposal_pdf(proposal_text, pdf_path)
        log(f"[INFO] PDF saved: {pdf_path}")
    except Exception as e:
        log(f"[ERROR] PDF generation failed: {e}")
        pdf_path = ""

    result = {
        "proposalText": proposal_text,
        "rating": rating,
        "pdfPath": pdf_path,
        "region": region,
        "portfolioMatches": [p["name"] for p in portfolio_matches],
        "store": store_name,
        "domain": domain,
        "website": website,
    }
    print(f"<<<PROPOSAL_RESULT>>>{json.dumps(result)}", flush=True)
    log("[INFO] Done.")


if __name__ == "__main__":
    main()
