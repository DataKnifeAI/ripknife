#!/usr/bin/env python3
"""Ripknife README hero: Disc → Cuehash → MakeMKV → Verify → Library."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).resolve().parents[1] / "docs/ripknife-hero.png"
W, H = 1600, 640
BG = (14, 14, 16)
LINE = (230, 230, 225)
GOLD = (232, 176, 72)
MUTED = (160, 160, 155)


def font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    name = "NotoSans-Medium.ttf" if bold else "NotoSans-Regular.ttf"
    return ImageFont.truetype(f"/usr/share/fonts/noto/{name}", size)


def box(draw: ImageDraw.ImageDraw, x: int, y: int, w: int, h: int, n: str, label: str) -> None:
    draw.rounded_rectangle((x, y, x + w, y + h), radius=18, outline=LINE, width=2)
    draw.ellipse((x + 18, y + 16, x + 46, y + 44), outline=GOLD, width=2)
    draw.text((x + 26, y + 18), n, font=font(16, True), fill=GOLD)
    draw.text((x + w / 2, y + h - 48), label, font=font(22, True), fill=LINE, anchor="mt")


def arrow(draw: ImageDraw.ImageDraw, x0: int, x1: int, y: int) -> None:
    draw.line((x0, y, x1 - 12, y), fill=GOLD, width=3)
    draw.polygon([(x1, y), (x1 - 14, y - 7), (x1 - 14, y + 7)], fill=GOLD)


def main() -> None:
    img = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)
    labels = ["Disc", "Cuehash", "MakeMKV", "Verify", "Library"]
    bw, bh = 220, 280
    gap = 40
    total = 5 * bw + 4 * gap
    x0 = (W - total) // 2
    y = (H - bh) // 2
    ay = y + bh // 2
    for i, lab in enumerate(labels):
        x = x0 + i * (bw + gap)
        box(draw, x, y, bw, bh, str(i + 1), lab)
        if i < 4:
            arrow(draw, x + bw, x + bw + gap, ay)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    img.save(OUT, "PNG", optimize=True)
    print(OUT)


if __name__ == "__main__":
    main()
