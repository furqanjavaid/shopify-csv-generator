"""CLI entrypoints for Electron / headless tooling.

The extractor CLI entry (`main`) lives in the sibling module file
``sentivo_extractor/cli.py``. That file is shadowed by this package
directory, so we load it by path when ``main`` is requested.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any, Callable

__all__ = ["main"]


def __getattr__(name: str) -> Any:
    if name == "main":
        path = Path(__file__).resolve().parent.parent / "cli.py"
        spec = importlib.util.spec_from_file_location(
            "sentivo_extractor._extractor_cli_file", path
        )
        if spec is None or spec.loader is None:
            raise ImportError(f"Cannot load extractor CLI from {path}")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        main_fn: Callable[..., None] = mod.main
        return main_fn
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
