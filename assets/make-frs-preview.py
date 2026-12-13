#!/usr/bin/env python3
"""Render assets/frs-social-preview.png (1280x640) for GitHub social preview.

Draws the frs shield with redaction bars plus title text with
Pillow. Upload the PNG manually via repo Settings -> General ->
Social preview (GitHub has no API for it).
"""

import os

from PIL import Image, ImageDraw, ImageFont

W, H = 1280, 640
BG = (22, 32, 43)
CYAN = (56, 189, 248)
BAR = (232, 238, 244)
WHITE = (255, 255, 255)
MUTED = (184, 200, 214)
FAINT = (138, 156, 172)

FONT_CANDIDATES = [
    "/usr/share/fonts/google-noto/NotoSans-Bold.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
]


def font(size):
    for path in FONT_CANDIDATES:
        if os.path.isfile(path):
            return ImageFont.truetype(path, size)
    raise SystemExit("no bold sans font found (looked for NotoSans/DejaVuSans Bold)")


def fit_font(draw, text, start_size, max_width):
    size = start_size
    while size > 10 and draw.textlength(text, font=font(size)) > max_width:
        size -= 2
    return font(size)


def main():
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)

    # Shield with redaction bars, left side (scaled from assets/frs.svg).
    cx, cy, s = 320, 320, 2.2

    def pt(x, y):
        return (cx + (x - 128) * s, cy + (y - 128) * s)

    shield = [pt(128, 34), pt(198, 60), pt(198, 126), pt(168, 206),
              pt(128, 224), pt(88, 206), pt(58, 126), pt(58, 60)]
    d.polygon(shield, outline=CYAN, width=12)
    for x, y, w, color in (
        (90, 98, 76, BAR),
        (90, 126, 52, BAR),
        (90, 154, 34, BAR),
        (124, 154, 32, CYAN),
    ):
        x0, y0 = pt(x, y)
        d.rounded_rectangle([x0, y0, x0 + w * s, y0 + 13 * s], radius=14, fill=color)

    # Title block, right side.
    x = 620
    width = W - x - 48
    d.text((x, 215), "frs", font=fit_font(d, "frs", 170, width), fill=WHITE, anchor="lm")
    d.text((x, 330), "Free-Redacted Stack",
           font=fit_font(d, "Free-Redacted Stack", 54, width), fill=MUTED, anchor="lm")
    d.text((x, 415), "one endpoint · free models · failover",
           font=fit_font(d, "one endpoint · free models · failover", 36, width), fill=FAINT, anchor="lm")
    d.text((x, 465), "your machine facts kept home",
           font=fit_font(d, "your machine facts kept home", 36, width), fill=FAINT, anchor="lm")

    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "frs-social-preview.png")
    img.save(out, optimize=True)
    print("wrote", out, img.size)


if __name__ == "__main__":
    main()
