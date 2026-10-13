"""Sentivo Tools — desktop entry point.

Screens: HomeScreen, UploadScreen, ScraperScreen, MappingScreen,
SuccessScreen, AuditScreen, ConverterScreen, SettingsScreen.

Also supports Universal Product Extractor CLI when --input is passed:
  python main.py --input input/websites.csv --output output/ --use-playwright true
"""

from __future__ import annotations

import sys
import threading
from pathlib import Path


def _wants_extractor_cli(argv: list[str]) -> bool:
    """Route to sentivo_extractor / tool CLIs when subcommands are present."""
    if len(argv) > 1 and argv[1] in ("audit", "extract", "upload"):
        return True
    flags = {"--input", "--output", "--download-images", "--use-playwright"}
    return any(a == "--input" or a.startswith("--input=") for a in argv) or (
        len(argv) > 1 and any(a.split("=")[0] in flags for a in argv[1:])
    )


def _run_store_audit_url_cli(argv: list[str]) -> int:
    """Electron: python main.py audit --url <storeUrl> [--mode cro|full]."""
    import argparse
    import asyncio

    parser = argparse.ArgumentParser(description="Store auditor (URL mode)")
    parser.add_argument("--url", required=True, help="Storefront URL")
    parser.add_argument("--mode", default="cro", help="cro or full")
    args = parser.parse_args(argv)

    from app.core.audit_report import generate_report
    from app.core.store_auditor import run_audit

    def progress(msg: str) -> None:
        print(f"[INFO] {msg}")

    print(f"[INFO] Starting store audit for {args.url}")
    try:
        audit_data, output_dir = asyncio.run(
            run_audit(args.url, mode=str(args.mode or "cro"), progress=progress)
        )
        report_path = generate_report(audit_data, output_dir)
    except Exception as exc:  # noqa: BLE001
        print(f"[ERROR] Audit failed: {exc}")
        return 2

    findings = len(audit_data.get("findings") or [])
    print(f"[INFO] Findings: {findings}")
    print(f"[INFO] Output Path: {output_dir}")
    print(f"[INFO] Report: {report_path}")
    print("[INFO] progress=100%")
    print("[INFO] Audit complete.")
    return 0


def _run_upload_cli(argv: list[str]) -> int:
    """Electron: python main.py upload --input <file> [--mapping json] [--output path]."""
    import argparse
    import json
    from pathlib import Path as _Path

    parser = argparse.ArgumentParser(description="Spreadsheet → Shopify CSV")
    parser.add_argument("--input", required=True, help="CSV/XLSX path")
    parser.add_argument(
        "--mapping",
        default="",
        help="JSON list of {client_col, shopify_field} (optional; auto-map if empty)",
    )
    parser.add_argument(
        "--output",
        default="",
        help="Output CSV path (default: <input>_shopify.csv beside input)",
    )
    args = parser.parse_args(argv)

    from app.core.column_mapper import SKIP_LABEL, ColumnMapper
    from app.core.file_parser import FileParser
    from app.core.shopify_generator import ShopifyGenerator

    input_path = _Path(args.input)
    if not input_path.is_file():
        print(f"[ERROR] File not found: {input_path}")
        return 2

    print(f"[INFO] Parsing {input_path.name}…")
    print("[INFO] progress=10%")
    try:
        parsed = FileParser().parse(str(input_path))
    except Exception as exc:  # noqa: BLE001
        print(f"[ERROR] Parse failed: {exc}")
        return 2

    headers = list(parsed.get("headers") or [])
    print(f"[INFO] Columns: {len(headers)} · Rows: {parsed.get('row_count', 0)}")
    print("[INFO] progress=35%")

    mapping: list[dict] = []
    raw_map = (args.mapping or "").strip()
    if raw_map:
        try:
            mapping = json.loads(raw_map)
            if not isinstance(mapping, list):
                raise ValueError("mapping must be a JSON list")
        except Exception as exc:  # noqa: BLE001
            print(f"[ERROR] Invalid --mapping JSON: {exc}")
            return 2
    else:
        print("[INFO] Auto-mapping columns…")
        mapping = ColumnMapper().auto_map(headers)

    mapped_fields = {
        m.get("shopify_field")
        for m in mapping
        if m.get("shopify_field") and m.get("shopify_field") != SKIP_LABEL
    }
    if "Title" not in mapped_fields:
        print("[ERROR] Mapping must include Title. Adjust column mapping and retry.")
        return 2

    out = _Path(args.output) if str(args.output or "").strip() else None
    if out is None:
        out = input_path.with_name(f"{input_path.stem}_shopify.csv")
    out.parent.mkdir(parents=True, exist_ok=True)

    print(f"[INFO] Generating Shopify CSV → {out}")
    print("[INFO] progress=70%")
    try:
        result = ShopifyGenerator().generate(parsed, mapping, str(out))
    except Exception as exc:  # noqa: BLE001
        print(f"[ERROR] Generate failed: {exc}")
        return 2

    print(f"[INFO] Products: {result.get('product_count', result.get('products', '?'))}")
    print(f"[INFO] Output Path: {out.resolve()}")
    print("[INFO] progress=100%")
    print("[INFO] Upload conversion complete.")
    return 0


if __name__ == "__main__" and _wants_extractor_cli(sys.argv):
    command = sys.argv[1]
    rest = sys.argv[2:]
    if command == "upload":
        raise SystemExit(_run_upload_cli(rest))
    if command == "audit" and any(
        a == "--url" or a.startswith("--url=") for a in rest
    ):
        raise SystemExit(_run_store_audit_url_cli(rest))
    # sentivo_extractor/cli/ package shadows cli.py; load the module file directly.
    import importlib.util
    from pathlib import Path as _Path

    _cli_py = _Path(__file__).resolve().parent / "sentivo_extractor" / "cli.py"
    _spec = importlib.util.spec_from_file_location("sentivo_extractor_cli_mod", _cli_py)
    _cli_mod = importlib.util.module_from_spec(_spec)
    assert _spec.loader is not None
    _spec.loader.exec_module(_cli_mod)
    raise SystemExit(_cli_mod.run_cli(sys.argv[1:]))

import customtkinter as ctk

from app.ui import theme as T
from app.ui.audit_screen import AuditScreen  # noqa: F401
from app.ui.converter_screen import ConverterScreen  # noqa: F401
from app.ui.home_screen import HomeScreen
from app.utils.helpers import resource_path
from app.utils.updater import check_for_update, download_and_install, get_current_version

PROJECT_ROOT = Path(__file__).resolve().parent


def _apply_window_icon(app: ctk.CTk) -> None:
    """Set taskbar / window icon from assets."""
    icon_ico = Path(resource_path("assets/icon.ico"))
    icon_png = Path(resource_path("assets/sentivo icon.png"))
    try:
        if icon_ico.exists():
            app.iconbitmap(default=str(icon_ico))
            app.iconbitmap(str(icon_ico))
    except Exception:
        pass
    try:
        if icon_png.exists():
            from PIL import Image, ImageTk

            img = Image.open(icon_png)
            photo = ImageTk.PhotoImage(img)
            app.iconphoto(True, photo)
            app._icon_photo = photo  # prevent GC
    except Exception:
        pass


class App(ctk.CTk):
    """Main application window with screen navigation."""

    def __init__(self) -> None:
        super().__init__()

        self.title(f"Sentivo Tools  v{get_current_version()}")
        self.geometry("980x700")
        self.minsize(960, 640)
        self.resizable(True, True)
        self.configure(fg_color=T.get("BG_PRIMARY"))
        _apply_window_icon(self)

        self._center_window()
        self._update_banner = None

        self.container = ctk.CTkFrame(self, fg_color=T.get("BG_PRIMARY"), corner_radius=0)
        self.container.pack(fill="both", expand=True)

        from app.utils.job_status import JobStatusStore

        self.job_status = JobStatusStore()

        self.current_screen = None
        self.show_screen(HomeScreen)

    def _center_window(self) -> None:
        self.update_idletasks()
        width, height = 980, 700
        screen_w = self.winfo_screenwidth()
        screen_h = self.winfo_screenheight()
        x = (screen_w - width) // 2
        y = (screen_h - height) // 2
        self.geometry(f"{width}x{height}+{x}+{y}")

    def show_screen(self, screen_class, **kwargs) -> None:
        """Destroy the current screen and show a new one."""
        if self.current_screen is not None:
            self.current_screen.destroy()
            self.current_screen = None

        self.current_screen = screen_class(self.container, app=self, **kwargs)
        self.current_screen.pack(fill="both", expand=True)

    def show_update_banner(
        self, latest_version: str, download_url: str | None, release_notes: str
    ) -> None:
        """Show update banner at top of window with a clickable Update Now button."""
        if self._update_banner is not None:
            try:
                self._update_banner.destroy()
            except Exception:
                pass

        notes = (release_notes or "Bug fixes and improvements").replace("\n", " ")
        banner = ctk.CTkFrame(self, fg_color="#1a3a1a", height=48, corner_radius=0)
        # Pack above content so the banner (and its buttons) stay clickable.
        banner.pack(fill="x", side="top", before=self.container)
        banner.pack_propagate(False)
        self._update_banner = banner
        try:
            banner.lift()
        except Exception:
            pass

        # Put controls directly on the banner (avoid transparent nested frames
        # that can swallow clicks on some CustomTkinter / Windows setups).
        ctk.CTkLabel(
            banner,
            text=f"🔔 Update v{latest_version} available — {notes[:60]}",
            font=T.font(12),
            text_color="#90EE90",
        ).pack(side="left", padx=(16, 12), pady=10)

        has_installer = bool(download_url and str(download_url).lower().endswith(".exe"))
        btn_text = "Update Now" if has_installer else "Get Update"

        def _do_update() -> None:
            update_btn.configure(state="disabled")
            if has_installer:
                update_btn.configure(text="Downloading...")

                def _progress(pct: int) -> None:
                    self.after(
                        0,
                        lambda p=pct: update_btn.configure(
                            text=f"Downloading {p}%...", state="disabled"
                        ),
                    )

                threading.Thread(
                    target=lambda: download_and_install(
                        str(download_url), _progress
                    ),
                    daemon=True,
                ).start()
            else:
                # No .exe on the release yet — open the release page in browser.
                update_btn.configure(text="Opening…")
                threading.Thread(
                    target=lambda: download_and_install(
                        str(download_url or ""), None
                    ),
                    daemon=True,
                ).start()
                self.after(
                    1500,
                    lambda: update_btn.configure(text=btn_text, state="normal"),
                )

        update_btn = ctk.CTkButton(
            banner,
            text=btn_text,
            command=_do_update,
            fg_color="#2d5a2d",
            hover_color="#3a7a3a",
            text_color="white",
            height=30,
            width=110,
            font=T.font(12, "bold"),
            corner_radius=6,
        )
        update_btn.pack(side="left", padx=(0, 8), pady=9)

        ctk.CTkButton(
            banner,
            text="✕",
            command=lambda: (banner.destroy(), setattr(self, "_update_banner", None)),
            fg_color="transparent",
            hover_color="#2d5a2d",
            text_color="#90EE90",
            height=30,
            width=30,
            font=T.font(12),
            corner_radius=6,
        ).pack(side="right", padx=(0, 12), pady=9)


def main() -> None:
    # Mockups are light-only — force light and persist so inputs stay readable.
    try:
        from app.utils.config import set_theme

        set_theme("light")
    except Exception:
        pass
    T.apply_theme("light")
    ctk.set_appearance_mode("light")
    ctk.set_default_color_theme("blue")
    try:
        from app.ui.scroll_fix import install_scroll_fix

        install_scroll_fix()
    except Exception:
        pass
    app = App()
    try:
        T.apply_thin_scrollbars(app)
    except Exception:
        pass

    def _on_update_available(latest_version, download_url, release_notes):
        app.after(
            0,
            lambda: app.show_update_banner(
                latest_version, download_url, release_notes
            ),
        )

    check_for_update(_on_update_available)
    app.mainloop()


if __name__ == "__main__":
    main()
