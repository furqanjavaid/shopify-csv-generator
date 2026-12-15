"""Persistent on-disk HTTP response cache for polite, resumable fetches."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any


class DiskHttpCache:
    """
    Cache GET bodies by URL under a directory.
    Stores meta JSON alongside body bytes for content-type / status.
    """

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _key(self, url: str) -> str:
        return hashlib.sha256(url.encode("utf-8")).hexdigest()

    def _paths(self, url: str) -> tuple[Path, Path]:
        key = self._key(url)
        return self.root / f"{key}.bin", self.root / f"{key}.meta.json"

    def get(self, url: str) -> tuple[bytes, dict[str, Any]] | None:
        body_path, meta_path = self._paths(url)
        if not body_path.is_file() or not meta_path.is_file():
            return None
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            body = body_path.read_bytes()
            return body, meta if isinstance(meta, dict) else {}
        except Exception:
            return None

    def put(
        self,
        url: str,
        body: bytes,
        *,
        status: int = 200,
        content_type: str = "",
        extra: dict[str, Any] | None = None,
    ) -> None:
        body_path, meta_path = self._paths(url)
        meta = {
            "url": url,
            "status": int(status),
            "content_type": content_type or "",
            "saved_at": time.time(),
            "size": len(body),
        }
        if extra:
            meta.update(extra)
        body_path.write_bytes(body)
        meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")

    def has(self, url: str) -> bool:
        body_path, meta_path = self._paths(url)
        return body_path.is_file() and meta_path.is_file()
