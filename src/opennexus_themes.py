"""Local, reversible OpenCode Desktop palettes. Default leaves native styling untouched."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
from functools import lru_cache

from ouc_common import DEST_DIR
from opennexus_ascii_themes import ASCII_BY_ID, ASCII_THEMES

STATE_FILE = DEST_DIR / 'desktop_theme.json'
WALLPAPER_DIR = DEST_DIR / 'wallpaper'
WALLPAPER_EXTS = {
    '.png': 'image/png',
    '.jpg': 'image/jpeg',
    '.jpeg': 'image/jpeg',
    '.webp': 'image/webp',
    '.gif': 'image/gif',
    '.bmp': 'image/bmp',
}
MAX_WALLPAPER_BYTES = 25 * 1024 * 1024
DEFAULT_WALLPAPER = {
    'enabled': False,
    'file': '',
    'name': '',
    'opacity': 85,
    'blur': 0,
    'dim': 35,
    'fit': 'cover',
    'rev': '',
}
WALLPAPER_FITS = ('cover', 'contain', 'center')
PRISM_MASCOTS = ('clawd', 'cat', 'dragon', 'whale', 'cowboy', 'shades', 'wizard', 'bloub')
PRISM_POSITIONS = ('right', 'left', 'center')
DEFAULT_PRISM = {
    'mascot_enabled': True,
    'mascot_primary': 'clawd',
    'mascot_secondary': 'cat',
    'mascot_scale': 1.0,
    'mascot_position': 'right',
    'mascot_glow': True,
    'prism_rim': True,
    'hud_bar': True,
    'home_widget': True,
}
LOCK = threading.RLock()

DEFAULT_ASCII_OPTS = {'glyphs': 'ascii', 'scale': 'normal', 'intensity': 88, 'paused': False}
ASCII_GLYPHS = ('ascii', 'braille', 'blocks', 'katakana')
ASCII_SCALES = ('fine', 'normal', 'chunky')


def _clean_ascii_opts(raw) -> dict:
    d = dict(DEFAULT_ASCII_OPTS)
    if not isinstance(raw, dict):
        return d
    if raw.get('glyphs') in ASCII_GLYPHS:
        d['glyphs'] = raw['glyphs']
    if raw.get('scale') in ASCII_SCALES:
        d['scale'] = raw['scale']
    try:
        iv = int(raw.get('intensity', d['intensity']))
        d['intensity'] = max(20, min(100, iv))
    except (TypeError, ValueError):
        pass
    d['paused'] = bool(raw.get('paused', False))
    return d


def _clean_wallpaper(raw) -> dict:
    d = dict(DEFAULT_WALLPAPER)
    if not isinstance(raw, dict):
        return d
    fname = raw.get('file')
    if isinstance(fname, str) and fname and '/' not in fname and '\\' not in fname and '..' not in fname:
        p = WALLPAPER_DIR / fname
        if p.suffix.lower() in WALLPAPER_EXTS and p.is_file():
            d['file'] = fname
    name = raw.get('name')
    if isinstance(name, str):
        d['name'] = name[:140]
    rev = raw.get('rev')
    if isinstance(rev, str) and re.fullmatch(r'[0-9a-fA-F]{4,32}', rev):
        d['rev'] = rev
    if raw.get('fit') in WALLPAPER_FITS:
        d['fit'] = raw['fit']
    for k, lo, hi in (('opacity', 10, 100), ('blur', 0, 24), ('dim', 0, 85)):
        try:
            d[k] = max(lo, min(hi, int(raw.get(k, d[k]))))
        except (TypeError, ValueError):
            pass
    d['enabled'] = bool(raw.get('enabled', False)) and bool(d['file'])
    return d


def _clean_prism(raw) -> dict:
    d = dict(DEFAULT_PRISM)
    if not isinstance(raw, dict):
        return d
    for bk in ('mascot_enabled', 'mascot_glow', 'prism_rim', 'hud_bar', 'home_widget'):
        if bk in raw:
            d[bk] = bool(raw[bk])
    if raw.get('mascot_primary') in PRISM_MASCOTS:
        d['mascot_primary'] = raw['mascot_primary']
    sec = raw.get('mascot_secondary')
    if sec == 'none' or sec in PRISM_MASCOTS:
        d['mascot_secondary'] = sec
    if raw.get('mascot_position') in PRISM_POSITIONS:
        d['mascot_position'] = raw['mascot_position']
    try:
        sc = float(raw.get('mascot_scale', d['mascot_scale']))
        d['mascot_scale'] = round(max(0.7, min(1.5, sc)), 2)
    except (TypeError, ValueError):
        pass
    return d


def wallpaper_bytes() -> tuple[bytes, str] | None:
    wp = _read_state()['wallpaper']
    fname = wp.get('file') or ''
    if not fname:
        return None
    p = WALLPAPER_DIR / fname
    ctype = WALLPAPER_EXTS.get(p.suffix.lower())
    if not ctype or not p.is_file():
        return None
    try:
        data = p.read_bytes()
        if not data or len(data) > MAX_WALLPAPER_BYTES:
            return None
        return data, ctype
    except OSError:
        return None


_WP_PREVIEW_CACHE: tuple[str, str] = ('', '')


def wallpaper_preview_data_url() -> str:
    global _WP_PREVIEW_CACHE
    wp = _read_state()['wallpaper']
    cache_key = f"{wp.get('file','')}:{wp.get('rev','')}"
    if not wp.get('file'):
        _WP_PREVIEW_CACHE = ('', '')
        return ''
    if _WP_PREVIEW_CACHE[0] == cache_key and _WP_PREVIEW_CACHE[1]:
        return _WP_PREVIEW_CACHE[1]
    got = wallpaper_bytes()
    if not got:
        _WP_PREVIEW_CACHE = ('', '')
        return ''
    data, ctype = got
    if ctype == 'image/gif' or len(data) <= 1_200_000:
        out = f'data:{ctype};base64,' + base64.b64encode(data).decode('ascii')
    else:
        try:
            from PIL import Image
            with Image.open(io.BytesIO(data)) as im:
                im.thumbnail((960, 540))
                if im.mode not in ('RGB', 'L'):
                    im = im.convert('RGB')
                buf = io.BytesIO()
                im.save(buf, format='JPEG', quality=82)
                out = 'data:image/jpeg;base64,' + base64.b64encode(buf.getvalue()).decode('ascii')
        except Exception:
            out = f'data:{ctype};base64,' + base64.b64encode(data).decode('ascii')
    _WP_PREVIEW_CACHE = (cache_key, out)
    return out


def _rgba(hex_color: str, alpha: float) -> str:
    r, g, b = _hex_rgb(hex_color)
    return f'rgba({r},{g},{b},{alpha:.2f})'


def ascii_scenes_bytes() -> bytes:
    try:
        from opennexus_ascii_engine import ASCII_SCENES_JS
        return ASCII_SCENES_JS.encode('utf-8')
    except Exception:
        pass
    base = Path(getattr(sys, '_MEIPASS', Path(__file__).parent))
    for rel in ('ui/ascii_scenes.js', 'src/ui/ascii_scenes.js', 'ascii_scenes.js'):
        p = base / rel
        if p.is_file():
            try:
                return p.read_bytes()
            except OSError:
                pass
    return b''


def _ascii_theme_obj(scene_id: str) -> dict | None:
    a = ASCII_BY_ID.get(scene_id)
    if not a:
        return None
    light = bool(a['light'])
    bg = a['sky']
    panel = a['panel']
    card = a['card']
    fg = a['fg']
    muted = a['muted']
    border = a['border']
    accent = a['accent']
    deep = _mix(a['floor'], '#000000' if not light else '#dce3ec', 0.28)
    hover = _mix(card, accent, 0.16)
    strong = _mix(border, accent, 0.45)
    faint = _mix(muted, bg, 0.35)
    secondary = _mix(accent, '#ffffff' if not light else '#000000', 0.25)
    return {
        'id': 'ascii:' + scene_id,
        'name': a['name'],
        'description': 'Wallpaper ASCII animado adaptado para o OpenCode Desktop.',
        'scheme': 'light' if light else 'dark',
        'ascii': a,
        'palette': {
            'bg': bg, 'deep': deep, 'panel': panel, 'raised': card, 'hover': hover,
            'line': border, 'strong': strong, 'text': fg, 'muted': muted, 'faint': faint,
            'accent': accent, 'secondary': secondary, 'on_accent': _on_color(accent),
            'green': '#34d399' if not light else '#059669',
            'red': '#f87171' if not light else '#dc2626',
            'yellow': '#fbbf24' if not light else '#d97706',
            'blue': accent,
        },
    }

HEX_RE = re.compile(r'^#[0-9a-fA-F]{6}$')
DEFAULT_CUSTOM = {
    'scheme': 'dark',
    'bg': '#0b0e14',
    'panel': '#121824',
    'accent': '#38bdf8',
    'text': '#f1f5f9',
    'line': '#243044',
    'font': 'default',
    'radius': 'default',
    'size': 'default',
    'glow': False,
}
FONT_CSS = {
    'default': '',
    'inter': '"Inter", "Segoe UI", system-ui, sans-serif',
    'segoe': '"Segoe UI", system-ui, sans-serif',
    'mono': '"Cascadia Mono", "JetBrains Mono", Consolas, monospace',
}
RADIUS_CSS = {'sharp': '4px', 'default': '', 'round': '16px'}
SIZE_CSS = {'compact': '13px', 'default': '', 'large': '15px'}


def _hex_rgb(h: str) -> tuple[int, int, int]:
    return int(h[1:3], 16), int(h[3:5], 16), int(h[5:7], 16)


def _mix(h1: str, h2: str, t: float) -> str:
    r1, g1, b1 = _hex_rgb(h1)
    r2, g2, b2 = _hex_rgb(h2)
    r = max(0, min(255, round(r1 + (r2 - r1) * t)))
    g = max(0, min(255, round(g1 + (g2 - g1) * t)))
    b = max(0, min(255, round(b1 + (b2 - b1) * t)))
    return f'#{r:02x}{g:02x}{b:02x}'


def _on_color(h: str) -> str:
    r, g, b = _hex_rgb(h)

    def channel(value: int) -> float:
        c = value / 255.0
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    lum = 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)
    # Pick whichever of near-black/white has the larger WCAG contrast ratio.
    dark = (lum + 0.05) / 0.05
    light = 1.05 / (lum + 0.05)
    return '#090d14' if dark >= light else '#ffffff'


def _clean_custom(raw) -> dict:
    d = dict(DEFAULT_CUSTOM)
    if not isinstance(raw, dict):
        return d
    if raw.get('scheme') in ('dark', 'light'):
        d['scheme'] = raw['scheme']
    for k in ('bg', 'panel', 'accent', 'text', 'line'):
        v = str(raw.get(k) or '').strip()
        if HEX_RE.match(v):
            d[k] = v.lower()
    if raw.get('font') in FONT_CSS:
        d['font'] = raw['font']
    if raw.get('radius') in RADIUS_CSS:
        d['radius'] = raw['radius']
    if raw.get('size') in SIZE_CSS:
        d['size'] = raw['size']
    d['glow'] = bool(raw.get('glow', False))
    return d


def _custom_theme_obj(cfg: dict) -> dict:
    c = _clean_custom(cfg)
    dark = c['scheme'] == 'dark'
    bg, panel, accent, text, line = c['bg'], c['panel'], c['accent'], c['text'], c['line']
    deep = _mix(bg, '#000000' if dark else '#dce3ec', 0.35 if dark else 0.35)
    raised = _mix(panel, '#ffffff' if dark else '#000000', 0.06 if dark else 0.03)
    hover = _mix(panel, accent, 0.14)
    strong = _mix(line, accent, 0.45)
    muted = _mix(text, bg, 0.34)
    faint = _mix(text, bg, 0.52)
    secondary = _mix(accent, '#ffffff' if dark else '#000000', 0.25)
    return {
        'id': 'custom',
        'name': 'Personalizado',
        'description': 'Suas cores e estilo próprios aplicados ao OpenCode Desktop.',
        'scheme': c['scheme'],
        'palette': {
            'bg': bg, 'deep': deep, 'panel': panel, 'raised': raised, 'hover': hover,
            'line': line, 'strong': strong, 'text': text, 'muted': muted, 'faint': faint,
            'accent': accent, 'secondary': secondary, 'on_accent': _on_color(accent),
            'green': '#34d399' if dark else '#059669',
            'red': '#f87171' if dark else '#dc2626',
            'yellow': '#fbbf24' if dark else '#d97706',
            'blue': accent,
        },
        'style': c,
    }


def _theme(key, name, description, scheme, colors):
    keys = ('bg', 'deep', 'panel', 'raised', 'hover', 'line', 'strong', 'text', 'muted',
            'faint', 'accent', 'secondary', 'on_accent', 'green', 'red', 'yellow', 'blue')
    return dict(id=key, name=name, description=description, scheme=scheme,
                palette=dict(zip(keys, colors.split())))


THEMES = [
    _theme('default', 'Default', 'O visual original do OpenCode. Exatamente como você deixou.', 'dark',
           '#111113 #09090b #19191c #222226 #2c2c31 #303036 #494950 #eeeeF0 #aaaab3 #858590 #eeeeF0 #b3b3bd #111113 #8cdaa2 #ff8c95 #e8c77b #9abfff'),
    _theme('opennexus', 'OpenNexus · Obsidian Sky', 'Preto profundo, bordas translúcidas e destaque azul-claro.', 'dark',
           '#05070b #030407 #0a0f18 #111927 #182336 #1e2d45 #38bdf8 #f1f5f9 #94a3b8 #64748b #38bdf8 #7dd3fc #030712 #34d399 #f87171 #fbbf24 #38bdf8'),
    _theme('opennexus-light', 'OpenNexus · Daylight', 'Superfície clara arquitetônica com detalhes pretos e azul-claro.', 'light',
           '#f4f7fb #eaf0f7 #ffffff #f1f5f9 #e2e8f0 #cbd5e1 #0284c7 #090d16 #475569 #64748b #0ea5e9 #090d16 #090d14 #059669 #dc2626 #d97706 #0284c7'),
    _theme('aurora', 'Aurora', 'Verde boreal, menta e a tranquilidade da meia-noite.', 'dark',
           '#0b1718 #071011 #122325 #193033 #224044 #29464a #3d666a #e0f4ef #a1bfba #789b96 #84e5c0 #8fcfdf #08231b #9ce3ad #f59da6 #e4ce94 #9fccef'),
    _theme('nebula', 'Nebula', 'Índigo profundo com luzes violeta e azul glacial.', 'dark',
           '#10101f #0a0a15 #19192c #23233b #2e2e49 #373750 #535374 #eeebff #b5afd2 #9189b0 #b8a1ff #8ec8f5 #1b1236 #a2dec1 #f5a0ba #e9d394 #97c9ff'),
    _theme('ember', 'Ember', 'Carvão quente, cobre e pequenos pontos de luz âmbar.', 'dark',
           '#19130f #100c09 #251c16 #30251c #403025 #4b392c #6d503a #f7eadb #c8b19c #a98d76 #f4b97a #e38d77 #301d0a #b9d7a0 #f29b90 #ead189 #a2c6da'),
    _theme('rose', 'Rose Quartz', 'Bordô aveludado, rosa suave e detalhes de champanhe.', 'dark',
           '#1a111b #100b12 #291b2a #352336 #452d45 #51344e #74506c #f7e8f3 #cbb0c5 #ad89a6 #f2b1d2 #d6b5f5 #321329 #acd9c4 #ff9eb3 #e9ce9f #abc9ee'),
    _theme('porcelain', 'Porcelain', 'Papel claro, azul cerâmico e contraste descansado.', 'light',
           '#f4f1eb #e9e5dd #fffcf7 #ede9e1 #e2e7eb #d1cec6 #aaa9a2 #292e37 #59616c #737b85 #315e9a #7b559d #ffffff #347650 #b74755 #94631f #315e9a'),
    _theme('gengar', 'Gengar', 'Uma presença fantasma. Roxo noturno, névoa e um sorriso travesso.', 'dark',
           '#130d20 #0b0713 #20152f #2d1e40 #3b2854 #46315e #6c4b8b #f2e9ff #bea9d4 #a389bc #bc94f5 #f494bb #211035 #a5dfb9 #ff7d9c #e7cb8a #a9beff'),
    _theme('mewtwo', 'Mewtwo', 'Obsidiana, prata e energia psíquica. Uma presença à altura do poder.', 'dark',
           '#100e19 #080710 #191523 #241e32 #322941 #423650 #68547c #eeeaf7 #bcb0ce #9d8eaf #c1a0f0 #eb9bdf #20112e #a6dcc3 #ff9ab9 #e7cb9e #b2c6f5'),
    _theme('haunter', 'Haunter', 'Azul abissal, violeta espectral e mãos que flutuam no escuro.', 'dark',
           '#101325 #090c19 #1a1e35 #242942 #303650 #3c4260 #596384 #e9edff #afb8d5 #8b98be #b2a3fa #85ded8 #1e1737 #a1dfbe #fc99be #e6d598 #a8c9ff'),
]
BY_ID = {theme['id']: theme for theme in THEMES}

GENGAR_SVG = '''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 240 220" fill="none">
<defs><linearGradient id="tcGhost" x1="50" y1="40" x2="185" y2="190" gradientUnits="userSpaceOnUse"><stop stop-color="#ac79dc"/><stop offset=".55" stop-color="#7044a4"/><stop offset="1" stop-color="#412260"/></linearGradient><radialGradient id="tcMist"><stop stop-color="#b18be5" stop-opacity=".5"/><stop offset="1" stop-color="#b18be5" stop-opacity="0"/></radialGradient></defs>
<ellipse class="tc-ghost-shadow" cx="121" cy="197" rx="79" ry="15" fill="url(#tcMist)"/>
<g class="tc-ghost-body"><path d="m39 100-8-31 23 7-1-49 40 33 16-25 14 22 26-30 4 35 46-35-7 49 22-7-9 37 15 13-19 10 13 27-25 3 1 24-27-5-9 22-26-14-26 15-24-17-24 4 2-25-25-5 15-24-16-15Z" fill="url(#tcGhost)" stroke="#352044" stroke-width="4" stroke-linejoin="round"/>
<path d="m57 169-16 19 30-2m95-17 16 19-30-2" fill="#7449a1" stroke="#352044" stroke-width="4" stroke-linejoin="round"/>
<path d="m54 85 40 17-7 17c-15 1-28-10-33-34Zm133 0-40 17 7 17c15 1 28-10 33-34Z" fill="#f06584" stroke="#352044" stroke-width="3"/>
<g class="tc-ghost-eyes" fill="#ffb0bd"><path d="m61 92 25 12-3 6c-9-1-17-7-22-18Zm119 0-25 12 3 6c9-1 17-7 22-18Z"/></g>
<path d="M60 122q60 28 121-1c-11 37-29 48-60 48-30 0-51-15-61-47Z" fill="#fffbf4" stroke="#352044" stroke-width="4" stroke-linejoin="round"/>
<path d="m78 130 7 24m16-18 4 29m18-29v31m19-34-3 30m22-37-7 28" stroke="#5e3a7b" stroke-width="2.5"/>
<path d="m113 105 8-5 8 5" stroke="#4b2969" stroke-width="4" stroke-linecap="round"/>
<path d="m59 63 3-18 16 17m87-1 21-16-3 22" stroke="#ca9ef0" stroke-opacity=".4" stroke-width="4" stroke-linecap="round"/>
</g></svg>'''

HAUNTER_SVG = '''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 260 220" fill="none">
<defs><linearGradient id="tcHaunt" x1="74" y1="41" x2="172" y2="175" gradientUnits="userSpaceOnUse"><stop stop-color="#a58ae6"/><stop offset="1" stop-color="#554484"/></linearGradient><radialGradient id="tcHauntMist"><stop stop-color="#a08ae0" stop-opacity=".35"/><stop offset="1" stop-color="#a08ae0" stop-opacity="0"/></radialGradient></defs>
<ellipse class="tc-ghost-shadow" cx="130" cy="188" rx="87" ry="19" fill="url(#tcHauntMist)"/>
<g class="tc-ghost-body"><path d="m62 82-11-37 33 15 11-33 26 30 28-22 9 25 39-16-7 36 20 15-23 16 8 18-26 3-4 22-24-7-15 21-22-13-24 12-7-22-26 6 2-27-20-10Z" fill="url(#tcHaunt)" stroke="#342b58" stroke-width="3.5" stroke-linejoin="round"/>
<path d="m75 78 35 17-10 18c-15-2-22-13-25-35Zm101 0-35 17 10 18c15-2 22-13 25-35Z" fill="#f3f0ff" stroke="#342b58" stroke-width="2"/>
<g class="tc-ghost-eyes" fill="#202139"><path d="m97 92 7 4-6 11-5-5Zm56 0-7 4 6 11 5-5Z"/></g>
<path d="M76 120q51 20 102-2c-7 28-26 42-52 41-21-1-41-15-50-39Z" fill="#281f43" stroke="#342b58" stroke-width="3"/>
<path d="m87 124 11 16 8-11m39-1 9 10 11-15" fill="#f7f3ff"/>
<path d="M111 145c11-9 23-4 29 6l-4 25c-4 10-16 12-23 4l-3-14" fill="#ec8bb8" stroke="#7c4c88" stroke-width="2.5"/><path d="m124 152 1 20" stroke="#c75f99" stroke-width="2" stroke-linecap="round"/>
</g>
<g class="tc-haunt-left" fill="url(#tcHaunt)" stroke="#342b58" stroke-width="3" stroke-linejoin="round"><path d="m46 123-7-26-10-10 1 24-10-9-8 4 14 19-10 4 1 9 18 2 14 11 12-11Z"/></g>
<g class="tc-haunt-right" fill="url(#tcHaunt)" stroke="#342b58" stroke-width="3" stroke-linejoin="round"><path d="m213 119 8-26 11-10-2 24 11-9 8 4-15 19 10 4-1 9-18 2-14 11-12-11Z"/></g>
</svg>'''

from opennexus_mewtwo_art import MEWTWO_IMAGE

MEWTWO_SVG = '''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 500 500" fill="none">
<defs><radialGradient id="tcPsyField"><stop stop-color="#be8bff" stop-opacity=".45"/><stop offset=".45" stop-color="#8154c8" stop-opacity=".15"/><stop offset="1" stop-color="#8154c8" stop-opacity="0"/></radialGradient><linearGradient id="tcPsyArc"><stop stop-color="#d1a6ff" stop-opacity="0"/><stop offset=".5" stop-color="#d1a6ff" stop-opacity=".85"/><stop offset="1" stop-color="#f1a4ed" stop-opacity="0"/></linearGradient></defs>
<circle class="tc-psy-aura" cx="250" cy="250" r="235" fill="url(#tcPsyField)"/>
<g class="tc-psy-orbits" stroke="url(#tcPsyArc)" stroke-width="1.5"><ellipse cx="250" cy="253" rx="228" ry="95" transform="rotate(-28 250 253)"/><ellipse cx="250" cy="253" rx="212" ry="85" transform="rotate(35 250 253)"/></g>
<g class="tc-ghost-body"><image x="28" y="12" width="444" height="465" href="''' + MEWTWO_IMAGE + '''"/>
<g class="tc-psy-sparks" fill="#f2c9ff"><circle cx="125" cy="144" r="3"/><circle cx="94" cy="171" r="2"/><circle cx="152" cy="164" r="2.5"/><circle cx="345" cy="90" r="2"/></g></g>
<path class="tc-psy-tail" d="M50 332c37 86 209 124 338 19" stroke="url(#tcPsyArc)" stroke-width="2" stroke-linecap="round"/>
<ellipse class="tc-ghost-shadow" cx="255" cy="466" rx="85" ry="10" fill="#ac77ef" opacity=".16"/>
</svg>'''

MASCOTS = {'gengar': GENGAR_SVG, 'mewtwo': MEWTWO_SVG, 'haunter': HAUNTER_SVG}


def _is_valid_key(key) -> bool:
    if not isinstance(key, str):
        return False
    if key in ('default', 'custom') or key in BY_ID:
        return True
    if key.startswith('ascii:') and key[6:] in ASCII_BY_ID:
        return True
    return False


def _read_state() -> dict:
    fallback = {
        'id': 'ascii:galaxy',
        'custom': dict(DEFAULT_CUSTOM),
        'ascii_opts': dict(DEFAULT_ASCII_OPTS),
        'wallpaper': dict(DEFAULT_WALLPAPER),
        'prism': dict(DEFAULT_PRISM),
    }
    try:
        if STATE_FILE.stat().st_size > 16384:
            return fallback
        data = json.loads(STATE_FILE.read_text(encoding='utf-8'))
        if not isinstance(data, dict):
            return fallback
        key = data.get('id')
        custom = _clean_custom(data.get('custom'))
        ascii_opts = _clean_ascii_opts(data.get('ascii_opts'))
        wallpaper = _clean_wallpaper(data.get('wallpaper'))
        prism = _clean_prism(data.get('prism'))
        if not _is_valid_key(key):
            key = 'default'
        return {'id': key, 'custom': custom, 'ascii_opts': ascii_opts, 'wallpaper': wallpaper, 'prism': prism}
    except (OSError, ValueError):
        return fallback


def selected() -> str:
    return _read_state()['id']


def _wallpaper_css(wp_cfg: dict | None, panel_hex: str = '#0f1218', card_hex: str = '#151924',
                   chrome_hex: str = '#0b0e14', border_hex: str = '#2a3242', light: bool = False) -> str:
    if not wp_cfg or not wp_cfg.get('enabled') or not wp_cfg.get('file'):
        return ''
    panel_glass = _rgba(panel_hex, 0.92 if light else 0.90)
    chrome_glass = _rgba(chrome_hex, 0.94 if light else 0.92)
    card_glass = _rgba(card_hex, 0.96 if light else 0.94)
    dialog_glass = _rgba(panel_hex, 0.97 if light else 0.96)
    vars_map = {
        '--background-base': 'transparent',
        '--background-stronger': 'transparent',
        '--v2-background-bg-base': 'transparent',
        '--background-strong': chrome_glass,
        '--v2-background-bg-deep': chrome_glass,
        '--background-weak': panel_glass,
        '--surface-base': panel_glass,
        '--v2-background-bg-layer-01': panel_glass,
        '--surface-raised-base': card_glass,
        '--surface-raised-strong': card_glass,
        '--surface-raised-stronger': card_glass,
        '--surface-raised-stronger-non-alpha': card_glass,
        '--surface-stronger-non-alpha': card_glass,
        '--surface-float-base': card_glass,
        '--input-base': card_glass,
        '--v2-background-bg-layer-02': card_glass,
    }
    for k, v in list(vars_map.items()):
        vars_map['--color-' + k[2:]] = v
    body = ';'.join(f'{k}:{v}!important' for k, v in vars_map.items())
    return (
        f'html[data-tc-wp="1"]{{{body};background:{chrome_hex}!important}}'
        f'html[data-tc-wp="1"] body{{background:transparent!important}}'
        f'html[data-tc-wp="1"] #root,html[data-tc-wp="1"] main{{position:relative;z-index:1;background:transparent!important}}'
        f'html[data-tc-wp="1"] [data-component=composer]{{background:{card_glass}!important;border-color:{border_hex}!important}}'
        f'html[data-tc-wp="1"] [role=dialog],html[data-tc-wp="1"] [data-component=menu-v2-content],html[data-tc-wp="1"] [data-component=select-dialog],html[data-tc-wp="1"] [data-composer-pill]{{background:{dialog_glass}!important}}'
        f'#nx-wp-bg{{position:fixed;inset:0;width:100vw;height:100vh;pointer-events:none;z-index:0;overflow:hidden}}'
        f'#nx-wp-bg .nx-wp-img{{position:absolute;inset:0;background-position:center;background-repeat:no-repeat}}'
        f'#nx-wp-bg .nx-wp-dim{{position:absolute;inset:0}}'
    )


def stylesheet(key: str, custom_cfg: dict | None = None, wp_cfg: dict | None = None) -> str:
    if key == 'default':
        return _wallpaper_css(wp_cfg)
    if key == 'custom':
        t = _custom_theme_obj(custom_cfg or _read_state()['custom'])
    elif key.startswith('ascii:'):
        t = _ascii_theme_obj(key[6:])
        if not t:
            return ''
    elif key in BY_ID:
        t = BY_ID[key]
    else:
        return ''
    p = t['palette']
    variables = {}

    def assign(names, color):
        for name in names.split():
            variables['--' + name] = p.get(color, color)

    assign('background-base background-stronger v2-background-bg-base', 'bg')
    assign('background-strong v2-background-bg-deep surface-inset-base surface-inset-strong', 'deep')
    assign('background-weak surface-base surface-raised-base input-base v2-background-bg-layer-01', 'panel')
    assign('surface-raised-strong surface-float-base input-hover input-focus v2-background-bg-layer-02 v2-background-bg-code-path v2-background-bg-button-neutral', 'raised')
    assign('surface-raised-stronger surface-raised-stronger-non-alpha surface-stronger-non-alpha surface-base-hover surface-raised-base-hover surface-float-base-hover surface-inset-base-hover button-ghost-hover button-ghost-hover2 button-secondary-base v2-background-bg-layer-03', 'hover')
    assign('v2-background-bg-layer-04 button-secondary-hover surface-raised-base-active', 'line')
    assign('text-base text-strong text-stronger icon-base icon-strong-base v2-text-text-base v2-icon-icon-base', 'text')
    assign('text-weak icon-weak-base v2-text-text-muted v2-icon-icon-muted', 'muted')
    assign('text-weaker icon-disabled v2-text-text-faint v2-icon-icon-faint', 'faint')
    assign('border-base border-weak-base border-weaker-base border-disabled v2-border-border-base v2-border-border-muted', 'line')
    assign('border-strong-base border-hover border-weak-hover v2-border-border-strong', 'strong')
    assign('border-focus border-selected border-interactive-base v2-border-border-focus text-interactive-base icon-interactive-base icon-brand-base surface-brand-base button-primary-base v2-background-bg-accent v2-text-text-accent v2-text-text-accent-hover v2-icon-icon-accent v2-icon-icon-accent-hover v2-text-text-code-accent', 'accent')
    assign('text-on-brand-base text-on-brand-strong icon-on-brand-base text-on-interactive-base v2-text-text-inverse v2-text-text-contrast v2-icon-icon-inverse v2-icon-icon-contrast', 'on_accent')
    assign('v2-background-bg-inverse v2-background-bg-contrast v2-background-bg-icon-button-contrast', 'accent')
    assign('surface-interactive-base surface-interactive-weak surface-interactive-hover', 'hover')
    for token, color in [('success', 'green'), ('critical', 'red'), ('warning', 'yellow'), ('info', 'blue')]:
        assign(f'text-on-{token}-base icon-{token}-base syntax-{token}', color)
    for token, color in [('comment', 'faint'), ('keyword', 'accent'), ('string', 'green'),
                         ('constant', 'secondary'), ('type', 'blue'), ('primitive', 'secondary'),
                         ('operator', 'accent'), ('variable', 'text'), ('object', 'text'),
                         ('property', 'blue'), ('punctuation', 'muted'), ('regexp', 'yellow')]:
        assign('syntax-' + token, color)
    assign('markdown-text', 'text')
    assign('markdown-link-text', 'accent')
    assign('markdown-code-background markdown-shell-code-background', 'deep')
    assign('markdown-shell-code-border', 'line')
    assign('v2-state-text-danger', 'red')
    assign('v2-state-text-success', 'green')
    assign('v2-state-text-warning', 'yellow')
    assign('v2-state-text-info', 'blue')
    if key.startswith('ascii:'):
        a = t['ascii']
        light = bool(a['light'])
        # High alpha: native menus/popups read these tokens and must stay legible
        # over the animated canvas; the wallpaper itself remains visible in the gaps.
        panel_glass = _rgba(a['panel'], 0.92 if light else 0.90)
        chrome_glass = _rgba(a['chrome'], 0.94 if light else 0.92)
        card_glass = _rgba(a['card'], 0.96 if light else 0.94)
        inset_glass = _rgba(p['deep'], 0.88 if light else 0.86)
        assign('background-base background-stronger v2-background-bg-base', 'transparent')
        assign('background-strong v2-background-bg-deep', chrome_glass)
        assign('surface-inset-base surface-inset-strong', inset_glass)
        assign('background-weak surface-base v2-background-bg-layer-01', panel_glass)
        assign('surface-raised-base surface-raised-strong surface-raised-stronger surface-raised-stronger-non-alpha surface-stronger-non-alpha surface-float-base input-base v2-background-bg-layer-02', card_glass)
    # Current Desktop components and older renderers share these semantic aliases.
    for name, value in list(variables.items()):
        variables['--color-' + name[2:]] = value
    body = ';'.join(f'{name}:{value}!important' for name, value in variables.items())
    # Glass aliases above are intentionally translucent; overlays that carry text
    # need an opaque base so their contrast does not depend on the ASCII canvas.
    opaque = (
        f'--kore-panel:{p["panel"]};--kore-raised:{p["raised"]};'
        f'--kore-deep:{p["deep"]};--kore-text:{p["text"]};--kore-muted:{p["muted"]};'
        f'--kore-accent:{p["accent"]};--kore-on-accent:{p["on_accent"]}'
    )
    css = f'html[data-tc-theme="{key}"]{{color-scheme:{t["scheme"]};{body};{opaque}}}'
    css += f'html[data-tc-theme="{key}"] body{{background:{p["bg"]};color:{p["text"]}}}'
    css += '.tc-theme-mascot{display:none}'
    if key in ('gengar', 'mewtwo', 'haunter'):
        accent = p['accent']
        effects = '''
html[data-tc-theme="__KEY__"] .tc-theme-mascot{display:block;position:fixed;right:26px;bottom:52px;width:180px;height:166px;pointer-events:none;z-index:1;opacity:.26;filter:drop-shadow(0 0 28px __ACCENT__55)}
.tc-theme-mascot svg{width:100%;height:100%;overflow:visible}
.tc-theme-mascot::before{content:'';position:absolute;inset:25% -35% -5%;z-index:-1;background:radial-gradient(ellipse,__ACCENT__60,transparent 68%);animation:tcGhostMist 9s ease-in-out infinite alternate}
.tc-ghost-body{animation:tcGhostFloat 5s ease-in-out infinite;transform-origin:120px 115px}
.tc-ghost-shadow{animation:tcGhostShadow 5s ease-in-out infinite;transform-origin:120px 197px}
.tc-ghost-eyes{animation:tcGhostEyes 7s ease-in-out infinite}
.tc-psy-tail{animation:tcPsyTail 6s ease-in-out infinite;transform-origin:136px 166px}
.tc-psy-aura{animation:tcPsyAura 6s ease-in-out infinite;transform-origin:126px 123px}
.tc-psy-orbits{animation:tcPsyAura 8s ease-in-out infinite;transform-origin:124px 121px}
.tc-psy-sparks{animation:tcGhostEyes 4s ease-in-out infinite}
.tc-haunt-left{animation:tcHauntLeft 4s ease-in-out infinite;transform-origin:40px 130px}
.tc-haunt-right{animation:tcHauntRight 4.5s ease-in-out infinite;transform-origin:222px 126px}
__EXTRA__
html[data-tc-theme="__KEY__"] [data-component=composer]{box-shadow:0 0 32px __ACCENT__1a}
@keyframes tcGhostFloat{0%,100%{transform:translateY(0) rotate(-2deg)}50%{transform:translateY(-12px) rotate(2deg)}}
@keyframes tcGhostShadow{0%,100%{transform:scaleX(1);opacity:.7}50%{transform:scaleX(.78);opacity:.35}}
@keyframes tcGhostEyes{0%,86%,94%,100%{opacity:1}90%{opacity:.35}}
@keyframes tcGhostMist{from{transform:translateX(-10px) scale(.9);opacity:.45}to{transform:translateX(12px) scale(1.2);opacity:1}}
@keyframes tcPsyTail{0%,100%{transform:rotate(-3deg)}50%{transform:rotate(4deg)}}
@keyframes tcPsyAura{0%,100%{transform:scale(.92);opacity:.45}50%{transform:scale(1.05);opacity:1}}
@keyframes tcHauntLeft{0%,100%{transform:translate(0,0) rotate(-5deg)}50%{transform:translate(-6px,-12px) rotate(6deg)}}
@keyframes tcHauntRight{0%,100%{transform:translate(0,-7px) rotate(4deg)}50%{transform:translate(6px,7px) rotate(-6deg)}}
@media(prefers-reduced-motion:reduce){.tc-theme-mascot *,.tc-theme-mascot,.tc-theme-mascot::before{animation:none!important}}
@media(max-width:750px){html[data-tc-theme="__KEY__"] .tc-theme-mascot{width:110px;height:105px;right:12px;bottom:24px;opacity:.16}}
'''
        extras = ''
        if key == 'mewtwo':
            extras = f'''html[data-tc-theme="{key}"] .tc-theme-mascot{{width:245px;height:245px;opacity:.5;right:20px;bottom:40px}}
html[data-tc-theme="{key}"] .tc-ghost-body{{transform-origin:250px 250px}}
html[data-tc-theme="{key}"] .tc-psy-aura,html[data-tc-theme="{key}"] .tc-psy-orbits{{transform-origin:250px 250px}}
'''
        css += effects.replace('__KEY__', key).replace('__ACCENT__', accent).replace('__EXTRA__', extras)
    if key == 'custom':
        st = t.get('style') or DEFAULT_CUSTOM
        font_val = FONT_CSS.get(st.get('font', 'default'), '')
        rad_val = RADIUS_CSS.get(st.get('radius', 'default'), '')
        sz_val = SIZE_CSS.get(st.get('size', 'default'), '')
        if font_val:
            css += f'html[data-tc-theme="custom"],html[data-tc-theme="custom"] body{{font-family:{font_val}!important}}'
        if sz_val:
            css += f'html[data-tc-theme="custom"] body{{font-size:{sz_val}!important}}'
        if rad_val:
            css += f'html[data-tc-theme="custom"] [data-component=composer],html[data-tc-theme="custom"] button,html[data-tc-theme="custom"] input,html[data-tc-theme="custom"] textarea{{border-radius:{rad_val}!important}}'
        if st.get('glow'):
            css += f'html[data-tc-theme="custom"] [data-component=composer]{{box-shadow:0 0 28px {p["accent"]}2e!important;border-color:{p["accent"]}88!important}}'
    if key.startswith('ascii:'):
        a = t['ascii']
        light = bool(a['light'])
        card_glass = _rgba(a['card'], 0.82 if light else 0.78)
        dialog_glass = _rgba(a['panel'], 0.90 if light else 0.88)
        sel = f'html[data-tc-theme="{key}"]'
        css += (
            f'{sel}{{background:{a["sky"]}!important}}'
            f'{sel} body{{background:transparent!important}}'
            f'{sel} #root,{sel} main{{position:relative;z-index:1;background:transparent!important}}'
            f'{sel} [data-component=composer]{{background:{card_glass}!important;border-color:{a["border"]}!important}}'
            f'{sel} [role=dialog],{sel} [data-component=menu-v2-content],{sel} [data-component=select-dialog],{sel} [data-composer-pill]{{background:{dialog_glass}!important}}'
            f'#nx-ascii-bg{{position:fixed;inset:0;width:100vw;height:100vh;pointer-events:none;z-index:0;display:block}}'
        )
    if wp_cfg and wp_cfg.get('enabled') and wp_cfg.get('file'):
        css += _wallpaper_css(
            wp_cfg,
            panel_hex=p.get('panel', '#0f1218'),
            card_hex=p.get('raised', '#151924'),
            chrome_hex=p.get('deep', '#0b0e14'),
            border_hex=p.get('line', '#2a3242'),
            light=(t.get('scheme') == 'light'),
        )
    return css


def _appearance_current() -> dict:
    st = _read_state()
    key = st['id']
    wp = st['wallpaper']
    wp_active = bool(wp.get('enabled') and wp.get('file'))
    css = stylesheet(key, st['custom'], wp)
    mascot = MASCOTS.get(key, '')
    if key == 'default':
        scheme = 'dark'
    elif key == 'custom':
        scheme = _custom_theme_obj(st['custom'])['scheme']
    elif key.startswith('ascii:'):
        t = _ascii_theme_obj(key[6:])
        scheme = t['scheme'] if t else 'dark'
    else:
        scheme = BY_ID.get(key, {}).get('scheme', 'dark')
    ascii_payload = None
    if not wp_active and key.startswith('ascii:') and key[6:] in ASCII_BY_ID:
        ascii_payload = {
            'theme': ASCII_BY_ID[key[6:]],
            **st['ascii_opts'],
        }
    wp_payload = None
    if wp_active:
        wp_payload = {
            'enabled': True,
            'opacity': wp['opacity'],
            'blur': wp['blur'],
            'dim': wp['dim'],
            'fit': wp['fit'],
            'rev': wp['rev'],
        }
    prism_payload = st['prism']
    rev_src = (
        key + css + mascot + scheme
        + json.dumps(ascii_payload or {}, sort_keys=True)
        + json.dumps(wp_payload or {}, sort_keys=True)
        + json.dumps(prism_payload or {}, sort_keys=True)
    )
    revision = hashlib.sha256(rev_src.encode()).hexdigest()[:16]
    return {
        'ok': True, 'id': key, 'css': css, 'mascot': mascot, 'scheme': scheme,
        'ascii': ascii_payload, 'wallpaper': wp_payload, 'prism': prism_payload, 'revision': revision,
    }


def appearance(revision: str = '') -> dict:
    value = _appearance_current()
    if revision and revision == value['revision']:
        return {'ok': True, 'unchanged': True, 'revision': revision}
    return value.copy()


def catalog_state() -> dict:
    import kore_asar
    st = _read_state()
    info = kore_asar.status()
    ready = kore_asar.integration_mode() != 'patch' or bool(info.get('patched'))
    note = 'As trocas aplicam ao vivo no OpenCode em até 2 segundos.' if ready else 'Integre o Kore ao OpenCode para aplicar os temas.'
    wp = dict(st['wallpaper'])
    wp['has_image'] = bool(wp.get('file'))
    wp['preview'] = wallpaper_preview_data_url() if wp['has_image'] else ''
    return {'ok': True, 'selected': st['id'], 'custom': st['custom'], 'ascii_opts': st['ascii_opts'],
            'wallpaper': wp, 'prism': st['prism'], 'themes': THEMES, 'ascii_themes': ASCII_THEMES,
            'mascots': MASCOTS, 'ready': ready, 'message': note}


def _write_state(key: str, custom_cfg: dict, ascii_opts: dict | None = None,
                 wallpaper_cfg: dict | None = None, prism_cfg: dict | None = None) -> dict:
    tmp = None
    try:
        cur = _read_state()
        opts = _clean_ascii_opts(ascii_opts if ascii_opts is not None else cur['ascii_opts'])
        wp = _clean_wallpaper(wallpaper_cfg if wallpaper_cfg is not None else cur['wallpaper'])
        pr = _clean_prism(prism_cfg if prism_cfg is not None else cur['prism'])
        with LOCK:
            STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=STATE_FILE.parent, prefix='.theme-', delete=False) as out:
                tmp = Path(out.name)
                payload = {
                    'id': key,
                    'custom': _clean_custom(custom_cfg),
                    'ascii_opts': opts,
                    'wallpaper': wp,
                    'prism': pr,
                }
                out.write(json.dumps(payload).encode('utf-8'))
                out.flush()
                os.fsync(out.fileno())
            os.replace(tmp, STATE_FILE)
            tmp = None
        return catalog_state()
    except (OSError, ValueError) as exc:
        return {'ok': False, 'error': str(exc)}
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def select(key: str) -> dict:
    if not _is_valid_key(key):
        return {'ok': False, 'error': 'Tema desconhecido.'}
    cur = _read_state()
    return _write_state(key, cur['custom'], cur['ascii_opts'], cur['wallpaper'])


def save_custom(cfg: dict) -> dict:
    cur = _read_state()
    return _write_state('custom', _clean_custom(cfg), cur['ascii_opts'], cur['wallpaper'])


def save_ascii(scene_id: str | None, opts: dict | None) -> dict:
    cur = _read_state()
    key = cur['id']
    if scene_id:
        clean_id = scene_id[6:] if scene_id.startswith('ascii:') else scene_id
        if clean_id not in ASCII_BY_ID:
            return {'ok': False, 'error': 'Cena ASCII desconhecida.'}
        key = 'ascii:' + clean_id
    merged = dict(cur['ascii_opts'])
    if isinstance(opts, dict):
        merged.update(opts)
    wp = dict(cur['wallpaper'])
    if wp.get('enabled'):
        wp['enabled'] = False
    return _write_state(key, cur['custom'], _clean_ascii_opts(merged), wp)


def set_wallpaper_file(src_path: str) -> dict:
    try:
        src = Path(src_path)
        if not src.is_file():
            return {'ok': False, 'error': 'Arquivo de imagem não encontrado.'}
        ext = src.suffix.lower()
        if ext not in WALLPAPER_EXTS:
            return {'ok': False, 'error': 'Formato não suportado. Use PNG, JPG, WEBP, GIF ou BMP.'}
        size = src.stat().st_size
        if size <= 0 or size > MAX_WALLPAPER_BYTES:
            return {'ok': False, 'error': 'A imagem deve ter até 25 MB.'}
        data = src.read_bytes()
        rev = hashlib.sha256(data).hexdigest()[:12]
        dest_name = 'custom' + ext
        with LOCK:
            WALLPAPER_DIR.mkdir(parents=True, exist_ok=True)
            for old in WALLPAPER_DIR.glob('custom.*'):
                if old.name != dest_name:
                    old.unlink(missing_ok=True)
            tmp = WALLPAPER_DIR / ('.wp-' + rev + '.tmp')
            tmp.write_bytes(data)
            os.replace(tmp, WALLPAPER_DIR / dest_name)
        cur = _read_state()
        wp = dict(cur['wallpaper'])
        wp.update({'enabled': True, 'file': dest_name, 'name': src.name[:140], 'rev': rev})
        return _write_state(cur['id'], cur['custom'], cur['ascii_opts'], wp)
    except OSError as exc:
        return {'ok': False, 'error': str(exc)}


def save_wallpaper_data_url(data_url: str, name: str = 'wallpaper.png') -> dict:
    """Save a renderer data: URL using the same validation as a file upload."""
    try:
        match = re.match(r'^data:([^;,]+);base64,(.*)$', str(data_url or ''), re.S)
        if not match:
            return {'ok': False, 'error': 'Imagem inválida.'}
        mime = match.group(1).lower()
        ext = next((e for e, m in WALLPAPER_EXTS.items() if m == mime), '')
        if not ext:
            return {'ok': False, 'error': 'Formato não suportado. Use PNG, JPG, WEBP, GIF ou BMP.'}
        raw = base64.b64decode(match.group(2).strip(), validate=True)
        if not raw or len(raw) > MAX_WALLPAPER_BYTES:
            return {'ok': False, 'error': 'A imagem deve ter até 25 MB.'}
        rev = hashlib.sha256(raw).hexdigest()[:12]
        tmp = WALLPAPER_DIR / ('.upload-' + rev + ext)
        with LOCK:
            WALLPAPER_DIR.mkdir(parents=True, exist_ok=True)
            tmp.write_bytes(raw)
        try:
            res = set_wallpaper_file(str(tmp))
        finally:
            tmp.unlink(missing_ok=True)
        if res.get('ok'):
            cur = _read_state()
            wp = dict(cur['wallpaper'])
            wp['name'] = Path(name).name[:140]
            res = _write_state(cur['id'], cur['custom'], cur['ascii_opts'], wp)
        return res
    except (OSError, ValueError) as exc:
        return {'ok': False, 'error': str(exc)}


def set_custom(cfg: dict) -> dict:
    return save_custom(cfg)


def set_ascii_opts(opts: dict | None) -> dict:
    return save_ascii(None, opts)


def set_wallpaper(opts: dict | None) -> dict:
    return save_wallpaper_opts(opts)


def save_wallpaper_opts(opts: dict | None) -> dict:
    cur = _read_state()
    wp = dict(cur['wallpaper'])
    if isinstance(opts, dict):
        for k in ('enabled', 'opacity', 'blur', 'dim', 'fit'):
            if k in opts:
                wp[k] = opts[k]
    if wp.get('enabled') and not wp.get('file'):
        return {'ok': False, 'error': 'Escolha uma imagem primeiro.'}
    return _write_state(cur['id'], cur['custom'], cur['ascii_opts'], wp)


def clear_wallpaper() -> dict:
    with LOCK:
        if WALLPAPER_DIR.is_dir():
            for old in WALLPAPER_DIR.glob('custom.*'):
                old.unlink(missing_ok=True)
    cur = _read_state()
    return _write_state(cur['id'], cur['custom'], cur['ascii_opts'], dict(DEFAULT_WALLPAPER))


def save_prism(opts: dict | None) -> dict:
    cur = _read_state()
    merged = dict(cur['prism'])
    if isinstance(opts, dict):
        merged.update(opts)
    return _write_state(cur['id'], cur['custom'], cur['ascii_opts'], cur['wallpaper'], merged)


def dispatch(action='state', payload=None) -> dict:
    if action == 'state':
        return catalog_state()
    if action == 'select':
        return select((payload or {}).get('id'))
    if action == 'custom':
        return save_custom((payload or {}).get('custom') or payload or {})
    if action == 'ascii':
        p = payload or {}
        return save_ascii(p.get('id'), p.get('opts'))
    if action == 'wallpaper_set':
        return set_wallpaper_file((payload or {}).get('path') or '')
    if action == 'wallpaper_opts':
        return save_wallpaper_opts(payload or {})
    if action == 'wallpaper_clear':
        return clear_wallpaper()
    if action == 'prism':
        return save_prism(payload or {})
    if action == 'usage':
        import opennexus_usage
        return opennexus_usage.stats(force=bool((payload or {}).get('force')))
    return {'ok': False, 'error': 'Ação de tema desconhecida.'}


THEME_JS = r'''
(() => {
  if (window.__opennexusTheme) window.__opennexusTheme.dispose();
  const key = 'opennexus.desktop.theme.v2';
  let last = '', revision = '', disposed = false, pending = false, controller;
  const style = document.createElement('style');
  style.id = 'opennexus-theme';
  document.head.appendChild(style);
  const mascot = document.createElement('div');
  mascot.className = 'tc-theme-mascot';
  mascot.setAttribute('aria-hidden', 'true');
  document.body.appendChild(mascot);

  const wpBox = document.createElement('div');
  wpBox.id = 'nx-wp-bg';
  wpBox.setAttribute('aria-hidden', 'true');
  wpBox.style.display = 'none';
  const wpImg = document.createElement('div');
  wpImg.className = 'nx-wp-img';
  const wpDim = document.createElement('div');
  wpDim.className = 'nx-wp-dim';
  wpBox.appendChild(wpImg);
  wpBox.appendChild(wpDim);
  document.body.insertBefore(wpBox, document.body.firstChild);

  const bgCanvas = document.createElement('canvas');
  bgCanvas.id = 'nx-ascii-bg';
  bgCanvas.setAttribute('aria-hidden', 'true');
  bgCanvas.style.display = 'none';
  document.body.insertBefore(bgCanvas, wpBox.nextSibling);
  const bgCtx = bgCanvas.getContext('2d');
  let asciiCfg = null, waitTimer = 0, lastTick = 0, elapsed = 0, winBlurred = false;
  let wpRevLoaded = '', wpBlobUrl = '';
  let calmRect = null, overlayOpen = false;
  function clearLoop() {
    if (waitTimer) { clearTimeout(waitTimer); waitTimer = 0; }
  }
  const OVERLAY_SELECTOR = '[data-component="image-preview"],[data-component="dialog-v2"]';
  function readModalOpen() {
    const b = document.getElementById('koreBackdrop');
    if (b && !b.hidden) return true;
    // Image lightbox and native dialogs are portalled into body while open.
    return !!document.querySelector(OVERLAY_SELECTOR);
  }
  function refreshModal() { overlayOpen = readModalOpen(); }
  // The canvas only needs the composer's box to dim the area behind it. Read
  // geometry when it changes (Prism's scan, resize, loop start), never in the
  // 20 fps tick: a layout read there forces style/layout on every frame.
  function measureCalmRect() {
    const cached = window.__koreComposerRect;
    if (cached && performance.now() - cached.at < 1500) {
      calmRect = { l: Math.max(0, cached.l - 24), r: cached.r + 24, t: 40 };
      return;
    }
    const comp = document.querySelector('[data-component=composer]');
    if (!comp) { calmRect = null; return; }
    const r = comp.getBoundingClientRect();
    calmRect = r.width > 180 ? { l: Math.max(0, r.left - 24), r: r.right + 24, t: 40 } : null;
  }
  const onComposerRect = () => measureCalmRect();
  window.addEventListener('kore-composer-rect', onComposerRect);
  const modalOpen = () => overlayOpen;

  function releaseWallpaperBlob() {
    if (wpBlobUrl) { try { URL.revokeObjectURL(wpBlobUrl); } catch (e) {} wpBlobUrl = ''; }
    wpRevLoaded = '';
    wpImg.style.backgroundImage = 'none';
  }

  function applyWallpaper(wp) {
    if (!wp || !wp.enabled) {
      document.documentElement.removeAttribute('data-tc-wp');
      wpBox.style.display = 'none';
      releaseWallpaperBlob();
      return;
    }
    document.documentElement.setAttribute('data-tc-wp', '1');
    wpBox.style.display = 'block';
    const fit = wp.fit === 'contain' ? 'contain' : (wp.fit === 'center' ? 'auto' : 'cover');
    const blur = Math.max(0, Math.min(24, Number(wp.blur) || 0));
    const op = Math.max(10, Math.min(100, Number(wp.opacity) || 85)) / 100;
    const dim = Math.max(0, Math.min(85, Number(wp.dim) || 35)) / 100;
    wpImg.style.backgroundSize = fit;
    wpImg.style.opacity = String(op);
    wpImg.style.filter = blur > 0 ? ('blur(' + blur + 'px)') : 'none';
    wpImg.style.transform = blur > 0 ? 'scale(1.06)' : 'none';
    wpDim.style.background = 'rgba(0,0,0,' + dim + ')';
    const rev = wp.rev || '1';
    if (wpRevLoaded === rev && wpBlobUrl) return;
    wpRevLoaded = rev;
    fetch('http://127.0.0.1:__PORT__/wallpaper/image?v=' + encodeURIComponent(rev), {
      headers: {'X-OpenNexus': '1'}, cache: 'no-store'
    }).then(r => r.ok ? r.blob() : null).then(blob => {
      if (!blob || disposed) return;
      if (wpBlobUrl) { try { URL.revokeObjectURL(wpBlobUrl); } catch (e) {} }
      wpBlobUrl = URL.createObjectURL(blob);
      wpImg.style.backgroundImage = 'url("' + wpBlobUrl + '")';
    }).catch(() => {});
  }

  function ensureEngine() {
    // O engine vem inlined no bundle servido por /kore.js (kore_ui_js.py:31).
    // Nao ha endpoint dedicado ao engine; nada a carregar aqui.
    return;
  }

  function resizeBg() {
    const w = window.innerWidth || 1280, h = window.innerHeight || 800;
    if (bgCanvas.width !== w || bgCanvas.height !== h) {
      bgCanvas.width = w; bgCanvas.height = h;
    }
    bgCtx.setTransform(1, 0, 0, 1, 0, 0);
    return [w, h];
  }

  function step(now) {
    waitTimer = 0;
    if (typeof now !== 'number') now = performance.now();
    if (disposed || !asciiCfg || typeof window.drawAsciiScene !== 'function') return;
    if (document.hidden || winBlurred || modalOpen()) return;
    if (!lastTick) lastTick = now;
    const dt = now - lastTick;
    if (dt >= 50 || elapsed === 0) {
      lastTick = now;
      if (!asciiCfg.paused) elapsed += Math.min(dt, 120) / 1000;
      const [w, h] = resizeBg();
      const calm = calmRect ? { l: calmRect.l, r: Math.min(w, calmRect.r), t: calmRect.t } : null;
      try {
        window.drawAsciiScene(
          bgCtx, w, h, asciiCfg.theme, elapsed,
          Math.max(0.2, Math.min(1, (asciiCfg.intensity || 88) / 100)),
          calm,
          { glyphs: asciiCfg.glyphs || 'ascii', scale: asciiCfg.scale || 'normal' }
        );
      } catch (e) {}
    }
    // One timer callback per 50 ms window: the previous rAF+timer pair woke
    // the renderer twice per budget (~40/s) just to check state.
    if (!asciiCfg.paused) waitTimer = setTimeout(step, Math.max(1, 50 - (now - lastTick)));
  }

  function startLoop() {
    clearLoop();
    lastTick = 0;
    if (!asciiCfg) {
      bgCanvas.style.display = 'none';
      if (bgCanvas.width || bgCanvas.height) { bgCanvas.width = 0; bgCanvas.height = 0; }
      return;
    }
    bgCanvas.style.display = 'block';
    if (typeof window.drawAsciiScene !== 'function') { ensureEngine(); return; }
    measureCalmRect();
    if (!document.hidden && !winBlurred && !modalOpen()) waitTimer = setTimeout(step, 50);
  }

  const onVis = () => { if (!document.hidden && !winBlurred && !modalOpen() && asciiCfg && !asciiCfg.paused) startLoop(); };
  const onBlur = () => { winBlurred = true; clearLoop(); };
  const onWinFocus = () => { winBlurred = false; poll(); if (asciiCfg && !asciiCfg.paused) startLoop(); };
  const onResize = () => { if (asciiCfg && !document.hidden && !winBlurred) { measureCalmRect(); startLoop(); } };
  const onModal = () => {
    refreshModal();
    if (modalOpen()) { clearLoop(); return; }
    if (!document.hidden && !winBlurred && asciiCfg && !asciiCfg.paused) startLoop();
  };
  document.addEventListener('visibilitychange', onVis);
  window.addEventListener('blur', onBlur);
  window.addEventListener('resize', onResize);
  window.addEventListener('kore-modal-toggle', onModal);
  // Agent output mutates body continuously. A blind readModalOpen() per record
  // costs two document queries per mutation; only records that can add, remove
  // or hide an overlay may change the canvas cadence. Equivalent to the
  // "observers ignore irrelevant changes" rule used for Prism's observer.
  const isOverlayNode = n => n && n.nodeType === 1 && (
    n.id === 'koreBackdrop' ||
    (n.matches && n.matches(OVERLAY_SELECTOR)) ||
    (n.querySelector && n.querySelector(OVERLAY_SELECTOR))
  );
  const overlayObserver = new MutationObserver(records => {
    let relevant = false;
    for (const r of records) {
      if (r.type === 'attributes') {
        if (r.target.id === 'koreBackdrop') { relevant = true; break; }
        continue;
      }
      for (const n of r.addedNodes) if (isOverlayNode(n)) { relevant = true; break; }
      if (relevant) break;
      for (const n of r.removedNodes) if (isOverlayNode(n)) { relevant = true; break; }
      if (relevant) break;
    }
    if (!relevant) return;
    const was = overlayOpen;
    refreshModal();
    if (was !== overlayOpen) onModal();
  });
  overlayObserver.observe(document.body, { childList: true, attributes: true, attributeFilter: ['hidden'] });

  function paint(data) {
    if (!data || data.ok !== true || typeof data.id !== 'string' || typeof data.css !== 'string') return;
    const signature = data.id + data.css + (data.mascot || '') + JSON.stringify(data.ascii || null) + JSON.stringify(data.wallpaper || null) + JSON.stringify(data.prism || null);
    if (signature === last) return;
    last = signature;
    style.textContent = data.css;
    if (data.id === 'default') document.documentElement.removeAttribute('data-tc-theme');
    else document.documentElement.setAttribute('data-tc-theme', data.id);
    if (data.scheme === 'light' || data.scheme === 'dark') document.documentElement.setAttribute('data-color-scheme', data.scheme);
    else document.documentElement.removeAttribute('data-color-scheme');
    mascot.innerHTML = data.mascot || '';
    window.dispatchEvent(new Event('kore-theme-applied'));
    applyWallpaper(data.wallpaper || null);
    window.__opennexusLastPrism = data.prism || null;
    if (data.prism && typeof window.__opennexusPrismApply === 'function') window.__opennexusPrismApply(data.prism);
    asciiCfg = (data.wallpaper && data.wallpaper.enabled) ? null : (data.ascii || null);
    startLoop();
    revision = data.revision || '';
    try { localStorage.setItem(key, JSON.stringify(data)); }
    catch (e) {
      try { localStorage.setItem(key, JSON.stringify({ok:true,id:data.id,css:data.css,mascot:'',ascii:data.ascii||null,wallpaper:data.wallpaper||null,prism:data.prism||null,revision:''})); } catch (e) {}
    }
  }
  refreshModal();
  try { paint(JSON.parse(localStorage.getItem(key) || 'null')); } catch (e) {}
  async function poll() {
    if (pending || disposed) return;
    pending = true;
    controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 2500);
    try {
      const response = await fetch('http://127.0.0.1:__PORT__/appearance?rev=' + encodeURIComponent(revision), {
        headers: {'X-OpenNexus': '1'}, cache: 'no-store', signal: controller.signal
      });
      if (response.ok) { const data = await response.json(); if (!disposed) paint(data); }
    } catch (e) {} finally { clearTimeout(timeout); pending = false; }
  }
  const timer = setInterval(poll, 2000);
  window.addEventListener('focus', onWinFocus);
  poll();
  window.__opennexusTheme = {dispose() {
    disposed = true; clearInterval(timer); clearLoop();
    if (controller) controller.abort();
    releaseWallpaperBlob();
    overlayObserver.disconnect();
    window.removeEventListener('kore-composer-rect', onComposerRect);
    if (bgCanvas.width || bgCanvas.height) { bgCanvas.width = 0; bgCanvas.height = 0; }
    document.removeEventListener('visibilitychange', onVis);
    window.removeEventListener('blur', onBlur);
    window.removeEventListener('resize', onResize);
    window.removeEventListener('focus', onWinFocus);
    window.removeEventListener('kore-modal-toggle', onModal);
    wpBox.remove(); bgCanvas.remove(); style.remove(); mascot.remove();
    document.documentElement.removeAttribute('data-tc-theme');
    document.documentElement.removeAttribute('data-color-scheme');
    document.documentElement.removeAttribute('data-tc-wp');
  }};
})();
'''
