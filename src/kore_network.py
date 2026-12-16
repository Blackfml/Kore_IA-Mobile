"""Full Kore network & limit-reset engine backed by the proven WARP/Tor/Proxy/Guard stack."""
from __future__ import annotations

import ctypes as ct
from ctypes import wintypes as wt
import json
import os
from pathlib import Path
import socket
import struct
import sys
import threading
import time
from typing import Any

from kore_common import (
    KORE_DIR,
    append_log,
    kore_launch_argv,
    is_port_open,
    spawn_detached,
)
from kore_platform import opencode_service_file
from ouc_common import (
    DEST_DIR,
    GUARD_DIR,
    GUARD_STATE_FILE,
    LANE_DIR,
    MUTEX_GUARD,
    MUTEX_KEEPER,
    SERVICE_PROXY_PORT,
    bump_egress_epoch,
    current_warp_scope,
    ensure_dirs as ouc_ensure_dirs,
    find_warp_cli,
    get_egress_v6,
    get_warp_local_v6,
    hop_once,
    is_mutex_held,
    keeper_pause_ctx,
    next_free_reset,
    normalize_v6_64,
    rotate_lock_ctx,
    trace_service_proxy,
    trace_via_socks,
    warp_status as ouc_warp_status,
)
import auto_resume
import chat_handoff
import clean_endpoint
import proxy_chain
import tor_manager

_SETTINGS_FILE = DEST_DIR / "app_settings.json"
_SERVICE_ENV_KEYS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")
HEARTBEAT_MAX_AGE = 90.0
MAX_ROTATE_ATTEMPTS = 8
MAX_ROTATE_TOTAL_SECONDS = 120.0


def _load_app_settings() -> dict[str, Any]:
    try:
        if _SETTINGS_FILE.is_file():
            raw = json.loads(_SETTINGS_FILE.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return raw
    except (OSError, ValueError):
        pass
    return {}


def _save_app_settings(patch: dict[str, Any]) -> dict[str, Any]:
    cur = _load_app_settings()
    cur.update(patch)
    _SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    _SETTINGS_FILE.write_text(json.dumps(cur, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return cur


def _worker_cmd(role: str) -> list[str]:
    return kore_launch_argv("--worker", role)


# Restaurado: o fork Linux removeu esta definição, mas o guardião de porta do
# oficial a usa para limitar avisos de dono estrangeiro a 1x/60s.
_PORT_WARN_CACHE: dict[tuple[int, int], float] = {}
_AF_INET = 2
_TCP_TABLE_OWNER_PID_LISTENER = 3
_ERROR_INSUFFICIENT_BUFFER = 122


def _find_tcp_listener_pid(port: int) -> int | None:
    """Return PID listening on IPv4 TCP `port` via GetExtendedTcpTable (no elevation needed), psutil fallback."""
    if os.name == "nt":
        try:
            iphlpapi = ct.WinDLL("iphlpapi")
            iphlpapi.GetExtendedTcpTable.argtypes = [
                wt.LPVOID, ct.POINTER(wt.DWORD), wt.BOOL, wt.ULONG, ct.c_int, wt.ULONG
            ]
            iphlpapi.GetExtendedTcpTable.restype = wt.DWORD
            size = wt.DWORD(0)
            rc = iphlpapi.GetExtendedTcpTable(None, ct.byref(size), False, _AF_INET, _TCP_TABLE_OWNER_PID_LISTENER, 0)
            if rc == _ERROR_INSUFFICIENT_BUFFER and size.value >= 4:
                buf = ct.create_string_buffer(size.value)
                rc = iphlpapi.GetExtendedTcpTable(buf, ct.byref(size), False, _AF_INET, _TCP_TABLE_OWNER_PID_LISTENER, 0)
                if rc == 0:
                    raw = buf.raw
                    count = struct.unpack_from("<I", raw, 0)[0]
                    off = 4
                    for _ in range(count):
                        if off + 24 > len(raw):
                            break
                        _state, _laddr, lport, _raddr, _rport, pid = struct.unpack_from("<6I", raw, off)
                        off += 24
                        if socket.ntohs(lport & 0xFFFF) == port and pid:
                            return int(pid)
        except Exception:
            pass
    try:
        import psutil
        for conn in psutil.net_connections(kind="inet"):
            if conn.status == "LISTEN" and conn.laddr and conn.laddr.port == port and conn.pid:
                return int(conn.pid)
    except Exception:
        pass
    return None


def _find_tcp_listener_owner(port: int) -> dict[str, Any] | None:
    """Return {'pid', 'name', 'exe', 'cmdline'} for the process listening on TCP `port`, or None."""
    pid = _find_tcp_listener_pid(port)
    if not pid:
        return None
    name = ""
    exe = ""
    cmdline = ""
    try:
        import psutil
        proc = psutil.Process(pid)
        name = proc.name() or ""
        try:
            exe = proc.exe() or ""
        except (psutil.AccessDenied, psutil.ZombieProcess):
            exe = ""
        try:
            cmd = proc.cmdline()
            cmdline = " ".join(cmd)[:200] if cmd else name
        except (psutil.AccessDenied, psutil.ZombieProcess):
            cmdline = name
    except Exception:
        pass
    return {"pid": pid, "name": name, "exe": exe, "cmdline": cmdline}


def _is_our_proxy_owner(owner: dict[str, Any] | None) -> bool:
    """True when the process listening on SERVICE_PROXY_PORT belongs to this Kore install."""
    if not owner:
        return False
    exe_l = str(owner.get("exe") or "").lower()
    cmd_l = str(owner.get("cmdline") or "").lower()
    name_l = str(owner.get("name") or "").lower()
    # Explicit Kore executables in %LOCALAPPDATA%\Kore or Programs\Kore
    kore_dir_l = str(KORE_DIR).lower()
    dest_dir_l = str(DEST_DIR).lower()
    if exe_l and (exe_l.startswith(kore_dir_l) or exe_l.startswith(dest_dir_l)):
        return True
    if "programs\\kore\\kore.exe" in exe_l or "programs\\kore\\resources\\kore\\kore.exe" in exe_l:
        return True
    if name_l in ("kore.exe", "koresetup.exe") and "--worker keeper" in cmd_l:
        return True
    # Linux/Nix: o binário pode estar no store (/nix/store/...-kore-1.0.15/bin/kore)
    # e não dentro de KORE_DIR, que no fork é um diretório de dados XDG.
    exe_base = exe_l.rstrip("/\\").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    if "--worker keeper" in cmd_l and (
        exe_base in ("kore", "kore.exe", "kore-daemon", "koresetup", "koresetup.exe", "kore-setup")
        or "warp_keeper.py" in cmd_l
        or "kore_setup.py" in cmd_l
    ):
        return True
    # Dev run from source: python running Kore\src\warp_keeper.py or kore_setup.py --worker keeper
    if "python" in name_l and ("kore" in cmd_l and ("warp_keeper" in cmd_l or "--worker keeper" in cmd_l)):
        return True
    return False


def _foreign_proxy_owner(port: int = SERVICE_PROXY_PORT) -> dict[str, Any] | None:
    """Return owner dict when `port` is bound by a process that is NOT this Kore installation."""
    if not is_port_open("127.0.0.1", port):
        return None
    owner = _find_tcp_listener_owner(port)
    if owner and not _is_our_proxy_owner(owner):
        return owner
    return None


def _worker_mutex_name(role: str) -> str:
    return MUTEX_KEEPER if role == "keeper" else MUTEX_GUARD


def _worker_running(role: str) -> bool:
    # For keeper, never report alive if port 41987 is owned by a foreign process (e.g. another install).
    if role == "keeper":
        foreign = _foreign_proxy_owner(SERVICE_PROXY_PORT)
        if foreign:
            pid = int(foreign.get("pid") or 0)
            now = time.time()
            key = (SERVICE_PROXY_PORT, pid)
            if now - _PORT_WARN_CACHE.get(key, 0.0) >= 60.0:
                _PORT_WARN_CACHE[key] = now
                append_log(
                    f"port {SERVICE_PROXY_PORT} occupied by foreign process: pid={pid} exe={foreign.get('exe') or foreign.get('name')} cmdline={foreign.get('cmdline')}",
                    level="warn",
                )
            return False

    # The named OS mutex is the ground truth of process liveness; never trust an orphan heartbeat file
    # left behind by a worker that exited a few seconds ago.
    if is_mutex_held(_worker_mutex_name(role)):
        return True

    if role == "keeper" and is_port_open("127.0.0.1", SERVICE_PROXY_PORT):
        # Mantém a verificação de dono do oficial: heartbeat é 45s no keeper e
        # um arquivo órfão não prova que o processo está vivo. Se a porta é
        # servida por binário nosso, o keeper está trabalhando — não spawnar
        # duplicado (ele morreria no mutex e geraria spam de log).
        owner = _find_tcp_listener_owner(SERVICE_PROXY_PORT)
        if _is_our_proxy_owner(owner):
            return True
        pid = int(owner["pid"]) if owner else 0
        now = time.time()
        key = (SERVICE_PROXY_PORT, pid)
        if now - _PORT_WARN_CACHE.get(key, 0.0) >= 60.0:
            _PORT_WARN_CACHE[key] = now
            if owner:
                append_log(
                    f"port {SERVICE_PROXY_PORT} occupied with stale keeper heartbeat: pid={owner['pid']} cmdline={owner['cmdline']}",
                    level="warn",
                )
            else:
                append_log(
                    f"port {SERVICE_PROXY_PORT} occupied with stale keeper heartbeat (owner unknown)",
                    level="warn",
                )
    return False


def ensure_workers_running() -> dict[str, bool]:
    """Start the real warp_keeper (:41987 proxy) and zen_guard (auto limit-reset) workers."""
    import win_job
    ouc_ensure_dirs()
    started = {"keeper": False, "guard": False}
    for role in ("keeper", "guard"):
        # Never spawn a duplicate worker when its named mutex is already held.
        if is_mutex_held(_worker_mutex_name(role)):
            continue
        if not _worker_running(role):
            try:
                proc = spawn_detached(_worker_cmd(role), pdeathsig=True)
                assigned = win_job.assign(proc)
                started[role] = True
                append_log(f"spawned Kore worker: {role} (pid={proc.pid}, job={assigned})")
            except Exception as exc:
                append_log(f"failed to spawn worker {role}: {exc}")
    return started


def clear_stale_service_proxy_if_down() -> None:
    """Avoid 'Desktop IPC handler failed' if :41987 proxy is not listening."""
    if is_port_open("127.0.0.1", SERVICE_PROXY_PORT):
        return
    svc_cfg = opencode_service_file()
    if not svc_cfg.is_file():
        return
    try:
        raw = json.loads(svc_cfg.read_text(encoding="utf-8-sig"))
        env_d = raw.get("env") if isinstance(raw, dict) else None
        if isinstance(env_d, dict) and any(f"127.0.0.1:{SERVICE_PROXY_PORT}" in str(v) for v in env_d.values()):
            for k in _SERVICE_ENV_KEYS:
                env_d.pop(k, None)
            if not env_d:
                raw.pop("env", None)
            svc_cfg.write_text(json.dumps(raw, indent=2), encoding="utf-8")
    except Exception:
        pass


class KoreNetworkEngine:
    """Unified controller for WARP (isolated/system), Tor, Custom Proxy, VPN, Keeper & Guard."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._rotate_cond = threading.Condition(self._lock)
        self._rotating = False
        self._started = False
        self._stopping = False
        self._healing = False
        self._tor_setup = False
        self._ip_cache = ""
        self._verified_ip = ""
        self._verified_by = ""
        self._ip_mode = ""
        self._ip_ts = 0.0
        self._last_message = "Pronto."
        self._last_error = ""
        self._last_rotate_ok: bool | None = None
        self._last_rotate_result: dict[str, Any] = {}

    def start(self) -> None:
        self._started = True
        self._stopping = False
        ensure_workers_running()
        threading.Thread(target=self._worker_watchdog_loop, name="kore-worker-watchdog", daemon=True).start()

    def _worker_watchdog_loop(self) -> None:
        while not self._stopping:
            time.sleep(5.0)
            if self._stopping:
                break
            try:
                ensure_workers_running()
            except Exception as exc:
                append_log(f"worker watchdog error: {exc}", level="warn")

    def stop(self) -> None:
        self._stopping = True
        clear_stale_service_proxy_if_down()

    def _read_guard_state(self) -> dict[str, Any]:
        try:
            if GUARD_STATE_FILE.is_file():
                raw = json.loads(GUARD_STATE_FILE.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    return raw
        except Exception:
            pass
        return {}

    def _record_hop(self, new_ip: str) -> None:
        try:
            st = self._read_guard_state()
            st["hops"] = int(st.get("hops", 0) or 0) + 1
            st["last_hop"] = int(time.time())
            st["last_ok_hop"] = time.time()
            st["backoff_until"] = 0
            day = int(next_free_reset())
            if int(st.get("day_key", 0) or 0) != day:
                st["day_key"] = day
                st["day_hops"] = 0
            st["day_hops"] = int(st.get("day_hops", 0) or 0) + 1
            if new_ip:
                st["current"] = new_ip
                st["verified_ip"] = new_ip
                st["verified_by"] = "service-proxy"
            st["last_rotate_ok"] = True
            st["last_error"] = ""
            GUARD_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
            GUARD_STATE_FILE.write_text(json.dumps(st, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        except Exception:
            pass

    def _blacklist_burned_ip(self, addr: str) -> set[str]:
        """Record a limit-burned IPv6 /64 (or IPv4) until the next daily OpenCode quota reset."""
        key = normalize_v6_64(addr) if ":" in (addr or "") else (addr or "").strip()
        now = time.time()
        try:
            st = self._read_guard_state()
            raw_until = st.get("burnt_until") if isinstance(st.get("burnt_until"), dict) else {}
            until = {str(k): float(v) for k, v in raw_until.items() if k and float(v or 0) > now}
            if key:
                until.pop(key, None)
                until[key] = float(next_free_reset(now))
            until = dict(list(until.items())[-200:])
            st["burnt_until"] = until
            st["blacklist"] = list(until.keys())
            GUARD_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
            GUARD_STATE_FILE.write_text(json.dumps(st, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            return set(until.keys())
        except Exception:
            return {key} if key else set()

    def recent_logs(self, lines: int = 35) -> dict[str, Any]:
        def _tail(p: Path) -> list[str]:
            try:
                if p.is_file():
                    return p.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:]
            except OSError:
                pass
            return []
        return {
            "ok": True,
            "guard": _tail(DEST_DIR / "guard" / "guard.log"),
            "keeper": _tail(DEST_DIR / "keeper" / "keeper.log"),
            "kore": _tail(DEST_DIR / "logs" / "kore.log"),
        }

    def run_doctor(self) -> dict[str, Any]:
        try:
            import doctor
            checks = doctor.run_checks() if hasattr(doctor, "run_checks") else []
            return {"ok": True, "checks": checks}
        except Exception as exc:
            return {"ok": False, "error": str(exc), "checks": []}

    def _fetch_ip_for_mode(self, mode: str) -> str:
        if mode == "tor":
            target = tor_manager.get_active_tor_target()
            if target:
                return str(trace_via_socks(target[0], target[1], timeout=7.0).get("ip", "") or "")
            return ""
        if mode in ("warp", "clean"):
            try:
                import warp_aether
                if warp_aether.ready_for_egress():
                    vip = str(warp_aether.status().get("verified_ip") or "")
                    if vip:
                        return vip
            except Exception:
                pass
            return get_egress_v6(timeout=5.0) or (get_warp_local_v6() or "")
        return get_egress_v6(timeout=4.0)

    def status(self, refresh_ip: bool = False) -> dict[str, Any]:
        cfg = proxy_chain.get_egress_config()
        mode = str(cfg.get("mode", "warp") or "warp")
        scope = current_warp_scope()
        now = time.time()
        if refresh_ip or not self._ip_cache or self._ip_mode != mode or (now - self._ip_ts) > 25.0:
            ip = self._fetch_ip_for_mode(mode)
            if ip or mode != self._ip_mode:
                self._ip_cache = ip
                self._ip_mode = mode
                self._ip_ts = now

        warp_bin = find_warp_cli()
        warp_conn = False
        if warp_bin:
            try:
                warp_conn, _, _ = ouc_warp_status(warp_bin)
            except Exception:
                warp_conn = False

        tor_target = tor_manager.get_active_tor_target()
        tor_installed = bool(tor_target or tor_manager.find_tor_exe())
        gstate = self._read_guard_state()
        app_cfg = _load_app_settings()
        backoff_until = int(gstate.get("backoff_until", 0) or 0)
        phase = "rotating" if self._rotating else ("paused" if backoff_until > now else "idle")

        proxy_open = is_port_open("127.0.0.1", SERVICE_PROXY_PORT)
        keeper_owner = _find_tcp_listener_owner(SERVICE_PROXY_PORT) if proxy_open else None
        foreign_owner = keeper_owner if (keeper_owner and not _is_our_proxy_owner(keeper_owner)) else None
        pending_map = gstate.get("pending") if isinstance(gstate.get("pending"), dict) else {}
        verified_ip = self._verified_ip or str(gstate.get("verified_ip", "") or "")
        verified_by = self._verified_by or str(gstate.get("verified_by", "") or ("service-proxy" if verified_ip else ""))
        last_wall_at = int(gstate.get("last_wall_at", 0) or 0)
        last_error = self._last_error or str(gstate.get("last_error", "") or "")
        last_rotate_ok = (
            self._last_rotate_ok
            if self._last_rotate_ok is not None
            else (gstate.get("last_rotate_ok") if "last_rotate_ok" in gstate else None)
        )
        return {
            "ok": True,
            "mode": mode,
            "warp_scope": scope,
            "custom_proxy": str(cfg.get("custom_proxy", "127.0.0.1:10808")),
            "custom_type": str(cfg.get("custom_type", "socks5")),
            "public_ip": verified_ip or self._ip_cache or str(gstate.get("current", "")),
            "verified_ip": verified_ip,
            "verified_by": verified_by,
            "rotating": self._rotating,
            "healing": self._healing,
            "tor_downloading": self._tor_setup,
            "phase": phase,
            "hops": int(gstate.get("hops", 0) or 0),
            "day_hops": int(gstate.get("day_hops", 0) or 0),
            "failed_hops": int(gstate.get("failed_hops", 0) or 0),
            "backoff_until": backoff_until,
            "last_message": self._last_message,
            "last_error": last_error,
            "last_wall_at": last_wall_at,
            "last_rotate_ok": last_rotate_ok,
            "pending_chats": len(pending_map),
            "proxy_running": proxy_open,
            "proxy_port": SERVICE_PROXY_PORT,
            "proxy_owner": keeper_owner,
            "proxy_foreign_owner": foreign_owner,
            "keeper_running": _worker_running("keeper"),
            "keeper_port_owner": keeper_owner,
            "guard_running": _worker_running("guard"),
            "warp_installed": bool(warp_bin),
            "warp_connected": bool(warp_conn),
            "tor_installed": tor_installed,
            "tor_running": bool(tor_target),
            "auto_resume": auto_resume.is_auto_resume_enabled(),
            "chat_handoff": bool(app_cfg.get("new_chat_on_limit", True)),
            "auto_tor": bool(app_cfg.get("auto_tor", True)),
            "recent_handoffs": chat_handoff.recent_moves(max_age=900),
        }

    def set_mode(
        self,
        mode: str,
        custom_proxy: str | None = None,
        custom_type: str | None = None,
        warp_scope: str | None = None,
    ) -> dict[str, Any]:
        mode = str(mode or "warp").strip().lower()
        if mode not in ("warp", "clean", "tor", "custom", "vpn"):
            return {"ok": False, "error": f"Modo de rede inválido: {mode}"}
        cur = proxy_chain.get_egress_config()
        cp = custom_proxy if custom_proxy is not None else str(cur.get("custom_proxy", "127.0.0.1:10808"))
        ct = custom_type if custom_type is not None else str(cur.get("custom_type", "socks5"))
        ws = warp_scope if warp_scope is not None else cur.get("warp_scope")

        if mode == "tor":
            ready, _ = tor_manager.is_tor_bootstrapped()
            if ready:
                ok, msg = proxy_chain.switch_to_tor(wait=False)
                self._ip_cache = ""
                self._ip_mode = "tor"
                self._last_message = msg or "Modo Tor ativado (100% conectado)."
                return {"ok": ok, "message": self._last_message}
            # Bootstrap Tor to 100% in a single background worker BEFORE flipping egress_mode.json,
            # so WARP keeps carrying traffic cleanly instead of dropping connections mid-bootstrap.
            self._start_tor_bootstrap_and_switch_async()
            has_bin = bool(tor_manager.find_tor_exe())
            self._last_message = (
                "Conectando circuito Tor (aguardando 100% bootstrap)…"
                if has_bin
                else "Baixando e conectando Tor portátil (~15 MB) em segundo plano…"
            )
            return {"ok": True, "tor_downloading": True, "message": self._last_message}

        proxy_chain.set_egress_config(mode, cp, ct, ws)
        bump_egress_epoch()
        self._ip_cache = ""
        self._ip_mode = mode
        self._last_message = f"Modo alterado para {mode.upper()}."
        ensure_workers_running()
        return {"ok": True, "message": self._last_message}

    def _start_tor_bootstrap_and_switch_async(self) -> None:
        if self._tor_setup:
            return
        self._tor_setup = True

        def _run() -> None:
            try:
                ok, msg = proxy_chain.switch_to_tor(wait=True)
                if ok:
                    self._ip_cache = ""
                    self._ip_mode = "tor"
                    self._last_error = ""
                    self._last_message = "Modo Tor ativado e conectado (100%)."
                else:
                    self._last_error = msg
                    self._last_message = f"Tor não conectou ({msg}) — mantendo modo atual."
                append_log(f"tor switch: ok={ok} {msg}")
            finally:
                self._tor_setup = False

        threading.Thread(target=_run, name="kore-tor-bootstrap", daemon=True).start()

    def _trigger_limit_resume(self, session_id: str, reason: str) -> None:
        is_limit = bool(session_id) or ("limit" in (reason or "").lower())
        if not is_limit or not auto_resume.is_auto_resume_enabled():
            return
        now = int(time.time())
        if session_id:
            try:
                st = self._read_guard_state()
                pending = st.get("pending") if isinstance(st.get("pending"), dict) else {}
                pending[session_id] = now
                st["pending"] = pending
                st["last_wall_at"] = now
                GUARD_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
                GUARD_STATE_FILE.write_text(json.dumps(st, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            except Exception:
                pass
        try:
            GUARD_DIR.mkdir(parents=True, exist_ok=True)
            (GUARD_DIR / "kick").write_text(str(time.time()), encoding="utf-8")
        except Exception:
            pass

        def _dispatch() -> None:
            time.sleep(1.2)
            try:
                auto_resume.clear_opencode_free_limit()
                handoff_on = bool(_load_app_settings().get("new_chat_on_limit", True)) and bool(
                    getattr(chat_handoff, "AVAILABLE", True)
                )
                target_sid = session_id
                if not target_sid:
                    latest_info = auto_resume.get_latest_session_info()
                    if latest_info:
                        target_sid = str(latest_info[0] or "")
                if handoff_on and target_sid:
                    new_sid, h_note = chat_handoff.move_to_new_chat(target_sid)
                    if new_sid:
                        try:
                            st2 = self._read_guard_state()
                            st2.setdefault("resumed", {})[target_sid] = time.time()
                            (st2.get("pending") or {}).pop(target_sid, None)
                            GUARD_STATE_FILE.write_text(json.dumps(st2, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                        except Exception:
                            pass
                        append_log(f"post-rotate handoff ({target_sid[:12]} -> {new_sid[:12]}): ok {h_note}")
                        return
                    append_log(f"post-rotate handoff fallback ({target_sid[:12]}): {h_note}", level="warn")
                targets = [target_sid] if target_sid else None
                ok, note = auto_resume.resume_active_session(targets)
                append_log(f"post-rotate auto-resume ({target_sid or 'latest'}): ok={ok} {note}")
            except Exception as exc:
                append_log(f"post-rotate auto-resume error: {exc}", level="warn")

        threading.Thread(target=_dispatch, name="kore-post-rotate-resume", daemon=True).start()

    def _fallback_to_tor_rotation(self, old_ip: str) -> dict[str, Any] | None:
        """Automatic Tor fallback when WARP is absent or exhausted and auto_tor is enabled."""
        if not bool(_load_app_settings().get("auto_tor", True)):
            return None
        try:
            if not tor_manager.get_active_tor_target() and not tor_manager.find_tor_exe():
                ok_dl, msg_dl = tor_manager.download_and_extract_tor()
                if not ok_dl:
                    append_log(f"auto-tor download failed: {msg_dl}", level="warn")
                    return None
            ok_sw, msg_sw = proxy_chain.switch_to_tor(wait=True)
            if not ok_sw:
                append_log(f"auto-tor switch failed: {msg_sw}", level="warn")
                return None
            tor_manager.rotate_tor_circuit()
            for _ in range(3):
                after_trace = trace_service_proxy(timeout=8.0)
                ip = str(after_trace.get("ip", "") or "")
                if ip and (not old_ip or ip != old_ip):
                    bump_egress_epoch()
                    self._record_hop(ip)
                    self._verified_ip = ip
                    self._verified_by = "service-proxy"
                    self._ip_cache = ip
                    self._ip_mode = "tor"
                    self._ip_ts = time.time()
                    self._last_error = ""
                    self._last_rotate_ok = True
                    self._last_message = f"Fallback Tor ativo — novo IP confirmado via :{SERVICE_PROXY_PORT}: {ip}"
                    return {"ok": True, "ip": ip, "mode": "tor", "verified_by": "service-proxy", "message": self._last_message}
                time.sleep(1.5)
        except Exception as exc:
            append_log(f"auto-tor fallback error: {exc}", level="warn")
        return None

    def rotate_now(self, reason: str = "", session_id: str = "") -> dict[str, Any]:
        session_id = (session_id or "").strip()
        reason = (reason or "").strip()
        with self._rotate_cond:
            if self._rotating:
                # Coalesce concurrent callers: wait for the active rotation instead of failing with HTTP 400.
                self._rotate_cond.wait(timeout=130.0)
                if self._last_rotate_result:
                    if self._last_rotate_result.get("ok") and session_id:
                        self._trigger_limit_resume(session_id, reason)
                    return dict(self._last_rotate_result)
                msg = "Troca de IP já está em andamento."
                return {"ok": False, "error": msg, "message": msg}
            self._rotating = True

        result: dict[str, Any] = {"ok": False, "error": "Falha desconhecida na rotação.", "message": "Falha desconhecida na rotação."}
        try:
            if self._started:
                ensure_workers_running()
                if not is_port_open("127.0.0.1", SERVICE_PROXY_PORT):
                    deadline_port = time.monotonic() + 6.0
                    while time.monotonic() < deadline_port and not is_port_open("127.0.0.1", SERVICE_PROXY_PORT):
                        time.sleep(0.3)

            cfg = proxy_chain.get_egress_config()
            mode = str(cfg.get("mode", "warp") or "warp")
            auto_resume.clear_opencode_free_limit()

            if mode == "vpn":
                self._last_error = ""
                self._last_rotate_ok = True
                self._last_message = "Modo VPN: troque o servidor no app da sua VPN."
                result = {"ok": True, "message": self._last_message}
                return result

            foreign = _foreign_proxy_owner(SERVICE_PROXY_PORT)
            if foreign:
                owner_desc = f"PID {foreign.get('pid')} ({foreign.get('name') or foreign.get('exe') or 'processo externo'})"
                self._last_rotate_ok = False
                self._last_error = f"Porta {SERVICE_PROXY_PORT} ocupada por outra cópia: {owner_desc}. Feche-a para o Kore controlar o proxy."
                self._last_message = self._last_error
                result = {"ok": False, "error": self._last_error, "message": self._last_message, "proxy_foreign_owner": foreign}
                return result

            before_trace_initial = trace_service_proxy(timeout=6.0)
            initial_ip = str(before_trace_initial.get("ip", "") or "")
            initial_prefix = normalize_v6_64(initial_ip)

            with rotate_lock_ctx(timeout=135.0) as waited_for_peer:
                if waited_for_peer:
                    # zen_guard just finished rotating in the worker process; check if the proxy IP already changed!
                    peer_trace = trace_service_proxy(timeout=6.0)
                    peer_ip = str(peer_trace.get("ip", "") or "")
                    peer_warp = str(peer_trace.get("warp", "") or "").lower()
                    peer_changed = bool(peer_ip) and (
                        (mode == "tor" and peer_ip != initial_ip)
                        or (mode != "tor" and peer_warp in ("on", "plus") and (not initial_prefix or normalize_v6_64(peer_ip) != initial_prefix))
                    )
                    if peer_changed:
                        self._verified_ip = peer_ip
                        self._verified_by = "service-proxy"
                        self._ip_cache = peer_ip
                        self._ip_mode = mode
                        self._ip_ts = time.time()
                        self._last_error = ""
                        self._last_rotate_ok = True
                        self._last_message = f"Novo IP confirmado via :{SERVICE_PROXY_PORT}: {peer_ip}"
                        self._trigger_limit_resume(session_id, reason)
                        result = {"ok": True, "ip": peer_ip, "verified_by": "service-proxy", "message": self._last_message}
                        return result

                cfg = proxy_chain.get_egress_config()
                mode = str(cfg.get("mode", "warp") or "warp")

                if mode == "tor":
                    old_ip = initial_ip
                    ok, msg = tor_manager.rotate_tor_circuit()
                    ip = ""
                    for _ in range(3):
                        after_trace = trace_service_proxy(timeout=8.0)
                        ip = str(after_trace.get("ip", "") or "")
                        if ip and (not old_ip or ip != old_ip):
                            break
                        time.sleep(1.2)
                    if not ok or not ip or (old_ip and ip == old_ip):
                        self._last_rotate_ok = False
                        self._last_error = f"Tor não confirmou novo IP no proxy :{SERVICE_PROXY_PORT} ({msg or 'sem resposta'})."
                        self._last_message = self._last_error
                        result = {"ok": False, "ip": ip, "error": self._last_error, "message": self._last_message}
                        return result
                    bump_egress_epoch()
                    self._record_hop(ip)
                    self._verified_ip = ip
                    self._verified_by = "service-proxy"
                    self._ip_cache = ip
                    self._ip_mode = "tor"
                    self._ip_ts = time.time()
                    self._last_error = ""
                    self._last_rotate_ok = True
                    self._last_message = f"Tor rotacionado ({ip}) via :{SERVICE_PROXY_PORT}."
                    self._trigger_limit_resume(session_id, reason)
                    result = {"ok": True, "ip": ip, "verified_by": "service-proxy", "message": self._last_message}
                    return result

                if mode == "custom":
                    old_ip = initial_ip
                    ok, msg = proxy_chain.rotate_custom_proxy()
                    if not ok:
                        self._last_rotate_ok = False
                        self._last_error = msg
                        self._last_message = msg
                        result = {"ok": False, "error": msg, "message": msg}
                        return result
                    bump_egress_epoch()
                    after_trace = trace_service_proxy(timeout=8.0)
                    ip = str(after_trace.get("ip", "") or "")
                    self._verified_ip = ip
                    self._verified_by = "service-proxy" if ip else ""
                    if ip:
                        self._ip_cache = ip
                        self._ip_mode = "custom"
                        self._ip_ts = time.time()
                    self._last_error = ""
                    self._last_rotate_ok = True
                    self._last_message = f"{msg} ({old_ip or '?'} -> {ip or '?'})"
                    self._trigger_limit_resume(session_id, reason)
                    result = {"ok": True, "ip": ip, "verified_by": self._verified_by, "message": self._last_message}
                    return result

                # 1. Aether multi-hop user-space backend (Windows & Linux)
                try:
                    import warp_aether
                    if warp_aether.enabled() and (warp_aether.ready_for_egress() or warp_aether.locate_binary()[0]):
                        proxy_listening = is_port_open("127.0.0.1", SERVICE_PROXY_PORT)
                        init_buck = normalize_v6_64(initial_ip) if ":" in initial_ip else initial_ip
                        last_ae_err = ""
                        for ae_attempt in range(2):
                            ae_res = warp_aether.rotate(force=(ae_attempt > 0))
                            if not ae_res or not ae_res.get("ok"):
                                last_ae_err = str((ae_res or {}).get("msg") or "rotate_failed")
                                if getattr(warp_aether, "_RUNTIME_BLOCKED", False):
                                    break
                                continue
                            bump_egress_epoch()
                            after = trace_service_proxy(timeout=8.0) if proxy_listening else {}
                            ip = str(after.get("ip", "") or ("" if proxy_listening else ae_res.get("ip", "")) or "")
                            new_buck = normalize_v6_64(ip) if ":" in ip else ip
                            if ip and (not init_buck or new_buck != init_buck):
                                tier_lbl = f"{ae_res.get('tier', 'masque')}/slot{ae_res.get('slot', 0)}"
                                self._record_hop(ip)
                                self._verified_ip = ip
                                self._verified_by = "service-proxy"
                                self._ip_cache = ip
                                self._ip_mode = mode
                                self._ip_ts = time.time()
                                self._last_error = ""
                                self._last_rotate_ok = True
                                self._last_message = f"Aether WARP ({tier_lbl}) rotacionado ({ip}) via :{SERVICE_PROXY_PORT}."
                                self._trigger_limit_resume(session_id, reason)
                                result = {
                                    "ok": True,
                                    "ip": ip,
                                    "tier": ae_res.get("tier"),
                                    "slot": ae_res.get("slot"),
                                    "verified_by": "service-proxy",
                                    "message": self._last_message,
                                }
                                return result
                            last_ae_err = "mesmo IP/prefixo após rotação"
                        if not getattr(warp_aether, "_RUNTIME_BLOCKED", False) and warp_aether.locate_binary()[0]:
                            self._last_error = f"Aether WARP não confirmou novo IP via :{SERVICE_PROXY_PORT} ({last_ae_err})."
                            self._last_rotate_ok = False
                            self._last_message = self._last_error
                            result = {"ok": False, "error": self._last_error, "message": self._last_message}
                            return result
                except Exception as exc:
                    append_log(f"kore_network: Aether WARP rotation error: {exc}", level="warn")

                # 2. No Linux/Nix (ou fallback Windows) o backend embutido (usque) substitui o warp-cli
                # quando não há CLI ou quando o usuário escolheu explicitamente 'embedded'.
                warp_bin = find_warp_cli()
                try:
                    import warp_embedded
                    configured_backend, _ = warp_embedded._resolve_backend()
                    if (not warp_bin or configured_backend == "embedded") and warp_embedded.ready_for_egress():
                        we_res = warp_embedded.rotate()
                        if we_res and we_res.get("ok"):
                            after = trace_service_proxy(timeout=8.0)
                            ip = str(after.get("ip", "") or "")
                            if ip and (not initial_ip or ip != initial_ip):
                                bump_egress_epoch()
                                self._record_hop(ip)
                                self._verified_ip = ip
                                self._verified_by = "service-proxy"
                                self._ip_cache = ip
                                self._ip_mode = mode
                                self._ip_ts = time.time()
                                self._last_error = ""
                                self._last_rotate_ok = True
                                self._last_message = f"WARP embutido rotacionado ({ip}) via :{SERVICE_PROXY_PORT}."
                                self._trigger_limit_resume(session_id, reason)
                                return {"ok": True, "ip": ip, "verified_by": "service-proxy", "message": self._last_message}
                            self._last_error = "WARP embutido rotacionou, mas o proxy não confirmou novo IP."
                            self._last_rotate_ok = False
                            self._last_message = self._last_error
                            return {"ok": False, "error": self._last_error, "message": self._last_message}
                except Exception as exc:
                    append_log(f"kore_network: embedded WARP rotation error: {exc}", level="warn")

                if not warp_bin:
                    tor_res = self._fallback_to_tor_rotation(initial_ip)
                    if tor_res:
                        self._trigger_limit_resume(session_id, reason)
                        result = tor_res
                        return result
                    self._last_rotate_ok = False
                    self._last_error = "Cloudflare WARP (warp-cli) não instalado e fallback Tor indisponível."
                    self._last_message = self._last_error
                    result = {"ok": False, "error": self._last_error, "message": self._last_message}
                    return result

                old_ip = initial_ip
                old_prefix = initial_prefix
                is_limit = bool(session_id) or ("limit" in (reason or "").lower())
                gstate = self._read_guard_state()
                now_ts = time.time()
                rapid_rewall = is_limit and (now_ts - float(gstate.get("last_ok_hop", 0) or 0) <= 180.0)
                if is_limit and old_ip:
                    active_blacklist = self._blacklist_burned_ip(old_ip)
                else:
                    blacklist = {str(x) for x in (gstate.get("blacklist") or []) if x}
                    burnt_until = gstate.get("burnt_until") if isinstance(gstate.get("burnt_until"), dict) else {}
                    active_blacklist = {
                        p for p in blacklist
                        if float(burnt_until.get(p, now_ts + 1) or 0) > now_ts
                    }

                warp_endpoints = (
                    "",
                    "162.159.192.1:2408",
                    "188.114.96.1:2408",
                    "162.159.193.5:2408",
                    "188.114.98.1:2408",
                    "162.159.195.1:2408",
                    "162.159.192.1:500",
                    "188.114.96.1:4500",
                )

                confirmed_ip = ""
                burnt_candidate = ""
                fail_reason = "proxy-down"
                deadline = time.monotonic() + MAX_ROTATE_TOTAL_SECONDS
                with keeper_pause_ctx("kore-ui-hop", seconds=180):
                    for attempt in range(1, MAX_ROTATE_ATTEMPTS + 1):
                        if time.monotonic() >= deadline:
                            fail_reason = "timeout"
                            break
                        use_new_reg = rapid_rewall or (attempt >= 2)
                        alt_ep = warp_endpoints[(attempt - 1) % len(warp_endpoints)] if attempt >= 2 else ""
                        try:
                            cand = hop_once(
                                warp_bin,
                                max_reg_tries=3,
                                force_new_reg=use_new_reg,
                                alt_endpoint=alt_ep,
                            )
                        except TypeError:
                            cand = hop_once(warp_bin, max_reg_tries=3)
                        if not cand:
                            fail_reason = "warp-hop-failed"
                            continue
                        proxy_ip = ""
                        proxy_warp = ""
                        for settle_try in range(2):
                            after_trace = trace_service_proxy(timeout=6.0)
                            proxy_ip = str(after_trace.get("ip", "") or "")
                            proxy_warp = str(after_trace.get("warp", "") or "").lower()
                            if proxy_ip and proxy_warp in ("on", "plus"):
                                break
                            if settle_try == 0:
                                time.sleep(1.5)
                        if not proxy_ip:
                            fail_reason = f"proxy :{SERVICE_PROXY_PORT} não respondeu após hop"
                            continue
                        if proxy_warp not in ("on", "plus"):
                            fail_reason = f"leak (warp={proxy_warp or 'off'} no proxy :{SERVICE_PROXY_PORT})"
                            continue
                        new_prefix = normalize_v6_64(proxy_ip)
                        if old_prefix and new_prefix == old_prefix:
                            fail_reason = f"mesmo /64 ({proxy_ip}) após tentativa {attempt}"
                            continue
                        if new_prefix and new_prefix in active_blacklist:
                            burnt_candidate = proxy_ip
                            fail_reason = f"/64 na blacklist ({proxy_ip})"
                            continue
                        confirmed_ip = proxy_ip
                        break

                    if not confirmed_ip and burnt_candidate:
                        # Keep WARP active as primary engine: recycle least-recently-used /64 rather than abandoning WARP.
                        confirmed_ip = burnt_candidate

                if not confirmed_ip:
                    tor_res = self._fallback_to_tor_rotation(old_ip)
                    if tor_res:
                        self._trigger_limit_resume(session_id, reason)
                        result = tor_res
                        return result
                    self._last_rotate_ok = False
                    self._last_error = f"Rotação WARP não confirmada via :{SERVICE_PROXY_PORT}: {fail_reason}."
                    self._last_message = self._last_error
                    append_log(f"rotate_now failed: {self._last_error}", level="warn")
                    result = {"ok": False, "error": self._last_error, "message": self._last_message}
                    return result

                try:
                    (LANE_DIR / "edge_reroll").write_text(str(time.time()), encoding="utf-8")
                except OSError:
                    pass
                bump_egress_epoch()
                self._record_hop(confirmed_ip)
                self._verified_ip = confirmed_ip
                self._verified_by = "service-proxy"
                self._ip_cache = confirmed_ip
                self._ip_mode = mode
                self._ip_ts = time.time()
                self._last_error = ""
                self._last_rotate_ok = True
                self._last_message = f"Novo IP WARP confirmado via :{SERVICE_PROXY_PORT}: {confirmed_ip}"
                self._trigger_limit_resume(session_id, reason)
                result = {"ok": True, "ip": confirmed_ip, "verified_by": "service-proxy", "message": self._last_message}
                return result
        finally:
            if result.get("ok"):
                # Quota is bound to the old exit address: clear ALL gateway model cooldowns
                # after any confirmed egress rotation (egress.rotated -> clear_cooldowns).
                try:
                    import opennexus_gateway
                    opennexus_gateway.clear_cooldowns()
                except Exception:  # noqa: BLE001
                    pass
            with self._rotate_cond:
                self._last_rotate_result = result
                self._rotating = False
                self._rotate_cond.notify_all()

    def heal_warp(self) -> dict[str, Any]:
        with self._lock:
            if self._healing:
                return {"ok": False, "message": "Desbloqueio do WARP já em andamento."}
            self._healing = True
        try:
            ok, msg = clean_endpoint.auto_heal_warp_endpoint(timeout=18.0)
            self._last_message = msg
            return {"ok": ok, "message": msg}
        finally:
            with self._lock:
                self._healing = False

    def reconcile_warp_backends(self) -> dict[str, str]:
        """Stop inactive embedded WARP backends so switching backends leaves no orphan process/port."""
        stopped: list[str] = []
        resolved = "cli"
        try:
            import warp_aether
            _, resolved = warp_aether._resolve_backend()
            if resolved != "aether":
                st_ae = warp_aether.status()
                if st_ae.get("aether_pid") or warp_aether._RELAY_SERVER is not None:
                    warp_aether.stop()
                    stopped.append("aether")
        except Exception as exc:
            append_log(f"reconcile_warp_backends (aether): {exc}", level="warn")
        try:
            import warp_embedded
            _, emb_resolved = warp_embedded._resolve_backend()
            if emb_resolved != "embedded":
                st_we = warp_embedded.status()
                if st_we.get("usque_pid") or warp_embedded._RELAY_SERVER is not None:
                    warp_embedded.stop()
                    stopped.append("embedded")
        except Exception as exc:
            append_log(f"reconcile_warp_backends (embedded): {exc}", level="warn")
        return {"resolved": resolved, "stopped": ",".join(stopped)}

    def update_options(self, patch: dict[str, Any]) -> dict[str, Any]:
        if "warp_backend" in patch:
            self.reconcile_warp_backends()
        if "auto_resume" in patch:
            auto_resume.set_auto_resume(bool(patch["auto_resume"]))
        if "chat_handoff" in patch:
            _save_app_settings({"new_chat_on_limit": bool(patch["chat_handoff"])})
        if "auto_tor" in patch:
            _save_app_settings({"auto_tor": bool(patch["auto_tor"])})
        if "egress_mode" in patch or "warp_scope" in patch or "custom_proxy" in patch:
            cur = proxy_chain.get_egress_config()
            self.set_mode(
                mode=str(patch.get("egress_mode") or cur.get("mode", "warp")),
                custom_proxy=patch.get("custom_proxy"),
                custom_type=patch.get("custom_type"),
                warp_scope=patch.get("warp_scope"),
            )
        return self.status(refresh_ip=False)
