"""Obsidian Prism-inspired customization layer for OpenCode Desktop:
- Pixel-art animated mascots perched on the chat composer (single or duo, 8 characters)
- Interactive prism rim glow on the composer following cursor position
- Live token HUD pill + full Activity Heatmap & Per-Model Usage drawer (reads real opencode.db)
- Translucent home-screen activity widget compatible with all themes, ASCII scenes, and custom wallpapers
"""
from __future__ import annotations

PRISM_JS = r'''
(() => {
  if (window.__opennexusPrism) window.__opennexusPrism.dispose();
  let disposed = false;
  let cfg = {
    mascot_enabled: true,
    mascot_primary: 'clawd',
    mascot_secondary: 'cat',
    mascot_scale: 1.0,
    mascot_position: 'right',
    mascot_glow: true,
    prism_rim: true,
    hud_bar: true,
    home_widget: true,
  };
  let stats = null;
  let drawerOpen = false;
  let mouseX = -9999, mouseY = -9999;
  let typingUntil = 0;
  let winBlurred = false, scanQueued = false, moveQueued = false, lastScanAt = 0, scanTimer = 0;
  const modalVisible = () => !!document.querySelector('#koreBackdrop:not([hidden]),[data-component="dialog-v2"],[data-component="image-preview"]');

  const STYLE = document.createElement('style');
  STYLE.id = 'opennexus-prism-css';
  STYLE.textContent = `
    .nxp-mascot-dock,.nxp-hud-pill,.nxp-drawer,.nxp-home-card,[data-component=composer].nxp-rim-on{
      --nxp-bg:color-mix(in srgb,var(--kore-panel,var(--v2-background-bg-layer-01,#0f1218)) 88%,transparent);
      --nxp-card:var(--kore-raised,var(--v2-background-bg-layer-02,#151924));
      --nxp-line:color-mix(in srgb,var(--kore-muted,var(--v2-border-border-base,var(--border-base,rgba(148,163,184,.26)))) 32%,transparent);
      --nxp-text:var(--kore-text,var(--v2-text-text-base,var(--text-base,#e2e8f0)));
      --nxp-muted:var(--kore-muted,var(--v2-text-text-muted,var(--text-weak,#94a3b8)));
      --nxp-accent:var(--kore-accent,var(--v2-icon-icon-accent,var(--text-interactive-base,#a855f7)));
      --nxp-on-accent:var(--kore-on-accent,var(--v2-text-text-inverse,var(--text-on-brand-base,#0b131e)));
    }
    .nxp-mascot-dock{position:fixed;left:0;top:0;z-index:9985;display:none;align-items:flex-end;gap:6px;pointer-events:none;transition:opacity .2s ease}
    .nxp-pet{position:relative;pointer-events:auto;cursor:pointer;user-select:none;transition:transform .16s cubic-bezier(.22,1,.36,1)}
    .nxp-pet:hover{transform:translateY(-3px) scale(1.06)}
    .nxp-pet canvas{display:block;image-rendering:pixelated}
    .nxp-pet[data-glow="1"]::after{content:"";position:absolute;left:50%;bottom:-2px;width:120%;height:12px;transform:translateX(-50%);border-radius:50%;background:radial-gradient(ellipse,color-mix(in srgb,var(--nxp-accent) 55%,transparent),color-mix(in srgb,var(--nxp-accent) 22%,transparent) 55%,transparent 75%);pointer-events:none;z-index:-1;animation:nxpBreath 3.6s ease-in-out infinite}
    @keyframes nxpBreath{0%,100%{opacity:.65;transform:translateX(-50%) scale(.94)}50%{opacity:1;transform:translateX(-50%) scale(1.08)}}
    .nxp-spark{position:absolute;left:50%;top:-4px;font-size:11px;font-weight:700;pointer-events:none;color:var(--nxp-accent);animation:nxpSpark .75s ease-out forwards;text-shadow:0 0 8px currentColor}
    @keyframes nxpSpark{0%{opacity:1;transform:translate(-50%,0) scale(.7)}100%{opacity:0;transform:translate(var(--dx,0px),-26px) scale(1.25)}}

    [data-component=composer].nxp-anchor{position:relative}
    [data-component=composer].nxp-rim-on{position:relative}
    .nxp-rim-line{position:absolute;left:10px;right:10px;top:-1px;height:2px;border-radius:999px;pointer-events:none;z-index:15;opacity:.72;background:linear-gradient(90deg,transparent 0%,rgba(56,189,248,.85) 22%,var(--nxp-accent) 50%,rgba(244,114,182,.85) 78%,transparent 100%);filter:drop-shadow(0 0 6px color-mix(in srgb,var(--nxp-accent) 55%,transparent));transition:opacity .2s ease}
    .nxp-rim-spot{position:absolute;left:0;top:-2px;width:110px;height:4px;border-radius:999px;pointer-events:none;z-index:16;opacity:0;background:radial-gradient(ellipse,color-mix(in srgb,var(--nxp-text) 95%,transparent),color-mix(in srgb,var(--nxp-accent) 70%,transparent) 45%,transparent 75%);transform:translateX(-55px);transition:opacity .18s ease}

    .nxp-hud-pill{position:fixed;right:16px;bottom:12px;z-index:9990;display:inline-flex;align-items:center;gap:8px;padding:5px 11px;border-radius:999px;border:1px solid var(--nxp-line);background:var(--nxp-bg);color:var(--nxp-text);font-family:inherit;font-size:11.5px;font-weight:500;line-height:1.2;cursor:pointer;box-shadow:0 6px 20px rgba(0,0,0,.32);transition:transform .14s ease,border-color .16s ease}
    .nxp-hud-pill:hover{transform:translateY(-1px);border-color:var(--nxp-accent)}
    .nxp-hud-dot{width:8px;height:8px;border-radius:50%;background:linear-gradient(135deg,#38bdf8,var(--nxp-accent));box-shadow:0 0 8px color-mix(in srgb,var(--nxp-accent) 80%,transparent)}
    .nxp-hud-sep{opacity:.38}

    .nxp-drawer{position:fixed;right:16px;bottom:52px;z-index:9995;width:min(460px,calc(100vw - 32px));max-height:min(540px,calc(100vh - 80px));overflow:auto;padding:16px;border-radius:14px;border:1px solid var(--nxp-line);background:var(--nxp-card);color:var(--nxp-text);font-family:inherit;font-size:12.5px;font-weight:400;line-height:1.45;box-shadow:0 18px 48px rgba(0,0,0,.55)}
    .nxp-drawer-head{display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:12px}
    .nxp-drawer-head h3{margin:0;font-size:13.5px;font-weight:700;letter-spacing:.01em}
    .nxp-drawer-head button{border:1px solid var(--nxp-line);background:color-mix(in srgb,var(--nxp-text) 8%,transparent);color:var(--nxp-text);border-radius:8px;padding:3px 9px;font-size:11.5px;cursor:pointer}
    .nxp-drawer-head button:hover{background:color-mix(in srgb,var(--nxp-text) 14%,transparent)}
    .nxp-kpis{display:grid;grid-template-columns:repeat(4,1fr);gap:8px;margin-bottom:12px}
    .nxp-kpi{padding:8px 9px;border-radius:10px;background:color-mix(in srgb,var(--nxp-text) 6%,transparent);border:1px solid var(--nxp-line)}
    .nxp-kpi b{display:block;font-size:13.5px;font-weight:700;color:var(--nxp-text)}
    .nxp-kpi small{font-size:10.5px;color:var(--nxp-muted)}
    .nxp-sec-title{display:flex;align-items:center;justify-content:space-between;font-size:11.5px;font-weight:600;color:var(--nxp-muted);margin:10px 0 6px}
    .nxp-heat{display:grid;grid-template-rows:repeat(7,10px);grid-auto-flow:column;grid-auto-columns:10px;gap:3px;padding:8px;border-radius:10px;background:color-mix(in srgb,var(--nxp-text) 4%,transparent);border:1px solid var(--nxp-line);overflow-x:auto}
    .nxp-cell{width:10px;height:10px;border-radius:2.5px;background:color-mix(in srgb,var(--nxp-muted) 16%,transparent)}
    .nxp-cell[data-l="1"]{background:color-mix(in srgb,var(--nxp-accent) 28%,transparent)}
    .nxp-cell[data-l="2"]{background:color-mix(in srgb,var(--nxp-accent) 52%,transparent)}
    .nxp-cell[data-l="3"]{background:var(--nxp-accent)}
    .nxp-cell[data-l="4"]{background:color-mix(in srgb,var(--nxp-accent) 72%,var(--nxp-text));box-shadow:0 0 6px color-mix(in srgb,var(--nxp-accent) 60%,transparent)}
    .nxp-books{font-size:11.5px;color:var(--nxp-muted);margin-top:6px}
    .nxp-books strong{color:var(--nxp-accent)}
    .nxp-models{display:flex;flex-direction:column;gap:8px;margin-top:6px}
    .nxp-m-row{display:flex;flex-direction:column;gap:3px}
    .nxp-m-top{display:flex;justify-content:space-between;gap:8px;font-size:11.5px}
    .nxp-m-name{font-weight:600;color:var(--nxp-text);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
    .nxp-m-meta{color:var(--nxp-muted);white-space:nowrap}
    .nxp-m-track{height:6px;border-radius:999px;background:color-mix(in srgb,var(--nxp-muted) 18%,transparent);overflow:hidden}
    .nxp-m-fill{height:100%;border-radius:999px;background:linear-gradient(90deg,#38bdf8,var(--nxp-accent),#ec4899)}

    .nxp-home-card{margin:14px auto 0;width:min(680px,92%);padding:14px 16px;border-radius:14px;border:1px solid var(--nxp-line);background:var(--nxp-bg);color:var(--nxp-text);font-family:inherit;font-size:12px;font-weight:400;line-height:1.4;display:grid;grid-template-columns:1.15fr 1fr;gap:14px;box-shadow:0 10px 30px rgba(0,0,0,.22)}
    @media(max-width:680px){.nxp-home-card{grid-template-columns:1fr}}
  `;
  document.head.appendChild(STYLE);

  // ---- Pixel-art mascot renderer (8 characters, clean 16x13 grid) ----
  const PET_PALS = {
    clawd:  { '#': '#d97757', s: '#b55c3f', o: '#141413', a: '#f0a689', h: '#8b5e3c' },
    cat:    { '#': '#947fd6', s: '#7059b8', o: '#141413', a: '#d6c8ff', h: '#f472b6' },
    dragon: { '#': '#cbd5e1', s: '#8fa1c0', o: '#1e1936', a: '#38bdf8', h: '#a855f7' },
    whale:  { '#': '#4e8cff', s: '#2f63d6', o: '#141413', a: '#bae6fd', h: '#38bdf8' },
    cowboy: { '#': '#d97757', s: '#b55c3f', o: '#141413', a: '#f5c26b', h: '#8b5e3c' },
    shades: { '#': '#e0896b', s: '#ba664a', o: '#111827', a: '#38bdf8', h: '#111827' },
    wizard: { '#': '#8a74cf', s: '#654ea8', o: '#141413', a: '#fde047', h: '#4c1d95' },
    bloub:  { '#': '#ff4b6e', s: '#cc294b', o: '#141413', a: '#ffd1dc', h: '#fbbf24' },
  };

  // Character identity stays, but the tones follow the active theme accent.
  const colorProbe = document.createElement('canvas').getContext('2d');
  function cssColorToHex(value) {
    colorProbe.fillStyle = '#a855f7';
    colorProbe.fillStyle = String(value || '').trim();
    const parsed = colorProbe.fillStyle;
    if (parsed[0] === '#') {
      if (parsed.length === 4) return '#' + parsed[1] + parsed[1] + parsed[2] + parsed[2] + parsed[3] + parsed[3];
      return parsed.slice(0, 7);
    }
    const match = /rgba?\(([^)]+)\)/.exec(parsed);
    if (!match) return '#a855f7';
    const nums = match[1].split(',').map(Number);
    return '#' + nums.slice(0, 3).map(n => Math.max(0, Math.min(255, Math.round(n || 0))).toString(16).padStart(2, '0')).join('');
  }
  function mixHex(a, b, t) {
    const pa = parseInt(a.slice(1), 16), pb = parseInt(b.slice(1), 16);
    return '#' + [16, 8, 0].map(shift => {
      const av = (pa >> shift) & 255, bv = (pb >> shift) & 255;
      return Math.round(av + (bv - av) * t).toString(16).padStart(2, '0');
    }).join('');
  }
  // Reading a custom property forces a style recalculation; the accent only
  // changes when the theme changes, so cache it and invalidate on that event.
  let cachedAccent = '';
  const invalidateAccent = () => { cachedAccent = ''; };
  window.addEventListener('kore-theme-applied', invalidateAccent);
  function themePetPalette(kind) {
    const base = PET_PALS[kind] || PET_PALS.clawd;
    const accent = cachedAccent || (cachedAccent = cssColorToHex(getComputedStyle(mascotDock).getPropertyValue('--nxp-accent')));
    return {
      '#': mixHex(base['#'], accent, 0.55),
      s: mixHex(base.s, accent, 0.62),
      o: base.o,
      a: mixHex(base.a, accent, 0.72),
      h: mixHex(base.h, accent, 0.50),
    };
  }

  function getSprite(kind, blink, step, jump) {
    const base = [
      '................',
      '................',
      '..############..',
      '..############..',
      '..##o######o##..',
      '..##o######o##..',
      '..############..',
      '################',
      '################',
      '..############..',
      '...#.#....#.#...',
      '...#.#....#.#...',
      '................',
    ];
    let g = base.map(r => r.split(''));
    if (kind === 'cat') {
      g[1][2] = '#'; g[1][3] = '#'; g[1][12] = '#'; g[1][13] = '#';
      g[0][2] = 's'; g[0][13] = 's';
      g[6][14] = '#'; g[5][15] = '#'; g[4][15] = 'a';
      g[7][0] = '.'; g[7][1] = '.'; g[8][0] = '.'; g[8][1] = '.';
    } else if (kind === 'dragon') {
      g[0][3] = 'h'; g[1][3] = 'h'; g[0][12] = 'h'; g[1][12] = 'h';
      g[6][5] = 'a'; g[6][6] = 'a'; g[6][9] = 'a'; g[6][10] = 'a';
      g[7][5] = 'a'; g[7][6] = 'a'; g[7][9] = 'a'; g[7][10] = 'a';
      g[5][15] = 'h'; g[6][14] = 's';
    } else if (kind === 'whale') {
      g[0][7] = 'a'; g[0][8] = 'a'; g[1][6] = 'a'; g[1][9] = 'a';
      g[8][4] = 'a'; g[8][5] = 'a'; g[8][6] = 'a'; g[8][7] = 'a'; g[8][8] = 'a'; g[8][9] = 'a'; g[8][10] = 'a'; g[8][11] = 'a';
    } else if (kind === 'cowboy') {
      for (let x = 4; x <= 11; x++) g[0][x] = 'h';
      for (let x = 1; x <= 14; x++) g[1][x] = 'h';
      g[1][7] = 'a'; g[1][8] = 'a';
    } else if (kind === 'shades') {
      for (let x = 3; x <= 12; x++) g[4][x] = 'h';
      for (let x = 3; x <= 6; x++) g[5][x] = 'h';
      for (let x = 9; x <= 12; x++) g[5][x] = 'h';
      g[4][4] = 'a'; g[4][10] = 'a';
    } else if (kind === 'wizard') {
      g[0][7] = 'h'; g[0][8] = 'h';
      for (let x = 5; x <= 10; x++) g[1][x] = 'h';
      g[1][7] = 'a';
      for (let x = 2; x <= 13; x++) g[2][x] = 'h';
    } else if (kind === 'bloub') {
      g[1][4] = '#'; g[1][11] = '#';
      g[6][3] = 'a'; g[6][12] = 'a';
      g[0][7] = 'h'; g[0][8] = 'h';
    }
    // Blink
    if (blink && kind !== 'shades') {
      g[4][4] = '#'; g[4][11] = '#';
      g[5][4] = 's'; g[5][11] = 's';
    }
    // Walk/bob legs
    if (jump) {
      g[10] = '................'.split('');
      g[11] = '...#.#....#.#...'.split('');
    } else if (step % 2 === 1) {
      g[11][3] = '.'; g[11][12] = '.';
    }
    return g;
  }

  function drawPet(canvas, kind, blink, step, jump, scale, palette) {
    const px = Math.max(2, Math.round(3 * scale));
    const w = 16 * px, h = 13 * px;
    if (canvas.width !== w || canvas.height !== h) {
      canvas.width = w; canvas.height = h;
      canvas.style.width = w + 'px'; canvas.style.height = h + 'px';
    }
    const ctx = canvas.getContext('2d');
    ctx.clearRect(0, 0, w, h);
    const pal = palette || PET_PALS[kind] || PET_PALS.clawd;
    const grid = getSprite(kind, blink, step, jump);
    const dy = jump ? -px : (step % 4 === 2 ? -1 : 0);
    for (let y = 0; y < grid.length; y++) {
      const row = grid[y];
      for (let x = 0; x < row.length; x++) {
        const ch = row[x];
        if (ch === '.' || !pal[ch]) continue;
        ctx.fillStyle = pal[ch];
        ctx.fillRect(x * px, y * px + dy, px, px);
      }
    }
  }

  function fmtTok(n) {
    n = Number(n) || 0;
    if (n >= 1e9) return (n / 1e9).toFixed(2) + 'B';
    if (n >= 1e6) return (n / 1e6).toFixed(1) + 'M';
    if (n >= 1e3) return (n / 1e3).toFixed(1) + 'k';
    return String(Math.round(n));
  }

  function escHtml(s) {
    return String(s || '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  }

  // ---- HUD pill + drawer ----
  const pill = document.createElement('button');
  pill.type = 'button';
  pill.className = 'nxp-hud-pill';
  pill.style.display = 'none';
  pill.title = 'Uso de tokens, modelos e atividade (OpenNexus)';
  document.body.appendChild(pill);

  const drawer = document.createElement('div');
  drawer.className = 'nxp-drawer';
  drawer.style.display = 'none';
  document.body.appendChild(drawer);

  pill.addEventListener('click', (e) => {
    e.stopPropagation();
    drawerOpen = !drawerOpen;
    drawer.style.display = drawerOpen ? 'block' : 'none';
    if (drawerOpen) { drawer.dataset.h = ''; renderDrawer(); fetchStats(false); }
  });

  drawer.addEventListener('click', (e) => {
    const btn = e.target && e.target.closest ? e.target.closest('button') : null;
    if (!btn) return;
    if (btn.hasAttribute('data-nxp-close')) {
      e.preventDefault();
      e.stopPropagation();
      drawerOpen = false;
      drawer.style.display = 'none';
    } else if (btn.hasAttribute('data-nxp-ref')) {
      e.preventDefault();
      e.stopPropagation();
      btn.textContent = 'Atualizando…';
      btn.disabled = true;
      fetchStats(true).finally(() => {
        if (drawerOpen) { drawer.dataset.h = ''; renderDrawer(); }
      });
    }
  });

  function renderPill() {
    if (!cfg.hud_bar || !stats || !stats.available) {
      if (pill.dataset.h) { pill.dataset.h = ''; pill.replaceChildren(); }
      pill.style.display = 'none';
      return;
    }
    const t = stats.totals || {};
    const html =
      '<span class="nxp-hud-dot"></span>' +
      '<span>' + (t.avg_tps ? t.avg_tps + ' tok/s' : 'OpenCode') + '</span>' +
      '<span class="nxp-hud-sep">·</span>' +
      '<span>Cache ' + (t.cache_hit_pct || 0) + '%</span>' +
      '<span class="nxp-hud-sep">·</span>' +
      '<span>Hoje ' + fmtTok(t.today_tokens) + '</span>';
    if (pill.dataset.h !== html) { pill.dataset.h = html; pill.innerHTML = html; }
    pill.style.display = 'inline-flex';
  }

  function buildUsageInnerHtml(compact) {
    if (!stats || !stats.available) {
      return '<div style="opacity:.75">Sem dados de uso registrados ainda no OpenCode.</div>';
    }
    const t = stats.totals || {};
    const sk = stats.streak || {};
    const heat = (stats.heatmap || []).map(c =>
      '<i class="nxp-cell" data-l="' + c.level + '" title="' + escHtml(c.date + ' · ' + fmtTok(c.tokens) + ' tokens · ' + c.messages + ' msgs') + '"></i>'
    ).join('');
    const models = (stats.models || []).slice(0, compact ? 4 : 8).map(m =>
      '<div class="nxp-m-row">' +
        '<div class="nxp-m-top"><span class="nxp-m-name">' + escHtml(m.id) + '</span><span class="nxp-m-meta">' + fmtTok(m.total) + ' (' + m.pct + '%) · ' + m.avg_tps + ' tok/s</span></div>' +
        '<div class="nxp-m-track"><div class="nxp-m-fill" style="width:' + Math.max(3, Math.min(100, m.pct)) + '%"></div></div>' +
      '</div>'
    ).join('') || '<div style="opacity:.6">Nenhum modelo registrado ainda.</div>';

    if (compact) {
      return (
        '<div>' +
          '<div class="nxp-sec-title"><span>Atividade (12 semanas)</span><span>' + (sk.active_days || 0) + ' dias · streak ' + (sk.current || 0) + 'd</span></div>' +
          '<div class="nxp-heat">' + heat + '</div>' +
          '<div class="nxp-books">Equivalente a <strong>' + (t.books || 0) + ' livros</strong> · ' + fmtTok(t.total) + ' tokens · Cache ' + (t.cache_hit_pct || 0) + '%</div>' +
        '</div>' +
        '<div>' +
          '<div class="nxp-sec-title"><span>Uso por modelo</span><span>' + (t.avg_tps || 0) + ' tok/s</span></div>' +
          '<div class="nxp-models">' + models + '</div>' +
        '</div>'
      );
    }
    return (
      '<div class="nxp-drawer-head"><h3>Uso de Tokens & Atividade</h3><div style="display:flex;gap:6px"><button type="button" data-nxp-ref>Atualizar</button><button type="button" data-nxp-close>Fechar</button></div></div>' +
      '<div class="nxp-kpis">' +
        '<div class="nxp-kpi"><b>' + fmtTok(t.total) + '</b><small>Total tokens</small></div>' +
        '<div class="nxp-kpi"><b>' + (sk.current || 0) + 'd</b><small>Streak (' + (sk.active_days || 0) + ' ativos)</small></div>' +
        '<div class="nxp-kpi"><b>' + (t.avg_tps || 0) + '</b><small>TPS médio</small></div>' +
        '<div class="nxp-kpi"><b>' + (t.cache_hit_pct || 0) + '%</b><small>Cache hit</small></div>' +
      '</div>' +
      '<div class="nxp-sec-title"><span>Heatmap diário (84 dias)</span><span>Hoje: ' + fmtTok(t.today_tokens) + '</span></div>' +
      '<div class="nxp-heat">' + heat + '</div>' +
      '<div class="nxp-books">Equivalente a <strong>' + (t.books || 0) + ' livros escritos</strong> · ' + (t.messages || 0) + ' respostas em ' + (t.sessions || 0) + ' sessões · TTFT ' + (t.avg_ttft_ms || 0) + 'ms</div>' +
      '<div class="nxp-sec-title" style="margin-top:12px"><span>Tokens por modelo</span><span>In ' + fmtTok(t.input) + ' · Out ' + fmtTok(t.output) + ' · Reas ' + fmtTok(t.reasoning) + '</span></div>' +
      '<div class="nxp-models">' + models + '</div>'
    );
  }

  function renderDrawer() {
    if (!drawerOpen) return;
    const html = buildUsageInnerHtml(false);
    if (drawer.dataset.h !== html) {
      drawer.dataset.h = html;
      drawer.innerHTML = html;
    }
  }

  // ---- Composer mount (fixed body mascot dock + prism rim) & Home widget ----
  const petSlots = [];
  let petStep = 0;
  const mascotDock = document.createElement('div');
  mascotDock.className = 'nxp-mascot-dock';
  document.body.appendChild(mascotDock);

  function prunePets() {
    for (let i = petSlots.length - 1; i >= 0; i--) {
      const s = petSlots[i];
      if (!s.cv.isConnected) {
        s.cv.width = 0; s.cv.height = 0;
        petSlots.splice(i, 1);
      }
    }
  }

  function clearDock(dock) {
    if (!dock) return;
    dock.querySelectorAll('canvas').forEach(cv => { cv.width = 0; cv.height = 0; });
    dock.replaceChildren();
    prunePets();
  }

  let composerNode = null, composerRect = null;
  function findVisibleComposer() {
    if (composerNode && composerNode.isConnected) return composerNode;
    const list = document.querySelectorAll('[data-component=composer]');
    for (let i = 0; i < list.length; i++) {
      const r = list[i].getBoundingClientRect();
      if (r.width > 40 && r.height > 20) { composerNode = list[i]; return composerNode; }
    }
    return null;
  }
  function measureComposer() {
    const comp = findVisibleComposer();
    if (!comp) {
      composerRect = null; window.__koreComposerRect = null;
      window.dispatchEvent(new CustomEvent('kore-composer-rect', { detail: null }));
      return null;
    }
    composerRect = comp.getBoundingClientRect();
    window.__koreComposerRect = {
      l: composerRect.left, r: composerRect.right, t: composerRect.top,
      w: composerRect.width, h: composerRect.height, at: performance.now(),
    };
    // The ASCII loop consumes this instead of measuring layout every tick.
    window.dispatchEvent(new CustomEvent('kore-composer-rect', { detail: window.__koreComposerRect }));
    return composerRect;
  }

  function positionMascotDock() {
    if (disposed || !cfg.mascot_enabled) {
      mascotDock.style.display = 'none';
      return;
    }
    const comp = findVisibleComposer();
    if (!comp) {
      mascotDock.style.display = 'none';
      return;
    }
    const r = composerRect || measureComposer();
    if (!r || r.width <= 0 || r.height <= 0 || r.bottom < 0 || r.top > window.innerHeight) {
      mascotDock.style.display = 'none';
      return;
    }
    mascotDock.style.display = 'flex';
    const dockW = mascotDock.offsetWidth || 60;
    const dockH = mascotDock.offsetHeight || 39;
    const pos = cfg.mascot_position || 'right';
    let left = r.right - dockW - 18;
    if (pos === 'left') left = r.left + 18;
    else if (pos === 'center') left = r.left + (r.width - dockW) / 2;
    left = Math.max(8, Math.min(window.innerWidth - dockW - 8, left));
    const top = Math.max(4, r.top - dockH + 5);
    // transform avoids layout shifts; left/top on a fixed element still reflow.
    mascotDock.style.transform = 'translate(' + Math.round(left) + 'px,' + Math.round(top) + 'px)';
  }

  function syncMascots() {
    if (!cfg.mascot_enabled) {
      if (mascotDock.dataset.sig) {
        mascotDock.dataset.sig = '';
        clearDock(mascotDock);
      }
      mascotDock.style.display = 'none';
      return;
    }
    const desired = [cfg.mascot_primary || 'clawd'];
    if (cfg.mascot_secondary && cfg.mascot_secondary !== 'none') desired.push(cfg.mascot_secondary);
    const sig = desired.join(',') + '|' + cfg.mascot_position + '|' + cfg.mascot_scale + '|' + (cfg.mascot_glow ? 1 : 0);
    if (mascotDock.dataset.sig !== sig) {
      mascotDock.dataset.sig = sig;
      clearDock(mascotDock);
      desired.forEach((kind, idx) => {
        const wrap = document.createElement('div');
        wrap.className = 'nxp-pet';
        wrap.setAttribute('data-glow', cfg.mascot_glow ? '1' : '0');
        wrap.title = kind.toUpperCase() + ' · Clique para interagir';
        const cv = document.createElement('canvas');
        wrap.appendChild(cv);
        const slot = { cv, wrap, kind, jumpUntil: 0, phase: idx * 3 };
        wrap.addEventListener('click', () => {
          slot.jumpUntil = performance.now() + 650;
          const sp = document.createElement('span');
          sp.className = 'nxp-spark';
          sp.textContent = idx === 0 ? '✦' : '♥';
          sp.style.setProperty('--dx', ((Math.random() - 0.5) * 28).toFixed(0) + 'px');
          wrap.appendChild(sp);
          setTimeout(() => sp.remove(), 780);
        });
        mascotDock.appendChild(wrap);
        petSlots.push(slot);
        drawPet(cv, kind, false, 0, false, cfg.mascot_scale || 1.0, themePetPalette(kind));
      });
    }
    positionMascotDock();
  }

  function mountComposer(comp) {
    if (!comp || !comp.isConnected) return;
    comp.classList.add('nxp-anchor');
    // Prism rim
    let rim = comp.querySelector(':scope > .nxp-rim-line');
    let spot = comp.querySelector(':scope > .nxp-rim-spot');
    if (cfg.prism_rim) {
      comp.classList.add('nxp-rim-on');
      if (!rim) {
        rim = document.createElement('div');
        rim.className = 'nxp-rim-line';
        comp.appendChild(rim);
      }
      if (!spot) {
        spot = document.createElement('div');
        spot.className = 'nxp-rim-spot';
        comp.appendChild(spot);
      }
    } else {
      comp.classList.remove('nxp-rim-on');
      if (rim) rim.remove();
      if (spot) spot.remove();
    }
  }

  function mountHomeWidget() {
    const wm = document.querySelector('[data-component=new-session-wordmark]');
    const existing = document.querySelector('.nxp-home-card');
    if (!cfg.home_widget || !wm || !stats || !stats.available) {
      if (existing) existing.remove();
      return;
    }
    const host = wm.parentElement;
    if (!host) return;
    let card = existing;
    if (!card || card.parentElement !== host) {
      if (card) card.remove();
      card = document.createElement('div');
      card.className = 'nxp-home-card';
      host.insertBefore(card, wm.nextSibling);
    }
    const html = buildUsageInnerHtml(true);
    if (card.dataset.h !== html) {
      card.dataset.h = html;
      card.innerHTML = html;
    }
  }

  function scan() {
    if (disposed) return;
    measureComposer();
    document.querySelectorAll('[data-component=composer]').forEach(mountComposer);
    syncMascots();
    mountHomeWidget();
    renderPill();
    renderDrawer();
  }

  // ---- Animation tick (10fps pixel-art beat, paused when hidden/unfocused) ----
  // Repositioning happens on throttled scans/resizes, never in this draw loop:
  // getBoundingClientRect() here was the main forced-reflow source in the trace.
  const petTimer = setInterval(() => {
    if (disposed || document.hidden || winBlurred || modalVisible() || !cfg.mascot_enabled) return;
    if (!petSlots.length) return;
    petStep++;
    const now = performance.now();
    for (let i = petSlots.length - 1; i >= 0; i--) {
      const s = petSlots[i];
      if (!s.cv.isConnected) { s.cv.width = 0; s.cv.height = 0; petSlots.splice(i, 1); continue; }
      const blink = ((petStep + s.phase) % 34) === 0;
      const jump = now < s.jumpUntil || (now < typingUntil && ((petStep + s.phase) % 4 === 0));
      drawPet(s.cv, s.kind, blink, petStep + s.phase, jump, cfg.mascot_scale || 1.0, themePetPalette(s.kind));
    }
  }, 120);

  function paintRimSpot() {
    moveQueued = false;
    if (disposed || !cfg.prism_rim || document.hidden || winBlurred || modalVisible()) return;
    document.querySelectorAll('[data-component=composer].nxp-rim-on').forEach(comp => {
      const spot = comp.querySelector(':scope > .nxp-rim-spot');
      if (!spot) return;
      const r = comp.getBoundingClientRect();
      const near = mouseX >= r.left - 80 && mouseX <= r.right + 80 && mouseY >= r.top - 90 && mouseY <= r.bottom + 40;
      if (near) {
        const lx = Math.max(20, Math.min(r.width - 20, mouseX - r.left));
        spot.style.transform = 'translateX(' + (lx - 55) + 'px)';
        spot.style.opacity = '0.92';
        // Promote only while moving (MDN: toggle will-change, don't keep it on).
        spot.style.willChange = 'transform';
      } else if (spot.style.opacity !== '0') {
        spot.style.opacity = '0';
        spot.style.willChange = 'auto';
      }
    });
  }

  const onMove = (e) => {
    if (!cfg.prism_rim || document.hidden || winBlurred) return;
    mouseX = e.clientX; mouseY = e.clientY;
    if (!moveQueued) { moveQueued = true; requestAnimationFrame(paintRimSpot); }
  };
  const onKey = (e) => {
    if (e.key === 'Escape' && drawerOpen) {
      drawerOpen = false;
      drawer.style.display = 'none';
      return;
    }
    if (e.target && e.target.closest && e.target.closest('[data-component=composer]')) {
      typingUntil = performance.now() + 900;
      queueScan();
    }
  };
  const onBlur = () => { winBlurred = true; };
  const onFocus = () => { winBlurred = false; queueScan(); };
  const onViewport = () => { if (!disposed && cfg.mascot_enabled) queueScan(); };
  window.addEventListener('mousemove', onMove, { passive: true });
  window.addEventListener('keydown', onKey, { passive: true });
  window.addEventListener('blur', onBlur);
  window.addEventListener('focus', onFocus);
  window.addEventListener('resize', onViewport, { passive: true });
  window.addEventListener('scroll', onViewport, { capture: true, passive: true });

  // ---- Poll prism config + real usage stats (only when active) ----
  async function fetchStats(force) {
    if (disposed || (!force && (document.hidden || winBlurred))) return;
    try {
      const r = await fetch('http://127.0.0.1:__PORT__/usage/stats' + (force ? '?force=1' : ''), {
        headers: { 'X-OpenNexus': '1' }, cache: 'no-store'
      });
      if (r.ok) {
        const d = await r.json();
        if (!disposed && d && d.ok) { stats = d; renderPill(); renderDrawer(); mountHomeWidget(); }
      }
    } catch (e) {}
  }

  function applyConfig(next) {
    if (!next || typeof next !== 'object') return;
    cfg = Object.assign({}, cfg, next);
    queueScan();
  }

  // A full scan re-reads composer geometry and rewrites the HUD. The trace
  // showed 429 scans in 10 s; cap it at one per 400 ms.
  function queueScan() {
    if (disposed || scanQueued || document.hidden) return;
    scanQueued = true;
    const wait = Math.max(0, 400 - (performance.now() - lastScanAt));
    scanTimer = setTimeout(() => {
      scanQueued = false;
      if (disposed) return;
      lastScanAt = performance.now();
      scan();
    }, wait);
  }

  window.__opennexusPrismApply = applyConfig;
  if (window.__opennexusLastPrism) applyConfig(window.__opennexusLastPrism);

  // One throttled scan per burst of childList changes. The old observer
  // iterated every added/removed node with matches()/querySelector() on each
  // chat delta; that scan itself was the hot path. Check only the mutation
  // target (O(records)) to ignore our own HUD writes and avoid a feedback loop.
  const SELF_SELECTOR = '#koreBackdrop,[data-component="dialog-v2"],[data-component="image-preview"],[class*="nxp-"]';
  const mo = new MutationObserver(records => {
    if (records.some(r => r.target && r.target.nodeType === 1 && r.target.closest && r.target.closest(SELF_SELECTOR))) return;
    queueScan();
  });
  mo.observe(document.documentElement, { childList: true, subtree: true });
  const statsTimer = setInterval(() => fetchStats(false), 20000);
  fetchStats(true);
  scan();

  window.__opennexusPrism = {
    apply: applyConfig,
    dispose() {
      disposed = true;
      mo.disconnect();
      clearTimeout(scanTimer);
      window.removeEventListener('kore-theme-applied', invalidateAccent);
      clearInterval(petTimer);
      clearInterval(statsTimer);
      window.removeEventListener('mousemove', onMove);
      window.removeEventListener('keydown', onKey);
      window.removeEventListener('blur', onBlur);
      window.removeEventListener('focus', onFocus);
      window.removeEventListener('resize', onViewport);
      window.removeEventListener('scroll', onViewport, { capture: true });
      petSlots.forEach(s => { if (s.cv) { s.cv.width = 0; s.cv.height = 0; } });
      petSlots.length = 0;
      mascotDock.remove();
      STYLE.remove();
      pill.remove();
      drawer.remove();
      document.querySelectorAll('.nxp-mascot-dock,.nxp-rim-line,.nxp-rim-spot,.nxp-home-card').forEach(el => el.remove());
      document.querySelectorAll('.nxp-rim-on,.nxp-anchor').forEach(el => el.classList.remove('nxp-rim-on', 'nxp-anchor'));
      window.__opennexusPrism = null;
      window.__opennexusPrismApply = null;
    },
  };
})();
'''
