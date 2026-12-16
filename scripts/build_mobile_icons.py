#!/usr/bin/env python3
"""Build the Kore Mobile PWA icons from assets/branding/app.ico."""
from __future__ import annotations

from pathlib import Path
import shutil

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "assets" / "branding" / "app.ico"
OUT = ROOT / "assets" / "mobile"
BG = (8, 8, 8, 255)


def _render(source: Image.Image, size: int, scale: float) -> Image.Image:
    canvas = Image.new("RGBA", (size, size), BG)
    target = max(1, round(size * scale))
    icon = source.resize((target, target), Image.Resampling.LANCZOS)
    offset = ((size - target) // 2, (size - target) // 2)
    canvas.alpha_composite(icon, offset)
    return canvas.convert("RGB")


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    source = Image.open(SRC).convert("RGBA")
    # Use the largest frame available in the .ico.
    try:
        ico = Image.open(SRC)
        if hasattr(ico, "ico"):
            largest = max(ico.ico.sizes())
            ico.size = largest
            source = ico.convert("RGBA")
    except Exception:
        pass
    _render(source, 192, 1.0).save(OUT / "icon-192.png", format="PNG", optimize=True)
    _render(source, 512, 1.0).save(OUT / "icon-512.png", format="PNG", optimize=True)
    _render(source, 512, 0.78).save(OUT / "maskable-512.png", format="PNG", optimize=True)
    _render(source, 180, 0.9).save(OUT / "apple-touch-icon.png", format="PNG", optimize=True)
    shutil.copyfile(SRC, OUT / "favicon.ico")
    for path in sorted(OUT.iterdir()):
        if path.is_file():
            print(f"{path.relative_to(ROOT)} {path.stat().st_size} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
