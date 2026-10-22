"""
Lead Engine — Outreach Engine CLI
5-email cold outreach sequence via Resend API + SQLite queue + APScheduler.

Commands:
  add / start / status / pause / resume / process / test-smtp

Emits <<<OUTREACH_RESULT>>>{json} for Electron-friendly status/add responses.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import sqlite3
import sys
import time
import traceback
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# Paths / config from master data folder
try:
    from sentivo_extractor.config import (
        db_path as _cfg_db,
        log_path as _cfg_log,
        ensure_master_structure,
        get_config_path as _get_config_path,
        get_resend_api_key as _get_resend_api_key,
    )
except Exception:
    import sys as _sys
    _sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    from sentivo_extractor.config import (
        db_path as _cfg_db,
        log_path as _cfg_log,
        ensure_master_structure,
        get_config_path as _get_config_path,
        get_resend_api_key as _get_resend_api_key,
    )

ensure_master_structure()

# ── Resend API config ────────────────────────────────────────────
RESEND_API_KEY = os.environ.get("RESEND_API_KEY", "")
if not RESEND_API_KEY:
    try:
        with open(_get_config_path(), encoding="utf-8") as f:
            RESEND_API_KEY = json.load(f).get("resend_api_key", "") or ""
    except Exception:
        RESEND_API_KEY = ""
FROM_EMAIL = "hello@sentivo.co.uk"
FROM_NAME = "Sentivo Limited"
RESEND_API_URL = "https://api.resend.com/emails"

# Sequence offsets (days from enqueue date)
SEQUENCE_DAYS = {
    1: 0,   # Day 1 — send immediately
    2: 3,   # Day 3
    3: 6,   # Day 6 — main pitch + PDF
    4: 10,  # Day 10
    5: 15,  # Day 15
}

MAX_RETRIES = 3

DB_PATH = Path(_cfg_db("outreach_queue.db"))
LOG_PATH = Path(_cfg_log("outreach_log.txt"))
DATA_DIR = DB_PATH.parent


def _resolve_resend_api_key() -> str:
    """Fresh lookup each send — picks up Settings saves without restart."""
    try:
        key = _get_resend_api_key()
        if key:
            return key
    except Exception:
        pass
    return str(RESEND_API_KEY or "").strip()


def log(msg: str) -> None:
    line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(msg, flush=True)
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def _conn() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with _conn() as conn:
        conn.execute(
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
        cols = {
            str(r[1])
            for r in conn.execute("PRAGMA table_info(outreach_queue)").fetchall()
        }
        if "campaign_id" not in cols:
            conn.execute(
                "ALTER TABLE outreach_queue ADD COLUMN campaign_id INTEGER"
            )
        conn.commit()
    try:
        from sentivo_extractor.cli.lead_engine.campaign_cli import ensure_schema

        ensure_schema()
    except Exception:
        pass


def build_email_content(email_number, brand_name, audit_issues, region):
    """Return (subject, body) for email number 1–5."""
    brand = (brand_name or "there").strip() or "there"
    region = (region or "").strip() or "your market"
    issues = [str(i).strip() for i in (audit_issues or []) if str(i).strip()][:3]
    sign = "Best regards,\nSentivo Limited"

    if email_number == 1:
        subject = f"{brand} — quick note from Sentivo"
        body = (
            f"Hi {brand} team,\n\n"
            f"I looked at your Shopify store this week and noticed a few things "
            f"worth a short conversation.\n\n"
            f"Happy to share what I found — no pitch deck, just specifics.\n\n"
            f"{sign}"
        )
    elif email_number == 2:
        subject = f"Still relevant for {brand}?"
        body = (
            f"Hi {brand} team,\n\n"
            f"Circling back on my note about your store. The issues I flagged "
            f"are the kind that quietly cost conversions week after week.\n\n"
            f"Worth 10 minutes if you're open to it.\n\n"
            f"{sign}"
        )
    elif email_number == 3:
        subject = f"What we found on {brand}'s store"
        if issues:
            if len(issues) == 1:
                issues_line = issues[0]
            elif len(issues) == 2:
                issues_line = f"{issues[0]}, and {issues[1]}"
            else:
                issues_line = f"{issues[0]}, {issues[1]}, and {issues[2]}"
            issues_para = (
                f"The main ones: {issues_line}. "
                f"None of these need a rebuild — targeted fixes land fast."
            )
        else:
            issues_para = (
                "A few technical and conversion issues stood out that are "
                "straightforward to fix without a rebuild."
            )
        body = (
            f"Hi {brand} team,\n\n"
            f"I put together a short proposal after reviewing your store "
            f"({region}). {issues_para}\n\n"
            f"I've attached the PDF — it covers what we found and how we'd "
            f"approach it. If useful, we can walk through it on a quick call.\n\n"
            f"{sign}"
        )
    elif email_number == 4:
        subject = f"{brand} — one more thought"
        body = (
            f"Hi {brand} team,\n\n"
            f"Didn't want this to disappear into the inbox. If the timing "
            f"isn't right, just say so — otherwise happy to jump on a short call.\n\n"
            f"{sign}"
        )
    elif email_number == 5:
        subject = f"Closing the loop on {brand}"
        body = (
            f"Hi {brand} team,\n\n"
            f"Last note from me on this. If you ever want a second pair of "
            f"eyes on Shopify performance or conversion, we're here.\n\n"
            f"{sign}"
        )
    else:
        raise ValueError(f"Invalid email_number: {email_number}")

    return subject, body


def send_email(to_email, subject, body, attachment_path=None):
    """Send via Resend HTTP API. Returns True on success."""
    api_key = _resolve_resend_api_key()
    if not api_key:
        raise RuntimeError(
            "Resend API key is not set. Add it in Settings → Resend API Key, "
            "or set RESEND_API_KEY / config.json resend_api_key."
        )
    if not to_email or "@" not in to_email:
        raise ValueError(f"Invalid recipient email: {to_email}")

    payload = {
        "from": f"{FROM_NAME} <{FROM_EMAIL}>",
        "to": [to_email],
        "subject": subject,
        "text": body,
    }

    if attachment_path and os.path.isfile(attachment_path):
        with open(attachment_path, "rb") as f:
            content_b64 = base64.b64encode(f.read()).decode("ascii")
        payload["attachments"] = [
            {
                "filename": os.path.basename(attachment_path),
                "content": content_b64,
            }
        ]

    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        RESEND_API_URL,
        data=data,
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            # Cloudflare blocks Python-urllib default UA (error 1010)
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) SentivoTools/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            status = getattr(resp, "status", None) or resp.getcode()
            body_text = resp.read().decode("utf-8", errors="replace")
            if status in (200, 201):
                return True
            raise Exception(f"Resend API error {status}: {body_text}")
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="replace") if e.fp else ""
        raise Exception(f"Resend API error {e.code}: {err_body or e.reason}") from e
    except urllib.error.URLError as e:
        raise Exception(f"Resend API request failed: {e.reason}") from e


def add_to_queue(
    brand_name,
    recipient_email,
    proposal_pdf_path,
    audit_issues,
    region,
    campaign_id=None,
):
    """Add lead to SQLite queue with all 5 scheduled dates."""
    init_db()
    now = datetime.now()
    dates = {
        n: (now + timedelta(days=offset)).strftime("%Y-%m-%d %H:%M:%S")
        for n, offset in SEQUENCE_DAYS.items()
    }
    issues_json = json.dumps(list(audit_issues or []), ensure_ascii=False)
    try:
        camp_id = int(campaign_id) if campaign_id not in (None, "", 0, "0") else None
    except Exception:
        camp_id = None

    with _conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO outreach_queue (
                brand_name, recipient_email, proposal_pdf_path, audit_issues_json, region,
                email_1_date, email_2_date, email_3_date, email_4_date, email_5_date,
                campaign_id, created_at, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active')
            """,
            (
                brand_name,
                recipient_email,
                proposal_pdf_path or "",
                issues_json,
                region or "",
                dates[1],
                dates[2],
                dates[3],
                dates[4],
                dates[5],
                camp_id,
                now.strftime("%Y-%m-%d %H:%M:%S"),
            ),
        )
        lead_id = cur.lastrowid
        conn.commit()

    log(f"[INFO] Added to outreach queue id={lead_id}: {brand_name} <{recipient_email}>")
    return lead_id


def _parse_issues(row) -> list:
    try:
        return json.loads(row["audit_issues_json"] or "[]")
    except Exception:
        return []


def _mark_sent(conn, lead_id: int, n: int) -> None:
    conn.execute(
        f"UPDATE outreach_queue SET email_{n}_sent = 1 WHERE id = ?",
        (lead_id,),
    )


def _inc_retry(conn, lead_id: int, n: int) -> int:
    conn.execute(
        f"UPDATE outreach_queue SET email_{n}_retries = email_{n}_retries + 1 WHERE id = ?",
        (lead_id,),
    )
    row = conn.execute(
        f"SELECT email_{n}_retries AS r FROM outreach_queue WHERE id = ?",
        (lead_id,),
    ).fetchone()
    return int(row["r"] if row else 0)


def process_queue():
    """Check active leads and send any due emails."""
    init_db()
    now = datetime.now()
    sent_count = 0
    fail_count = 0

    with _conn() as conn:
        rows = conn.execute(
            "SELECT * FROM outreach_queue WHERE status IN ('active', 'failed')"
        ).fetchall()

        for row in rows:
            lead_id = row["id"]
            status = row["status"]
            if status == "paused":
                continue

            issues = _parse_issues(row)
            any_due_failed = False

            for n in range(1, 6):
                sent = int(row[f"email_{n}_sent"] or 0)
                if sent:
                    continue
                scheduled = row[f"email_{n}_date"]
                retries = int(row[f"email_{n}_retries"] or 0)
                if retries >= MAX_RETRIES:
                    any_due_failed = True
                    continue
                try:
                    due = datetime.strptime(scheduled, "%Y-%m-%d %H:%M:%S")
                except Exception:
                    continue
                if due > now:
                    continue

                subject, body = build_email_content(
                    n, row["brand_name"], issues, row["region"]
                )
                attachment = None
                if n == 3 and row["proposal_pdf_path"]:
                    attachment = row["proposal_pdf_path"]

                try:
                    log(
                        f"[INFO] Sending email {n}/5 to {row['recipient_email']} "
                        f"({row['brand_name']})"
                    )
                    send_email(
                        row["recipient_email"], subject, body, attachment_path=attachment
                    )
                    _mark_sent(conn, lead_id, n)
                    sent_count += 1
                    log(f"[INFO] Email {n} sent for lead id={lead_id}")
                except Exception as e:
                    fail_count += 1
                    r = _inc_retry(conn, lead_id, n)
                    log(f"[ERROR] Email {n} failed for lead id={lead_id} (retry {r}): {e}")
                    if r >= MAX_RETRIES:
                        any_due_failed = True

            # Refresh row send flags
            refreshed = conn.execute(
                "SELECT * FROM outreach_queue WHERE id = ?", (lead_id,)
            ).fetchone()
            all_sent = all(int(refreshed[f"email_{n}_sent"] or 0) for n in range(1, 6))
            if all_sent:
                conn.execute(
                    "UPDATE outreach_queue SET status = 'completed' WHERE id = ?",
                    (lead_id,),
                )
            elif any_due_failed and status != "completed":
                conn.execute(
                    "UPDATE outreach_queue SET status = 'failed' WHERE id = ?",
                    (lead_id,),
                )
            elif status == "failed" and not any_due_failed:
                # allow retries from failed status via process_queue
                conn.execute(
                    "UPDATE outreach_queue SET status = 'active' WHERE id = ?",
                    (lead_id,),
                )

        conn.commit()

    log(f"[INFO] process_queue done — sent={sent_count}, failed={fail_count}")
    return {"sent": sent_count, "failed": fail_count}


def _email_ui_state(sent: int, scheduled, retries: int, now: datetime | None = None) -> str:
    """Map DB flags → UI status: sent / failed / pending."""
    if int(sent or 0):
        return "sent"
    if int(retries or 0) >= MAX_RETRIES:
        return "failed"
    now = now or datetime.now()
    try:
        due = datetime.strptime(str(scheduled or ""), "%Y-%m-%d %H:%M:%S")
    except Exception:
        return "pending"
    # Past due and not sent → show failed in queue table
    if due <= now:
        return "failed"
    return "pending"


def get_queue_status():
    """Return all leads with email send status for UI."""
    init_db()
    with _conn() as conn:
        rows = conn.execute(
            "SELECT * FROM outreach_queue ORDER BY id DESC"
        ).fetchall()

    now = datetime.now()
    out = []
    for row in rows:
        emails = []
        lead = {
            "id": row["id"],
            "brand_name": row["brand_name"],
            "recipient_email": row["recipient_email"],
            "proposal_pdf_path": row["proposal_pdf_path"],
            "region": row["region"],
            "status": row["status"],
            "created_at": row["created_at"],
        }
        for n in range(1, 6):
            sent = int(row[f"email_{n}_sent"] or 0)
            retries = int(row[f"email_{n}_retries"] or 0)
            scheduled = row[f"email_{n}_date"]
            state = _email_ui_state(sent, scheduled, retries, now)
            lead[f"email_{n}_sent"] = sent
            lead[f"email_{n}_date"] = scheduled
            lead[f"email_{n}_retries"] = retries
            emails.append(
                {
                    "n": n,
                    "status": state,
                    "sent": sent,
                    "scheduled": scheduled,
                    "retries": retries,
                }
            )
        lead["emails"] = emails
        out.append(lead)
    return out


def pause_lead(lead_id: int) -> bool:
    init_db()
    with _conn() as conn:
        cur = conn.execute(
            "UPDATE outreach_queue SET status = 'paused' WHERE id = ?",
            (lead_id,),
        )
        conn.commit()
        ok = cur.rowcount > 0
    log(f"[INFO] pause_lead id={lead_id} ok={ok}")
    return ok


def resume_lead(lead_id: int) -> bool:
    init_db()
    with _conn() as conn:
        cur = conn.execute(
            "UPDATE outreach_queue SET status = 'active' WHERE id = ?",
            (lead_id,),
        )
        conn.commit()
        ok = cur.rowcount > 0
    log(f"[INFO] resume_lead id={lead_id} ok={ok}")
    return ok


def test_resend():
    """Verify Resend API key is configured (no email sent)."""
    api_key = _resolve_resend_api_key()
    if not api_key:
        log(
            "[ERROR] Resend API key not set. "
            "Add it in Settings → Resend API Key (or config.json resend_api_key)."
        )
        return False
    log(f"[INFO] Resend API key OK — from {FROM_NAME} <{FROM_EMAIL}>")
    return True


def test_smtp():
    """Backward-compatible alias for test_resend()."""
    return test_resend()


def _emit_result(payload: dict) -> None:
    print(f"<<<OUTREACH_RESULT>>>{json.dumps(payload, ensure_ascii=False)}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Sentivo Outreach Engine")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_add = sub.add_parser("add", help="Add lead to outreach queue")
    p_add.add_argument("--brand", required=True)
    p_add.add_argument("--email", required=True)
    p_add.add_argument("--proposal", default="")
    p_add.add_argument("--issues", default="", help="Comma-separated issue titles")
    p_add.add_argument("--region", default="")
    p_add.add_argument("--campaign-id", default="", dest="campaign_id")

    sub.add_parser("status", help="Print queue status")
    sub.add_parser("process", help="Process due emails once")
    sub.add_parser("test-smtp", help="Test Resend API key (legacy command name)")

    p_pause = sub.add_parser("pause", help="Pause a lead")
    p_pause.add_argument("--id", type=int, required=True)

    p_resume = sub.add_parser("resume", help="Resume a lead")
    p_resume.add_argument("--id", type=int, required=True)

    args = parser.parse_args()
    init_db()

    try:
        if args.cmd == "add":
            issues = [x.strip() for x in (args.issues or "").split(",") if x.strip()]
            lead_id = add_to_queue(
                args.brand,
                args.email,
                args.proposal,
                issues,
                args.region,
                campaign_id=args.campaign_id or None,
            )
            # Send Email 1 immediately if due (day 0)
            process_queue()
            _emit_result({"ok": True, "action": "add", "id": lead_id})
        elif args.cmd == "status":
            status = get_queue_status()
            # Human table
            log(f"[INFO] Outreach queue: {len(status)} lead(s)")
            for row in status:
                flags = " ".join(
                    f"E{e['n']}:"
                    + (
                        "✅"
                        if e["status"] == "sent"
                        else ("❌" if e["status"] == "failed" else "⏳")
                    )
                    for e in row["emails"]
                )
                log(
                    f"  #{row['id']} {row['brand_name']} <{row['recipient_email']}> "
                    f"[{row['status']}] {flags}"
                )
            _emit_result({"ok": True, "action": "status", "leads": status})
        elif args.cmd == "process":
            result = process_queue()
            _emit_result({"ok": True, "action": "process", **result})
        elif args.cmd == "test-smtp":
            ok = test_resend()
            _emit_result({"ok": ok, "action": "test-smtp"})
            if not ok:
                sys.exit(1)
        elif args.cmd == "pause":
            ok = pause_lead(args.id)
            _emit_result({"ok": ok, "action": "pause", "id": args.id})
        elif args.cmd == "resume":
            ok = resume_lead(args.id)
            _emit_result({"ok": ok, "action": "resume", "id": args.id})
    except Exception as e:
        log(f"[ERROR] {e}")
        log(traceback.format_exc())
        _emit_result({"ok": False, "error": str(e)})
        sys.exit(1)


if __name__ == "__main__":
    main()
