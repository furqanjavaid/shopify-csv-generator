"""Sentivo Experience Letter Generator"""
from __future__ import annotations

import json
import os
import re
import sys
from datetime import date, datetime
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from sentivo_extractor.cli.documents.letterhead_cli import _draw_page
from sentivo_extractor.cli.documents.stamp_draw import draw_sentivo_stamp


def log(msg: str) -> None:
    print(msg, flush=True)


def _safe_name(name: str) -> str:
    return re.sub(r"[^\w\-]+", "_", (name or "client").strip())[:60] or "client"


def _format_date(raw: str) -> str:
    raw = (raw or "").strip()
    if not raw:
        return date.today().strftime("%d %B %Y")
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(raw, fmt).strftime("%d %B %Y")
        except ValueError:
            continue
    return raw


def main() -> None:
    config = json.loads(sys.stdin.read() or "{}")
    client_name = str(config.get("clientName") or "").strip()
    if not client_name:
        log("[ERROR] Client Full Name is required.")
        sys.exit(1)

    father_name = str(config.get("fatherName") or "").strip()
    cnic = str(config.get("cnic") or "").strip()
    position = str(config.get("position") or "Contractor").strip() or "Contractor"
    services = str(config.get("services") or "professional services").strip()
    duration = str(config.get("duration") or "").strip()
    letter_date = _format_date(str(config.get("date") or ""))
    include_stamp = bool(config.get("includeStamp", True))
    include_watermark = bool(config.get("includeWatermark", True))
    output_folder = str(config.get("outputFolder") or "").strip() or os.path.join(
        os.path.expanduser("~"), "Desktop"
    )
    os.makedirs(output_folder, exist_ok=True)

    from reportlab.lib.colors import HexColor, black, white
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas as pdf_canvas

    LOGO_PATH = r"D:\Sentivo Tools\assets\sentivo-logo-transparent.png"
    ICON_PATH = r"D:\Sentivo Tools\assets\sentivo icon.png"
    DARK = HexColor("#0D1B2A")
    RED = HexColor("#8B1A2E")
    LGRAY = HexColor("#94A3B8")
    SLATE = HexColor("#475569")
    GRAY = HexColor("#6B7280")

    pw, ph = A4
    slug = _safe_name(client_name)
    date_slug = date.today().strftime("%Y%m%d")
    pdf_path = os.path.join(output_folder, f"experience_letter_{slug}_{date_slug}.pdf")

    c = pdf_canvas.Canvas(pdf_path, pagesize=A4)
    # Letterhead without logo watermark (icon watermark optional below)
    _draw_page(
        c, pw, ph, LOGO_PATH, DARK, RED, LGRAY, SLATE, GRAY, white, black, watermark=False
    )

    # Icon watermark at ~12% opacity
    if include_watermark and os.path.exists(ICON_PATH):
        c.saveState()
        try:
            c.setFillAlpha(0.12)
        except Exception:
            pass
        try:
            c.drawImage(
                ICON_PATH,
                pw * 0.28,
                ph * 0.30,
                width=pw * 0.44,
                height=pw * 0.44,
                mask="auto",
                preserveAspectRatio=True,
            )
        except Exception:
            pass
        c.restoreState()

    margin = 48
    y = ph - 130
    c.setFillColor(black)
    c.setFont("Helvetica", 10)
    c.drawRightString(pw - margin, y, letter_date)
    y -= 28

    c.setFont("Helvetica-Bold", 13)
    c.drawCentredString(pw / 2, y, "TO WHOM IT MAY CONCERN")
    y -= 28

    c.setFont("Helvetica", 10.5)
    lines = []
    intro = f"This is to certify that {client_name}"
    if father_name:
        intro += f", son/daughter of {father_name},"
    if cnic:
        intro += f" holding CNIC {cnic},"
    intro += (
        f" has worked with Sentivo Limited in the capacity of {position}."
    )
    lines.append(intro)
    lines.append("")
    if services:
        lines.append(f"During their engagement they provided services including: {services}.")
        lines.append("")
    if duration:
        lines.append(f"Duration of engagement: {duration}.")
        lines.append("")
    lines.append(
        "Throughout this period they demonstrated professionalism, reliability, "
        "and a strong commitment to delivering high-quality work."
    )
    lines.append("")
    lines.append(
        "We wish them every success in their future endeavours. "
        "For verification, please contact Sentivo Limited at info@sentivo.co.uk."
    )

    def wrap(text: str, width: int = 92) -> list[str]:
        words = text.split()
        out, cur = [], ""
        for w in words:
            trial = (cur + " " + w).strip()
            if len(trial) <= width:
                cur = trial
            else:
                if cur:
                    out.append(cur)
                cur = w
        if cur:
            out.append(cur)
        return out or [""]

    for para in lines:
        if not para:
            y -= 10
            continue
        for part in wrap(para):
            if y < 160:
                break
            c.drawString(margin, y, part)
            y -= 15
        y -= 4

    y -= 10
    c.drawString(margin, y, "Yours sincerely,")
    y -= 36
    c.setFont("Helvetica-Bold", 11)
    c.drawString(margin, y, "Sentivo Limited")
    y -= 14
    c.setFont("Helvetica", 9)
    c.setFillColor(GRAY)
    c.drawString(margin, y, "Shopify Development & CRO Specialists")

    if include_stamp:
        draw_sentivo_stamp(c, pw - 110, 130, 48, opacity=0.95)

    c.save()
    log(f"[INFO] Experience letter saved: {pdf_path}")
    print(f"<<<RESULT>>>{json.dumps({'pdfPath': pdf_path})}", flush=True)


if __name__ == "__main__":
    main()
