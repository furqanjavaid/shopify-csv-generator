"""Sentivo Letterhead Generator"""
from __future__ import annotations

import json
import os
import sys
from datetime import date

sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def log(msg: str) -> None:
    print(msg, flush=True)


def _draw_page(c, pw, ph, LOGO_PATH, DARK, RED, LGRAY, SLATE, GRAY, white, black, watermark=True):
    from reportlab.lib.colors import HexColor

    # Header bg
    c.setFillColor(DARK)
    c.rect(0, ph - 90, pw, 90, fill=1, stroke=0)
    # Top red bar
    c.setFillColor(RED)
    c.rect(0, ph - 3, pw, 3, fill=1, stroke=0)
    # Logo
    try:
        if os.path.exists(LOGO_PATH):
            c.drawImage(
                LOGO_PATH,
                30,
                ph - 75,
                width=130,
                height=42,
                mask="auto",
                preserveAspectRatio=True,
            )
    except Exception:
        pass
    # Divider
    c.setStrokeColor(HexColor("#334155"))
    c.setLineWidth(0.8)
    c.line(pw * 0.55, ph - 75, pw * 0.55, ph - 18)
    # Company details
    c.setFillColor(white)
    c.setFont("Helvetica-Bold", 9)
    c.drawString(pw * 0.57, ph - 30, "Sentivo Limited")
    c.setFillColor(LGRAY)
    c.setFont("Helvetica", 8)
    c.drawString(pw * 0.57, ph - 43, "sentivo.co.uk")
    c.drawString(pw * 0.57, ph - 55, "info@sentivo.co.uk")
    c.drawString(pw * 0.57, ph - 67, "Registered in England & Wales")
    # Double line
    c.setStrokeColor(DARK)
    c.setLineWidth(3)
    c.line(0, ph - 93, pw, ph - 93)
    c.setStrokeColor(RED)
    c.setLineWidth(1.5)
    c.line(0, ph - 96, pw, ph - 96)
    # Watermark
    if watermark:
        c.saveState()
        c.setFillColor(DARK)
        try:
            c.setFillAlpha(0.06)
        except Exception:
            pass
        try:
            if os.path.exists(LOGO_PATH):
                c.drawImage(
                    LOGO_PATH,
                    pw * 0.12,
                    ph * 0.32,
                    width=pw * 0.76,
                    height=ph * 0.22,
                    mask="auto",
                    preserveAspectRatio=True,
                )
        except Exception:
            pass
        c.restoreState()
    # Footer
    c.setStrokeColor(RED)
    c.setLineWidth(1.5)
    c.line(0, 52, pw, 52)
    c.setStrokeColor(DARK)
    c.setLineWidth(3)
    c.line(0, 50, pw, 50)
    c.setFillColor(DARK)
    c.rect(0, 0, pw, 50, fill=1, stroke=0)
    c.setFillColor(white)
    c.setFont("Helvetica-Bold", 8)
    c.drawString(30, 32, "Sentivo Limited")
    c.setFillColor(LGRAY)
    c.setFont("Helvetica", 7.5)
    c.drawString(30, 20, "Registered in England & Wales  |  Company No. 17388623")
    c.drawRightString(pw - 30, 32, "sentivo.co.uk")
    c.drawRightString(pw - 30, 20, "info@sentivo.co.uk")
    c.setStrokeColor(HexColor("#334155"))
    c.setLineWidth(0.5)
    c.line(pw / 2, 15, pw / 2, 42)


def main() -> None:
    config = json.loads(sys.stdin.read() or "{}")
    content = str(config.get("content") or "").strip()
    output_folder = str(config.get("outputFolder") or "").strip() or os.path.join(
        os.path.expanduser("~"), "Desktop"
    )
    os.makedirs(output_folder, exist_ok=True)

    from reportlab.lib.colors import HexColor, black, white
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas as pdf_canvas

    LOGO_PATH = r"D:\Sentivo Tools\assets\sentivo-logo-transparent.png"
    DARK = HexColor("#0D1B2A")
    RED = HexColor("#8B1A2E")
    LGRAY = HexColor("#94A3B8")
    SLATE = HexColor("#475569")
    GRAY = HexColor("#6B7280")

    pw, ph = A4
    today_str = date.today().strftime("%d%m%Y")
    pdf_path = os.path.join(output_folder, f"sentivo_letterhead_{today_str}.pdf")

    c = pdf_canvas.Canvas(pdf_path, pagesize=A4)
    _draw_page(c, pw, ph, LOGO_PATH, DARK, RED, LGRAY, SLATE, GRAY, white, black, watermark=True)

    if content:
        c.setFillColor(black)
        c.setFont("Helvetica", 10)
        margin = 40
        y = ph - 115
        line_height = 15
        for line in content.split("\n"):
            if y < 80:
                break
            c.drawString(margin, y, line[:110])
            y -= line_height

    c.save()
    log(f"[INFO] Letterhead saved: {pdf_path}")
    print(f"<<<RESULT>>>{json.dumps({'pdfPath': pdf_path})}", flush=True)


if __name__ == "__main__":
    main()
