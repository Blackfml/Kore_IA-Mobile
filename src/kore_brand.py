"""Kore pixel-grid wordmark ("kore") and splash emblem for OpenCode Desktop."""
from __future__ import annotations

import re
from urllib.parse import quote

# Same 6-unit pixel grid as OpenCode's native start-screen wordmark
_GLYPHS = {
    "k": ("", "M0 0H6V18H12V12H18V6H24V18H18V24H24V36H18V30H12V24H6V36H0V0Z"),
    "o": ("M18 30H6V18H18V30Z", "M18 12H6V30H18V12ZM24 36H0V6H24V36Z"),
    "r": ("M18 18H6V12H18V18Z", "M0 6H24V18H18V12H6V36H0V6Z"),
    "e": ("M24 24V30H6V24H24Z", "M24 24H6V30H24V36H0V6H24V24ZM6 18H18V12H6V18Z"),
}


def _shift(path: str, dx: int) -> str:
    out, cmd = [], ""
    for tok in re.findall(r"[MHVZ]|-?\d+(?:\.\d+)?", path):
        if tok in "MHVZ":
            cmd = tok
            out.append(tok)
            continue
        n = float(tok)
        if cmd == "H" or (cmd == "M" and (not out or out[-1] == "M")):
            n += dx
        out.append(f"{n:g}")
        if cmd == "M" and out[-2] != "M":
            cmd = "_"
    s = ""
    for tok in out:
        s += tok if (tok in "MHVZ" or not s or s[-1] in "MHVZ") else " " + tok
    return s


def wordmark_css() -> str:
    base, strong, x = [], [], 0
    for ch, is_strong in (("k", True), ("o", False), ("r", False), ("e", False)):
        weak, main = _GLYPHS[ch]
        if weak:
            base.append(f'<path d="{_shift(weak, x)}" fill-opacity=".32"/>')
        (strong if is_strong else base).append(f'<path d="{_shift(main, x)}"/>')
        x += 30
    width = x - 6

    def svg_uri(paths: list[str]) -> str:
        svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} 42" fill="#000">{"".join(paths)}</svg>'
        return "data:image/svg+xml," + quote(svg, safe="/:=;,. ")

    box = "[data-component=new-session-wordmark] [data-slot=wordmark-box]"
    layer = "content:'';position:absolute;inset:0;pointer-events:none;opacity:.18;"
    m_base = f'url("{svg_uri(base)}") center/contain no-repeat'
    m_strong = f'url("{svg_uri(strong)}") center/contain no-repeat'
    return (
        f"{box}>*{{visibility:hidden!important;pointer-events:none!important}}"
        f"{box}::before{{{layer}-webkit-mask:{m_base};mask:{m_base};background:var(--icon-base,currentColor)}}"
        f"{box}::after{{{layer}opacity:.26;-webkit-mask:{m_strong};mask:{m_strong};background:color-mix(in srgb,#96a8ff 72%,var(--icon-strong-base,currentColor))}}"
    )
