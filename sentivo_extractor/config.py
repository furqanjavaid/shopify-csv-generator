"""
Sentivo Tools — central data-path config.

All runtime data lives under the master folder (default D:\\Sentivo Data).
Nothing is written to C: or into the app install tree as data.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime
from typing import Optional

# Project-root config.json (bootstrap — points at master_folder)
_PKG_DIR = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.path.dirname(_PKG_DIR)
CONFIG_PATH = os.path.join(_PROJECT_ROOT, "config.json")

DEFAULT_MASTER = r"D:\Sentivo Data"
DEFAULT_VERSION = "1.4.0"

_SUBFOLDERS = ("leads", "db", "logs", "exports", "uploads")


def _default_config() -> dict:
    return {"master_folder": DEFAULT_MASTER, "version": DEFAULT_VERSION}


def load_config() -> dict:
    """Load project config.json, creating it if missing."""
    if not os.path.isfile(CONFIG_PATH):
        cfg = _default_config()
        save_config(cfg)
        return cfg
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f) or {}
    except Exception:
        data = {}
    if not data.get("master_folder"):
        data["master_folder"] = DEFAULT_MASTER
    if not data.get("version"):
        data["version"] = DEFAULT_VERSION
    return data


def save_config(cfg: dict) -> None:
    os.makedirs(os.path.dirname(CONFIG_PATH) or ".", exist_ok=True)
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
    # Mirror into master folder for the documented layout
    try:
        master = str(cfg.get("master_folder") or DEFAULT_MASTER)
        os.makedirs(master, exist_ok=True)
        mirror = os.path.join(master, "config.json")
        with open(mirror, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
    except Exception:
        pass


def get_config_path() -> str:
    """Absolute path to project-root config.json."""
    return CONFIG_PATH


def get_master_folder() -> str:
    return str(load_config().get("master_folder") or DEFAULT_MASTER)


def set_master_folder(path: str) -> str:
    path = os.path.abspath(str(path or "").strip() or DEFAULT_MASTER)
    cfg = load_config()
    cfg["master_folder"] = path
    cfg["version"] = cfg.get("version") or DEFAULT_VERSION
    save_config(cfg)
    ensure_master_structure(path)
    return path


def get_path(*parts: str) -> str:
    return os.path.join(get_master_folder(), *[str(p) for p in parts])


def ensure_master_structure(master: Optional[str] = None) -> str:
    """Create master folder + leads/db/logs/exports/uploads. Returns master path."""
    master = os.path.abspath(master or get_master_folder())
    os.makedirs(master, exist_ok=True)
    for name in _SUBFOLDERS:
        os.makedirs(os.path.join(master, name), exist_ok=True)
    # Keep mirrored config in sync
    cfg = load_config()
    cfg["master_folder"] = master
    try:
        with open(os.path.join(master, "config.json"), "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
    except Exception:
        pass
    return master


def safe_domain(url_or_domain: str) -> str:
    raw = str(url_or_domain or "").strip().lower()
    if "://" in raw:
        try:
            from urllib.parse import urlparse

            host = urlparse(raw).netloc or raw
        except Exception:
            host = raw
    else:
        host = raw
    host = host.split("@")[-1].split(":")[0].strip().lstrip("www.")
    host = re.sub(r"[^\w.\-]+", "_", host) or "store"
    return host


def today_str() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def run_stamp() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def leads_folder(domain: str, date: Optional[str] = None) -> str:
    """Per-store lead folder: leads/{domain}_{date}/ (+ screenshots/)."""
    date = date or today_str()
    folder = get_path("leads", f"{safe_domain(domain)}_{date}")
    os.makedirs(folder, exist_ok=True)
    os.makedirs(os.path.join(folder, "screenshots"), exist_ok=True)
    return folder


def leads_run_folder(label: str = "run") -> str:
    """Batch finder run folder: leads/run_{stamp}_{label}/"""
    safe = re.sub(r"[^\w\-]+", "_", str(label or "run"))[:60] or "run"
    folder = get_path("leads", f"run_{run_stamp()}_{safe}")
    os.makedirs(folder, exist_ok=True)
    return folder


def db_path(name: str) -> str:
    ensure_master_structure()
    return get_path("db", name)


def log_path(name: str) -> str:
    ensure_master_structure()
    return get_path("logs", name)


def exports_folder() -> str:
    ensure_master_structure()
    path = get_path("exports")
    os.makedirs(path, exist_ok=True)
    return path


def uploads_folder() -> str:
    ensure_master_structure()
    path = get_path("uploads")
    os.makedirs(path, exist_ok=True)
    return path


def screenshots_folder(domain: str, date: Optional[str] = None) -> str:
    folder = os.path.join(leads_folder(domain, date), "screenshots")
    os.makedirs(folder, exist_ok=True)
    return folder


def migrate_old_data() -> dict:
    """
    Ensure master structure exists. Lead-engine DB/log migration removed.
    Returns a summary dict.
    """
    master = ensure_master_structure()
    return {"copied": [], "skipped": [], "master": master}


def bootstrap() -> dict:
    """
    First-launch helper: ensure config + folder tree + migrate legacy data.
    Returns {master_folder, created, migrated}.
    """
    created = not os.path.isdir(get_master_folder())
    # Also treat empty/missing subfolders as needing creation
    master = ensure_master_structure()
    if not os.path.isfile(CONFIG_PATH):
        save_config(_default_config())
        created = True
    migrated = migrate_old_data()
    return {
        "master_folder": master,
        "created": created,
        "migrated": migrated,
        "version": load_config().get("version", DEFAULT_VERSION),
    }
