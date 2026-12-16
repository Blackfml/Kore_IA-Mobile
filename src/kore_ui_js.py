"""Native-grade Kore UI, Themes/ASCII/Mascots/Media runtime, and wordmark injected inside OpenCode Desktop."""
from __future__ import annotations

import json

import kore_brand
from kore_common import DAEMON_HOST, DAEMON_PORT, VERSION, load_settings


def build_kore_bundle_js() -> str:
    """Assemble the complete live runtime served at http://127.0.0.1:41990/kore.js."""
    from opennexus_ascii_engine import ASCII_SCENES_JS
    from opennexus_prism_js import PRISM_JS
    from opennexus_spotify_js import SPOTIFY_JS
    from opennexus_themes import THEME_JS

    base_url = f"http://{DAEMON_HOST}:{DAEMON_PORT}"
    port_str = str(DAEMON_PORT)
    cfg = load_settings()
    wm_css = kore_brand.wordmark_css() if cfg.get("kore_wordmark", True) else ""

    raw_ui_js = (
        _KORE_NATIVE_UI_JS
        .replace("__KORE_BASE__", base_url)
        .replace("__KORE_VERSION__", VERSION)
        .replace("__KORE_WORDMARK_CSS__", json.dumps(wm_css))
    )
    ui_js = "\n".join(
        line.lstrip()
        for line in raw_ui_js.splitlines()
        if line.strip() and not line.lstrip().startswith("//")
    )

    # Electron performance guide: defer non-critical work so the first paint
    # of the renderer is not blocked by parsing/initializing optional modules.
    idle = "(window.requestIdleCallback || function (fn) { return setTimeout(fn, 1); })"
    parts = [
        ui_js,
        "if (typeof window.drawAsciiScene !== 'function') { try { (function() {\n" + ASCII_SCENES_JS + "\n})(); } catch (e) { console.error('[Kore ASCII]', e); } }",
        "try {\n" + THEME_JS.replace("__PORT__", port_str) + "\n} catch (e) { console.error('[Kore Theme]', e); }",
        "try {\n" + idle + "(() => {\n" + PRISM_JS.replace("__PORT__", port_str) + "\n}); } catch (e) { console.error('[Kore Prism]', e); }",
        "try {\n" + idle + "(() => {\n" + SPOTIFY_JS.replace("__PORT__", port_str) + "\n}); } catch (e) { console.error('[Kore Media]', e); }",
    ]
    return "\n;\n".join(parts)


_KORE_NATIVE_UI_JS = r'''
(() => {
  if (window.__koreMounted && window.__koreDispose) {
    try { window.__koreDispose(); } catch (e) {}
  }
  window.__koreMounted = true;
  const BASE = '__KORE_BASE__';
  const VERSION = '__KORE_VERSION__';
  const WORDMARK_CSS = __KORE_WORDMARK_CSS__;

  let wmStyle = document.getElementById('kore-wordmark-style');
  if (!wmStyle) {
    wmStyle = document.createElement('style');
    wmStyle.id = 'kore-wordmark-style';
    document.head.appendChild(wmStyle);
  }
  wmStyle.textContent = WORDMARK_CSS || '';

  const style = document.createElement('style');
  style.id = 'kore-core-style';
  style.textContent = `
  .kr-nav-item{display:flex;align-items:center;gap:9px;width:100%;padding:6px 8px;margin-top:2px;border:0;border-radius:8px;background:transparent;color:var(--text-weak,#9aa3b2);font-family:inherit;font-size:13px;font-weight:500;line-height:1.35;cursor:pointer;text-align:left;transition:background .14s,color .14s}
  .kr-nav-item:hover{background:var(--surface-base-hover,rgba(255,255,255,.06));color:var(--text-base,#eef1f7)}
  .kr-nav-icon{width:15px;height:15px;display:grid;place-items:center;flex:none;color:var(--text-interactive-base,#96a8ff)}
  .kr-nav-dot{width:6px;height:6px;border-radius:50%;margin-left:auto;background:var(--v2-state-text-success,var(--text-success,#4ade80));box-shadow:0 0 6px var(--v2-state-text-success,var(--text-success,#4ade80))}
  .kr-nav-dot[data-phase="rotating"]{background:var(--v2-state-text-warning,var(--text-warning,#fbbf24));box-shadow:0 0 6px var(--v2-state-text-warning,var(--text-warning,#fbbf24));animation:krPulse 1s infinite}
  .kr-nav-dot[data-phase="paused"],.kr-nav-dot[data-phase="offline"]{background:var(--v2-state-text-danger,var(--text-critical,#f87171));box-shadow:0 0 6px var(--v2-state-text-danger,var(--text-critical,#f87171))}
  .kr-fab{position:fixed;left:14px;bottom:14px;z-index:2147482400;display:inline-flex;align-items:center;gap:7px;height:30px;padding:0 11px;border-radius:9px;border:1px solid var(--border-base,rgba(255,255,255,.1));background:color-mix(in srgb,var(--surface-raised-base,#13161e) 90%,transparent);color:var(--text-base,#eef1f7);font-family:inherit;font-size:12px;font-weight:600;line-height:1.2;cursor:pointer;box-shadow:0 8px 24px rgba(0,0,0,.4);transition:border-color .15s,background .15s}
  .kr-fab:hover{border-color:var(--text-interactive-base,#96a8ff)}
  .kr-fab[hidden]{display:none!important}
  .kr-backdrop{position:fixed;inset:0;z-index:2147482900;background:color-mix(in srgb,var(--kore-deep,var(--v2-background-bg-deep,#04060b)) 74%,transparent);display:grid;place-items:center;padding:20px;animation:krFade .14s ease-out}
  .kr-backdrop[hidden]{display:none!important}
  .kr-modal{--kr-bg:var(--kore-deep,var(--background-strong,#0c0e14));--kr-panel:var(--kore-panel,var(--surface-raised-base,#13161f));--kr-elev:var(--kore-raised,var(--surface-raised-strong,#1a1e2a));--kr-line:var(--border-base,rgba(255,255,255,.09));--kr-text:var(--kore-text,var(--text-base,#eef1f7));--kr-muted:var(--kore-muted,var(--text-weak,#8f98ab));--kr-accent:var(--kore-accent,var(--text-interactive-base,#96a8ff));--kr-on-accent:var(--kore-on-accent,var(--text-on-brand-base,#090b10));--kr-warn:var(--v2-state-text-warning,var(--text-warning,#fbbf24));--kr-ok:var(--v2-state-text-success,var(--text-success,#4ade80));width:min(940px,94vw);height:min(680px,88vh);display:grid;grid-template-columns:214px 1fr;border-radius:16px;background:var(--kr-bg);border:1px solid var(--kr-line);box-shadow:0 32px 90px rgba(0,0,0,.72),inset 0 1px rgba(255,255,255,.06);color:var(--kr-text);overflow:hidden;font-family:inherit;font-size:13px;line-height:1.45}
  .kr-modal *{box-sizing:border-box}
  .kr-side{background:color-mix(in srgb,var(--kr-panel) 84%,transparent);border-right:1px solid var(--kr-line);padding:16px 12px;display:flex;flex-direction:column;gap:4px}
  .kr-brand{display:flex;align-items:center;gap:9px;padding:4px 8px 14px;border-bottom:1px solid var(--kr-line);margin-bottom:8px}
  .kr-logo{width:26px;height:26px;border-radius:8px;display:grid;place-items:center;background:var(--kr-accent);color:var(--kr-on-accent);font-weight:800;font-size:14px}
  .kr-brand-name{font-size:15px;font-weight:700;letter-spacing:-.2px}
  .kr-brand-ver{margin-left:auto;font-size:10px;color:var(--kr-muted);padding:2px 6px;border-radius:999px;border:1px solid var(--kr-line)}
  .kr-side-btn{display:flex;align-items:center;gap:9px;width:100%;padding:8px 10px;border:0;border-radius:9px;background:transparent;color:var(--kr-muted);font-family:inherit;font-size:12.5px;font-weight:500;line-height:1.2;cursor:pointer;text-align:left;transition:background .14s,color .14s}
  .kr-side-btn:hover{background:color-mix(in srgb,var(--kr-text) 8%,transparent);color:var(--kr-text)}
  .kr-side-btn[aria-selected="true"]{background:color-mix(in srgb,var(--kr-accent) 16%,transparent);color:var(--kr-accent);font-weight:600}
  .kr-side-foot{margin-top:auto;padding:10px 8px 2px;border-top:1px solid var(--kr-line);font-size:11px;color:var(--kr-muted);display:flex;flex-direction:column;gap:4px}
  .kr-main{display:flex;flex-direction:column;min-width:0;min-height:0}
  .kr-main-head{display:flex;align-items:center;justify-content:space-between;padding:16px 22px 13px;border-bottom:1px solid var(--kr-line)}
  .kr-main-head h2{margin:0;font-size:16px;font-weight:700;letter-spacing:-.2px}
  .kr-main-head small{display:block;font-size:11.5px;color:var(--kr-muted);margin-top:2px}
  .kr-close{width:28px;height:28px;border:0;border-radius:8px;background:transparent;color:var(--kr-muted);font-size:20px;cursor:pointer;display:grid;place-items:center}
  .kr-close:hover{background:color-mix(in srgb,var(--kr-text) 8%,transparent);color:var(--kr-text)}
  .kr-scroll{flex:1;overflow-y:auto;padding:18px 22px 24px;display:flex;flex-direction:column;gap:14px}
  .kr-grid-2{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
  .kr-grid-3{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px}
  .kr-grid-4{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px}
  .kr-card{background:color-mix(in srgb,var(--kr-panel) 78%,transparent);border:1px solid var(--kr-line);border-radius:12px;padding:14px 15px;display:flex;flex-direction:column;gap:10px}
  .kr-card h3{margin:0;font-size:13px;font-weight:650;color:var(--kr-text)}
  .kr-stat{font-size:22px;font-weight:750;letter-spacing:-.4px;color:var(--kr-text)}
  .kr-row{display:flex;align-items:center;justify-content:space-between;gap:10px}
  .kr-sub{font-size:11.5px;color:var(--kr-muted);margin:0;line-height:1.45}
  .kr-mono{font-family:var(--v2-font-family-code,var(--font-family-mono,inherit));font-size:11.5px;color:var(--kr-accent)}
  .kr-seg{display:flex;gap:4px;padding:3px;border-radius:9px;background:color-mix(in srgb,var(--kr-muted) 14%,transparent);border:1px solid var(--kr-line)}
  .kr-seg button{flex:1;border:0;border-radius:7px;padding:6px 8px;font-size:11.5px;font-weight:600;background:transparent;color:var(--kr-muted);cursor:pointer}
  .kr-seg button[aria-pressed="true"]{background:color-mix(in srgb,var(--kr-accent) 22%,transparent);color:var(--kr-accent)}
  .kr-btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;border:1px solid var(--kr-line);border-radius:9px;padding:7px 12px;background:var(--kr-elev);color:var(--kr-text);font-family:inherit;font-size:12px;font-weight:600;line-height:1.2;cursor:pointer;transition:border-color .15s,background .15s}
  .kr-btn:hover{border-color:color-mix(in srgb,var(--kr-accent) 55%,transparent);background:color-mix(in srgb,var(--kr-accent) 14%,transparent)}
  .kr-btn.primary{background:var(--kr-accent);color:var(--kr-on-accent);border-color:transparent}
  .kr-btn.danger{color:var(--v2-state-text-danger,var(--text-critical,#f87171));border-color:color-mix(in srgb,var(--v2-state-text-danger,var(--text-critical,#f87171)) 40%,transparent)}
  .kr-btn:disabled{opacity:.45;cursor:default}
  .kr-input,.kr-select{width:100%;padding:7px 10px;border-radius:8px;border:1px solid var(--kr-line);background:color-mix(in srgb,var(--kr-text) 6%,var(--kr-panel));color:var(--kr-text);font-family:inherit;font-size:12px;line-height:1.3;outline:none}
  .kr-input:focus,.kr-select:focus{border-color:var(--kr-accent)}
  .kr-select{appearance:none;-webkit-appearance:none;padding-right:28px;background-image:linear-gradient(45deg,transparent 50%,currentColor 50%),linear-gradient(135deg,currentColor 50%,transparent 50%);background-position:calc(100% - 15px) 50%,calc(100% - 10px) 50%;background-size:5px 5px,5px 5px;background-repeat:no-repeat}
  .kr-input[type="color"]{height:30px;padding:2px;cursor:pointer}
  .kr-modal :where(button,input,select,[tabindex]):focus-visible{outline:2px solid var(--kr-accent);outline-offset:2px}
  .kr-switch{position:relative;width:36px;height:20px;appearance:none;-webkit-appearance:none;background:color-mix(in srgb,var(--kr-muted) 32%,transparent);border-radius:999px;cursor:pointer;flex:none;transition:background .15s}
  .kr-switch::after{content:'';position:absolute;top:3px;left:3px;width:14px;height:14px;border-radius:50%;background:var(--kr-text);transition:transform .15s}
  .kr-switch:checked{background:var(--kr-accent)}
  .kr-switch:checked::after{transform:translateX(16px)}
  .kr-theme-card{border:1px solid var(--kr-line);border-radius:10px;padding:9px 10px;background:color-mix(in srgb,var(--kr-text) 4%,var(--kr-panel));cursor:pointer;text-align:left;color:var(--kr-text);display:flex;flex-direction:column;gap:6px;transition:border-color .15s,transform .12s;content-visibility:auto;contain-intrinsic-size:auto 66px}
  .kr-theme-card:hover{border-color:color-mix(in srgb,var(--kr-accent) 55%,transparent);transform:translateY(-1px)}
  .kr-theme-card.active{border-color:var(--kr-accent);box-shadow:inset 0 0 0 1px var(--kr-accent)}
  .kr-swatches{display:flex;gap:4px}
  .kr-swatches i{width:14px;height:14px;border-radius:4px;border:1px solid color-mix(in srgb,var(--v2-text-text-base,var(--text-base,#e2e8f0)) 24%,transparent);display:block}
  .kr-logbox{background:color-mix(in srgb,var(--kr-text) 7%,var(--kr-panel));border:1px solid var(--kr-line);border-radius:9px;padding:10px;font-family:var(--v2-font-family-code,var(--font-family-mono,inherit));font-size:11px;line-height:1.45;color:var(--kr-text);max-height:170px;overflow:auto;white-space:pre-wrap;word-break:break-word;margin:0}
  .kr-tag{font-size:10px;padding:2px 7px;border-radius:999px;background:color-mix(in srgb,var(--kr-accent) 16%,transparent);color:var(--kr-accent)}
  .kr-cats{display:flex;gap:5px;flex-wrap:wrap}
  .kr-cats button{border:1px solid var(--kr-line);background:transparent;color:var(--kr-muted);border-radius:999px;padding:4px 10px;font-size:11px;cursor:pointer}
  .kr-cats button[aria-pressed="true"]{background:color-mix(in srgb,var(--kr-accent) 18%,transparent);color:var(--kr-accent);border-color:var(--kr-accent)}
  html[data-tc-theme] [data-component="composer-suggestions"]:has([data-suggestion-id^="file:"]){display:none!important}
  html[data-tc-theme] [data-component="composer-suggestions"]:has([data-suggestion-id^="skill:"]){display:none!important}
  html[data-tc-theme] [data-component="composer-suggestions"]:has([data-suggestion-id^="agent:"]){display:none!important}
  html[data-tc-theme] :is([data-component="composer-suggestions"],[data-component="popover-content"],[data-slot="popover-content"],[data-component="menu-v2-content"]){backdrop-filter:none!important;-webkit-backdrop-filter:none!important}
  /* Zooming a large image composites a mask over every frame; the fade is cosmetic. */
  html[data-tc-theme] [data-slot="image-preview-body"]{mask-image:none!important;-webkit-mask-image:none!important}
  .kr-toast{position:fixed;right:22px;bottom:22px;z-index:2147483100;padding:10px 15px;border-radius:10px;background:color-mix(in srgb,var(--kore-raised,var(--surface-raised-base,#10141b)) 94%,transparent);border:1px solid var(--v2-border-border-base,var(--border-base,rgba(150,168,255,.4)));color:var(--v2-text-text-base,var(--text-base,#eef1f7));font-family:inherit;font-size:12.5px;font-weight:500;line-height:1.3;box-shadow:0 12px 32px rgba(0,0,0,.6)}
  .kr-toast[hidden]{display:none!important}
  @keyframes krFade{from{opacity:0}to{opacity:1}}
  @keyframes krPulse{0%,100%{opacity:1}50%{opacity:.35}}
  @media(max-width:720px){.kr-modal{grid-template-columns:1fr;height:90vh}.kr-side{flex-direction:row;overflow-x:auto;border-right:0;border-bottom:1px solid var(--kr-line)}.kr-side-foot,.kr-brand{display:none}.kr-grid-2,.kr-grid-3,.kr-grid-4{grid-template-columns:1fr}}
  `;
  document.head.appendChild(style);

  // Floating fallback button when inside a chat session (hidden whenever home sidebar item is mounted)
  const fab = document.createElement('button');
  fab.type = 'button';
  fab.className = 'kr-fab';
  fab.id = 'koreFab';
  fab.title = 'Abrir Kore (Ctrl+Shift+K)';
  fab.innerHTML = '<span class="kr-nav-dot" id="krFabDot" style="margin:0"></span><span>Kore</span>';
  document.body.appendChild(fab);

  // Native-style modal dialog
  const backdrop = document.createElement('div');
  backdrop.className = 'kr-backdrop';
  backdrop.id = 'koreBackdrop';
  backdrop.hidden = true;
  backdrop.innerHTML = `
    <div class="kr-modal" role="dialog" aria-modal="true" aria-labelledby="krTitle" tabindex="-1">
      <nav class="kr-side" role="tablist" aria-label="Seções do Kore">
        <div class="kr-brand">
          <span class="kr-logo">K</span>
          <span class="kr-brand-name">Kore</span>
          <span class="kr-brand-ver">v${VERSION}</span>
        </div>
        <button type="button" class="kr-side-btn" role="tab" id="krTab-overview" data-tab="overview" aria-controls="krBody" aria-selected="true">Visão geral</button>
        <button type="button" class="kr-side-btn" role="tab" id="krTab-network" data-tab="network" aria-controls="krBody" aria-selected="false">Conexão &amp; Limite</button>
        <button type="button" class="kr-side-btn" role="tab" id="krTab-themes" data-tab="themes" aria-controls="krBody" aria-selected="false">Aparência &amp; Temas</button>
        <button type="button" class="kr-side-btn" role="tab" id="krTab-plugins" data-tab="plugins" aria-controls="krBody" aria-selected="false">Loja de plugins</button>
        <button type="button" class="kr-side-btn" role="tab" id="krTab-settings" data-tab="settings" aria-controls="krBody" aria-selected="false">Configurações</button>
        <div class="kr-side-foot">
          <span id="krSideStatus">Conectando…</span>
          <span>Atalho: Ctrl+Shift+K</span>
        </div>
      </nav>
      <section class="kr-main">
        <header class="kr-main-head">
          <div><h2 id="krTitle">Visão geral</h2><small id="krSubtitle">Proteção, temas e plugins integrados ao OpenCode.</small></div>
          <button type="button" class="kr-close" id="krClose" aria-label="Fechar">×</button>
        </header>
        <div class="kr-scroll" id="krBody" role="tabpanel" aria-labelledby="krTab-overview"></div>
      </section>
    </div>
  `;
  document.body.appendChild(backdrop);

  const toastEl = document.createElement('div');
  toastEl.className = 'kr-toast';
  toastEl.setAttribute('role', 'status');
  toastEl.setAttribute('aria-live', 'polite');
  toastEl.hidden = true;
  document.body.appendChild(toastEl);

  let toastTimer = 0;
  function toast(msg) {
    toastEl.textContent = String(msg || '');
    toastEl.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { toastEl.hidden = true; }, 3400);
  }

  async function api(path, opts = {}) {
    const url = new URL(BASE + path, location.href);
    const tok = window.__KORE_TOKEN__;
    if (tok && !url.searchParams.has('t')) url.searchParams.set('t', tok);
    const res = await fetch(url.toString(), {
      method: opts.method || 'GET',
      headers: opts.body ? { 'Content-Type': 'application/json' } : {},
      body: opts.body ? JSON.stringify(opts.body) : undefined,
      cache: 'no-store',
    });
    const data = await res.json();
    if (!res.ok || data.ok === false) {
      throw new Error((data.error || data.message || data.msg || 'Erro no Kore.') + ' (HTTP ' + res.status + ')');
    }
    return data;
  }

  const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, m => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[m]));
  const fmtNum = n => { n = Number(n || 0); if (n >= 1e6) return (n / 1e6).toFixed(1) + 'M'; if (n >= 1e3) return (n / 1e3).toFixed(1) + 'k'; return String(n); };

  let activeTab = 'overview';
  let state = { network: {}, settings: {}, asar: {} };
  let lastStateSig = '';
  let usageData = null;
  let themeCatalog = null;
  let themeSub = 'ascii'; // ascii | palettes | custom | wallpaper | prism
  let asciiSearch = '';
  let pluginCatalog = { plugins: [], registry_ok: true };
  let pluginQuery = '';
  let pluginCat = 'all';
  let logsData = null;
  let memoryData = { projects: [], active: { key: 'global', name: 'global', path: '', entries: [] }, max_entries: 25 };
  let providerData = { providers: [] };
  let memoryKey = '';
  let pluginRev = '';
  const pluginCleanups = [];

  window.Kore = {
    version: VERSION,
    apiBase: BASE,
    toast,
    open(tab) { if (tab) activeTab = tab; openModal(); },
    registerCleanup(fn) { if (typeof fn === 'function') pluginCleanups.push(fn); },
  };

  // Mount "Kore" button right below "Ajuda" / "Help" in OpenCode's left home menu
  function mountSidebarButton() {
    let navBtn = document.getElementById('koreSidebarNavBtn');
    const candidates = Array.from(document.querySelectorAll('button, a, [role="button"]')).filter(el => {
      if (el.id === 'koreSidebarNavBtn' || el.closest('#koreBackdrop')) return false;
      const r = el.getBoundingClientRect();
      if (r.width < 36 || r.height < 16 || r.left > window.innerWidth * 0.6) return false;
      const txt = (el.innerText || el.textContent || '').trim().toLowerCase();
      return txt === 'ajuda' || txt === 'help';
    });
    const anchor = candidates[0];
    if (anchor && anchor.parentElement) {
      if (!navBtn) {
        navBtn = document.createElement('button');
        navBtn.type = 'button';
        navBtn.id = 'koreSidebarNavBtn';
        navBtn.className = 'kr-nav-item';
        navBtn.innerHTML = '<span class="kr-nav-icon"><svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="5"/><path d="M9 8v8M15 8l-5 4 5 4"/></svg></span><span>Kore</span><span class="kr-nav-dot" id="krNavDot"></span>';
        navBtn.onclick = () => openModal(navBtn);
      }
      if (navBtn.previousElementSibling !== anchor) {
        anchor.insertAdjacentElement('afterend', navBtn);
      }
      fab.hidden = true;
    } else {
      if (navBtn && !navBtn.isConnected) navBtn = null;
      fab.hidden = Boolean(navBtn && navBtn.isConnected && navBtn.getBoundingClientRect().width > 0);
    }
    syncDots();
  }

  function syncDots() {
    const phase = (state.network && state.network.phase) || 'idle';
    const d1 = document.getElementById('krNavDot');
    const d2 = document.getElementById('krFabDot');
    if (d1) d1.dataset.phase = phase;
    if (d2) d2.dataset.phase = phase;
  }

  const limitSeenBySession = new Map();
  const limitFiredAt = new Map();
  const followedHandoffs = new Set();

  function activeSessionId() {
    const m = (window.location.pathname || '').match(/\/session\/(ses_[A-Za-z0-9]+)/);
    return m ? m[1] : '';
  }

  function navigateToSession(oldSid, newSid) {
    if (!newSid || oldSid === newSid) return false;
    const link = Array.from(document.querySelectorAll('a[href*="/session/"]'))
      .find(a => (a.getAttribute('href') || '').includes('/session/' + newSid));
    if (link) {
      try { link.click(); return true; } catch (e) {}
    }
    const curPath = window.location.pathname || '';
    if (oldSid && curPath.includes('/session/' + oldSid)) {
      const nextPath = curPath.replace('/session/' + oldSid, '/session/' + newSid);
      try {
        window.history.pushState(null, '', nextPath + (window.location.search || ''));
        window.dispatchEvent(new PopStateEvent('popstate'));
        return true;
      } catch (e) {}
    }
    return false;
  }

  function followSessionHandoff() {
    const curSid = activeSessionId();
    if (!curSid) return;
    const moves = (state.network && Array.isArray(state.network.recent_handoffs))
      ? state.network.recent_handoffs
      : [];
    const hit = moves.find(m => m && m.old === curSid && m.new && m.new !== curSid);
    if (!hit) return;
    const key = hit.old + '->' + hit.new;
    if (followedHandoffs.has(key)) return;
    if (navigateToSession(curSid, hit.new)) {
      followedHandoffs.add(key);
      toast('Novo IP ativo — conversa continuada automaticamente com todo o contexto ✓');
    }
  }

  function watchInlineFreeLimit() {
    const sid = activeSessionId();
    if (!sid) return;
    const net = state.network || {};
    if (net.rotating || net.auto_resume === false) return;
    const moves = Array.isArray(net.recent_handoffs) ? net.recent_handoffs : [];
    if (moves.some(m => m && m.old === sid)) {
      followSessionHandoff();
      return;
    }
    const root = document.querySelector('main') || document.body;
    if (!root) return;
    const raw = (root.innerText || '');
    const matches = raw.match(/mensagens gratuitas de hoje|serão redefinidas às|free usage limit reached|free messages for today/gi);
    const count = matches ? matches.length : 0;
    if (!limitSeenBySession.has(sid)) {
      limitSeenBySession.set(sid, count);
      return;
    }
    const prev = limitSeenBySession.get(sid) || 0;
    limitSeenBySession.set(sid, count);
    if (count <= prev) return;
    const now = Date.now();
    if (now - (limitFiredAt.get(sid) || 0) < 45000) return;
    limitFiredAt.set(sid, now);
    toast('Limite do OpenCode detectado — trocando IP e migrando contexto…');
    api('/api/rotate', { method: 'POST', body: { reason: 'ui-inline-free-limit', session_id: sid } })
      .then(() => { setTimeout(() => refresh(false).then(followSessionHandoff), 1800); })
      .catch(() => {});
  }

  function dismissFreeLimitModal() {
    if (state.settings && state.settings.auto_dismiss_modal === false) return;
    const dialogs = document.querySelectorAll('[role="dialog"], dialog, [data-component*="dialog"]');
    for (const dlg of dialogs) {
      if (!dlg || dlg.closest('#koreBackdrop') || dlg.dataset.krDismissed === '1') continue;
      const r = dlg.getBoundingClientRect();
      if (r.width < 120 || r.height < 80) continue;
      const txt = (dlg.innerText || dlg.textContent || '').toLowerCase();
      if ((txt.includes('free limit reached') || txt.includes('free messages reset')
           || txt.includes('free messages for today') || txt.includes('mensagens gratuitas de hoje')
           || txt.includes('serão redefinidas'))
          && (txt.includes('opencode go') || txt.includes('subscribe') || txt.includes("don't show again"))) {
        const btns = Array.from(dlg.querySelectorAll('button, [role="button"]'));
        const target = btns.find(b => (b.innerText || '').toLowerCase().includes("don't show again"))
          || btns.find(b => ['×', '✕', 'x'].includes((b.innerText || '').trim().toLowerCase()) || (b.getAttribute('aria-label') || '').toLowerCase().includes('close'));
        if (target) {
          dlg.dataset.krDismissed = '1';
          try { target.click(); } catch (e) {}
        }
      }
    }
  }

  async function syncPluginBundle() {
    try {
      const b = await api('/api/plugins/bundle');
      if (b.revision === pluginRev) return;
      pluginRev = b.revision;
      while (pluginCleanups.length) { try { pluginCleanups.pop()(); } catch (e) {} }
      let pStyle = document.getElementById('kore-plugins-style');
      if (!pStyle) { pStyle = document.createElement('style'); pStyle.id = 'kore-plugins-style'; document.head.appendChild(pStyle); }
      pStyle.textContent = b.css || '';
      for (const item of (b.scripts || [])) {
        try {
          const perms = new Set(Array.isArray(item.permissions) ? item.permissions : ['ui.inject']);
          const auditBlock = (permission, detail) => {
            try { api('/api/plugins/audit', { method: 'POST', body: { id: item.id, plugin_id: item.id, permission, detail } }).catch(() => {}); } catch (e) {}
          };
          const mediatedFetch = (input, init) => {
            const url = typeof input === 'string' ? input : (input && input.url ? input.url : String(input || ''));
            if (!perms.has('ui.network') && !url.startsWith(BASE)) {
              auditBlock('ui.network', 'fetch blocked: ' + url.slice(0, 140));
              return Promise.reject(new Error('[Kore] Plugin "' + item.id + '" não possui permissão ui.network.'));
            }
            return window.fetch(input, init);
          };
          const OrigXHR = window.XMLHttpRequest;
          const MediatedXHR = function() {
            const xhr = new OrigXHR();
            const origOpen = xhr.open.bind(xhr);
            xhr.open = function(method, url) {
              const sUrl = String(url || '');
              if (!perms.has('ui.network') && !sUrl.startsWith(BASE)) {
                auditBlock('ui.network', 'XHR blocked: ' + sUrl.slice(0, 140));
                throw new Error('[Kore] Plugin "' + item.id + '" não possui permissão ui.network.');
              }
              return origOpen.apply(this, arguments);
            };
            return xhr;
          };
          const mediatedStorage = perms.has('storage.read') ? window.localStorage : {
            getItem(k) { auditBlock('storage.read', 'localStorage.getItem blocked: ' + k); return null; },
            key() { auditBlock('storage.read', 'localStorage.key blocked'); return null; },
            setItem(k, v) { window.localStorage.setItem('kore.pl.' + item.id + '.' + k, v); },
            removeItem(k) { window.localStorage.removeItem('kore.pl.' + item.id + '.' + k); },
            get length() { return 0; },
          };
          new Function('Kore', 'fetch', 'XMLHttpRequest', 'localStorage', item.js)(
            window.Kore, mediatedFetch, MediatedXHR, mediatedStorage
          );
        } catch (err) { console.error('[Kore plugin]', item.id, err); }
      }
    } catch (e) {}
  }

  const TITLES = {
    overview: ['Visão geral', 'Conexão protegida, uso de tokens e status do motor de limite.'],
    network: ['Conexão & Limite', 'WARP isolado, Tor portátil, Proxy customizado, VPN e logs do Guard.'],
    themes: ['Aparência & Temas', '53 cenas ASCII animadas, paletas, tema customizado, wallpaper e mascotes.'],
    plugins: ['Plugins (Vercel)', 'Instale extensões da comunidade publicadas em kore-plugins.vercel.app.'],
    settings: ['Configurações', 'Inicialização, wordmark, backups e restauração limpa do OpenCode.'],
  };

  const scrollByTab = Object.create(null);
  let renderQueued = false;
  function scheduleRender() {
    if (renderQueued || backdrop.hidden) return;
    renderQueued = true;
    requestAnimationFrame(() => { renderQueued = false; render(); });
  }

  function render() {
    // All layout reads happen before any write in this frame (web.dev: avoid reflow).
    const body = backdrop.querySelector('#krBody');
    const prevTab = body.dataset.tab || '';
    const scrollNow = body.scrollTop;
    const focused = document.activeElement && document.activeElement.closest && document.activeElement.closest('#krBody')
      ? document.activeElement.id : '';
    if (prevTab && prevTab !== activeTab) scrollByTab[prevTab] = scrollNow;
    const keepScroll = prevTab === activeTab ? scrollNow : (scrollByTab[activeTab] || 0);
    const setBody = html => {
      body.innerHTML = html;
      body.dataset.tab = activeTab;
      body.scrollTop = keepScroll;
      backdrop.querySelector('.kr-modal').setAttribute('aria-labelledby', 'krTab-' + activeTab);
      if (focused) {
        const again = body.querySelector('#' + focused);
        if (again) again.focus({ preventScroll: true });
      }
    };
    const net = state.network || {};
    const cfg = state.settings || {};
    const asar = state.asar || {};
    syncDots();
    const sideSt = backdrop.querySelector('#krSideStatus');
    if (sideSt) sideSt.textContent = (net.guard_running ? 'Guard ativo' : 'Guard parado') + ' · ' + String(net.mode || 'warp').toUpperCase();
    backdrop.querySelectorAll('.kr-side-btn').forEach(b => b.setAttribute('aria-selected', String(b.dataset.tab === activeTab)));
    const [t, sub] = TITLES[activeTab] || TITLES.overview;
    backdrop.querySelector('#krTitle').textContent = t;
    backdrop.querySelector('#krSubtitle').textContent = sub;

    if (activeTab === 'overview') {
      const totals = (usageData && usageData.totals) || {};
      const streak = (usageData && usageData.streak) || {};
      setBody(`
        <div class="kr-grid-3">
          <div class="kr-card">
            <span class="kr-sub">IP de saída (${esc(String(net.mode || 'warp').toUpperCase())})</span>
            <div class="kr-mono" style="font-size:13px;word-break:break-all">${esc(net.public_ip || 'Verificando…')}</div>
            <span class="kr-sub">${net.proxy_running ? 'Proxy :41987 ativo ✓' : 'Proxy :41987 parado'}</span>
          </div>
          <div class="kr-card">
            <span class="kr-sub">Trocas de IP</span>
            <div class="kr-stat">${Number(net.hops || 0)}</div>
            <span class="kr-sub">${net.guard_running ? 'Guard monitorando limites ✓' : 'Guard inativo'}</span>
          </div>
          <div class="kr-card">
            <span class="kr-sub">Tokens no OpenCode</span>
            <div class="kr-stat">${fmtNum(totals.total || 0)}</div>
            <span class="kr-sub">Streak: ${Number(streak.active_days || 0)} dia(s)</span>
          </div>
        </div>
        <div class="kr-card">
          <div class="kr-row">
            <div>
              <h3>Ações rápidas</h3>
              <p class="kr-sub">${esc(net.last_message || 'Pronto.')}</p>
            </div>
            <div class="kr-row" style="gap:8px">
              <button type="button" class="kr-btn primary" id="krOvRotate" ${net.rotating ? 'disabled' : ''}>${net.rotating ? 'Trocando IP…' : 'Trocar IP agora'}</button>
              <button type="button" class="kr-btn" id="krOvRefresh">Atualizar</button>
            </div>
          </div>
        </div>
        <div class="kr-grid-2">
          <div class="kr-card">
            <h3>Aparência atual</h3>
            <p class="kr-sub">Tema ativo: <strong style="color:var(--kr-text)">${esc((themeCatalog && themeCatalog.selected) || 'ascii:galaxy')}</strong></p>
            <button type="button" class="kr-btn" id="krGoThemes">Personalizar temas &amp; ASCII →</button>
          </div>
          <div class="kr-card">
            <h3>Ecossistema de Plugins</h3>
            <p class="kr-sub">${(pluginCatalog.plugins || []).filter(p => p.installed).length} instalado(s) · Registry ${pluginCatalog.registry_ok ? 'online ✓' : 'offline'}</p>
            <button type="button" class="kr-btn" id="krGoPlugins">Explorar plugins →</button>
          </div>
        </div>
      `);
      body.querySelector('#krOvRotate').onclick = async () => {
        toast('Trocando IP…');
        try { const r = await api('/api/rotate', { method: 'POST', body: {} }); toast(r.message || 'IP atualizado.'); }
        catch (e) { toast(e.message); }
        await refresh(true);
      };
      body.querySelector('#krOvRefresh').onclick = () => { refresh(true); loadUsage(true); };
      body.querySelector('#krGoThemes').onclick = () => { activeTab = 'themes'; loadThemes(); scheduleRender(); };
      body.querySelector('#krGoPlugins').onclick = () => { activeTab = 'plugins'; loadPlugins(false); scheduleRender(); };
      return;
    }

    if (activeTab === 'network') {
      const mode = net.mode || 'warp';
      const scope = net.warp_scope || 'isolated';
      const gw = state.gateway || {};
      const gstats = gw.stats || {};
      const we = state.warp_embedded || {};
      const weErr = we.last_error ? String(we.last_error).slice(0, 120) : '';
      const weStatusLabel = we.ready ? 'ready' : (weErr ? 'erro' : 'parado');
      const weBackend = String(cfg.warp_backend || we.backend || 'auto');
      const ae = state.warp_aether || {};
      const aeErr = ae.last_error ? String(ae.last_error).slice(0, 120) : '';
      const aeStatusLabel = ae.ready ? 'ready' : (aeErr ? 'erro' : 'parado');
      const aeMode = String(cfg.aether_mode || 'auto');
      const aeNoize = String(cfg.aether_noize || ae.noize || 'balanced');
      const mem = memoryData || { projects: [], active: { key: 'global', name: 'global', entries: [] }, max_entries: 25 };
      const memActive = mem.active || { key: 'global', name: 'global', entries: [] };
      const memEntries = Array.isArray(memActive.entries) ? memActive.entries : [];
      const memMax = Number(mem.max_entries || cfg.memory_max_entries || 25);
      const memProjects = Array.isArray(mem.projects) && mem.projects.length
        ? mem.projects
        : [{ key: memActive.key || 'global', name: memActive.name || 'global', count: memEntries.length }];
      const guardTail = (logsData && logsData.guard && logsData.guard.length) ? logsData.guard.join('\n') : 'Sem registros recentes no guard.log.';
      const providerList = (providerData.providers || []);
      const providerCards = providerList.length ? providerList.map(p => `
        <div class="kr-card">
          <div class="kr-row"><h3>${esc(p.name || p.id)}</h3><span class="kr-tag">${esc(p.key_mode || 'missing')} · ${esc((p.models || []).length)} modelos</span></div>
          <p class="kr-sub">ID <span class="kr-mono">${esc(p.id)}</span> · ${esc((p.models || []).join(', '))}</p>
          <div class="kr-row" style="gap:8px;justify-content:flex-start">
            <button type="button" class="kr-btn danger" data-provider-clear="${esc(p.id)}">Remover chave</button>
            <button type="button" class="kr-btn" data-provider-test="${esc(p.id)}">Testar endpoint</button>
          </div>
        </div>`).join('') : '<div class="kr-card"><p class="kr-sub">Nenhum provider registrado. Edite <span class="kr-mono">~/.local/share/Kore/providers.json</span>.</p></div>';
      setBody(`
        <div class="kr-card">
          <div class="kr-row"><h3>Modo de saída</h3><span class="kr-mono">${esc(net.public_ip || '—')}</span></div>
          <div class="kr-seg" id="krModes">
            <button type="button" data-mode="warp" aria-pressed="${mode === 'warp' || mode === 'clean'}">Cloudflare WARP</button>
            <button type="button" data-mode="tor" aria-pressed="${mode === 'tor'}">Tor portátil</button>
            <button type="button" data-mode="custom" aria-pressed="${mode === 'custom'}">Proxy próprio</button>
            <button type="button" data-mode="vpn" aria-pressed="${mode === 'vpn'}">Minha VPN</button>
          </div>
          ${(mode === 'warp' || mode === 'clean') ? `
          <div class="kr-row">
            <div><div class="kr-label">Escopo do WARP</div><p class="kr-sub">"Só OpenCode" mantém jogos e navegador na sua rede normal.</p></div>
            <div class="kr-seg" id="krScope" style="width:230px">
              <button type="button" data-scope="isolated" aria-pressed="${scope === 'isolated'}">Só OpenCode</button>
              <button type="button" data-scope="system" aria-pressed="${scope !== 'isolated'}">PC inteiro</button>
            </div>
          </div>` : ''}
          ${mode === 'custom' ? `
          <div class="kr-row">
            <input class="kr-input" id="krCustomProxy" placeholder="host:porta (ex: 127.0.0.1:10808)" value="${esc(net.custom_proxy || '')}">
            <button type="button" class="kr-btn" id="krSaveProxy">Salvar proxy</button>
          </div>` : ''}
          <div class="kr-row" style="gap:8px">
            <button type="button" class="kr-btn primary" id="krNetRotate" ${net.rotating ? 'disabled' : ''}>${net.rotating ? 'Rotacionando…' : 'Trocar IP agora'}</button>
            ${(mode === 'warp' || mode === 'clean') ? `<button type="button" class="kr-btn" id="krHeal" ${net.healing ? 'disabled' : ''}>${net.healing ? 'Buscando endpoint…' : 'Desbloquear WARP'}</button>` : ''}
            <button type="button" class="kr-btn" id="krReloadLogs">Atualizar logs</button>
          </div>
        </div>
        <div class="kr-card">
          <div class="kr-row">
            <h3>WARP embutido</h3>
            <span class="kr-tag">${esc(weStatusLabel)}${we.usque_pid ? ' · PID ' + esc(we.usque_pid) : ''}</span>
          </div>
          <p class="kr-sub">Status: <span class="kr-mono">${esc(weStatusLabel)}</span> · Relay :${esc(we.relay_port || 41992)} · Binário: ${we.binary_ok ? 'OK ✓' : 'ausente'}${weErr ? ' · ' + esc(weErr) : ''}</p>
          <div class="kr-row">
            <span>Backend WARP</span>
            <select class="kr-select" data-cfg="warp_backend" style="width:210px">
              <option value="auto" ${weBackend === 'auto' ? 'selected' : ''}>auto (Aether → CLI → usque)</option>
              <option value="aether" ${weBackend === 'aether' ? 'selected' : ''}>aether (multi-hop)</option>
              <option value="cli" ${weBackend === 'cli' ? 'selected' : ''}>cli (warp-cli)</option>
              <option value="embedded" ${weBackend === 'embedded' ? 'selected' : ''}>embedded (usque)</option>
            </select>
          </div>
          <div class="kr-row">
            <span>Usar HTTP/2 no WARP embutido</span>
            <input class="kr-switch" type="checkbox" data-cfg="warp_embedded_http2" ${cfg.warp_embedded_http2 !== false ? 'checked' : ''}>
          </div>
          <div class="kr-row" style="gap:8px;justify-content:flex-start">
            <button type="button" class="kr-btn primary" id="krWeStart">Iniciar</button>
            <button type="button" class="kr-btn" id="krWeStop">Parar</button>
            <button type="button" class="kr-btn" id="krWeRotate">Rotacionar</button>
          </div>
        </div>
        <div class="kr-card">
          <div class="kr-row">
            <h3>Aether WARP (Multi-hop user-space)</h3>
            <span class="kr-tag">${esc(aeStatusLabel)}${ae.tier ? ' · ' + esc(ae.tier) : ''}${ae.aether_pid ? ' · PID ' + esc(ae.aether_pid) : ''}</span>
          </div>
          <p class="kr-sub">Relay :${esc(ae.relay_port || 41994)} · Slot #${esc(ae.slot || 0)} · Binário: ${ae.binary_ok ? 'OK ✓' : 'ausente'}${aeErr ? ' · ' + esc(aeErr) : ''}</p>
          <div class="kr-row">
            <span>Escalonamento Aether</span>
            <select class="kr-select" data-cfg="aether_mode" style="width:210px">
              <option value="auto" ${aeMode === 'auto' ? 'selected' : ''}>auto (masque → mim → gool → tor)</option>
              <option value="masque" ${aeMode === 'masque' ? 'selected' : ''}>masque (1 salto)</option>
              <option value="mim" ${aeMode === 'mim' ? 'selected' : ''}>mim (MASQUE-in-MASQUE)</option>
              <option value="gool" ${aeMode === 'gool' ? 'selected' : ''}>gool (WG sobre MASQUE)</option>
              <option value="tor" ${aeMode === 'tor' ? 'selected' : ''}>tor (Tor dentro do WARP)</option>
            </select>
          </div>
          <div class="kr-row">
            <span>Ofuscação de handshake (--noize)</span>
            <select class="kr-select" data-cfg="aether_noize" style="width:160px">
              <option value="off" ${aeNoize === 'off' ? 'selected' : ''}>off</option>
              <option value="light" ${aeNoize === 'light' ? 'selected' : ''}>light</option>
              <option value="firewall" ${aeNoize === 'firewall' ? 'selected' : ''}>firewall</option>
              <option value="balanced" ${aeNoize === 'balanced' ? 'selected' : ''}>balanced</option>
              <option value="gfw" ${aeNoize === 'gfw' ? 'selected' : ''}>gfw</option>
              <option value="aggressive" ${aeNoize === 'aggressive' ? 'selected' : ''}>aggressive</option>
            </select>
          </div>
          <div class="kr-row">
            <span>Forçar HTTP/2 sobre TCP 443 (--h2)</span>
            <input class="kr-switch" type="checkbox" data-cfg="aether_h2" ${cfg.aether_h2 ? 'checked' : ''}>
          </div>
          <div class="kr-row" style="gap:8px;justify-content:flex-start">
            <button type="button" class="kr-btn primary" id="krAeStart">Iniciar Aether</button>
            <button type="button" class="kr-btn" id="krAeStop">Parar</button>
            <button type="button" class="kr-btn" id="krAeRotate">Escalar / Rotacionar</button>
          </div>
        </div>
        <div class="kr-card">
          <div class="kr-row">
            <div>
              <h3>Gateway Kore (:4199) · Failover Keyless &amp; Reset In-Place</h3>
              <p class="kr-sub">Cascata entre 4 modelos free + 6 backends keyless, sessão virtual in-place no limite e fingerprint TLS Chrome/Edge.</p>
            </div>
            <input class="kr-switch" type="checkbox" id="krGwToggle" ${gw.running ? 'checked' : ''}>
          </div>
          <div class="kr-grid-3">
            <div><span class="kr-sub">Status</span><div class="kr-mono">${gw.running ? 'ON :' + (gw.port || 4199) : 'OFF'}</div></div>
            <div><span class="kr-sub">Req / Resets</span><div class="kr-mono">${Number(gw.requests || gstats.requests || 0)} / ${Number(gw.in_place_resets || 0)}</div></div>
            <div><span class="kr-sub">TLS Impersonate</span><div class="kr-mono">${gw.impersonate_available ? 'Ativo ✓' : 'Stdlib'}</div></div>
          </div>
          <div class="kr-row"><span>Reset in-place no limite (sem abrir novo chat)</span><input class="kr-switch" type="checkbox" data-cfg="gateway_inplace_reset" ${cfg.gateway_inplace_reset !== false ? 'checked' : ''}></div>
          <div class="kr-row"><span>Fingerprint TLS (Chrome/Edge)</span><input class="kr-switch" type="checkbox" data-cfg="gateway_tls_impersonate" ${cfg.gateway_tls_impersonate !== false ? 'checked' : ''}></div>
          <div class="kr-row"><span>Saneamento de contexto</span><input class="kr-switch" type="checkbox" data-cfg="gateway_context_sanitize" ${cfg.gateway_context_sanitize !== false ? 'checked' : ''}></div>
          <div class="kr-row"><span>Cascata de upstreams keyless no 429/401</span><input class="kr-switch" type="checkbox" data-cfg="gateway_keyless_fallback" ${cfg.gateway_keyless_fallback !== false ? 'checked' : ''}></div>
          ${gw.running ? '<div><button type="button" class="kr-btn" id="krGwClearCd">Limpar cooldowns de modelos</button></div>' : ''}
        </div>
        <div class="kr-card">
          <div class="kr-row">
            <h3>Memória por projeto</h3>
            <span class="kr-tag">${memEntries.length}/${memMax}</span>
          </div>
          <p class="kr-sub">Grave um fato com #memoria: &lt;texto&gt; em qualquer mensagem, ou adicione aqui.</p>
          <div class="kr-row">
            <span>Ativar memória por projeto</span>
            <input class="kr-switch" type="checkbox" data-cfg="memory_enabled" ${cfg.memory_enabled !== false ? 'checked' : ''}>
          </div>
          <div class="kr-row">
            <span>Auto-capturar tags &lt;memory&gt; nas respostas</span>
            <input class="kr-switch" type="checkbox" data-cfg="memory_autolearn" ${cfg.memory_autolearn === true ? 'checked' : ''}>
          </div>
          <div class="kr-row">
            <select class="kr-select" id="krMemProject">
              ${memProjects.map(p => `<option value="${esc(p.key)}" ${p.key === memActive.key ? 'selected' : ''}>${esc(p.name)} (${Number(p.count || 0)})</option>`).join('')}
            </select>
            <button type="button" class="kr-btn danger" id="krMemClearProj">Limpar</button>
          </div>
          <div class="kr-row">
            <input class="kr-input" id="krMemInput" placeholder="Adicionar fato durável para este projeto…">
            <button type="button" class="kr-btn primary" id="krMemAdd">Adicionar</button>
          </div>
          <div style="display:flex;flex-direction:column;gap:6px;max-height:170px;overflow:auto">
            ${memEntries.length ? memEntries.map((e, idx) => {
              const dt = e.at ? new Date(Number(e.at) * 1000).toLocaleDateString('pt-BR') : '';
              return `<div class="kr-row" style="padding:6px 8px;border:1px solid var(--kr-line);border-radius:8px;background:rgba(0,0,0,.22)">
                <div style="min-width:0;flex:1"><div style="font-size:12px;word-break:break-word">${esc(e.text)}</div><span class="kr-sub">${esc(dt)}${e.source ? ' · ' + esc(e.source) : ''}</span></div>
                <button type="button" class="kr-btn danger" data-mem-del="${idx}" style="padding:4px 8px;font-size:11px">Remover</button>
              </div>`;
            }).join('') : '<p class="kr-sub">Nenhum fato salvo para este projeto ainda.</p>'}
          </div>
        </div>
        ${providerCards}
        <div class="kr-card">
          <h3>Automação no limite</h3>
          <div class="kr-row"><span>Trocar para Tor automaticamente após falhas no WARP</span><input class="kr-switch" type="checkbox" data-net="auto_tor" ${net.auto_tor !== false ? 'checked' : ''}></div>
          <div class="kr-row"><span>Enviar "continue" automaticamente após trocar IP</span><input class="kr-switch" type="checkbox" data-net="auto_resume" ${net.auto_resume !== false ? 'checked' : ''}></div>
          <div class="kr-row"><span>Continuar em nova conversa ao atingir limite (Handoff)</span><input class="kr-switch" type="checkbox" data-net="chat_handoff" ${net.chat_handoff !== false ? 'checked' : ''}></div>
          <div class="kr-row"><span>Fechar popup "Free limit reached" automaticamente</span><input class="kr-switch" type="checkbox" data-cfg="auto_dismiss_modal" ${cfg.auto_dismiss_modal !== false ? 'checked' : ''}></div>
        </div>
        <div class="kr-card">
          <div class="kr-row"><h3>Log ao vivo do Guard (detecção de limite &amp; trocas)</h3><span class="kr-tag">${net.guard_running ? 'Guard ON' : 'Guard OFF'}</span></div>
          <pre class="kr-logbox">${esc(guardTail)}</pre>
        </div>
      `);
      const runWeAction = async (action, label) => {
        toast(label);
        try {
          const r = await api('/api/warp-embedded', { method: 'POST', body: { action } });
          toast(r.msg || 'WARP embutido atualizado.');
        } catch (err) { toast(err.message); }
        await refresh(false);
      };
      body.querySelector('#krWeStart').onclick = () => runWeAction('start', 'Iniciando WARP embutido…');
      body.querySelector('#krWeStop').onclick = () => runWeAction('stop', 'Parando WARP embutido…');
      body.querySelector('#krWeRotate').onclick = () => runWeAction('rotate', 'Rotacionando identidade WARP embutida…');
      const runAeAction = async (action, label) => {
        toast(label);
        try {
          const r = await api('/api/warp-aether', { method: 'POST', body: { action } });
          toast(r.msg || 'Aether atualizado.');
        } catch (err) { toast(err.message); }
        await refresh(false);
      };
      body.querySelector('#krAeStart').onclick = () => runAeAction('start', 'Iniciando Aether WARP…');
      body.querySelector('#krAeStop').onclick = () => runAeAction('stop', 'Parando Aether WARP…');
      body.querySelector('#krAeRotate').onclick = () => runAeAction('rotate', 'Escalando/rotacionando Aether WARP…');
      body.querySelectorAll('[data-provider-clear]').forEach(btn => {
        btn.onclick = async () => {
          try {
            const r = await api('/api/providers', { method: 'POST', body: { action: 'clear_key', id: btn.dataset.providerClear } });
            toast(r.key_mode === 'empty' ? 'Chave removida.' : 'Chave atualizada.');
            await loadProviders();
          } catch (err) { toast(err.message); }
        };
      });
      body.querySelectorAll('[data-provider-test]').forEach(btn => {
        btn.onclick = async () => {
          toast('Testando endpoint do provider…');
          try {
            const r = await api('/api/providers', { method: 'POST', body: { action: 'test', id: btn.dataset.providerTest } });
            toast(r.ok ? ('OK · ' + (r.models || []).length + ' modelos') : ('Falha: ' + (r.error || r.status)));
          } catch (err) { toast(err.message); }
        };
      });
      body.querySelector('#krMemProject').onchange = e => { memoryKey = e.target.value; loadMemory(memoryKey); };
      body.querySelector('#krMemAdd').onclick = async () => {
        const inp = body.querySelector('#krMemInput');
        const txt = inp.value.trim();
        if (!txt) return;
        try {
          await api('/api/memory', { method: 'POST', body: { action: 'add', key: memActive.key || 'global', name: memActive.name || 'global', path: memActive.path || '', text: txt } });
          inp.value = '';
          toast('Fato salvo na memória.');
          await loadMemory(memActive.key || 'global');
        } catch (err) { toast(err.message); }
      };
      body.querySelector('#krMemClearProj').onclick = async () => {
        try {
          await api('/api/memory', { method: 'POST', body: { action: 'clear_project', key: memActive.key || 'global' } });
          toast('Memória do projeto limpa.');
          await loadMemory('');
        } catch (err) { toast(err.message); }
      };
      body.querySelectorAll('[data-mem-del]').forEach(btn => {
        btn.onclick = async () => {
          try {
            await api('/api/memory', { method: 'POST', body: { action: 'delete', key: memActive.key || 'global', index: Number(btn.dataset.memDel) } });
            await loadMemory(memActive.key || 'global');
          } catch (err) { toast(err.message); }
        };
      });
      body.querySelector('#krGwToggle').onchange = async e => {
        const act = e.target.checked ? 'start' : 'stop';
        toast(act === 'start' ? 'Iniciando Gateway Kore (:4199)…' : 'Parando Gateway Kore…');
        try {
          await api('/api/gateway', { method: 'POST', body: { action: act } });
          toast(act === 'start' ? 'Gateway Kore ativo na porta 4199!' : 'Gateway Kore desativado.');
        } catch (err) { toast(err.message); }
        await refresh(false);
      };
      if (body.querySelector('#krGwClearCd')) {
        body.querySelector('#krGwClearCd').onclick = async () => {
          await api('/api/gateway', { method: 'POST', body: { action: 'clear_cooldowns' } });
          toast('Cooldowns de modelos limpos.');
          await refresh(false);
        };
      }
      body.querySelectorAll('#krModes button').forEach(b => {
        b.onclick = async () => { toast('Mudando para ' + b.dataset.mode.toUpperCase() + '…'); await api('/api/network', { method: 'POST', body: { egress_mode: b.dataset.mode } }); await refresh(true); };
      });
      body.querySelectorAll('#krScope button').forEach(b => {
        b.onclick = async () => { await api('/api/network', { method: 'POST', body: { warp_scope: b.dataset.scope } }); toast('Escopo WARP atualizado.'); await refresh(true); };
      });
      if (body.querySelector('#krSaveProxy')) {
        body.querySelector('#krSaveProxy').onclick = async () => {
          await api('/api/network', { method: 'POST', body: { egress_mode: 'custom', custom_proxy: body.querySelector('#krCustomProxy').value.trim() } });
          toast('Proxy salvo.'); await refresh(true);
        };
      }
      if (body.querySelector('#krHeal')) {
        body.querySelector('#krHeal').onclick = async () => {
          toast('Testando endpoints limpos do WARP…');
          try { const r = await api('/api/heal-warp', { method: 'POST', body: {} }); toast(r.message); } catch (e) { toast(e.message); }
          await refresh(true);
        };
      }
      body.querySelector('#krNetRotate').onclick = async () => {
        toast('Rotacionando IP…');
        try { const r = await api('/api/rotate', { method: 'POST', body: {} }); toast(r.message); } catch (e) { toast(e.message); }
        await refresh(true); await loadLogs();
      };
      body.querySelector('#krReloadLogs').onclick = () => loadLogs();
      body.querySelectorAll('[data-net]').forEach(el => { el.onchange = async () => { await api('/api/network', { method: 'POST', body: { [el.dataset.net]: el.checked } }); await refresh(false); }; });
      body.querySelectorAll('[data-cfg]').forEach(el => {
        el.onchange = async () => {
          const val = el.type === 'checkbox' ? el.checked : el.value;
          await api('/api/settings', { method: 'POST', body: { [el.dataset.cfg]: val } });
          await refresh(false);
        };
      });
      return;
    }

    if (activeTab === 'themes') {
      const tc = themeCatalog || { selected: 'ascii:galaxy', themes: [], ascii_themes: [], custom: {}, ascii_opts: {}, wallpaper: {}, prism: {} };
      const sel = tc.selected || 'ascii:galaxy';
      const ao = tc.ascii_opts || {};
      const cu = tc.custom || {};
      const wp = tc.wallpaper || {};
      const pr = tc.prism || {};

      let inner = '';
      if (themeSub === 'ascii') {
        const list = (tc.ascii_themes || []).filter(a => !asciiSearch || (a.name + ' ' + a.id).toLowerCase().includes(asciiSearch.toLowerCase()));
        inner = `
          <div class="kr-card">
            <div class="kr-row">
              <input class="kr-input" id="krAsciiSearch" placeholder="Buscar entre ${(tc.ascii_themes || []).length} cenas ASCII (ex: Spiral Galaxy, Matrix, Sakura)…" value="${esc(asciiSearch)}">
              <button type="button" class="kr-btn" id="krAsciiPause">${ao.paused ? 'Retomar' : 'Pausar'}</button>
            </div>
            <div class="kr-grid-3">
              <label class="kr-sub">Glifos<select class="kr-select" id="krAsciiGlyph">${['ascii', 'braille', 'blocks', 'katakana'].map(g => `<option value="${g}" ${ao.glyphs === g ? 'selected' : ''}>${g}</option>`).join('')}</select></label>
              <label class="kr-sub">Escala<select class="kr-select" id="krAsciiScale">${['fine', 'normal', 'chunky'].map(s => `<option value="${s}" ${ao.scale === s ? 'selected' : ''}>${s}</option>`).join('')}</select></label>
              <label class="kr-sub">Intensidade (${ao.intensity || 88}%)<input type="range" id="krAsciiInt" min="20" max="100" value="${ao.intensity || 88}" style="width:100%"></label>
            </div>
          </div>
          <div class="kr-grid-3">
            ${list.map(a => `
              <button type="button" class="kr-theme-card ${sel === 'ascii:' + a.id ? 'active' : ''}" data-pick-theme="ascii:${esc(a.id)}">
                <div class="kr-swatches"><i style="background:${esc(a.sky)}"></i><i style="background:${esc(a.panel)}"></i><i style="background:${esc(a.accent)}"></i><i style="background:${esc(a.fg)}"></i></div>
                <strong style="font-size:12px">${esc(a.name)}</strong>
              </button>
            `).join('')}
          </div>
        `;
      } else if (themeSub === 'palettes') {
        inner = `
          <div class="kr-grid-3">
            ${(tc.themes || []).map(th => {
              const p = th.palette || {};
              return `
                <button type="button" class="kr-theme-card ${sel === th.id ? 'active' : ''}" data-pick-theme="${esc(th.id)}">
                  <div class="kr-swatches"><i style="background:${esc(p.bg || '#111')}"></i><i style="background:${esc(p.panel || '#1a1a1a')}"></i><i style="background:${esc(p.accent || '#88f')}"></i><i style="background:${esc(p.text || '#fff')}"></i></div>
                  <strong style="font-size:12px">${esc(th.name)}</strong>
                  <span class="kr-sub" style="font-size:10.5px">${esc((th.description || '').slice(0, 56))}</span>
                </button>
              `;
            }).join('')}
          </div>
        `;
      } else if (themeSub === 'custom') {
        inner = `
          <div class="kr-card">
            <h3>Criar tema personalizado</h3>
            <div class="kr-grid-2">
              <label class="kr-row"><span>Fundo</span><input type="color" id="krCuBg" value="${esc(cu.bg || '#0d1017')}"></label>
              <label class="kr-row"><span>Painéis</span><input type="color" id="krCuPanel" value="${esc(cu.panel || '#141923')}"></label>
              <label class="kr-row"><span>Cor de destaque</span><input type="color" id="krCuAccent" value="${esc(cu.accent || '#96a8ff')}"></label>
              <label class="kr-row"><span>Texto</span><input type="color" id="krCuText" value="${esc(cu.text || '#eef1f7')}"></label>
            </div>
            <div class="kr-row">
              <span>Esquema</span>
              <select class="kr-select" id="krCuScheme" style="width:160px"><option value="dark" ${cu.scheme !== 'light' ? 'selected' : ''}>Escuro</option><option value="light" ${cu.scheme === 'light' ? 'selected' : ''}>Claro</option></select>
            </div>
            <button type="button" class="kr-btn primary" id="krApplyCustom">Aplicar tema personalizado</button>
          </div>
        `;
      } else if (themeSub === 'wallpaper') {
        inner = `
          <div class="kr-card">
            <h3>Wallpaper / GIF próprio</h3>
            <p class="kr-sub">Envie uma imagem PNG, JPG, WebP ou GIF animado para usar no fundo do OpenCode.</p>
            <div class="kr-row">
              <input type="file" id="krWpFile" accept="image/*">
              ${wp.has_image ? '<button type="button" class="kr-btn danger" id="krWpClear">Remover</button>' : ''}
            </div>
            <div class="kr-grid-3">
              <label class="kr-sub">Opacidade (${wp.opacity || 85}%)<input type="range" id="krWpOp" min="15" max="100" value="${wp.opacity || 85}" style="width:100%"></label>
              <label class="kr-sub">Blur (${wp.blur || 0}px)<input type="range" id="krWpBlur" min="0" max="24" value="${wp.blur || 0}" style="width:100%"></label>
              <label class="kr-sub">Escurecer (${wp.dim || 35}%)<input type="range" id="krWpDim" min="0" max="85" value="${wp.dim || 35}" style="width:100%"></label>
            </div>
          </div>
        `;
      } else {
        const pets = ['clawd', 'cat', 'dragon', 'whale', 'cowboy', 'shades', 'wizard', 'bloub'];
        inner = `
          <div class="kr-card">
            <h3>Mascotes Pixel-Art &amp; HUD</h3>
            <div class="kr-row"><span>Mostrar mascotes no chat</span><input class="kr-switch" type="checkbox" data-pr="mascot_enabled" ${pr.mascot_enabled !== false ? 'checked' : ''}></div>
            <div class="kr-row"><span>Borda prismática animada</span><input class="kr-switch" type="checkbox" data-pr="prism_rim" ${pr.prism_rim !== false ? 'checked' : ''}></div>
            <div class="kr-row"><span>HUD de tokens &amp; cache</span><input class="kr-switch" type="checkbox" data-pr="hud_bar" ${pr.hud_bar !== false ? 'checked' : ''}></div>
            <div class="kr-grid-2">
              <label class="kr-sub">Mascote principal<select class="kr-select" id="krPet1">${pets.map(x => `<option value="${x}" ${pr.mascot_primary === x ? 'selected' : ''}>${x}</option>`).join('')}</select></label>
              <label class="kr-sub">Mascote secundário<select class="kr-select" id="krPet2">${pets.map(x => `<option value="${x}" ${pr.mascot_secondary === x ? 'selected' : ''}>${x}</option>`).join('')}</select></label>
            </div>
          </div>
        `;
      }

      setBody(`
        <div class="kr-seg" id="krThemeSub">
          <button type="button" data-sub="ascii" aria-pressed="${themeSub === 'ascii'}">Cenas ASCII (53)</button>
          <button type="button" data-sub="palettes" aria-pressed="${themeSub === 'palettes'}">Paletas</button>
          <button type="button" data-sub="custom" aria-pressed="${themeSub === 'custom'}">Personalizar</button>
          <button type="button" data-sub="wallpaper" aria-pressed="${themeSub === 'wallpaper'}">Wallpaper / GIF</button>
          <button type="button" data-sub="prism" aria-pressed="${themeSub === 'prism'}">Mascotes &amp; HUD</button>
        </div>
        ${inner}
      `);
      body.querySelectorAll('#krThemeSub button').forEach(b => { b.onclick = () => { themeSub = b.dataset.sub; scheduleRender(); }; });
      const themeApi = async (path, payload, okMsg) => {
        try {
          themeCatalog = await api(path, { method: 'POST', body: payload });
          if (okMsg) toast(okMsg);
          // Keep the clicked control alive: a full render would restart its
          // transitions and make every click animate twice.
          if (path === '/api/themes/select' || path === '/api/themes/custom') {
            const selected = themeCatalog && themeCatalog.selected;
            backdrop.querySelectorAll('#krBody [data-pick-theme]').forEach(card => {
              card.classList.toggle('active', card.dataset.pickTheme === selected);
            });
          }
        } catch (e) {
          toast('Erro ao aplicar tema: ' + (e && e.message ? e.message : e));
        }
      };
      body.querySelectorAll('[data-pick-theme]').forEach(b => {
        b.onclick = () => themeApi('/api/themes/select', { id: b.dataset.pickTheme }, 'Tema aplicado!');
      });
      if (body.querySelector('#krAsciiSearch')) {
        body.querySelector('#krAsciiSearch').oninput = e => { asciiSearch = e.target.value; scheduleRender(); };
        const pushAscii = patch => themeApi('/api/themes/ascii', patch);
        body.querySelector('#krAsciiPause').onclick = () => pushAscii({ paused: !ao.paused });
        body.querySelector('#krAsciiGlyph').onchange = e => pushAscii({ glyphs: e.target.value });
        body.querySelector('#krAsciiScale').onchange = e => pushAscii({ scale: e.target.value });
        body.querySelector('#krAsciiInt').onchange = e => pushAscii({ intensity: Number(e.target.value) });
      }
      if (body.querySelector('#krApplyCustom')) {
        body.querySelector('#krApplyCustom').onclick = () => themeApi('/api/themes/custom', {
          bg: body.querySelector('#krCuBg').value,
          panel: body.querySelector('#krCuPanel').value,
          accent: body.querySelector('#krCuAccent').value,
          text: body.querySelector('#krCuText').value,
          scheme: body.querySelector('#krCuScheme').value,
        }, 'Tema personalizado aplicado!');
      }
      if (body.querySelector('#krWpFile')) {
        body.querySelector('#krWpFile').onchange = e => {
          const f = e.target.files && e.target.files[0];
          if (!f) return;
          const reader = new FileReader();
          reader.onload = () => themeApi('/api/themes/wallpaper', { data_url: reader.result, name: f.name }, 'Wallpaper aplicado!');
          reader.readAsDataURL(f);
        };
        const pushWp = patch => themeApi('/api/themes/wallpaper', patch);
        body.querySelector('#krWpOp').onchange = e => pushWp({ opacity: Number(e.target.value) });
        body.querySelector('#krWpBlur').onchange = e => pushWp({ blur: Number(e.target.value) });
        body.querySelector('#krWpDim').onchange = e => pushWp({ dim: Number(e.target.value) });
        if (body.querySelector('#krWpClear')) body.querySelector('#krWpClear').onclick = () => themeApi('/api/themes/wallpaper-clear', {}, 'Wallpaper removido.');
      }
      body.querySelectorAll('[data-pr]').forEach(el => {
        el.onchange = () => themeApi('/api/themes/prism', { [el.dataset.pr]: el.checked });
      });
      if (body.querySelector('#krPet1')) {
        body.querySelector('#krPet1').onchange = e => themeApi('/api/themes/prism', { mascot_primary: e.target.value });
        body.querySelector('#krPet2').onchange = e => themeApi('/api/themes/prism', { mascot_secondary: e.target.value });
      }
      return;
    }

    if (activeTab === 'plugins') {
      const cats = [['all', 'Todos'], ['appearance', 'Interface'], ['productivity', 'Produtividade'], ['audio', 'Áudio'], ['network', 'Rede'], ['installed', 'Instalados']];
      const list = (pluginCatalog.plugins || []).filter(p => {
        if (pluginCat === 'installed' && !p.installed) return false;
        if (pluginCat !== 'all' && pluginCat !== 'installed' && (p.category || '').toLowerCase() !== pluginCat) return false;
        if (pluginQuery && !(p.name + ' ' + p.description + ' ' + p.author + ' ' + p.id).toLowerCase().includes(pluginQuery.toLowerCase())) return false;
        return true;
      });
      setBody(`
        <div class="kr-card">
          <div class="kr-row">
            <input class="kr-input" id="krPlSearch" placeholder="Buscar plugins da comunidade…" value="${esc(pluginQuery)}">
            <button type="button" class="kr-btn" id="krPlReload">Atualizar</button>
            <button type="button" class="kr-btn" id="krOpenSite">Site Vercel ↗</button>
          </div>
          <div class="kr-cats" id="krPlCats">${cats.map(([id, lbl]) => `<button type="button" data-cat="${id}" aria-pressed="${pluginCat === id}">${lbl}</button>`).join('')}</div>
          <div class="kr-row">
            <input class="kr-input" id="krRepoUrl" placeholder="Instalar direto via link de repositório GitHub">
            <button type="button" class="kr-btn primary" id="krRepoInstall">Instalar repo</button>
          </div>
        </div>
        <div class="kr-grid-2">
          ${list.length ? list.map(p => `
            <div class="kr-card">
              <div class="kr-row"><strong>${esc(p.name)}</strong><span class="kr-tag">${esc(p.category || 'appearance')} · v${esc(p.version)}</span></div>
              <p class="kr-sub">${esc(p.description || 'Sem descrição.')} — por ${esc(p.author || 'comunidade')}</p>
              <div class="kr-row">
                ${p.installed
                  ? `<label class="kr-row" style="gap:6px"><input class="kr-switch" type="checkbox" data-pl-toggle="${esc(p.id)}" ${p.enabled ? 'checked' : ''}><span class="kr-sub">${p.enabled ? 'Ativo' : 'Pausado'}</span></label><button type="button" class="kr-btn danger" data-pl-del="${esc(p.id)}">Remover</button>`
                  : `<button type="button" class="kr-btn primary" data-pl-inst="${esc(p.id)}">Instalar</button>`}
              </div>
            </div>
          `).join('') : '<div class="kr-card" style="grid-column:1/-1"><p class="kr-sub">Nenhum plugin publicado ainda em kore-plugins.vercel.app. Assim que alguém publicar um link de repositório lá (ou você colar um acima), ele aparece aqui.</p></div>'}
        </div>
      `);
      body.querySelector('#krPlSearch').oninput = e => { pluginQuery = e.target.value; scheduleRender(); };
      body.querySelector('#krPlReload').onclick = () => loadPlugins(true);
      body.querySelector('#krOpenSite').onclick = () => api('/api/open-url', { method: 'POST', body: { url: 'https://kore-plugins.vercel.app' } });
      body.querySelectorAll('#krPlCats button').forEach(b => { b.onclick = () => { pluginCat = b.dataset.cat; scheduleRender(); }; });
      body.querySelector('#krRepoInstall').onclick = async () => {
        const repo = body.querySelector('#krRepoUrl').value.trim();
        if (!repo) { toast('Cole o link do repositório GitHub.'); return; }
        toast('Baixando e instalando plugin…');
        try { await api('/api/plugins/install', { method: 'POST', body: { repo, branch: 'main' } }); toast('Plugin instalado!'); await loadPlugins(true); await syncPluginBundle(); }
        catch (e) { toast(e.message); }
      };
      body.querySelectorAll('[data-pl-inst]').forEach(b => {
        b.onclick = async () => {
          const item = (pluginCatalog.plugins || []).find(x => x.id === b.dataset.plInst);
          if (!item) return;
          b.disabled = true; b.textContent = 'Instalando…';
          try { await api('/api/plugins/install', { method: 'POST', body: { repo: item.repo, branch: item.branch || 'main', meta: item } }); toast(item.name + ' instalado!'); await loadPlugins(true); await syncPluginBundle(); }
          catch (e) { toast(e.message); b.disabled = false; b.textContent = 'Instalar'; }
        };
      });
      body.querySelectorAll('[data-pl-toggle]').forEach(el => {
        el.onchange = async () => { await api('/api/plugins/toggle', { method: 'POST', body: { id: el.dataset.plToggle, enabled: el.checked } }); await loadPlugins(false); await syncPluginBundle(); };
      });
      body.querySelectorAll('[data-pl-del]').forEach(b => {
        b.onclick = async () => { await api('/api/plugins/uninstall', { method: 'POST', body: { id: b.dataset.plDel } }); toast('Plugin removido.'); await loadPlugins(true); await syncPluginBundle(); };
      });
      return;
    }

    setBody(`
      <div class="kr-card">
        <h3>Preferências do Kore</h3>
        <div class="kr-row"><span>Iniciar serviço Kore com o sistema</span><input class="kr-switch" type="checkbox" data-cfg="start_with_windows" ${cfg.start_with_windows !== false ? 'checked' : ''}></div>
        <div class="kr-row"><span>Mostrar wordmark "kore" na tela inicial</span><input class="kr-switch" type="checkbox" data-cfg="kore_wordmark" ${cfg.kore_wordmark !== false ? 'checked' : ''}></div>
        <p class="kr-sub">Integração app.asar: ${asar.patched ? 'Ativa ✓' : 'Pendente'} · Backup original: ${asar.backup_exists ? 'Salvo ✓' : '—'}${asar.opencode_version ? ' · OpenCode ' + esc(asar.opencode_version) : ''}</p>
        ${asar.legacy_patch ? '<p class="kr-sub" style="color:var(--kr-warn)">Limpeza pendente: bloco legado (opennexus-extras) detectado no app.asar. Feche o OpenCode e rode o Kore para limpar.</p>' : ''}
        ${asar.integrity_locked ? '<p class="kr-sub" style="color:var(--kr-warn)">Esta build do OpenCode exige integridade assinada do app.asar (Electron fuse ativo); a injeção automática foi bloqueada para manter o binário íntegro.</p>' : ''}
        ${asar.restored_by_guard ? '<p class="kr-sub" style="color:var(--kr-warn)">O guard reverteu o patch anterior automaticamente após duas inicializações sem confirmação de saúde.</p>' : ''}
        ${asar.auto_repatch ? '<p class="kr-sub" style="color:var(--kr-ok)">Re-patch automático aplicado com sucesso após atualização do OpenCode.</p>' : ''}
        <p class="kr-sub">Registry: <span class="kr-mono">${esc(cfg.registry_url || 'https://kore-plugins.vercel.app/api/plugins')}</span></p>
      </div>
      <div class="kr-card">
        <h3>Restauração limpa</h3>
        <p class="kr-sub">Remove a integração do Kore e devolve o OpenCode Desktop exatamente ao estado original do backup.</p>
        <div><button type="button" class="kr-btn danger" id="krUninstall">Desinstalar Kore e restaurar OpenCode</button></div>
      </div>
    `);
    body.querySelectorAll('[data-cfg]').forEach(el => {
      el.onchange = async () => {
        await api('/api/settings', { method: 'POST', body: { [el.dataset.cfg]: el.checked } });
        if (el.dataset.cfg === 'kore_wordmark') wmStyle.textContent = el.checked ? (WORDMARK_CSS || '') : '';
        toast('Configuração salva.');
      };
    });
    body.querySelector('#krUninstall').onclick = async () => {
      if (!confirm('Desinstalar o Kore e restaurar o OpenCode Desktop original?')) return;
      try { const r = await api('/api/uninstall', { method: 'POST', body: {} }); toast(r.message); } catch (e) { toast(e.message); }
    };
  }

  async function refresh(forceIp = false) {
    try {
      state = await api('/api/status' + (forceIp ? '?refresh=1' : ''));
      if (backdrop.hidden) { syncDots(); return; }
      // Only the fields the modal actually renders; polling must not restart
      // every animation when nothing relevant changed.
      const net = state.network || {};
      const sig = JSON.stringify([
        net.mode, net.phase, net.rotating, net.guard_running, net.public_ip,
        net.hops, net.last_message, state.settings, state.asar,
      ]);
      if (sig !== lastStateSig) { lastStateSig = sig; scheduleRender(); }
    } catch (e) { state.network = { ...(state.network || {}), phase: 'offline' }; syncDots(); }
  }
  async function loadUsage(force = false) { try { usageData = await api('/usage/stats' + (force ? '?force=1' : '')); if (!backdrop.hidden && activeTab === 'overview') scheduleRender(); } catch (e) {} }
  async function loadThemes() { try { themeCatalog = await api('/api/themes'); if (!backdrop.hidden && (activeTab === 'themes' || activeTab === 'overview')) scheduleRender(); } catch (e) {} }
  async function loadPlugins(force = false) { try { pluginCatalog = await api('/api/plugins' + (force ? '?force=1' : '')); if (!backdrop.hidden && (activeTab === 'plugins' || activeTab === 'overview')) scheduleRender(); } catch (e) {} }
  async function loadLogs() { try { logsData = await api('/api/logs'); if (!backdrop.hidden && activeTab === 'network') scheduleRender(); } catch (e) {} }
  async function loadMemory(key = '') {
    try {
      const q = key ? ('?key=' + encodeURIComponent(key)) : '';
      memoryData = await api('/api/memory' + q);
      if (memoryData && memoryData.active && memoryData.active.key) memoryKey = memoryData.active.key;
      // Usa o agendamento do fork em vez de render() direto para não reintroduzir reflow.
      if (!backdrop.hidden && activeTab === 'network') scheduleRender();
    } catch (e) {}
  }
  async function loadProviders() {
    try {
      providerData = await api('/api/providers');
      if (!backdrop.hidden && activeTab === 'network') scheduleRender();
    } catch (e) {}
  }

  let lastTrigger = null;
  let chromeQueued = false;
  function queueChrome() {
    if (chromeQueued) return;
    chromeQueued = true;
    requestAnimationFrame(() => { chromeQueued = false; mountSidebarButton(); dismissFreeLimitModal(); });
  }

  function openModal(trigger) {
    if (!backdrop.hidden) { scheduleRender(); return; }
    lastTrigger = trigger || null;
    backdrop.hidden = false;
    refresh(false);
    loadUsage(false);
    loadThemes();
    loadPlugins(false);
    if (activeTab === 'network') { loadLogs(); loadMemory(memoryKey); loadProviders(); }
    scheduleRender();
    window.dispatchEvent(new Event('kore-modal-toggle'));
    requestAnimationFrame(() => {
      const dialog = backdrop.querySelector('.kr-modal');
      if (dialog) dialog.focus({ preventScroll: true });
    });
  }
  function closeModal() {
    if (backdrop.hidden) return;
    backdrop.hidden = true;
    window.dispatchEvent(new Event('kore-modal-toggle'));
    if (lastTrigger && lastTrigger.isConnected) lastTrigger.focus({ preventScroll: true });
    lastTrigger = null;
  }

  fab.onclick = () => openModal(fab);
  backdrop.querySelector('#krClose').onclick = closeModal;
  backdrop.onclick = e => { if (e.target === backdrop) closeModal(); };
  backdrop.querySelectorAll('.kr-side-btn').forEach(b => {
    b.onclick = () => {
      activeTab = b.dataset.tab;
      if (activeTab === 'themes' && !themeCatalog) loadThemes();
      if (activeTab === 'plugins') loadPlugins(false);
      if (activeTab === 'network') { loadLogs(); loadMemory(memoryKey); loadProviders(); }
      scheduleRender();
    };
  });
  function onKey(e) {
    if (e.key === 'Escape' && !backdrop.hidden) { e.preventDefault(); closeModal(); return; }
    if (e.ctrlKey && e.shiftKey && (e.key === 'K' || e.key === 'k')) {
      e.preventDefault();
      backdrop.hidden ? openModal() : closeModal();
      return;
    }
    if (backdrop.hidden) return;
    const active = document.activeElement;
    if ((e.key === 'ArrowRight' || e.key === 'ArrowLeft') && active && active.classList && active.classList.contains('kr-side-btn')) {
      const tabs = Array.from(backdrop.querySelectorAll('.kr-side-btn'));
      const index = tabs.indexOf(active);
      const next = tabs[(index + (e.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length];
      e.preventDefault();
      next.focus();
      next.click();
      return;
    }
    if (e.key === 'Tab') {
      const focusables = Array.from(backdrop.querySelectorAll('button:not([disabled]),input:not([disabled]),select:not([disabled])'))
        .filter(el => el.getClientRects().length);
      if (!focusables.length) return;
      const first = focusables[0], last = focusables[focusables.length - 1];
      if (e.shiftKey && active === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && active === last) { e.preventDefault(); first.focus(); }
      else if (!backdrop.contains(active)) { e.preventDefault(); first.focus(); }
    }
  }
  document.addEventListener('keydown', onKey, true);

  // The global MutationObserver fired 429 times in a 10 s trace and each
  // callback re-read every sidebar button's rect. A cheap 1 s check with an
  // early exit when the Kore button is already mounted is enough.
  const chromeTimer = setInterval(() => {
    if (document.hidden) return;
    const nb = document.getElementById('koreSidebarNavBtn');
    if (nb && nb.isConnected) return;
    queueChrome();
  }, 1000);
  mountSidebarButton();
  refresh(false);
  // Low-priority work runs in idle periods so it never competes with input
  // or animation frames (Electron performance guide, item 4).
  const idleWork = window.requestIdleCallback || function (fn) { return setTimeout(fn, 1); };
  idleWork(() => syncPluginBundle(), { timeout: 1000 });
  const poll = setInterval(() => {
    if (!document.hidden) {
      idleWork(() => {
        refresh(false).then(() => { followSessionHandoff(); });
        syncPluginBundle();
        watchInlineFreeLimit();
      }, { timeout: 1000 });
      dismissFreeLimitModal();
    }
  }, 3500);

  window.__koreDispose = () => {
    clearInterval(poll);
    clearInterval(chromeTimer);
    document.removeEventListener('keydown', onKey, true);
    const nb = document.getElementById('koreSidebarNavBtn');
    if (nb) nb.remove();
    fab.remove();
    backdrop.remove();
    toastEl.remove();
    style.remove();
    window.__koreMounted = false;
  };
})();
'''
