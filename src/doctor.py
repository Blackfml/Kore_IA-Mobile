"""Doctor: health check for WARP tunnel, background workers, and lane shim (Windows and Linux)."""

from __future__ import annotations

import json
import os
import shutil
import socket
import sys
from pathlib import Path

from kore_common import VERSION
from kore_platform import opencode_service_file
from ouc_common import (
    BIN_DIR,
    GUARD_STATE_FILE,
    IS_WINDOWS,
    MUTEX_GUARD,
    MUTEX_KEEPER,
    SERVICE_PROXY_PORT,
    TASK_GUARD,
    TASK_KEEPER,
    find_opencode_cli,
    find_warp_cli,
    get_egress_v6,
    get_warp_local_v6,
    is_cloudflare_v6,
    is_mutex_held,
    normalize_v6_64,
    run_hidden,
    warp_status,
)
from ouc_firewall import is_killswitch_installed


def _ok(msg: str) -> None:
    print(f"  [OK] {msg}")


def _warn(msg: str) -> None:
    print(f"  [!]  {msg}")


def _bad(msg: str) -> None:
    print(f"  [X]  {msg}")


def _is_mutex_held(name: str) -> bool:
    return is_mutex_held(name)


def _task_exists(task_name: str) -> bool:
    if not IS_WINDOWS:
        return False
    try:
        res = run_hidden(["schtasks", "/Query", "/TN", task_name], timeout=6.0)
        return res.returncode == 0
    except Exception:
        return False


def _worker_installed_hint(role: str) -> str:
    """What to tell the user when a worker is down, per platform."""
    if IS_WINDOWS:
        return f"run: schtasks /Run /TN {TASK_KEEPER if role == 'keeper' else TASK_GUARD}"
    return "start OpenCode (the Kore daemon respawns workers automatically)"


def main() -> int:
    # Force UTF-8 output safely on Windows consoles
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    print("")
    print("  ======================================")
    print(f"  Kore {VERSION} — doctor")
    print("  ======================================")
    print("")

    # 1. Keeper status
    if _is_mutex_held(MUTEX_KEEPER):
        _ok("warp-keeper process: running")
    elif _task_exists(TASK_KEEPER):
        _bad(f"warp-keeper down (task installed) — run: schtasks /Run /TN {TASK_KEEPER}")
    else:
        _bad("warp-keeper not running — " + _worker_installed_hint("keeper"))

    # 2. Egress Mode Check (WARP, Tor, or Custom Proxy)
    mode = "warp"
    from ouc_common import current_warp_scope
    warp_scope = current_warp_scope()
    try:
        from proxy_chain import get_egress_config
        mode = get_egress_config().get("mode", "warp")
    except Exception:
        pass

    print(f"  [i]  active egress mode: {mode.upper()} (scope: {warp_scope})")

    if mode == "tor":
        try:
            from tor_manager import get_active_tor_target, is_portable_tor_running, test_socks5_alive
            tor_target = get_active_tor_target()
            if tor_target:
                alive = test_socks5_alive(tor_target[1], host=tor_target[0])
                if alive:
                    _ok(f"Tor SOCKS5 listening on {tor_target[0]}:{tor_target[1]}")
                else:
                    _warn(f"Tor process detected on {tor_target[0]}:{tor_target[1]}, but SOCKS5 probe failed")
            elif is_portable_tor_running():
                _warn("Tor is starting up — establishing circuit...")
            else:
                _bad("Tor daemon not running — click 'Start Portable Tor' in app")
        except Exception as exc:
            _bad(f"Tor check error: {exc}")

    elif mode == "vpn":
        try:
            from proxy_chain import get_egress_config
            from vpn_detect import get_vpn, vpn_bind_address, vpn_exit_ip
            vid = str(get_egress_config().get("vpn_id") or "")
            name = (get_vpn(vid) or {}).get("name", vid or "?")
            if vpn_bind_address(vid, max_age=0):
                _ok(f"VPN app: {name} connected (exit IP {vpn_exit_ip(vid) or '?'})")
            else:
                _bad(f"VPN app: {name} is not connected — connect it in its app")
        except Exception as exc:
            _bad(f"VPN check error: {exc}")

    elif mode == "custom":
        try:
            from proxy_chain import get_current_custom_proxy, parse_proxy_list
            phost, pport, idx, total = get_current_custom_proxy()
            _ok(f"custom proxy pool active: node #{idx+1}/{total} ({phost}:{pport})")
        except Exception as exc:
            _bad(f"custom proxy configuration error: {exc}")

    else:
        # WARP Mode Check
        warp_bin = find_warp_cli()
        if not warp_bin:
            _warn("warp-cli not found — install Cloudflare WARP, or switch to Tor / Custom Proxy mode")
        else:
            connected, warp_m, raw = warp_status(warp_bin)
            if connected:
                mode_tag = f" (mode: {warp_m})" if warp_m else ""
                _ok(f"warp tunnel: connected{mode_tag}")
            else:
                _bad(f"warp not connected ({raw or 'unknown'}) — run: opennexus-hop, or press Fix everything in the app")

        if warp_scope == "isolated":
            try:
                from tor_manager import test_socks5_alive
                if test_socks5_alive(40000, host="127.0.0.1"):
                    _ok("WARP isolated SOCKS5 proxy: active on 127.0.0.1:40000 (app-only mode)")
                elif connected:
                    _ok("WARP running in Full TUN mode (adapter-bound IPv6 active) — port 40000 proxy bypassed")
                else:
                    _warn("WARP isolated port 40000 not responding — click Auto-Heal or Rotate in app")
            except Exception:
                pass
        else:
            local_v6 = get_warp_local_v6()
            if local_v6:
                _ok(f"WARP adapter IPv6: {local_v6}")
            else:
                _warn("CloudflareWARP adapter IPv6 missing — switch to App-Only (Isolated) mode or check WARP TUN adapter")

    # 4. External egress check
    egress = get_egress_v6(timeout=8.0)
    if egress:
        prefix = normalize_v6_64(egress)
        if is_cloudflare_v6(egress):
            _ok(f"egress is cloudflare (warp): {prefix}/64")
        else:
            _ok(f"egress IP verified: {egress}")
    else:
        _warn("no external egress check response (offline, tunnel still connecting, or IPv4 only)")

    # 5. Guard status
    if _is_mutex_held(MUTEX_GUARD):
        _ok("zen-guard process: running")
    elif _task_exists(TASK_GUARD):
        _bad(f"zen-guard down (task installed) — run: schtasks /Run /TN {TASK_GUARD}")
    else:
        _bad("zen-guard not running — " + _worker_installed_hint("guard"))

    if GUARD_STATE_FILE.is_file():
        try:
            data = json.loads(GUARD_STATE_FILE.read_text(encoding="utf-8"))
            hops = data.get("hops", 0)
            bl_count = len([x for x in data.get("blacklist", []) if x])
            print(f"       rotations so far: {hops} · blacklisted /64s: {bl_count}")
            import time
            if float(data.get("backoff_until", 0) or 0) > time.time():
                try:
                    from zen_guard import used_up_line
                    _warn(f"auto-rotation is paused for a few minutes: {used_up_line()}")
                except Exception:
                    _warn("auto-rotation is paused for a few minutes: every address tried today is used up")
        except Exception as exc:
            print(f"       guard state unreadable: {exc}")

    # 6. Leak blocker / rootless sandbox
    if not IS_WINDOWS:
        from kore_sandbox import sandbox_supported
        sb_ok, sb_detail = sandbox_supported()
        if sb_ok:
            _ok(f"rootless network sandbox: {sb_detail}")
        else:
            _warn(f"rootless network sandbox unavailable: {sb_detail}")

    if is_killswitch_installed():
        if IS_WINDOWS:
            _ok("firewall kill-switch (leak blocker): installed")
        else:
            _ok("leak blocker: enabled (bubblewrap network namespace, no root)")
    elif IS_WINDOWS:
        _warn("firewall kill-switch not installed (proxy still fails closed via WARP IPv6 bind; run install.bat as Admin to add firewall rule)")
    else:
        _warn("leak blocker off — enable it in the app to run the CLI in the rootless sandbox (no sudo needed)")

    # 7. Real opencode binary + PATH shim check
    real_oc = find_opencode_cli()
    if real_oc:
        _ok(f"real opencode CLI: {real_oc}")
    else:
        _bad("real opencode CLI not found")

    # 8. OpenCode Desktop / background service proxy integration
    proxy_up = False
    try:
        with socket.create_connection(("127.0.0.1", SERVICE_PROXY_PORT), timeout=1.5):
            proxy_up = True
    except OSError:
        pass
    svc_cfg = opencode_service_file()
    svc_proxied = False
    if svc_cfg.is_file():
        try:
            cfg = json.loads(svc_cfg.read_text(encoding="utf-8"))
            env_map = cfg.get("env", {}) if isinstance(cfg.get("env"), dict) else {}
            svc_proxied = f"127.0.0.1:{SERVICE_PROXY_PORT}" in str(env_map.get("HTTPS_PROXY", ""))
        except Exception:
            pass
    if proxy_up and svc_proxied:
        _ok(f"OpenCode Desktop & background service -> WARP lane (127.0.0.1:{SERVICE_PROXY_PORT})")
    elif proxy_up:
        _warn(
            f"service proxy listening on 127.0.0.1:{SERVICE_PROXY_PORT}, but service.json not wired "
            f"— re-run {'install.bat' if IS_WINDOWS else 'kore-setup'}"
        )
    else:
        _warn(
            f"Desktop/service proxy not listening on 127.0.0.1:{SERVICE_PROXY_PORT} — restart the Kore daemon "
            f"(or press Fix everything in the app)"
        )

    # 8b. Linux autostart: warn when it points at a transient `nix run` store path.
    if not IS_WINDOWS:
        autostart = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config")) / "autostart" / "kore.desktop"
        if autostart.is_file():
            try:
                text = autostart.read_text(encoding="utf-8", errors="replace")
                exec_line = next((ln for ln in text.splitlines() if ln.startswith("Exec=")), "")
                if "/nix/store/" in exec_line:
                    _warn(
                        "autostart points at a nix store path; install with `nix profile install .#` "
                        "so the daemon survives garbage collection"
                    )
                elif exec_line:
                    _ok("autostart entry present (XDG)")
            except OSError:
                pass
        else:
            _warn("autostart entry not found (enable 'start with system' in the app)")

    from zen_proxy import proxy_status
    transport = proxy_status()
    print(f"  [i]  proxy: {transport.get('active_tunnels', 0)} active tunnels, "
          f"{transport.get('stream_resets_5m', 0)} cut streams in 5 min")
    from proxy_chain import is_relay_mode, get_current_proxy_spec, relay_state
    if is_relay_mode():
        relay = relay_state(get_current_proxy_spec(), timeout=5.0)
        if relay.get("ok"):
            _ok(f"relay lane {relay.get('lane', '?')}: block {relay.get('block') or 'unassigned'}")
            print(f"       prefix capacity: {relay.get('prefix_capacity', '?')} · "
                  f"WarpGate capacity: {relay.get('warpgate_capacity', '?')}")
        else:
            _bad(f"relay unavailable: {relay.get('error', 'unknown error')}")

    which_oc = shutil.which("opencode")
    shim_name = "opencode.cmd" if IS_WINDOWS else "opencode"
    expected_shim = str(BIN_DIR / shim_name).lower()
    lane_installed = (BIN_DIR / shim_name).is_file()
    lane_bin = shutil.which("kore-lane") if not IS_WINDOWS else None
    if which_oc and which_oc.lower() == expected_shim:
        _ok(f"opencode on PATH -> lane ({which_oc})")
    elif not IS_WINDOWS and lane_bin:
        # NixOS/flake: `kore-lane` is the supported CLI entrypoint; a stale
        # ~/.local/share/Kore/bin/opencode is not needed.
        _ok(f"CLI lane: {lane_bin} (use `kore-lane` for proxy/rotation)")
    elif not IS_WINDOWS and not lane_installed:
        _ok("CLI lane available as `kore-lane`")
    elif which_oc:
        _warn(f"opencode on PATH resolves to {which_oc} instead of {BIN_DIR / shim_name} — open a new terminal or move {BIN_DIR} earlier in PATH")
    else:
        _warn(f"opencode not on PATH — add {BIN_DIR} to {'User PATH' if IS_WINDOWS else 'PATH'}")

    print("")
    print("  all [OK] = ready. run `opencode` from a fresh terminal.")
    print("")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
