"""Apply Sentivo stamp overlay to a PDF or image."""
from __future__ import annotations

import json
import os
import sys
from datetime import date
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from sentivo_extractor.cli.documents.stamp_draw import draw_sentivo_stamp


def log(msg: str) -> None:
    print(msg, flush=True)


SIZE_MAP = {
    "small": 36,
    "medium": 52,
    "large": 72,
}


def _position_xy(position: str, page_w: float, page_h: float, radius: float):
    pad = 36
    pos = (position or "bottom-right").lower()
    if pos == "bottom-left":
        return pad + radius, pad + radius
    if pos == "bottom-center":
        return page_w / 2, pad + radius
    if pos == "top-right":
        return page_w - pad - radius, page_h - pad - radius
    # bottom-right default
    return page_w - pad - radius, pad + radius


def _stamp_pdf(input_path: str, output_path: str, position: str, size: str, opacity: float) -> None:
    from io import BytesIO

    from pypdf import PdfReader, PdfWriter
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas as pdf_canvas

    reader = PdfReader(input_path)
    writer = PdfWriter()
    radius = SIZE_MAP.get(size, 52)

    for page in reader.pages:
        mediabox = page.mediabox
        pw = float(mediabox.width)
        ph = float(mediabox.height)
        buf = BytesIO()
        c = pdf_canvas.Canvas(buf, pagesize=(pw, ph))
        cx, cy = _position_xy(position, pw, ph, radius)
        draw_sentivo_stamp(c, cx, cy, radius, opacity=opacity)
        c.save()
        buf.seek(0)
        overlay = PdfReader(buf)
        page.merge_page(overlay.pages[0])
        writer.add_page(page)

    with open(output_path, "wb") as f:
        writer.write(f)


def _stamp_image(input_path: str, output_path: str, position: str, size: str, opacity: float) -> None:
    from io import BytesIO

    from PIL import Image
    from reportlab.pdfgen import canvas as pdf_canvas

    img = Image.open(input_path).convert("RGBA")
    iw, ih = img.size
    radius = SIZE_MAP.get(size, 52)
    # Scale stamp relative to image width
    stamp_r = max(24, int(iw * (radius / 595.0)))
    cx, cy_pdf = _position_xy(position, iw, ih, stamp_r)
    # reportlab y is bottom-up; PIL is top-down — draw stamp to temp PNG via reportlab then composite
    buf = BytesIO()
    # Use PDF page matching image pixel size in points (1:1 approximation)
    c = pdf_canvas.Canvas(buf, pagesize=(iw, ih))
    draw_sentivo_stamp(c, cx, cy_pdf, stamp_r, opacity=1.0)
    c.save()
    buf.seek(0)

    # Rasterize stamp via pypdf+pillow fallback: draw stamp PNG with Pillow directly
    stamp = Image.new("RGBA", (iw, ih), (0, 0, 0, 0))
    # Simple vector-like stamp using Pillow drawing
    from PIL import ImageDraw, ImageFont

    draw = ImageDraw.Draw(stamp)
    # Convert PDF coords (origin bottom-left) to PIL (origin top-left)
    cx_pil = cx
    cy_pil = ih - cy_pdf
    alpha = int(max(0.05, min(1.0, opacity)) * 255)
    red = (139, 26, 46, alpha)
    dark = (13, 27, 42, alpha)
    white = (255, 255, 255, int(alpha * 0.9))
    r = stamp_r
    bbox = [cx_pil - r, cy_pil - r, cx_pil + r, cy_pil + r]
    draw.ellipse(bbox, fill=white, outline=red, width=max(2, r // 16))
    inset = r * 0.12
    draw.ellipse(
        [cx_pil - r + inset, cy_pil - r + inset, cx_pil + r - inset, cy_pil + r - inset],
        outline=red,
        width=max(1, r // 22),
    )
    try:
        font_s = ImageFont.truetype("arialbd.ttf", max(14, r))
        font_sm = ImageFont.truetype("arial.ttf", max(8, r // 5))
    except Exception:
        font_s = ImageFont.load_default()
        font_sm = font_s
    draw.text((cx_pil, cy_pil), "S", fill=red, font=font_s, anchor="mm")
    draw.text((cx_pil, cy_pil - r * 0.55), "SENTIVO LIMITED", fill=dark, font=font_sm, anchor="mm")
    draw.text(
        (cx_pil, cy_pil + r * 0.55),
        "REGISTERED IN ENGLAND & WALES",
        fill=dark,
        font=font_sm,
        anchor="mm",
    )

    out = Image.alpha_composite(img, stamp)
    ext = os.path.splitext(output_path)[1].lower()
    if ext in (".jpg", ".jpeg"):
        out.convert("RGB").save(output_path, quality=92)
    else:
        out.save(output_path)


def main() -> None:
    config = json.loads(sys.stdin.read() or "{}")
    input_path = str(config.get("inputPath") or "").strip()
    if not input_path or not os.path.isfile(input_path):
        log(f"[ERROR] Input file not found: {input_path}")
        sys.exit(1)

    position = str(config.get("position") or "bottom-right")
    size = str(config.get("size") or "medium").lower()
    opacity = float(config.get("opacity") or 0.85)
    opacity = max(0.5, min(1.0, opacity))
    output_folder = str(config.get("outputFolder") or "").strip() or os.path.dirname(input_path)
    os.makedirs(output_folder, exist_ok=True)

    base = os.path.splitext(os.path.basename(input_path))[0]
    ext = os.path.splitext(input_path)[1].lower() or ".pdf"
    out_name = f"{base}_stamped_{date.today().strftime('%Y%m%d')}{ext}"
    output_path = os.path.join(output_folder, out_name)

    log(f"[INFO] Stamping: {input_path}")
    if ext == ".pdf":
        _stamp_pdf(input_path, output_path, position, size, opacity)
    elif ext in (".png", ".jpg", ".jpeg", ".webp"):
        # Always write stamped PNG/JPG
        if ext == ".webp":
            output_path = os.path.splitext(output_path)[0] + ".png"
        _stamp_image(input_path, output_path, position, size, opacity)
    else:
        log(f"[ERROR] Unsupported file type: {ext}")
        sys.exit(1)

    log(f"[INFO] Stamped file saved: {output_path}")
    print(f"<<<RESULT>>>{json.dumps({'pdfPath': output_path})}", flush=True)


if __name__ == "__main__":
    main()
