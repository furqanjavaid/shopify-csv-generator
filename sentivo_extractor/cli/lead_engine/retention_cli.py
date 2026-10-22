"""
Lead Engine — Retention Monitor CLI
Tracks Won clients, inactivity alerts, upsell suggestions, touchpoint log.

Commands:
  sync / list / due / touchpoint / followup / suggest / churn / stats / detail / start

Emits <<<RETENTION_RESULT>>>{json} for Electron-friendly responses.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import traceback
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

DATA_DIR = Path(r"D:\Sentivo Tools\sentivo_extractor\data")
CRM_DB_PATH = DATA_DIR / "crm.db"
LOG_PATH = DATA_DIR / "retention_log.txt"

DEFAULT_THRESHOLD_DAYS = 60
TOUCHPOINT_TYPES = (
    "check_in",
    "upsell_sent",
    "reply_received",
    "call_done",
    "project_started",
)

UPSELL_RULES = {
    "pagespeed": ["Klaviyo integration", "CRO audit"],
    "page speed": ["Klaviyo integration", "CRO audit"],
    "theme": ["PageSpeed optimization", "Metafields setup"],
    "klaviyo": ["Appstle subscriptions", "GA4 tracking"],
    "migration": ["PageSpeed optimization", "Theme customization"],
    "migrate": ["PageSpeed optimization", "Theme customization"],
}

DEFAULT_UPSELL = ["Full store audit"]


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


def _today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _emit_result(payload: dict) -> None:
    print(
        f"<<<RETENTION_RESULT>>>{json.dumps(payload, ensure_ascii=False, default=str)}",
        flush=True,
    )


def _row_to_dict(row: Optional[sqlite3.Row]) -> Optional[dict]:
    if row is None:
        return None
    return {k: row[k] for k in row.keys()}


def _conn() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(CRM_DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> bool:
    """Ensure retention tables exist. Returns False if crm.db unavailable."""
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with _conn() as conn:
            # Ensure leads table exists (CRM may not have been opened yet)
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
                    created_at TEXT,
                    last_activity_at TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS activity_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    lead_id INTEGER NOT NULL,
                    activity_type TEXT NOT NULL,
                    description TEXT,
                    created_at TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS retention_clients (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    lead_id INTEGER,
                    brand_name TEXT NOT NULL,
                    email TEXT,
                    region TEXT,
                    last_work_done TEXT,
                    last_contact_date TEXT,
                    next_followup_date TEXT,
                    inactivity_threshold_days INTEGER DEFAULT 60,
                    status TEXT DEFAULT 'active',
                    created_at TEXT,
                    UNIQUE(lead_id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS retention_touchpoints (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    client_id INTEGER NOT NULL,
                    touchpoint_type TEXT NOT NULL,
                    notes TEXT,
                    created_at TEXT,
                    FOREIGN KEY (client_id) REFERENCES retention_clients(id)
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ret_clients_status ON retention_clients(status)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ret_clients_followup ON retention_clients(next_followup_date)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ret_touch_client ON retention_touchpoints(client_id)"
            )
            conn.commit()
        return True
    except Exception as e:
        log(f"[ERROR] init_db failed: {e}")
        return False


def _log_crm_activity(conn: sqlite3.Connection, lead_id: Optional[int], description: str) -> None:
    if not lead_id:
        return
    try:
        conn.execute(
            """
            INSERT INTO activity_log (lead_id, activity_type, description, created_at)
            VALUES (?, 'status_changed', ?, ?)
            """,
            (lead_id, description, _now()),
        )
        conn.execute(
            "UPDATE leads SET last_activity_at = ? WHERE id = ?",
            (_now(), lead_id),
        )
    except Exception:
        pass


def _parse_date(raw: Optional[str]) -> Optional[datetime]:
    if not raw:
        return None
    s = str(raw).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(s[:19] if len(s) > 10 and fmt.endswith("%S") else s[:10], fmt if len(s) > 10 else "%Y-%m-%d")
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(s.replace("Z", ""))
    except Exception:
        return None


def _days_between(a: Optional[datetime], b: Optional[datetime]) -> Optional[int]:
    if not a or not b:
        return None
    return (b.date() - a.date()).days


def _enrich_client(row: sqlite3.Row, conn: Optional[sqlite3.Connection] = None) -> dict:
    d = _row_to_dict(row)
    assert d is not None
    today = datetime.now()
    next_dt = _parse_date(d.get("next_followup_date"))
    last_dt = _parse_date(d.get("last_contact_date"))
    days_overdue = 0
    if next_dt:
        delta = (today.date() - next_dt.date()).days
        days_overdue = delta if delta > 0 else 0
    d["days_overdue"] = days_overdue
    d["days_since_contact"] = _days_between(last_dt, today)
    d["is_due"] = bool(next_dt and next_dt.date() <= today.date() and (d.get("status") or "") == "active")
    d["upsell_suggestions"] = suggest_upsell_from_work(d.get("last_work_done") or "")
    d["upsell_suggestion"] = (d["upsell_suggestions"] or DEFAULT_UPSELL)[0]

    # Due flag also requires no touchpoint in last 30 days when checking alerts
    if conn is not None and d["is_due"]:
        cutoff = (today - timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S")
        recent = conn.execute(
            """
            SELECT COUNT(*) AS c FROM retention_touchpoints
            WHERE client_id = ? AND datetime(created_at) >= datetime(?)
            """,
            (d["id"], cutoff),
        ).fetchone()
        if recent and int(recent["c"]) > 0:
            d["is_due"] = False
            d["alert_suppressed"] = True
        else:
            d["alert_suppressed"] = False
    return d


def suggest_upsell_from_work(last_work: str) -> list:
    text = (last_work or "").lower()
    if not text.strip():
        return list(DEFAULT_UPSELL)
    for key, suggestions in UPSELL_RULES.items():
        if key in text:
            return list(suggestions)
    return list(DEFAULT_UPSELL)


def add_won_lead(lead_id: int, last_work_done: str = "") -> Optional[int]:
    """Add a single won lead to retention_clients. Safe to call from crm_cli."""
    if not init_db():
        return None
    try:
        with _conn() as conn:
            lead = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
            if not lead:
                return None
            if (lead["status"] or "").lower() != "won":
                # Still allow explicit add, but prefer won
                pass
            existing = conn.execute(
                "SELECT id FROM retention_clients WHERE lead_id = ?",
                (lead_id,),
            ).fetchone()
            if existing:
                return int(existing["id"])

            threshold = DEFAULT_THRESHOLD_DAYS
            next_date = (datetime.now() + timedelta(days=threshold)).strftime("%Y-%m-%d")
            work = (last_work_done or "").strip()
            cur = conn.execute(
                """
                INSERT INTO retention_clients (
                    lead_id, brand_name, email, region, last_work_done,
                    last_contact_date, next_followup_date,
                    inactivity_threshold_days, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?)
                """,
                (
                    lead_id,
                    lead["brand_name"] or "Unknown",
                    lead["email"] or "",
                    lead["region"] or "",
                    work,
                    _today(),
                    next_date,
                    threshold,
                    _now(),
                ),
            )
            client_id = int(cur.lastrowid)
            _log_crm_activity(
                conn,
                lead_id,
                f"Added to Retention Monitor (follow-up {next_date})",
            )
            conn.commit()
            log(f"[INFO] Added won lead #{lead_id} → retention client #{client_id}")
            return client_id
    except Exception as e:
        log(f"[ERROR] add_won_lead failed: {e}")
        log(traceback.format_exc())
        return None


def import_won_clients() -> dict:
    """Pull all leads with status=won into retention_clients."""
    if not CRM_DB_PATH.is_file():
        log("[INFO] crm.db not found — Retention shows empty state")
        init_db()
        return {"ok": True, "imported": 0, "skipped": 0, "crm_missing": True}

    if not init_db():
        return {"ok": False, "imported": 0, "skipped": 0, "error": "init_db failed"}

    imported = 0
    skipped = 0
    try:
        with _conn() as conn:
            won = conn.execute(
                "SELECT * FROM leads WHERE lower(status) = 'won' ORDER BY id ASC"
            ).fetchall()
            for lead in won:
                lead_id = int(lead["id"])
                exists = conn.execute(
                    "SELECT id FROM retention_clients WHERE lead_id = ?",
                    (lead_id,),
                ).fetchone()
                if exists:
                    skipped += 1
                    continue
                threshold = DEFAULT_THRESHOLD_DAYS
                next_date = (datetime.now() + timedelta(days=threshold)).strftime("%Y-%m-%d")
                conn.execute(
                    """
                    INSERT INTO retention_clients (
                        lead_id, brand_name, email, region, last_work_done,
                        last_contact_date, next_followup_date,
                        inactivity_threshold_days, status, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?)
                    """,
                    (
                        lead_id,
                        lead["brand_name"] or "Unknown",
                        lead["email"] or "",
                        lead["region"] or "",
                        "",
                        _today(),
                        next_date,
                        threshold,
                        _now(),
                    ),
                )
                _log_crm_activity(
                    conn,
                    lead_id,
                    f"Imported to Retention Monitor (follow-up {next_date})",
                )
                imported += 1
            conn.commit()
    except Exception as e:
        log(f"[ERROR] import_won_clients failed: {e}")
        log(traceback.format_exc())
        return {"ok": False, "imported": imported, "skipped": skipped, "error": str(e)}

    log(f"[INFO] Retention sync — imported={imported} skipped={skipped}")
    return {"ok": True, "imported": imported, "skipped": skipped}


def get_all_clients(filter_status: Optional[str] = None) -> list:
    if not init_db():
        return []
    try:
        with _conn() as conn:
            sql = "SELECT * FROM retention_clients WHERE 1=1"
            params: list[Any] = []
            if filter_status:
                sql += " AND lower(status) = ?"
                params.append(filter_status.lower().strip())
            sql += " ORDER BY datetime(COALESCE(next_followup_date, created_at)) ASC, id ASC"
            rows = conn.execute(sql, params).fetchall()
            return [_enrich_client(r, conn) for r in rows]
    except Exception as e:
        log(f"[ERROR] get_all_clients: {e}")
        return []


def get_due_clients() -> list:
    """Clients due for contact: next_followup_date <= today, active, no touchpoint in 30 days."""
    if not init_db():
        return []
    try:
        today = _today()
        with _conn() as conn:
            rows = conn.execute(
                """
                SELECT * FROM retention_clients
                WHERE status = 'active'
                  AND next_followup_date IS NOT NULL
                  AND date(next_followup_date) <= date(?)
                ORDER BY date(next_followup_date) ASC
                """,
                (today,),
            ).fetchall()
            due = []
            cutoff = (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S")
            for row in rows:
                recent = conn.execute(
                    """
                    SELECT COUNT(*) AS c FROM retention_touchpoints
                    WHERE client_id = ? AND datetime(created_at) >= datetime(?)
                    """,
                    (row["id"], cutoff),
                ).fetchone()
                if recent and int(recent["c"]) > 0:
                    continue
                due.append(_enrich_client(row, conn))
            return due
    except Exception as e:
        log(f"[ERROR] get_due_clients: {e}")
        return []


def get_client_detail(client_id: int) -> Optional[dict]:
    if not init_db():
        return None
    try:
        with _conn() as conn:
            row = conn.execute(
                "SELECT * FROM retention_clients WHERE id = ?",
                (client_id,),
            ).fetchone()
            if not row:
                return None
            client = _enrich_client(row, conn)
            client["touchpoints"] = [
                _row_to_dict(r)
                for r in conn.execute(
                    """
                    SELECT * FROM retention_touchpoints
                    WHERE client_id = ?
                    ORDER BY datetime(created_at) DESC, id DESC
                    """,
                    (client_id,),
                ).fetchall()
            ]
            return client
    except Exception as e:
        log(f"[ERROR] get_client_detail: {e}")
        return None


def log_touchpoint(client_id: int, touchpoint_type: str, notes: str = "") -> int:
    if not init_db():
        raise RuntimeError("Database unavailable")
    touchpoint_type = (touchpoint_type or "").strip().lower().replace(" ", "_")
    if touchpoint_type not in TOUCHPOINT_TYPES:
        raise ValueError(
            f"Invalid touchpoint_type. Valid: {', '.join(TOUCHPOINT_TYPES)}"
        )
    notes = (notes or "").strip()
    with _conn() as conn:
        row = conn.execute(
            "SELECT * FROM retention_clients WHERE id = ?",
            (client_id,),
        ).fetchone()
        if not row:
            raise ValueError(f"Client {client_id} not found")
        threshold = int(row["inactivity_threshold_days"] or DEFAULT_THRESHOLD_DAYS)
        next_date = (datetime.now() + timedelta(days=threshold)).strftime("%Y-%m-%d")
        cur = conn.execute(
            """
            INSERT INTO retention_touchpoints (client_id, touchpoint_type, notes, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (client_id, touchpoint_type, notes, _now()),
        )
        tp_id = int(cur.lastrowid)
        conn.execute(
            """
            UPDATE retention_clients SET
                last_contact_date = ?,
                next_followup_date = ?
            WHERE id = ?
            """,
            (_today(), next_date, client_id),
        )
        # If project_started and notes look like work description, update last_work_done
        if touchpoint_type == "project_started" and notes:
            conn.execute(
                "UPDATE retention_clients SET last_work_done = ? WHERE id = ?",
                (notes, client_id),
            )
        if row["lead_id"]:
            _log_crm_activity(
                conn,
                int(row["lead_id"]),
                f"Retention touchpoint ({touchpoint_type}): {notes[:160] or '—'}",
            )
        conn.commit()
    log(f"[INFO] log_touchpoint client={client_id} type={touchpoint_type} id={tp_id}")
    return tp_id


def set_followup(client_id: int, date: str, notes: str = "") -> bool:
    if not init_db():
        return False
    date = (date or "").strip()
    if not date:
        raise ValueError("date is required (YYYY-MM-DD)")
    if len(date) == 10:
        pass
    notes = (notes or "").strip()
    with _conn() as conn:
        row = conn.execute(
            "SELECT lead_id FROM retention_clients WHERE id = ?",
            (client_id,),
        ).fetchone()
        if not row:
            return False
        conn.execute(
            "UPDATE retention_clients SET next_followup_date = ? WHERE id = ?",
            (date[:10], client_id),
        )
        if notes:
            conn.execute(
                """
                INSERT INTO retention_touchpoints (client_id, touchpoint_type, notes, created_at)
                VALUES (?, 'check_in', ?, ?)
                """,
                (client_id, f"Follow-up set to {date[:10]}: {notes}", _now()),
            )
        if row["lead_id"]:
            _log_crm_activity(
                conn,
                int(row["lead_id"]),
                f"Retention follow-up set to {date[:10]}"
                + (f" — {notes[:120]}" if notes else ""),
            )
        conn.commit()
    log(f"[INFO] set_followup client={client_id} date={date[:10]}")
    return True


def set_last_work(client_id: int, last_work_done: str) -> bool:
    if not init_db():
        return False
    with _conn() as conn:
        cur = conn.execute(
            "UPDATE retention_clients SET last_work_done = ? WHERE id = ?",
            ((last_work_done or "").strip(), client_id),
        )
        conn.commit()
        return cur.rowcount > 0


def get_upsell_suggestion(client_id: int) -> dict:
    if not init_db():
        return {"suggestions": DEFAULT_UPSELL, "primary": DEFAULT_UPSELL[0]}
    with _conn() as conn:
        row = conn.execute(
            "SELECT last_work_done FROM retention_clients WHERE id = ?",
            (client_id,),
        ).fetchone()
        if not row:
            raise ValueError(f"Client {client_id} not found")
        suggestions = suggest_upsell_from_work(row["last_work_done"] or "")
        return {
            "client_id": client_id,
            "last_work_done": row["last_work_done"] or "",
            "suggestions": suggestions,
            "primary": suggestions[0] if suggestions else DEFAULT_UPSELL[0],
        }


def get_stats() -> dict:
    if not init_db():
        return {
            "total_clients": 0,
            "due_for_contact": 0,
            "contacted_this_month": 0,
            "churned_count": 0,
        }
    try:
        with _conn() as conn:
            total = conn.execute(
                "SELECT COUNT(*) AS c FROM retention_clients WHERE status != 'churned'"
            ).fetchone()["c"]
            churned = conn.execute(
                "SELECT COUNT(*) AS c FROM retention_clients WHERE status = 'churned'"
            ).fetchone()["c"]
            month_prefix = datetime.now().strftime("%Y-%m")
            contacted = conn.execute(
                """
                SELECT COUNT(DISTINCT client_id) AS c
                FROM retention_touchpoints
                WHERE substr(created_at, 1, 7) = ?
                """,
                (month_prefix,),
            ).fetchone()["c"]
        due = len(get_due_clients())
        return {
            "total_clients": int(total),
            "due_for_contact": int(due),
            "contacted_this_month": int(contacted),
            "churned_count": int(churned),
        }
    except Exception as e:
        log(f"[ERROR] get_stats: {e}")
        return {
            "total_clients": 0,
            "due_for_contact": 0,
            "contacted_this_month": 0,
            "churned_count": 0,
        }


def mark_churned(client_id: int) -> bool:
    if not init_db():
        return False
    with _conn() as conn:
        row = conn.execute(
            "SELECT lead_id, brand_name FROM retention_clients WHERE id = ?",
            (client_id,),
        ).fetchone()
        if not row:
            return False
        conn.execute(
            "UPDATE retention_clients SET status = 'churned' WHERE id = ?",
            (client_id,),
        )
        if row["lead_id"]:
            _log_crm_activity(
                conn,
                int(row["lead_id"]),
                f"Marked churned in Retention Monitor ({row['brand_name']})",
            )
        conn.commit()
    log(f"[INFO] mark_churned client={client_id}")
    return True


def check_due_and_log() -> dict:
    """Daily scheduler job — log due clients."""
    due = get_due_clients()
    if due:
        names = ", ".join(c.get("brand_name") or f"#{c['id']}" for c in due[:10])
        log(f"[ALERT] {len(due)} client(s) due for contact: {names}")
    else:
        log("[INFO] Daily check — no clients due for contact")
    return {"ok": True, "due_count": len(due), "due": due}


def start_scheduler() -> None:
    """APScheduler — daily due-client check at startup + every 24h."""
    if not init_db():
        log("[ERROR] Cannot start scheduler — DB unavailable")
        sys.exit(1)
    try:
        from apscheduler.schedulers.blocking import BlockingScheduler
    except ImportError:
        log("[ERROR] apscheduler not installed. Run: pip install apscheduler")
        sys.exit(1)

    log("[INFO] Retention scheduler starting — daily due-client check")
    import_won_clients()
    check_due_and_log()

    scheduler = BlockingScheduler()
    scheduler.add_job(import_won_clients, "interval", hours=24, id="retention_sync")
    scheduler.add_job(check_due_and_log, "interval", hours=24, id="retention_due")
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        log("[INFO] Retention scheduler stopped")


def main() -> None:
    parser = argparse.ArgumentParser(description="Sentivo Retention Monitor")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("sync", help="Import won clients from CRM")
    sub.add_parser("due", help="List clients due for contact")
    sub.add_parser("stats", help="Print retention stats")
    sub.add_parser("start", help="Start daily due-check scheduler")

    p_list = sub.add_parser("list", help="List retention clients")
    p_list.add_argument("--status", default="")

    p_tp = sub.add_parser("touchpoint", help="Log a touchpoint")
    p_tp.add_argument("--id", type=int, required=True)
    p_tp.add_argument("--type", dest="tp_type", required=True)
    p_tp.add_argument("--notes", default="")

    p_fu = sub.add_parser("followup", help="Set next follow-up date")
    p_fu.add_argument("--id", type=int, required=True)
    p_fu.add_argument("--date", required=True)
    p_fu.add_argument("--notes", default="")

    p_sug = sub.add_parser("suggest", help="Upsell suggestion")
    p_sug.add_argument("--id", type=int, required=True)

    p_churn = sub.add_parser("churn", help="Mark client churned")
    p_churn.add_argument("--id", type=int, required=True)

    p_detail = sub.add_parser("detail", help="Client detail + touchpoint history")
    p_detail.add_argument("--id", type=int, required=True)

    p_work = sub.add_parser("work", help="Set last work done")
    p_work.add_argument("--id", type=int, required=True)
    p_work.add_argument("--text", required=True)

    args = parser.parse_args()
    init_db()

    try:
        if args.cmd == "sync":
            result = import_won_clients()
            _emit_result({"ok": result.get("ok", True), "action": "sync", **result})
        elif args.cmd == "start":
            start_scheduler()
        elif args.cmd == "list":
            status = getattr(args, "status", "") or None
            clients = get_all_clients(filter_status=status or None)
            log(f"[INFO] Retention clients: {len(clients)}")
            for c in clients:
                overdue = c.get("days_overdue") or 0
                flag = f" overdue={overdue}d" if overdue else ""
                log(
                    f"  #{c['id']} {c['brand_name']} <{c.get('email') or '—'}> "
                    f"[{c['status']}] next={c.get('next_followup_date') or '—'}{flag} "
                    f"→ {c.get('upsell_suggestion')}"
                )
            _emit_result({"ok": True, "action": "list", "clients": clients})
        elif args.cmd == "due":
            due = get_due_clients()
            log(f"[INFO] Due for contact: {len(due)}")
            for c in due:
                log(
                    f"  #{c['id']} {c['brand_name']} overdue={c.get('days_overdue')}d "
                    f"next={c.get('next_followup_date')}"
                )
            _emit_result({"ok": True, "action": "due", "clients": due})
        elif args.cmd == "touchpoint":
            tp_id = log_touchpoint(args.id, args.tp_type, args.notes)
            _emit_result(
                {"ok": True, "action": "touchpoint", "id": args.id, "touchpoint_id": tp_id}
            )
        elif args.cmd == "followup":
            ok = set_followup(args.id, args.date, args.notes)
            _emit_result({"ok": ok, "action": "followup", "id": args.id})
            if not ok:
                sys.exit(1)
        elif args.cmd == "suggest":
            sug = get_upsell_suggestion(args.id)
            log(
                f"[INFO] Upsell for #{args.id}: {sug['primary']} "
                f"(from work: {sug['last_work_done'] or '—'})"
            )
            _emit_result({"ok": True, "action": "suggest", **sug})
        elif args.cmd == "churn":
            ok = mark_churned(args.id)
            _emit_result({"ok": ok, "action": "churn", "id": args.id})
            if not ok:
                sys.exit(1)
        elif args.cmd == "detail":
            detail = get_client_detail(args.id)
            if not detail:
                _emit_result({"ok": False, "action": "detail", "error": "Client not found"})
                sys.exit(1)
            log(f"[INFO] Client #{args.id}: {detail['brand_name']} [{detail['status']}]")
            _emit_result({"ok": True, "action": "detail", "client": detail})
        elif args.cmd == "work":
            ok = set_last_work(args.id, args.text)
            _emit_result({"ok": ok, "action": "work", "id": args.id})
            if not ok:
                sys.exit(1)
        elif args.cmd == "stats":
            stats = get_stats()
            log(
                f"[INFO] Stats — total={stats['total_clients']} "
                f"due={stats['due_for_contact']} "
                f"contacted_month={stats['contacted_this_month']} "
                f"churned={stats['churned_count']}"
            )
            _emit_result({"ok": True, "action": "stats", "stats": stats})
    except Exception as e:
        log(f"[ERROR] {e}")
        log(traceback.format_exc())
        _emit_result({"ok": False, "error": str(e)})
        sys.exit(1)


if __name__ == "__main__":
    main()
