"""
Lead Engine — CRM CLI
Lead lifecycle tracking: sync from outreach/proposals, notes, replies, reminders, stats.

Commands:
  sync / list / detail / note / reply / status / reminders / reminder-done / stats / start

Emits <<<CRM_RESULT>>>{json} for Electron-friendly responses.
"""
from __future__ import annotations

import argparse
import json
import os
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
        get_path as _cfg_get_path,
        ensure_master_structure,
    )
except Exception:
    import sys as _sys
    _sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    from sentivo_extractor.config import (
        db_path as _cfg_db,
        log_path as _cfg_log,
        get_path as _cfg_get_path,
        ensure_master_structure,
    )

ensure_master_structure()
DATA_DIR = Path(_cfg_db("crm.db")).parent
CRM_DB_PATH = Path(_cfg_db("crm.db"))
OUTREACH_DB_PATH = Path(_cfg_db("outreach_queue.db"))
LOG_PATH = Path(_cfg_log("crm_log.txt"))

PROPOSAL_FOLDERS = [
    Path(_cfg_get_path("leads")),
]

VALID_STATUSES = (
    "new",
    "inbound",
    "audited",
    "proposal_sent",
    "outreach_active",
    "replied",
    "in_discussion",
    "won",
    "lost",
    "dead",
)

STATUS_RANK = {s: i for i, s in enumerate(VALID_STATUSES)}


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


def _conn(db_path: Path = CRM_DB_PATH) -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with _conn() as conn:
        conn.executescript(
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
            );

            CREATE TABLE IF NOT EXISTS campaigns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                niche TEXT,
                location TEXT,
                slug TEXT UNIQUE,
                created_at TEXT,
                status TEXT DEFAULT 'active'
            );

            CREATE TABLE IF NOT EXISTS activity_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                lead_id INTEGER NOT NULL,
                activity_type TEXT NOT NULL,
                description TEXT,
                created_at TEXT,
                FOREIGN KEY (lead_id) REFERENCES leads(id)
            );

            CREATE TABLE IF NOT EXISTS notes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                lead_id INTEGER NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT,
                FOREIGN KEY (lead_id) REFERENCES leads(id)
            );

            CREATE TABLE IF NOT EXISTS reminders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                lead_id INTEGER NOT NULL,
                reminder_text TEXT NOT NULL,
                due_date TEXT NOT NULL,
                is_done INTEGER DEFAULT 0,
                created_at TEXT,
                FOREIGN KEY (lead_id) REFERENCES leads(id)
            );

            CREATE INDEX IF NOT EXISTS idx_leads_email ON leads(email);
            CREATE INDEX IF NOT EXISTS idx_leads_brand ON leads(brand_name);
            CREATE INDEX IF NOT EXISTS idx_leads_campaign ON leads(campaign_id);
            CREATE INDEX IF NOT EXISTS idx_leads_domain ON leads(domain);
            CREATE INDEX IF NOT EXISTS idx_activity_lead ON activity_log(lead_id);
            CREATE INDEX IF NOT EXISTS idx_notes_lead ON notes(lead_id);
            CREATE INDEX IF NOT EXISTS idx_reminders_due ON reminders(due_date, is_done);
            """
        )
        # Migrate older DBs that predate campaign_id / platform
        cols = {
            str(r[1])
            for r in conn.execute("PRAGMA table_info(leads)").fetchall()
        }
        if "campaign_id" not in cols:
            conn.execute("ALTER TABLE leads ADD COLUMN campaign_id INTEGER")
        if "platform" not in cols:
            conn.execute("ALTER TABLE leads ADD COLUMN platform TEXT")
        conn.commit()
    try:
        from sentivo_extractor.cli.lead_engine.campaign_cli import ensure_schema

        ensure_schema()
    except Exception:
        pass


def _emit_result(payload: dict) -> None:
    print(f"<<<CRM_RESULT>>>{json.dumps(payload, ensure_ascii=False, default=str)}", flush=True)


def _row_to_dict(row: Optional[sqlite3.Row]) -> Optional[dict]:
    if row is None:
        return None
    return {k: row[k] for k in row.keys()}


def _parse_issues(raw: Any) -> list:
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    if not raw:
        return []
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
        if isinstance(data, list):
            return [str(x).strip() for x in data if str(x).strip()]
    except Exception:
        pass
    if isinstance(raw, str) and "," in raw:
        return [x.strip() for x in raw.split(",") if x.strip()]
    return [str(raw).strip()] if str(raw).strip() else []


def _domain_from_path_or_name(brand: str, pdf_path: str = "") -> str:
    name = Path(pdf_path).stem if pdf_path else ""
    # proposal_brand_or_domain_stamp.pdf
    m = re.match(r"^proposal_(.+?)_\d{8}", name, re.I)
    if m:
        return m.group(1).replace("_", ".")
    brand = (brand or "").strip()
    if "." in brand and " " not in brand:
        return brand.lower()
    return ""


def _normalize_email(email: str) -> str:
    return (email or "").strip().lower()


def _prefer_status(current: str, candidate: str) -> str:
    cur = (current or "new").lower()
    cand = (candidate or "new").lower()
    if cand not in STATUS_RANK:
        return cur if cur in STATUS_RANK else "new"
    if cur not in STATUS_RANK:
        return cand
    # Don't auto-downgrade terminal / later pipeline states from sync
    terminal = {"replied", "in_discussion", "won", "lost", "dead"}
    if cur in terminal and cand not in terminal:
        return cur
    return cand if STATUS_RANK[cand] >= STATUS_RANK[cur] else cur


def _status_from_outreach(row: sqlite3.Row) -> str:
    sent = sum(1 for n in range(1, 6) if int(row[f"email_{n}_sent"] or 0))
    ostatus = (row["status"] or "").lower()
    if sent > 0 or ostatus in ("active", "completed", "paused"):
        return "outreach_active"
    if (row["proposal_pdf_path"] or "").strip():
        return "proposal_sent"
    return "new"


def _log_activity(conn: sqlite3.Connection, lead_id: int, activity_type: str, description: str) -> None:
    conn.execute(
        """
        INSERT INTO activity_log (lead_id, activity_type, description, created_at)
        VALUES (?, ?, ?, ?)
        """,
        (lead_id, activity_type, description, _now()),
    )
    conn.execute(
        "UPDATE leads SET last_activity_at = ? WHERE id = ?",
        (_now(), lead_id),
    )


def _find_existing_lead(conn: sqlite3.Connection, email: str, brand: str, domain: str = "") -> Optional[sqlite3.Row]:
    email_n = _normalize_email(email)
    if email_n:
        row = conn.execute(
            "SELECT * FROM leads WHERE lower(email) = ? LIMIT 1",
            (email_n,),
        ).fetchone()
        if row:
            return row
    if domain:
        row = conn.execute(
            "SELECT * FROM leads WHERE lower(domain) = ? LIMIT 1",
            (domain.lower(),),
        ).fetchone()
        if row:
            return row
    if brand:
        row = conn.execute(
            "SELECT * FROM leads WHERE lower(brand_name) = ? LIMIT 1",
            (brand.lower(),),
        ).fetchone()
        if row:
            return row
    return None


def _upsert_lead_from_outreach(conn: sqlite3.Connection, row: sqlite3.Row) -> int:
    brand = (row["brand_name"] or "").strip() or "Unknown"
    email = (row["recipient_email"] or "").strip()
    pdf = (row["proposal_pdf_path"] or "").strip()
    region = (row["region"] or "").strip()
    issues = _parse_issues(row["audit_issues_json"])
    domain = _domain_from_path_or_name(brand, pdf)
    inferred = _status_from_outreach(row)
    existing = _find_existing_lead(conn, email, brand, domain)

    try:
        camp_id = int(row["campaign_id"]) if row["campaign_id"] not in (None, "", 0) else None
    except Exception:
        camp_id = None

    if existing:
        lead_id = int(existing["id"])
        new_status = _prefer_status(existing["status"], inferred)
        conn.execute(
            """
            UPDATE leads SET
                brand_name = COALESCE(NULLIF(?, ''), brand_name),
                email = COALESCE(NULLIF(?, ''), email),
                region = COALESCE(NULLIF(?, ''), region),
                domain = COALESCE(NULLIF(?, ''), domain),
                proposal_pdf_path = COALESCE(NULLIF(?, ''), proposal_pdf_path),
                audit_issues_json = COALESCE(NULLIF(?, ''), audit_issues_json),
                outreach_queue_id = ?,
                campaign_id = COALESCE(?, campaign_id),
                status = ?,
                last_activity_at = ?
            WHERE id = ?
            """,
            (
                brand,
                email,
                region,
                domain,
                pdf,
                json.dumps(issues, ensure_ascii=False),
                int(row["id"]),
                camp_id,
                new_status,
                _now(),
                lead_id,
            ),
        )
        if new_status != existing["status"]:
            _log_activity(
                conn,
                lead_id,
                "status_changed",
                f"Status synced: {existing['status']} → {new_status}",
            )
        return lead_id

    cur = conn.execute(
        """
        INSERT INTO leads (
            brand_name, domain, email, region, status,
            audit_issues_json, proposal_pdf_path, outreach_queue_id,
            campaign_id, created_at, last_activity_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            brand,
            domain,
            email,
            region,
            inferred,
            json.dumps(issues, ensure_ascii=False),
            pdf,
            int(row["id"]),
            camp_id,
            row["created_at"] or _now(),
            _now(),
        ),
    )
    lead_id = int(cur.lastrowid)
    _log_activity(conn, lead_id, "found", f"Imported from outreach queue #{row['id']}")
    if inferred == "proposal_sent":
        _log_activity(conn, lead_id, "proposal_generated", f"Proposal linked: {pdf}")
    if inferred == "outreach_active":
        sent = sum(1 for n in range(1, 6) if int(row[f"email_{n}_sent"] or 0))
        _log_activity(conn, lead_id, "email_sent", f"Outreach active — {sent}/5 emails sent")
    return lead_id


def _scan_proposal_pdfs(conn: sqlite3.Connection) -> int:
    added = 0
    folders = list(PROPOSAL_FOLDERS)
    # Also include parent dirs of existing proposal paths
    for row in conn.execute(
        "SELECT proposal_pdf_path FROM leads WHERE proposal_pdf_path IS NOT NULL AND proposal_pdf_path != ''"
    ):
        p = Path(row["proposal_pdf_path"])
        if p.parent.is_dir():
            folders.append(p.parent)

    seen_dirs = set()
    for folder in folders:
        try:
            folder = folder.resolve()
        except Exception:
            continue
        if not folder.is_dir() or str(folder) in seen_dirs:
            continue
        seen_dirs.add(str(folder))
        try:
            # Nested leads/{domain}_{date}/proposal_*.pdf under master folder
            pdfs = list(folder.rglob("proposal_*.pdf"))
        except Exception as e:
            log(f"[WARNING] Could not scan {folder}: {e}")
            continue
        for pdf in pdfs:
            path_str = str(pdf)
            exists = conn.execute(
                "SELECT id FROM leads WHERE proposal_pdf_path = ? LIMIT 1",
                (path_str,),
            ).fetchone()
            if exists:
                continue
            stem = pdf.stem
            m = re.match(r"^proposal_(.+?)(?:_(\d{8}(?:_\d{6})?))?$", stem, re.I)
            raw = m.group(1) if m else stem.replace("proposal_", "", 1)
            brand = raw.replace("_", " ")
            domain = raw.replace("_", ".")
            existing = _find_existing_lead(conn, "", brand, domain)
            if existing:
                conn.execute(
                    """
                    UPDATE leads SET
                        proposal_pdf_path = COALESCE(NULLIF(proposal_pdf_path, ''), ?),
                        domain = COALESCE(NULLIF(domain, ''), ?),
                        status = ?,
                        last_activity_at = ?
                    WHERE id = ?
                    """,
                    (
                        path_str,
                        domain,
                        _prefer_status(existing["status"], "proposal_sent"),
                        _now(),
                        int(existing["id"]),
                    ),
                )
                continue
            cur = conn.execute(
                """
                INSERT INTO leads (
                    brand_name, domain, status, proposal_pdf_path,
                    created_at, last_activity_at
                ) VALUES (?, ?, 'proposal_sent', ?, ?, ?)
                """,
                (brand, domain, path_str, _now(), _now()),
            )
            lead_id = int(cur.lastrowid)
            _log_activity(conn, lead_id, "proposal_generated", f"Found proposal PDF: {pdf.name}")
            added += 1
    return added


def sync_from_pipeline() -> dict:
    """Pull leads from outreach_queue.db + proposal PDFs into crm.db."""
    init_db()
    imported = 0
    updated = 0
    pdf_added = 0

    try:
        with _conn() as conn:
            if OUTREACH_DB_PATH.is_file():
                try:
                    oconn = sqlite3.connect(str(OUTREACH_DB_PATH))
                    oconn.row_factory = sqlite3.Row
                    rows = oconn.execute("SELECT * FROM outreach_queue ORDER BY id ASC").fetchall()
                    oconn.close()
                    for row in rows:
                        before = _find_existing_lead(
                            conn,
                            row["recipient_email"] or "",
                            row["brand_name"] or "",
                            _domain_from_path_or_name(
                                row["brand_name"] or "",
                                row["proposal_pdf_path"] or "",
                            ),
                        )
                        _upsert_lead_from_outreach(conn, row)
                        if before:
                            updated += 1
                        else:
                            imported += 1
                except Exception as e:
                    log(f"[WARNING] Could not read outreach_queue.db: {e}")
            else:
                log("[INFO] outreach_queue.db not found — CRM continues without outreach data")

            pdf_added = _scan_proposal_pdfs(conn)
            conn.commit()
    except Exception as e:
        log(f"[ERROR] sync_from_pipeline failed: {e}")
        log(traceback.format_exc())
        return {"ok": False, "error": str(e), "imported": 0, "updated": 0, "pdf_added": 0}

    log(
        f"[INFO] CRM sync complete — imported={imported} updated={updated} "
        f"pdf_added={pdf_added}"
    )
    return {
        "ok": True,
        "imported": imported,
        "updated": updated,
        "pdf_added": pdf_added,
    }


def _outreach_progress_for(email: str, outreach_id: Optional[int] = None) -> dict:
    empty = {
        "sent": 0,
        "total": 5,
        "label": "0/5 emails sent",
        "emails": [],
        "outreach_status": None,
        "outreach_id": None,
    }
    if not OUTREACH_DB_PATH.is_file():
        return empty
    try:
        oconn = sqlite3.connect(str(OUTREACH_DB_PATH))
        oconn.row_factory = sqlite3.Row
        row = None
        if outreach_id:
            row = oconn.execute(
                "SELECT * FROM outreach_queue WHERE id = ?",
                (outreach_id,),
            ).fetchone()
        if row is None and email:
            row = oconn.execute(
                "SELECT * FROM outreach_queue WHERE lower(recipient_email) = ? ORDER BY id DESC LIMIT 1",
                (_normalize_email(email),),
            ).fetchone()
        oconn.close()
        if not row:
            return empty
        emails = []
        sent = 0
        for n in range(1, 6):
            is_sent = bool(int(row[f"email_{n}_sent"] or 0))
            retries = int(row[f"email_{n}_retries"] or 0)
            if is_sent:
                sent += 1
                st = "sent"
            elif retries >= 3:
                st = "failed"
            else:
                st = "pending"
            emails.append(
                {
                    "n": n,
                    "status": st,
                    "date": row[f"email_{n}_date"],
                    "retries": retries,
                }
            )
        return {
            "sent": sent,
            "total": 5,
            "label": f"{sent}/5 emails sent",
            "emails": emails,
            "outreach_status": row["status"],
            "outreach_id": int(row["id"]),
        }
    except Exception as e:
        log(f"[WARNING] outreach progress lookup failed: {e}")
        return empty


def get_all_leads(
    filter_status: Optional[str] = None,
    filter_region: Optional[str] = None,
    search: Optional[str] = None,
    filter_campaign_id: Optional[Any] = None,
) -> list:
    init_db()
    sql = (
        "SELECT l.*, c.name AS campaign_name, c.slug AS campaign_slug "
        "FROM leads l "
        "LEFT JOIN campaigns c ON c.id = l.campaign_id "
        "WHERE 1=1"
    )
    params: list[Any] = []
    if filter_status:
        sql += " AND lower(l.status) = ?"
        params.append(filter_status.lower().strip())
    if filter_region:
        sql += " AND lower(l.region) = ?"
        params.append(filter_region.lower().strip())
    if filter_campaign_id is not None and str(filter_campaign_id).strip() != "":
        raw = str(filter_campaign_id).strip().lower()
        if raw in ("none", "null", "uncategorized", "0"):
            sql += " AND (l.campaign_id IS NULL OR l.campaign_id = 0)"
        else:
            sql += " AND l.campaign_id = ?"
            params.append(int(filter_campaign_id))
    if search:
        q = f"%{search.strip().lower()}%"
        sql += (
            " AND (lower(l.brand_name) LIKE ? OR lower(l.email) LIKE ? "
            "OR lower(l.domain) LIKE ? OR lower(l.region) LIKE ? "
            "OR lower(COALESCE(c.name, '')) LIKE ?)"
        )
        params.extend([q, q, q, q, q])
    sql += (
        " ORDER BY datetime(COALESCE(l.last_activity_at, l.created_at)) DESC, l.id DESC"
    )

    out = []
    with _conn() as conn:
        rows = conn.execute(sql, params).fetchall()
        for row in rows:
            d = _row_to_dict(row)
            d["audit_issues"] = _parse_issues(d.get("audit_issues_json"))
            d["has_audit"] = _lead_has_audit(d)
            progress = _outreach_progress_for(
                d.get("email") or "",
                d.get("outreach_queue_id"),
            )
            d["outreach"] = progress
            d["outreach_progress"] = progress["label"]
            if not d.get("campaign_name"):
                d["campaign_name"] = "Uncategorized"
            out.append(d)
    return out


def _lead_has_audit(lead: dict) -> bool:
    """True if CRM already has audit results for this lead (no filesystem scan)."""
    if lead.get("audit_score") is not None and str(lead.get("audit_score")).strip() != "":
        return True
    issues = lead.get("audit_issues")
    if isinstance(issues, list) and len(issues) > 0:
        return True
    raw = lead.get("audit_issues_json")
    if raw and str(raw).strip() not in ("", "[]", "null", "None"):
        return True
    return False


def get_audit_score(lead_id: int = 0, domain: str = "") -> dict:
    """
    Fast audit-score lookup from crm.db only.
    If no audit_results exist for the lead/domain, returns immediately
    with has_audit=False (UI should show N/A and skip waiting).
    """
    init_db()
    with _conn() as conn:
        row = None
        if lead_id:
            row = conn.execute(
                "SELECT * FROM leads WHERE id = ? LIMIT 1", (int(lead_id),)
            ).fetchone()
        if row is None and domain:
            dom = str(domain).strip().lower().lstrip("www.")
            if dom:
                row = conn.execute(
                    """
                    SELECT * FROM leads
                    WHERE lower(REPLACE(COALESCE(domain, ''), 'www.', '')) = ?
                    ORDER BY id DESC LIMIT 1
                    """,
                    (dom,),
                ).fetchone()
        if row is None:
            return {
                "ok": True,
                "has_audit": False,
                "score": None,
                "id": lead_id or None,
                "domain": domain or None,
            }
        d = _row_to_dict(row)
        d["audit_issues"] = _parse_issues(d.get("audit_issues_json"))
        has_audit = _lead_has_audit(d)
        if not has_audit:
            return {
                "ok": True,
                "has_audit": False,
                "score": None,
                "id": d.get("id"),
                "domain": d.get("domain"),
            }
        score = d.get("audit_score")
        try:
            score = float(score) if score is not None and str(score).strip() != "" else None
        except Exception:
            score = None
        return {
            "ok": True,
            "has_audit": True,
            "score": score,
            "id": d.get("id"),
            "domain": d.get("domain"),
        }


def get_lead_detail(lead_id: int) -> Optional[dict]:
    init_db()
    with _conn() as conn:
        row = conn.execute(
            """
            SELECT l.*, c.name AS campaign_name, c.slug AS campaign_slug
            FROM leads l
            LEFT JOIN campaigns c ON c.id = l.campaign_id
            WHERE l.id = ?
            """,
            (lead_id,),
        ).fetchone()
        if not row:
            return None
        lead = _row_to_dict(row)
        if not lead.get("campaign_name"):
            lead["campaign_name"] = "Uncategorized"
        lead["audit_issues"] = _parse_issues(lead.get("audit_issues_json"))
        lead["outreach"] = _outreach_progress_for(
            lead.get("email") or "",
            lead.get("outreach_queue_id"),
        )
        lead["activity"] = [
            _row_to_dict(r)
            for r in conn.execute(
                "SELECT * FROM activity_log WHERE lead_id = ? ORDER BY datetime(created_at) DESC, id DESC",
                (lead_id,),
            ).fetchall()
        ]
        lead["notes"] = [
            _row_to_dict(r)
            for r in conn.execute(
                "SELECT * FROM notes WHERE lead_id = ? ORDER BY datetime(created_at) DESC, id DESC",
                (lead_id,),
            ).fetchall()
        ]
        lead["reminders"] = [
            _row_to_dict(r)
            for r in conn.execute(
                "SELECT * FROM reminders WHERE lead_id = ? ORDER BY datetime(due_date) ASC, id ASC",
                (lead_id,),
            ).fetchall()
        ]
    return lead


def update_status(lead_id: int, new_status: str) -> bool:
    init_db()
    new_status = (new_status or "").strip().lower().replace(" ", "_")
    if new_status not in VALID_STATUSES:
        raise ValueError(f"Invalid status '{new_status}'. Valid: {', '.join(VALID_STATUSES)}")
    with _conn() as conn:
        row = conn.execute("SELECT status FROM leads WHERE id = ?", (lead_id,)).fetchone()
        if not row:
            return False
        old = row["status"]
        conn.execute(
            "UPDATE leads SET status = ?, last_activity_at = ? WHERE id = ?",
            (new_status, _now(), lead_id),
        )
        _log_activity(
            conn,
            lead_id,
            "status_changed",
            f"Status changed: {old} → {new_status}",
        )
        conn.commit()
    log(f"[INFO] update_status id={lead_id} {new_status}")
    if new_status == "won":
        try:
            import importlib.util

            ret_path = Path(__file__).with_name("retention_cli.py")
            spec = importlib.util.spec_from_file_location("retention_cli", ret_path)
            if spec and spec.loader:
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                mod.add_won_lead(lead_id)
        except Exception as e:
            log(f"[WARNING] Retention auto-import failed for lead {lead_id}: {e}")
    return True


def add_note(lead_id: int, content: str) -> int:
    init_db()
    content = (content or "").strip()
    if not content:
        raise ValueError("Note content is required")
    with _conn() as conn:
        exists = conn.execute("SELECT id FROM leads WHERE id = ?", (lead_id,)).fetchone()
        if not exists:
            raise ValueError(f"Lead {lead_id} not found")
        cur = conn.execute(
            "INSERT INTO notes (lead_id, content, created_at) VALUES (?, ?, ?)",
            (lead_id, content, _now()),
        )
        note_id = int(cur.lastrowid)
        _log_activity(conn, lead_id, "note_added", content[:200])
        conn.commit()
    log(f"[INFO] add_note id={lead_id} note_id={note_id}")
    return note_id


def add_reply(lead_id: int, description: str) -> bool:
    init_db()
    description = (description or "").strip() or "Reply received"
    with _conn() as conn:
        row = conn.execute("SELECT status FROM leads WHERE id = ?", (lead_id,)).fetchone()
        if not row:
            return False
        old = row["status"]
        conn.execute(
            "UPDATE leads SET status = 'replied', last_activity_at = ? WHERE id = ?",
            (_now(), lead_id),
        )
        _log_activity(conn, lead_id, "reply_received", description)
        if old != "replied":
            _log_activity(
                conn,
                lead_id,
                "status_changed",
                f"Status changed: {old} → replied",
            )
        conn.commit()
    log(f"[INFO] add_reply id={lead_id}")
    return True


def set_reminder(lead_id: int, reminder_text: str, due_date: str) -> int:
    init_db()
    reminder_text = (reminder_text or "").strip()
    due_date = (due_date or "").strip()
    if not reminder_text:
        raise ValueError("reminder_text is required")
    if not due_date:
        raise ValueError("due_date is required (YYYY-MM-DD or YYYY-MM-DD HH:MM:SS)")
    # Normalize date-only to end of morning for sorting
    if re.match(r"^\d{4}-\d{2}-\d{2}$", due_date):
        due_date = f"{due_date} 09:00:00"
    with _conn() as conn:
        exists = conn.execute("SELECT id FROM leads WHERE id = ?", (lead_id,)).fetchone()
        if not exists:
            raise ValueError(f"Lead {lead_id} not found")
        cur = conn.execute(
            """
            INSERT INTO reminders (lead_id, reminder_text, due_date, is_done, created_at)
            VALUES (?, ?, ?, 0, ?)
            """,
            (lead_id, reminder_text, due_date, _now()),
        )
        rid = int(cur.lastrowid)
        _log_activity(
            conn,
            lead_id,
            "reminder_set",
            f"Reminder for {due_date}: {reminder_text[:160]}",
        )
        conn.commit()
    log(f"[INFO] set_reminder id={lead_id} reminder_id={rid}")
    return rid


def get_due_reminders() -> list:
    init_db()
    now = _now()
    with _conn() as conn:
        rows = conn.execute(
            """
            SELECT r.*, l.brand_name, l.email
            FROM reminders r
            JOIN leads l ON l.id = r.lead_id
            WHERE r.is_done = 0 AND datetime(r.due_date) <= datetime(?)
            ORDER BY datetime(r.due_date) ASC
            """,
            (now,),
        ).fetchall()
        return [_row_to_dict(r) for r in rows]


def mark_reminder_done(reminder_id: int) -> bool:
    init_db()
    with _conn() as conn:
        cur = conn.execute(
            "UPDATE reminders SET is_done = 1 WHERE id = ?",
            (reminder_id,),
        )
        conn.commit()
        ok = cur.rowcount > 0
    log(f"[INFO] mark_reminder_done id={reminder_id} ok={ok}")
    return ok


def get_stats() -> dict:
    init_db()
    with _conn() as conn:
        total = conn.execute("SELECT COUNT(*) AS c FROM leads").fetchone()["c"]
        outreach_active = conn.execute(
            "SELECT COUNT(*) AS c FROM leads WHERE status = 'outreach_active'"
        ).fetchone()["c"]
        replies = conn.execute(
            """
            SELECT COUNT(*) AS c FROM leads
            WHERE status IN ('replied', 'in_discussion', 'won', 'lost')
            """
        ).fetchone()["c"]
        month_prefix = datetime.now().strftime("%Y-%m")
        won_month = conn.execute(
            """
            SELECT COUNT(*) AS c FROM leads
            WHERE status = 'won'
              AND substr(COALESCE(last_activity_at, created_at), 1, 7) = ?
            """,
            (month_prefix,),
        ).fetchone()["c"]
        closed = conn.execute(
            "SELECT COUNT(*) AS c FROM leads WHERE status IN ('won', 'lost')"
        ).fetchone()["c"]
        won_all = conn.execute(
            "SELECT COUNT(*) AS c FROM leads WHERE status = 'won'"
        ).fetchone()["c"]
    rate = round((won_all / closed) * 100, 1) if closed else 0.0
    return {
        "total_leads": int(total),
        "outreach_active": int(outreach_active),
        "replies_received": int(replies),
        "won_this_month": int(won_month),
        "conversion_rate": rate,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Sentivo CRM")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("sync", help="Sync from outreach + proposal PDFs")
    sub.add_parser("stats", help="Print CRM stats")
    sub.add_parser("reminders", help="List due reminders")

    p_list = sub.add_parser("list", help="List leads")
    p_list.add_argument("--status", default="")
    p_list.add_argument("--region", default="")
    p_list.add_argument("--search", default="")
    p_list.add_argument("--campaign-id", default="", dest="campaign_id")

    p_detail = sub.add_parser("detail", help="Lead detail")
    p_detail.add_argument("--id", type=int, required=True)

    p_note = sub.add_parser("note", help="Add note")
    p_note.add_argument("--id", type=int, required=True)
    p_note.add_argument("--text", required=True)

    p_reply = sub.add_parser("reply", help="Log reply")
    p_reply.add_argument("--id", type=int, required=True)
    p_reply.add_argument("--text", default="Reply received")

    p_status = sub.add_parser("status", help="Update lead status")
    p_status.add_argument("--id", type=int, required=True)
    p_status.add_argument("--set", dest="new_status", required=True)

    p_rem = sub.add_parser("reminder", help="Set reminder")
    p_rem.add_argument("--id", type=int, required=True)
    p_rem.add_argument("--text", required=True)
    p_rem.add_argument("--due", required=True)

    p_done = sub.add_parser("reminder-done", help="Mark reminder done")
    p_done.add_argument("--id", type=int, required=True)

    p_score = sub.add_parser("audit-score", help="Get audit score for a lead (fast DB check)")
    p_score.add_argument("--id", type=int, default=0)
    p_score.add_argument("--domain", default="")

    args = parser.parse_args()
    init_db()

    try:
        if args.cmd == "sync":
            result = sync_from_pipeline()
            _emit_result({"ok": result.get("ok", True), "action": "sync", **result})
        elif args.cmd == "list":
            leads = get_all_leads(
                filter_status=args.status or None,
                filter_region=args.region or None,
                search=args.search or None,
                filter_campaign_id=args.campaign_id or None,
            )
            log(f"[INFO] CRM leads: {len(leads)}")
            for lead in leads:
                log(
                    f"  #{lead['id']} {lead['brand_name']} <{lead.get('email') or '—'}> "
                    f"[{lead['status']}] {lead.get('outreach_progress', '')}"
                )
            _emit_result({"ok": True, "action": "list", "leads": leads})
        elif args.cmd == "detail":
            detail = get_lead_detail(args.id)
            if not detail:
                _emit_result({"ok": False, "action": "detail", "error": "Lead not found"})
                sys.exit(1)
            log(f"[INFO] Lead #{args.id}: {detail['brand_name']} [{detail['status']}]")
            _emit_result({"ok": True, "action": "detail", "lead": detail})
        elif args.cmd == "note":
            note_id = add_note(args.id, args.text)
            _emit_result({"ok": True, "action": "note", "id": args.id, "note_id": note_id})
        elif args.cmd == "reply":
            ok = add_reply(args.id, args.text)
            _emit_result({"ok": ok, "action": "reply", "id": args.id})
            if not ok:
                sys.exit(1)
        elif args.cmd == "status":
            ok = update_status(args.id, args.new_status)
            _emit_result(
                {
                    "ok": ok,
                    "action": "status",
                    "id": args.id,
                    "status": args.new_status,
                }
            )
            if not ok:
                sys.exit(1)
        elif args.cmd == "reminder":
            rid = set_reminder(args.id, args.text, args.due)
            _emit_result({"ok": True, "action": "reminder", "id": args.id, "reminder_id": rid})
        elif args.cmd == "reminder-done":
            ok = mark_reminder_done(args.id)
            _emit_result({"ok": ok, "action": "reminder-done", "id": args.id})
            if not ok:
                sys.exit(1)
        elif args.cmd == "reminders":
            due = get_due_reminders()
            log(f"[INFO] Due reminders: {len(due)}")
            for r in due:
                log(
                    f"  #{r['id']} lead={r['lead_id']} {r.get('brand_name')} "
                    f"— {r['reminder_text']} (due {r['due_date']})"
                )
            _emit_result({"ok": True, "action": "reminders", "reminders": due})
        elif args.cmd == "stats":
            stats = get_stats()
            log(
                f"[INFO] Stats — total={stats['total_leads']} "
                f"outreach={stats['outreach_active']} replies={stats['replies_received']} "
                f"won_month={stats['won_this_month']} conv={stats['conversion_rate']}%"
            )
            _emit_result({"ok": True, "action": "stats", "stats": stats})
        elif args.cmd == "audit-score":
            result = get_audit_score(args.id or 0, args.domain or "")
            _emit_result({"ok": True, "action": "audit-score", **result})
    except Exception as e:
        log(f"[ERROR] {e}")
        log(traceback.format_exc())
        _emit_result({"ok": False, "error": str(e)})
        sys.exit(1)


if __name__ == "__main__":
    main()
