"""
Sentivo Lead Engine — Master Scheduler

Single APScheduler process for all background jobs.
Started by Electron on app launch: python scheduler.py start

Jobs:
  - outreach process_queue     every 60 minutes
  - CRM sync_from_pipeline     every 15 minutes
  - retention due check        every 24 hours
  - inbound stale sync         every 10 minutes
"""
from __future__ import annotations

import argparse
import sys
import traceback
from datetime import datetime
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

CLI_DIR = Path(__file__).resolve().parent
LEAD_ENGINE_DIR = CLI_DIR / "lead_engine"
SENTIVO_PKG = CLI_DIR.parent  # sentivo_extractor/
PROJECT_ROOT = SENTIVO_PKG.parent  # repo root

if str(LEAD_ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(LEAD_ENGINE_DIR))
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

try:
    from sentivo_extractor.config import log_path as _cfg_log, ensure_master_structure
    ensure_master_structure()
    LOG_PATH = Path(_cfg_log("scheduler_log.txt"))
except Exception:
    LOG_PATH = SENTIVO_PKG / "data" / "scheduler_log.txt"


def log(msg: str) -> None:
    line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(msg, flush=True)
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def _safe_job(name: str, fn) -> None:
    try:
        log(f"[INFO] Job start: {name}")
        fn()
        log(f"[INFO] Job done: {name}")
    except Exception as e:
        log(f"[ERROR] Job {name} failed: {e}")
        log(traceback.format_exc())


def job_outreach() -> None:
    import outreach_cli

    outreach_cli.init_db()
    outreach_cli.process_queue()


def job_crm_sync() -> None:
    import crm_cli

    crm_cli.init_db()
    crm_cli.sync_from_pipeline()


def job_retention() -> None:
    import retention_cli

    retention_cli.init_db()
    retention_cli.import_won_clients()
    retention_cli.check_due_and_log()


def job_inbound_sync() -> None:
    """Re-queue inbound leads stuck in 'received' (webhook thread may have died)."""
    import inbound_cli

    inbound_cli.init_db()
    leads = inbound_cli.get_all_inbound(filter_status="received")
    if not leads:
        log("[INFO] Inbound sync — no stuck 'received' leads")
        return
    for lead in leads:
        lid = lead.get("id")
        if not lid:
            continue
        log(f"[INFO] Inbound sync — re-queueing lead #{lid}")
        inbound_cli.process_lead_async(int(lid))


def start() -> None:
    try:
        from apscheduler.schedulers.blocking import BlockingScheduler
    except ImportError:
        log("[ERROR] apscheduler not installed. Run: pip install apscheduler")
        sys.exit(1)

    log("[INFO] Master scheduler starting")
    log("[INFO] Jobs: outreach=60m, crm=15m, retention=24h, inbound=10m")

    # Run once at startup (staggered lightly via order)
    _safe_job("crm_sync", job_crm_sync)
    _safe_job("outreach", job_outreach)
    _safe_job("retention", job_retention)
    _safe_job("inbound_sync", job_inbound_sync)

    scheduler = BlockingScheduler()
    scheduler.add_job(
        lambda: _safe_job("outreach", job_outreach),
        "interval",
        minutes=60,
        id="outreach",
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        lambda: _safe_job("crm_sync", job_crm_sync),
        "interval",
        minutes=15,
        id="crm_sync",
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        lambda: _safe_job("retention", job_retention),
        "interval",
        hours=24,
        id="retention",
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        lambda: _safe_job("inbound_sync", job_inbound_sync),
        "interval",
        minutes=10,
        id="inbound_sync",
        max_instances=1,
        coalesce=True,
    )

    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        log("[INFO] Master scheduler stopped")


def main() -> None:
    parser = argparse.ArgumentParser(description="Sentivo Master Scheduler")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("start", help="Start the master APScheduler")
    args = parser.parse_args()
    if args.cmd == "start":
        start()


if __name__ == "__main__":
    main()
