"""
Lead Engine — Inbound Trap CLI
Flask webhook on :5678 + auto audit → proposal → outreach → CRM pipeline.

Commands:
  start / list / stats / retry / test / health-check

Emits <<<INBOUND_RESULT>>>{json} for Electron-friendly responses.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
import sys
import threading
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

DATA_DIR = Path(r"D:\Sentivo Tools\sentivo_extractor\data")
CRM_DB_PATH = DATA_DIR / "crm.db"
LOG_PATH = DATA_DIR / "inbound_log.txt"
CLI_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CLI_DIR.parents[2]

WEBHOOK_HOST = "0.0.0.0"
WEBHOOK_PORT = 5678

AUDIT_OUTPUT = Path(os.path.expanduser("~")) / "Desktop" / "store-audits" / "inbound"
PROPOSAL_OUTPUT = Path(os.path.expanduser("~")) / "Desktop" / "proposals" / "inbound"

VALID_INBOUND_STATUSES = (
    "received",
    "auditing",
    "audit_done",
    "proposal_done",
    "outreach_queued",
    "failed",
)

TLD_REGION = {
    ".co.uk": "UK",
    ".uk": "UK",
    ".com.au": "AU",
    ".au": "AU",
    ".ca": "CA",
    ".co.nz": "NZ",
    ".nz": "NZ",
    ".ie": "IE",
    ".de": "DE",
    ".fr": "FR",
    ".nl": "NL",
    ".se": "SE",
    ".no": "NO",
    ".dk": "DK",
    ".in": "IN",
    ".sg": "SG",
    ".ae": "UAE",
}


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
        f"<<<INBOUND_RESULT>>>{json.dumps(payload, ensure_ascii=False, default=str)}",
        flush=True,
    )


def _row_to_dict(row: Optional[sqlite3.Row]) -> Optional[dict]:
    if row is None:
        return None
    return {k: row[k] for k in row.keys()}


def _conn() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(CRM_DB_PATH), timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> bool:
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with _conn() as conn:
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
                CREATE TABLE IF NOT EXISTS inbound_leads (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    brand_name TEXT NOT NULL,
                    email TEXT,
                    store_url TEXT NOT NULL,
                    region TEXT,
                    status TEXT DEFAULT 'received',
                    received_at TEXT,
                    processed_at TEXT,
                    audit_pdf_path TEXT,
                    proposal_pdf_path TEXT,
                    audit_result_json TEXT,
                    crm_lead_id INTEGER,
                    error_log TEXT,
                    last_step TEXT
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_inbound_status ON inbound_leads(status)"
            )
            conn.commit()
        return True
    except Exception as e:
        log(f"[ERROR] init_db failed: {e}")
        return False


def detect_region(store_url: str = "", email: str = "") -> str:
    """Detect region from store TLD / email domain. Falls back to INTL."""
    candidates = []
    for raw in (store_url, email):
        raw = (raw or "").strip().lower()
        if not raw:
            continue
        if "@" in raw:
            raw = raw.split("@", 1)[-1]
        if "://" not in raw and not raw.startswith("www."):
            host = raw.split("/")[0]
        else:
            try:
                host = urlparse(raw if "://" in raw else "https://" + raw).netloc
            except Exception:
                host = raw
        host = host.lower().lstrip("www.")
        candidates.append(host)

    for host in candidates:
        for tld, region in sorted(TLD_REGION.items(), key=lambda x: -len(x[0])):
            if host.endswith(tld):
                return region
    return "INTL"


def _set_status(
    lead_id: int,
    status: str,
    *,
    error: str = "",
    append_error: bool = False,
    **fields: Any,
) -> None:
    with _conn() as conn:
        sets = ["status = ?", "last_step = ?"]
        params: list[Any] = [status, status]
        if error:
            msg = f"[{_now()}] {error}"
            if append_error:
                sets.append("error_log = COALESCE(error_log, '') || ?")
                params.append("\n" + msg)
            else:
                sets.append("error_log = ?")
                params.append(msg)
        for key, val in fields.items():
            if key in (
                "audit_pdf_path",
                "proposal_pdf_path",
                "audit_result_json",
                "crm_lead_id",
                "processed_at",
                "region",
                "brand_name",
                "email",
                "store_url",
            ):
                sets.append(f"{key} = ?")
                params.append(val)
        params.append(lead_id)
        conn.execute(
            f"UPDATE inbound_leads SET {', '.join(sets)} WHERE id = ?",
            params,
        )
        conn.commit()


def _run_cli_json(script_name: str, config: dict, timeout: int = 900) -> dict:
    """Spawn a stdin-JSON CLI and parse <<<TAG>>>{json} marker."""
    script = CLI_DIR / script_name
    if not script.is_file():
        raise FileNotFoundError(f"Missing script: {script}")
    env = os.environ.copy()
    env["PYTHONPATH"] = str(PROJECT_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONUTF8"] = "1"
    try:
        proc = subprocess.run(
            [sys.executable, str(script)],
            input=json.dumps(config, ensure_ascii=False),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=str(PROJECT_ROOT),
            env=env,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(
            f"{script_name} timed out after {timeout}s"
        ) from e
    combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
    for line in combined.splitlines():
        for marker in ("<<<AUDIT_RESULT>>>", "<<<PROPOSAL_RESULT>>>"):
            if line.startswith(marker):
                return json.loads(line[len(marker) :])
        if line.startswith("[ERROR]") or line.startswith("[WARNING]"):
            log(line)
    if proc.returncode != 0:
        raise RuntimeError(
            f"{script_name} exited {proc.returncode}: {(proc.stderr or proc.stdout or '')[-800:]}"
        )
    raise RuntimeError(f"{script_name} produced no result marker")


def _issue_titles(audit: dict) -> list:
    issues = audit.get("issues") or []
    titles = []
    for item in issues:
        if isinstance(item, dict):
            t = item.get("title") or item.get("name") or item.get("issue") or ""
            if t:
                titles.append(str(t))
        elif item:
            titles.append(str(item))
    return titles[:8]


def _add_to_outreach(brand: str, email: str, proposal_path: str, issues: list, region: str) -> int:
    sys.path.insert(0, str(CLI_DIR))
    import outreach_cli  # noqa: WPS433

    return int(
        outreach_cli.add_to_queue(brand, email, proposal_path, issues, region)
    )


def _upsert_crm_inbound(
    brand: str,
    email: str,
    store_url: str,
    region: str,
    audit: dict,
    proposal_path: str,
    outreach_id: Optional[int],
) -> int:
    domain = (audit.get("domain") or "").strip()
    if not domain and store_url:
        try:
            domain = urlparse(
                store_url if "://" in store_url else "https://" + store_url
            ).netloc.lstrip("www.")
        except Exception:
            domain = ""
    scores = audit.get("scores") or {}
    perf = scores.get("performance")
    issues_json = json.dumps(audit.get("issues") or [], ensure_ascii=False)
    now = _now()

    with _conn() as conn:
        existing = None
        if email:
            existing = conn.execute(
                "SELECT id FROM leads WHERE lower(email) = ? LIMIT 1",
                (email.lower(),),
            ).fetchone()
        if existing is None and domain:
            existing = conn.execute(
                "SELECT id FROM leads WHERE lower(domain) = ? LIMIT 1",
                (domain.lower(),),
            ).fetchone()

        if existing:
            lead_id = int(existing["id"])
            conn.execute(
                """
                UPDATE leads SET
                    brand_name = COALESCE(NULLIF(?, ''), brand_name),
                    email = COALESCE(NULLIF(?, ''), email),
                    domain = COALESCE(NULLIF(?, ''), domain),
                    region = COALESCE(NULLIF(?, ''), region),
                    status = CASE
                        WHEN status IN ('won','lost','dead','replied','in_discussion','outreach_active')
                        THEN status ELSE 'inbound' END,
                    audit_score = COALESCE(?, audit_score),
                    audit_issues_json = COALESCE(NULLIF(?, ''), audit_issues_json),
                    proposal_pdf_path = COALESCE(NULLIF(?, ''), proposal_pdf_path),
                    outreach_queue_id = COALESCE(?, outreach_queue_id),
                    last_activity_at = ?
                WHERE id = ?
                """,
                (
                    brand,
                    email,
                    domain,
                    region,
                    perf,
                    issues_json,
                    proposal_path,
                    outreach_id,
                    now,
                    lead_id,
                ),
            )
        else:
            cur = conn.execute(
                """
                INSERT INTO leads (
                    brand_name, domain, email, region, status,
                    audit_score, audit_issues_json, proposal_pdf_path,
                    outreach_queue_id, created_at, last_activity_at
                ) VALUES (?, ?, ?, ?, 'inbound', ?, ?, ?, ?, ?, ?)
                """,
                (
                    brand or domain or "Inbound Lead",
                    domain,
                    email,
                    region,
                    perf,
                    issues_json,
                    proposal_path,
                    outreach_id,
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
            (lead_id, f"Inbound Trap lead from free-audit form ({store_url})", now),
        )
        conn.commit()
        return lead_id


def receive_lead(brand_name: str, email: str, store_url: str, region: str = "") -> int:
    """Save inbound lead and return id. Does not start processing."""
    init_db()
    brand_name = (brand_name or "").strip() or "Unknown"
    email = (email or "").strip()
    store_url = (store_url or "").strip()
    if not store_url:
        raise ValueError("store_url is required")
    if not store_url.startswith("http"):
        store_url = "https://" + store_url
    region = (region or "").strip() or detect_region(store_url, email)

    with _conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO inbound_leads (
                brand_name, email, store_url, region, status, received_at, last_step
            ) VALUES (?, ?, ?, ?, 'received', ?, 'received')
            """,
            (brand_name, email, store_url, region, _now()),
        )
        lead_id = int(cur.lastrowid)
        conn.commit()
    log(f"[INFO] Inbound lead #{lead_id} received: {brand_name} <{email}> {store_url}")
    return lead_id


def process_lead(lead_id: int, *, from_step: Optional[str] = None) -> dict:
    """
    Full pipeline: audit → proposal → outreach → CRM.
    from_step can force resume point for retries.
    """
    init_db()
    with _conn() as conn:
        row = conn.execute(
            "SELECT * FROM inbound_leads WHERE id = ?", (lead_id,)
        ).fetchone()
    if not row:
        return {"ok": False, "error": f"Lead {lead_id} not found"}

    brand = row["brand_name"]
    email = row["email"] or ""
    store_url = row["store_url"]
    region = row["region"] or detect_region(store_url, email)
    audit_pdf = row["audit_pdf_path"] or ""
    proposal_pdf = row["proposal_pdf_path"] or ""
    audit_data: dict = {}
    try:
        if row["audit_result_json"]:
            audit_data = json.loads(row["audit_result_json"])
    except Exception:
        audit_data = {}

    try:
        # ── Audit (skip if we already have audit data)
        if not audit_data:
            _set_status(lead_id, "auditing")
            log(f"[INFO] Lead #{lead_id}: status → auditing")
            AUDIT_OUTPUT.mkdir(parents=True, exist_ok=True)
            log(f"[INFO] Lead #{lead_id}: starting audit on {store_url}")
            try:
                audit_data = _run_cli_json(
                    "auditor_cli.py",
                    {
                        "url": store_url,
                        "mode": "batch",
                        "outputFolder": str(AUDIT_OUTPUT),
                    },
                    timeout=120,
                )
                audit_pdf = (audit_data.get("pdf_path") or audit_pdf or "").strip()
                if not audit_data or not isinstance(audit_data, dict):
                    raise RuntimeError("Audit returned no results")
                if not audit_pdf or not os.path.isfile(audit_pdf):
                    raise RuntimeError(
                        "Audit returned empty or missing PDF path"
                        + (f": {audit_pdf}" if audit_pdf else "")
                    )
            except Exception as audit_err:
                err = str(audit_err)
                log(f"[ERROR] Lead #{lead_id} audit failed: {err}")
                _set_status(lead_id, "failed", error=f"Audit failed: {err}", append_error=True)
                return {
                    "ok": False,
                    "id": lead_id,
                    "status": "failed",
                    "error": err,
                    "step": "audit",
                }
            _set_status(
                lead_id,
                "audit_done",
                audit_pdf_path=audit_pdf,
                audit_result_json=json.dumps(audit_data, ensure_ascii=False),
                region=region,
            )
            log(f"[INFO] Lead #{lead_id}: audit complete → {audit_pdf}")
        elif (row["status"] or "") in ("received", "auditing", "failed"):
            _set_status(
                lead_id,
                "audit_done",
                audit_pdf_path=audit_pdf,
                audit_result_json=json.dumps(audit_data, ensure_ascii=False),
            )
            log(f"[INFO] Lead #{lead_id}: status → audit_done (resumed)")

        # ── Proposal
        if not proposal_pdf:
            PROPOSAL_OUTPUT.mkdir(parents=True, exist_ok=True)
            log(f"[INFO] Lead #{lead_id}: generating proposal")
            proposal = _run_cli_json(
                "proposal_cli.py",
                {
                    "lead": {
                        "name": brand,
                        "website": store_url,
                        "email": email,
                    },
                    "audit": audit_data,
                    "location": region,
                    "outputFolder": str(PROPOSAL_OUTPUT),
                },
                timeout=300,
            )
            proposal_pdf = proposal.get("pdfPath") or proposal.get("pdf_path") or ""
            if proposal.get("region"):
                region = proposal["region"]
            if not proposal_pdf:
                raise RuntimeError("Proposal CLI returned no PDF path")
            _set_status(
                lead_id,
                "proposal_done",
                proposal_pdf_path=proposal_pdf,
                region=region,
            )
            log(f"[INFO] Lead #{lead_id}: proposal complete → {proposal_pdf}")

        # ── Outreach + CRM (idempotent if already queued)
        current = None
        with _conn() as conn:
            current = conn.execute(
                "SELECT status, crm_lead_id FROM inbound_leads WHERE id = ?",
                (lead_id,),
            ).fetchone()
        if not current or current["status"] != "outreach_queued":
            log(f"[INFO] Lead #{lead_id}: queuing outreach")
            issues = _issue_titles(audit_data)
            outreach_id = None
            if email and "@" in email:
                try:
                    outreach_id = _add_to_outreach(
                        brand, email, proposal_pdf, issues, region
                    )
                except Exception as e:
                    log(f"[WARNING] Outreach queue failed (continuing to CRM): {e}")
            else:
                log("[WARNING] No valid email — skipping outreach queue")

            crm_id = _upsert_crm_inbound(
                brand,
                email,
                store_url,
                region,
                audit_data,
                proposal_pdf,
                outreach_id,
            )
            _set_status(
                lead_id,
                "outreach_queued",
                crm_lead_id=crm_id,
                processed_at=_now(),
                region=region,
                proposal_pdf_path=proposal_pdf,
                audit_pdf_path=audit_pdf,
            )
            log(f"[INFO] Lead #{lead_id}: outreach queued (crm_lead_id={crm_id})")

        log(f"[INFO] Lead #{lead_id}: pipeline complete → outreach_queued")
        return {"ok": True, "id": lead_id, "status": "outreach_queued"}
    except Exception as e:
        err = str(e)
        log(f"[ERROR] Lead #{lead_id} pipeline failed: {err}")
        log(traceback.format_exc())
        _set_status(lead_id, "failed", error=err, append_error=True)
        return {"ok": False, "id": lead_id, "status": "failed", "error": err}


def process_lead_async(lead_id: int) -> None:
    t = threading.Thread(target=process_lead, args=(lead_id,), daemon=True)
    t.start()


def get_all_inbound(filter_status: Optional[str] = None) -> list:
    init_db()
    sql = "SELECT * FROM inbound_leads WHERE 1=1"
    params: list[Any] = []
    if filter_status:
        sql += " AND lower(status) = ?"
        params.append(filter_status.lower().strip())
    sql += " ORDER BY datetime(received_at) DESC, id DESC"
    with _conn() as conn:
        return [_row_to_dict(r) for r in conn.execute(sql, params).fetchall()]


def get_inbound_detail(lead_id: int) -> Optional[dict]:
    init_db()
    with _conn() as conn:
        row = conn.execute(
            "SELECT * FROM inbound_leads WHERE id = ?", (lead_id,)
        ).fetchone()
        return _row_to_dict(row)


def get_inbound_stats() -> dict:
    init_db()
    with _conn() as conn:
        total = conn.execute("SELECT COUNT(*) AS c FROM inbound_leads").fetchone()["c"]
        processing = conn.execute(
            """
            SELECT COUNT(*) AS c FROM inbound_leads
            WHERE status IN ('received', 'auditing', 'audit_done', 'proposal_done')
            """
        ).fetchone()["c"]
        completed = conn.execute(
            "SELECT COUNT(*) AS c FROM inbound_leads WHERE status = 'outreach_queued'"
        ).fetchone()["c"]
        failed = conn.execute(
            "SELECT COUNT(*) AS c FROM inbound_leads WHERE status = 'failed'"
        ).fetchone()["c"]
        converted = 0
        try:
            converted = conn.execute(
                """
                SELECT COUNT(*) AS c FROM leads
                WHERE status = 'won'
                  AND id IN (
                    SELECT crm_lead_id FROM inbound_leads
                    WHERE crm_lead_id IS NOT NULL
                  )
                """
            ).fetchone()["c"]
        except Exception:
            converted = 0
    return {
        "total_received": int(total),
        "processing": int(processing),
        "completed": int(completed),
        "failed": int(failed),
        "converted": int(converted),
    }


def retry_failed(lead_id: int, *, async_mode: bool = True) -> dict:
    """Reset status artifacts and re-run pipeline. Default: background thread (IPC-safe)."""
    init_db()
    with _conn() as conn:
        row = conn.execute(
            "SELECT status FROM inbound_leads WHERE id = ?", (lead_id,)
        ).fetchone()
    if not row:
        return {"ok": False, "error": "Lead not found"}
    with _conn() as conn:
        conn.execute(
            "UPDATE inbound_leads SET status = 'received' WHERE id = ? AND status = 'failed'",
            (lead_id,),
        )
        row2 = conn.execute(
            "SELECT * FROM inbound_leads WHERE id = ?", (lead_id,)
        ).fetchone()
        if row2 and row2["proposal_pdf_path"]:
            conn.execute(
                "UPDATE inbound_leads SET status = 'proposal_done' WHERE id = ?",
                (lead_id,),
            )
        elif row2 and (row2["audit_pdf_path"] or row2["audit_result_json"]):
            conn.execute(
                "UPDATE inbound_leads SET status = 'audit_done' WHERE id = ?",
                (lead_id,),
            )
        conn.commit()
    if async_mode:
        process_lead_async(lead_id)
        log(f"[INFO] Lead #{lead_id}: retry queued in background")
        return {"ok": True, "id": lead_id, "queued": True, "status": "retrying"}
    return process_lead(lead_id)


def start_webhook_server() -> None:
    """Flask webhook — POST /inbound, GET /health."""
    init_db()
    try:
        from flask import Flask, jsonify, request
        from flask_cors import CORS
    except ImportError:
        log("[ERROR] flask / flask-cors not installed. Run: pip install flask flask-cors")
        sys.exit(1)

    app = Flask(__name__)
    CORS(app)

    @app.get("/health")
    def health():
        return jsonify({"status": "ok", "service": "sentivo-inbound", "port": WEBHOOK_PORT})

    @app.post("/inbound")
    def inbound():
        try:
            data = request.get_json(force=True, silent=True) or {}
            brand = str(data.get("brand_name") or data.get("brand") or "").strip()
            email = str(data.get("email") or "").strip()
            store_url = str(
                data.get("store_url") or data.get("url") or data.get("website") or ""
            ).strip()
            if not store_url:
                return jsonify({"ok": False, "error": "store_url required"}), 400
            lead_id = receive_lead(brand, email, store_url)
            process_lead_async(lead_id)
            return jsonify({"ok": True, "id": lead_id, "status": "received"}), 202
        except Exception as e:
            log(f"[ERROR] /inbound failed: {e}")
            return jsonify({"ok": False, "error": str(e)}), 500

    log(f"[INFO] Inbound webhook starting on http://{WEBHOOK_HOST}:{WEBHOOK_PORT}/inbound")
    try:
        app.run(host=WEBHOOK_HOST, port=WEBHOOK_PORT, threaded=True, use_reloader=False)
    except OSError as e:
        log(f"[ERROR] Port {WEBHOOK_PORT} unavailable: {e}")
        log("[ERROR] Stop the other process using 5678, or restart the app.")
        sys.exit(1)


def main() -> None:
    parser = argparse.ArgumentParser(description="Sentivo Inbound Trap")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("start", help="Start Flask webhook on :5678")
    sub.add_parser("stats", help="Print inbound stats")

    p_list = sub.add_parser("list", help="List inbound leads")
    p_list.add_argument("--status", default="")

    p_retry = sub.add_parser("retry", help="Retry a failed lead")
    p_retry.add_argument("--id", type=int, required=True)

    p_detail = sub.add_parser("detail", help="Inbound lead detail")
    p_detail.add_argument("--id", type=int, required=True)

    p_test = sub.add_parser("test", help="Simulate form submission")
    p_test.add_argument("--url", required=True)
    p_test.add_argument("--email", default="")
    p_test.add_argument("--brand", default="")
    p_test.add_argument("--sync", action="store_true", help="Run pipeline in foreground")

    args = parser.parse_args()
    init_db()

    try:
        if args.cmd == "start":
            start_webhook_server()
        elif args.cmd == "list":
            leads = get_all_inbound(filter_status=args.status or None)
            log(f"[INFO] Inbound leads: {len(leads)}")
            for lead in leads:
                log(
                    f"  #{lead['id']} {lead['brand_name']} <{lead.get('email') or '—'}> "
                    f"[{lead['status']}] {lead.get('store_url')}"
                )
            _emit_result({"ok": True, "action": "list", "leads": leads})
        elif args.cmd == "stats":
            stats = get_inbound_stats()
            log(
                f"[INFO] Stats — total={stats['total_received']} "
                f"processing={stats['processing']} completed={stats['completed']} "
                f"failed={stats['failed']} converted={stats['converted']}"
            )
            _emit_result({"ok": True, "action": "stats", "stats": stats})
        elif args.cmd == "retry":
            result = retry_failed(args.id)
            _emit_result({"ok": result.get("ok", False), "action": "retry", **result})
            if not result.get("ok"):
                sys.exit(1)
        elif args.cmd == "detail":
            detail = get_inbound_detail(args.id)
            if not detail:
                _emit_result({"ok": False, "action": "detail", "error": "Not found"})
                sys.exit(1)
            _emit_result({"ok": True, "action": "detail", "lead": detail})
        elif args.cmd == "test":
            lead_id = receive_lead(args.brand, args.email, args.url)
            if args.sync:
                result = process_lead(lead_id)
                _emit_result(
                    {
                        "ok": result.get("ok", False),
                        "action": "test",
                        "id": lead_id,
                        **result,
                    }
                )
                if not result.get("ok"):
                    sys.exit(1)
            else:
                process_lead_async(lead_id)
                _emit_result(
                    {
                        "ok": True,
                        "action": "test",
                        "id": lead_id,
                        "status": "received",
                        "queued": True,
                    }
                )
    except Exception as e:
        log(f"[ERROR] {e}")
        log(traceback.format_exc())
        _emit_result({"ok": False, "error": str(e)})
        sys.exit(1)


if __name__ == "__main__":
    main()
