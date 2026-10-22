"""
Lead Engine — Campaign CLI
Organize lead-finding runs into named campaigns with folder structure + stats.

Commands:
  create / list / get / archive

Emits <<<CAMPAIGN_RESULT>>>{json} for Electron-friendly responses.
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

try:
    from sentivo_extractor.config import (
        db_path as _cfg_db,
        log_path as _cfg_log,
        ensure_master_structure,
        campaign_folder as _campaign_folder,
    )
except Exception:
    import sys as _sys

    _sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    from sentivo_extractor.config import (
        db_path as _cfg_db,
        log_path as _cfg_log,
        ensure_master_structure,
        campaign_folder as _campaign_folder,
    )

ensure_master_structure()

CRM_DB_PATH = Path(_cfg_db("crm.db"))
OUTREACH_DB_PATH = Path(_cfg_db("outreach_queue.db"))
LOG_PATH = Path(_cfg_log("campaign_log.txt"))
DATA_DIR = CRM_DB_PATH.parent


def log(msg: str) -> None:
    line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(msg, flush=True)
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _emit_result(payload: dict) -> None:
    print(
        f"<<<CAMPAIGN_RESULT>>>{json.dumps(payload, ensure_ascii=False, default=str)}",
        flush=True,
    )


def _conn(db_path: Path = CRM_DB_PATH) -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    return conn


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return {str(r["name"] if isinstance(r, sqlite3.Row) else r[1]) for r in rows}


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, ddl: str) -> None:
    cols = _table_columns(conn, table)
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")


def ensure_schema() -> None:
    """Create campaigns table + campaign_id on leads / outreach_queue."""
    with _conn() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS campaigns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                niche TEXT,
                location TEXT,
                slug TEXT UNIQUE,
                created_at TEXT,
                status TEXT DEFAULT 'active'
            )
            """
        )
        # leads may not exist yet (crm_cli creates it) — create minimal if missing
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS leads (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                brand_name TEXT NOT NULL,
                domain TEXT,
                email TEXT,
                region TEXT,
                score REAL,
                phone TEXT,
                socials TEXT,
                status TEXT DEFAULT 'new',
                audit_score REAL,
                audit_issues_json TEXT,
                proposal_pdf_path TEXT,
                outreach_queue_id INTEGER,
                campaign_id INTEGER,
                platform TEXT,
                created_at TEXT,
                last_activity_at TEXT
            )
            """
        )
        _ensure_column(conn, "leads", "campaign_id", "campaign_id INTEGER")
        _ensure_column(conn, "leads", "platform", "platform TEXT")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_leads_campaign ON leads(campaign_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_leads_domain ON leads(domain)"
        )
        conn.commit()

    # outreach_queue lives in a separate DB
    with _conn(OUTREACH_DB_PATH) as oconn:
        oconn.execute(
            """
            CREATE TABLE IF NOT EXISTS outreach_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                brand_name TEXT NOT NULL,
                recipient_email TEXT NOT NULL,
                proposal_pdf_path TEXT,
                audit_issues_json TEXT,
                region TEXT,
                email_1_sent INTEGER DEFAULT 0,
                email_2_sent INTEGER DEFAULT 0,
                email_3_sent INTEGER DEFAULT 0,
                email_4_sent INTEGER DEFAULT 0,
                email_5_sent INTEGER DEFAULT 0,
                email_1_date TEXT,
                email_2_date TEXT,
                email_3_date TEXT,
                email_4_date TEXT,
                email_5_date TEXT,
                email_1_retries INTEGER DEFAULT 0,
                email_2_retries INTEGER DEFAULT 0,
                email_3_retries INTEGER DEFAULT 0,
                email_4_retries INTEGER DEFAULT 0,
                email_5_retries INTEGER DEFAULT 0,
                campaign_id INTEGER,
                created_at TEXT,
                status TEXT DEFAULT 'active'
            )
            """
        )
        _ensure_column(oconn, "outreach_queue", "campaign_id", "campaign_id INTEGER")
        oconn.execute(
            "CREATE INDEX IF NOT EXISTS idx_outreach_campaign ON outreach_queue(campaign_id)"
        )
        oconn.commit()


def slugify(name: str, niche: str = "", location: str = "") -> str:
    base = (name or "").strip() or f"{niche} {location}".strip() or "campaign"
    now = datetime.now()
    if not re.search(r"\b(19|20)\d{2}\b", base):
        base = f"{base} {now.strftime('%b')} {now.year}"
    slug = re.sub(r"[^\w\s\-]+", "", base.lower())
    slug = re.sub(r"[\s_]+", "-", slug).strip("-")
    slug = re.sub(r"-{2,}", "-", slug) or "campaign"
    return slug[:80]


def _unique_slug(conn: sqlite3.Connection, base: str) -> str:
    slug = base
    n = 2
    while conn.execute(
        "SELECT 1 FROM campaigns WHERE slug = ? LIMIT 1", (slug,)
    ).fetchone():
        slug = f"{base}-{n}"
        n += 1
    return slug


def _row_to_dict(row: Optional[sqlite3.Row]) -> Optional[dict]:
    if row is None:
        return None
    return {k: row[k] for k in row.keys()}


def _campaign_stats(conn: sqlite3.Connection, campaign_id: int) -> dict:
    leads_count = conn.execute(
        "SELECT COUNT(*) AS c FROM leads WHERE campaign_id = ?",
        (campaign_id,),
    ).fetchone()["c"]
    replies = conn.execute(
        """
        SELECT COUNT(*) AS c FROM leads
        WHERE campaign_id = ? AND lower(status) IN ('replied', 'in_discussion')
        """,
        (campaign_id,),
    ).fetchone()["c"]

    emails_sent = 0
    try:
        with _conn(OUTREACH_DB_PATH) as oconn:
            # Prefer outreach rows tagged with campaign_id; fall back via lead emails
            row = oconn.execute(
                """
                SELECT
                  COALESCE(SUM(email_1_sent),0) + COALESCE(SUM(email_2_sent),0) +
                  COALESCE(SUM(email_3_sent),0) + COALESCE(SUM(email_4_sent),0) +
                  COALESCE(SUM(email_5_sent),0) AS s
                FROM outreach_queue WHERE campaign_id = ?
                """,
                (campaign_id,),
            ).fetchone()
            emails_sent = int(row["s"] or 0) if row else 0
            if emails_sent == 0:
                emails = [
                    (r["email"] or "").strip().lower()
                    for r in conn.execute(
                        "SELECT email FROM leads WHERE campaign_id = ? AND email IS NOT NULL AND email != ''",
                        (campaign_id,),
                    )
                ]
                for email in emails:
                    orow = oconn.execute(
                        """
                        SELECT
                          COALESCE(email_1_sent,0)+COALESCE(email_2_sent,0)+
                          COALESCE(email_3_sent,0)+COALESCE(email_4_sent,0)+
                          COALESCE(email_5_sent,0) AS s
                        FROM outreach_queue
                        WHERE lower(recipient_email) = ?
                        ORDER BY id DESC LIMIT 1
                        """,
                        (email,),
                    ).fetchone()
                    if orow:
                        emails_sent += int(orow["s"] or 0)
    except Exception as e:
        log(f"[WARNING] email stats failed for campaign {campaign_id}: {e}")

    return {
        "leads_count": int(leads_count or 0),
        "emails_sent": int(emails_sent or 0),
        "replies": int(replies or 0),
    }


def create_campaign(name: str, niche: str = "", location: str = "") -> dict:
    ensure_schema()
    name = (name or "").strip()
    niche = (niche or "").strip()
    location = (location or "").strip()
    if not name:
        raise ValueError("Campaign name is required.")

    with _conn() as conn:
        base_slug = slugify(name, niche, location)
        slug = _unique_slug(conn, base_slug)
        created = _now()
        cur = conn.execute(
            """
            INSERT INTO campaigns (name, niche, location, slug, created_at, status)
            VALUES (?, ?, ?, ?, ?, 'active')
            """,
            (name, niche, location, slug, created),
        )
        campaign_id = int(cur.lastrowid)
        conn.commit()

    folder = _campaign_folder(slug)
    log(f"[INFO] Created campaign #{campaign_id} '{name}' slug={slug}")
    log(f"[INFO] Campaign folder: {folder}")
    return {
        "id": campaign_id,
        "name": name,
        "niche": niche,
        "location": location,
        "slug": slug,
        "created_at": created,
        "status": "active",
        "folder": folder,
        "leads_count": 0,
        "emails_sent": 0,
        "replies": 0,
    }


def list_campaigns(include_archived: bool = True) -> list:
    ensure_schema()
    with _conn() as conn:
        if include_archived:
            rows = conn.execute(
                "SELECT * FROM campaigns ORDER BY datetime(created_at) DESC, id DESC"
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM campaigns WHERE status = 'active' "
                "ORDER BY datetime(created_at) DESC, id DESC"
            ).fetchall()
        out = []
        for row in rows:
            d = _row_to_dict(row)
            d.update(_campaign_stats(conn, int(d["id"])))
            out.append(d)
        return out


def get_campaign(campaign_id: int) -> Optional[dict]:
    ensure_schema()
    with _conn() as conn:
        row = conn.execute(
            "SELECT * FROM campaigns WHERE id = ?", (campaign_id,)
        ).fetchone()
        if not row:
            return None
        d = _row_to_dict(row)
        d.update(_campaign_stats(conn, int(d["id"])))
        d["folder"] = _campaign_folder(d["slug"]) if d.get("slug") else ""
        return d


def archive_campaign(campaign_id: int) -> bool:
    ensure_schema()
    with _conn() as conn:
        cur = conn.execute(
            "UPDATE campaigns SET status = 'archived' WHERE id = ?",
            (campaign_id,),
        )
        conn.commit()
        ok = cur.rowcount > 0
    log(f"[INFO] archive campaign id={campaign_id} ok={ok}")
    return ok


def _count_campaign_folder_files(slug: str, sub: str, prefixes: tuple[str, ...]) -> int:
    if not slug:
        return 0
    try:
        folder = Path(_campaign_folder(slug)) / sub
        if not folder.is_dir():
            return 0
        n = 0
        for p in folder.rglob("*"):
            if not p.is_file():
                continue
            lower = p.name.lower()
            if any(lower.startswith(pref) for pref in prefixes):
                n += 1
        return n
    except Exception:
        return 0


def get_campaign_progress(campaign_id: int) -> dict:
    """
    Campaign-scoped step progress for Lead Engine unlocks.
    step1 = leads exist, step2 = audits, step3 = proposals, step4 = outreach.
    """
    ensure_schema()
    camp = get_campaign(int(campaign_id))
    if not camp:
        return {
            "ok": False,
            "error": "Campaign not found",
            "campaign_id": campaign_id,
            "step1": False,
            "step2": False,
            "step3": False,
            "step4": False,
        }

    cid = int(camp["id"])
    slug = str(camp.get("slug") or "")

    with _conn() as conn:
        leads_count = int(
            conn.execute(
                "SELECT COUNT(*) AS c FROM leads WHERE campaign_id = ?",
                (cid,),
            ).fetchone()["c"]
            or 0
        )
        audit_count = int(
            conn.execute(
                """
                SELECT COUNT(*) AS c FROM leads
                WHERE campaign_id = ?
                  AND (
                    audit_score IS NOT NULL
                    OR (
                      audit_issues_json IS NOT NULL
                      AND TRIM(audit_issues_json) != ''
                      AND TRIM(audit_issues_json) != '[]'
                    )
                    OR lower(COALESCE(status, '')) IN (
                      'audited', 'proposal_sent', 'outreach_active',
                      'replied', 'in_discussion', 'won'
                    )
                  )
                """,
                (cid,),
            ).fetchone()["c"]
            or 0
        )
        proposal_count = int(
            conn.execute(
                """
                SELECT COUNT(*) AS c FROM leads
                WHERE campaign_id = ?
                  AND proposal_pdf_path IS NOT NULL
                  AND TRIM(proposal_pdf_path) != ''
                """,
                (cid,),
            ).fetchone()["c"]
            or 0
        )

    outreach_count = 0
    try:
        with _conn(OUTREACH_DB_PATH) as oconn:
            outreach_count = int(
                oconn.execute(
                    "SELECT COUNT(*) AS c FROM outreach_queue WHERE campaign_id = ?",
                    (cid,),
                ).fetchone()["c"]
                or 0
            )
    except Exception:
        outreach_count = 0

    audit_files = _count_campaign_folder_files(slug, "audits", ("audit_",))
    proposal_files = _count_campaign_folder_files(slug, "proposals", ("proposal_",))

    step1 = leads_count > 0
    step2 = audit_count > 0 or audit_files > 0
    step3 = proposal_count > 0 or proposal_files > 0
    step4 = outreach_count > 0

    return {
        "ok": True,
        "campaign_id": cid,
        "name": camp.get("name"),
        "slug": slug,
        "step1": bool(step1),
        "step2": bool(step2),
        "step3": bool(step3),
        "step4": bool(step4),
        "leads_count": leads_count,
        "audit_count": audit_count + audit_files,
        "proposal_count": proposal_count + proposal_files,
        "outreach_count": outreach_count,
    }


def find_domain_campaign(domain: str) -> Optional[dict]:
    """Return existing lead+campaign info if domain already in CRM."""
    ensure_schema()
    domain_n = (domain or "").strip().lower().lstrip("www.")
    if not domain_n:
        return None
    with _conn() as conn:
        row = conn.execute(
            """
            SELECT l.id AS lead_id, l.domain, l.brand_name, l.campaign_id,
                   c.name AS campaign_name, c.slug AS campaign_slug
            FROM leads l
            LEFT JOIN campaigns c ON c.id = l.campaign_id
            WHERE lower(REPLACE(l.domain, 'www.', '')) = ?
               OR lower(l.domain) = ?
            LIMIT 1
            """,
            (domain_n, domain_n),
        ).fetchone()
        return _row_to_dict(row)


def main() -> None:
    parser = argparse.ArgumentParser(description="Sentivo Campaigns")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_create = sub.add_parser("create", help="Create a campaign")
    p_create.add_argument("--name", required=True)
    p_create.add_argument("--niche", default="")
    p_create.add_argument("--location", default="")

    p_list = sub.add_parser("list", help="List campaigns")
    p_list.add_argument(
        "--active-only",
        action="store_true",
        help="Only active campaigns",
    )

    p_get = sub.add_parser("get", help="Get campaign detail")
    p_get.add_argument("--id", type=int, required=True)

    p_arch = sub.add_parser("archive", help="Archive a campaign")
    p_arch.add_argument("--id", type=int, required=True)

    p_prog = sub.add_parser("progress", help="Campaign step progress for unlocks")
    p_prog.add_argument("--id", type=int, required=True)

    args = parser.parse_args()
    ensure_schema()

    try:
        if args.cmd == "create":
            camp = create_campaign(args.name, args.niche, args.location)
            _emit_result({"ok": True, "action": "create", "campaign": camp, **camp})
        elif args.cmd == "list":
            camps = list_campaigns(include_archived=not args.active_only)
            log(f"[INFO] Campaigns: {len(camps)}")
            for c in camps:
                log(
                    f"  #{c['id']} {c['name']} [{c['status']}] "
                    f"leads={c['leads_count']} sent={c['emails_sent']} "
                    f"replies={c['replies']}"
                )
            _emit_result({"ok": True, "action": "list", "campaigns": camps})
        elif args.cmd == "get":
            camp = get_campaign(args.id)
            if not camp:
                _emit_result(
                    {"ok": False, "action": "get", "error": "Campaign not found"}
                )
                sys.exit(1)
            log(
                f"[INFO] Campaign #{camp['id']}: {camp['name']} "
                f"leads={camp['leads_count']}"
            )
            _emit_result({"ok": True, "action": "get", "campaign": camp})
        elif args.cmd == "archive":
            ok = archive_campaign(args.id)
            _emit_result({"ok": ok, "action": "archive", "id": args.id})
            if not ok:
                sys.exit(1)
        elif args.cmd == "progress":
            prog = get_campaign_progress(args.id)
            if not prog.get("ok"):
                _emit_result({"ok": False, "action": "progress", **prog})
                sys.exit(1)
            log(
                f"[INFO] Campaign #{prog['campaign_id']} progress — "
                f"s1={prog['step1']} s2={prog['step2']} "
                f"s3={prog['step3']} s4={prog['step4']}"
            )
            _emit_result({"ok": True, "action": "progress", **prog})
    except Exception as e:
        log(f"[ERROR] {e}")
        log(traceback.format_exc())
        _emit_result({"ok": False, "error": str(e)})
        sys.exit(1)


if __name__ == "__main__":
    main()
