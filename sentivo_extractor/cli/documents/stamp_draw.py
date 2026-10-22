"""Shared Sentivo circular stamp drawing for PDF canvas."""
from __future__ import annotations

import math


def draw_sentivo_stamp(c, cx: float, cy: float, radius: float, opacity: float = 1.0) -> None:
    """Draw circular seal: SENTIVO LIMITED / REGISTERED IN ENGLAND & WALES / S."""
    from reportlab.lib.colors import HexColor, white

    red = HexColor("#8B1A2E")
    dark = HexColor("#0D1B2A")

    c.saveState()
    try:
        c.setFillAlpha(max(0.05, min(1.0, float(opacity))))
        c.setStrokeAlpha(max(0.05, min(1.0, float(opacity))))
    except Exception:
        pass

    # Outer / inner rings
    c.setStrokeColor(red)
    c.setLineWidth(max(1.2, radius * 0.06))
    c.circle(cx, cy, radius, fill=0, stroke=1)
    c.setLineWidth(max(0.8, radius * 0.035))
    c.circle(cx, cy, radius * 0.88, fill=0, stroke=1)

    # Fill center lightly
    c.setFillColor(white)
    try:
        c.setFillAlpha(max(0.05, min(0.95, float(opacity) * 0.85)))
    except Exception:
        pass
    c.circle(cx, cy, radius * 0.82, fill=1, stroke=0)

    try:
        c.setFillAlpha(max(0.05, min(1.0, float(opacity))))
    except Exception:
        pass

    # Red dots around ring
    c.setFillColor(red)
    for i in range(24):
        ang = math.radians(i * (360 / 24))
        dx = cx + math.cos(ang) * radius * 0.94
        dy = cy + math.sin(ang) * radius * 0.94
        c.circle(dx, dy, max(0.8, radius * 0.035), fill=1, stroke=0)

    # Center S
    c.setFillColor(red)
    c.setFont("Helvetica-Bold", max(14, int(radius * 0.9)))
    c.drawCentredString(cx, cy - radius * 0.28, "S")

    # Arc text (approximated as chord labels)
    c.setFillColor(dark)
    c.setFont("Helvetica-Bold", max(5, int(radius * 0.18)))
    c.drawCentredString(cx, cy + radius * 0.52, "SENTIVO LIMITED")
    c.setFont("Helvetica", max(4, int(radius * 0.12)))
    c.drawCentredString(cx, cy - radius * 0.58, "REGISTERED IN ENGLAND & WALES")

    c.restoreState()
