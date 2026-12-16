"""Kore background daemon: local HTTP bridge (127.0.0.1:41990) for UI, Network, Themes, Usage, Media & Plugins."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ctypes
import hashlib
import hmac
import json
import os
from pathlib import Path
import sys
import threading
import time
import urllib.parse
from typing import Any

import kore_asar
import kore_platform
from kore_common import (
    DAEMON_HOST,
    DAEMON_PORT,
    KORE_DIR,
    VERSION,
    append_log,
    daemon_launch_command,
    daemon_token,
    ensure_dirs,
    kore_launch_argv,
    load_settings,
    save_settings,
    set_windows_autostart,
    spawn_detached,
)
from kore_network import KoreNetworkEngine, ensure_workers_running
import kore_plugins
import kore_providers
from kore_ui_js import build_kore_bundle_js
import opennexus_gateway
import opennexus_impersonate
import opennexus_memory
import opennexus_spotify
import opennexus_themes
import opennexus_usage
import ouc_migrate
import warp_aether
import warp_embedded
import win_job

_DAEMON_MUTEX_NAME = "Local\\Kore-Daemon"
_ERROR_ALREADY_EXISTS = 183
_ALLOWED_ORIGIN_SCHEMES = ("file://", "app://", "oc://", "opencode://", "tauri://")


def _origin_allowed(origin: str) -> bool:
    """Accept the desktop WebViews plus loopback HTTP origins (mobile PWA/proxy)."""
    low = (origin or "").strip().lower()
    if not low:
        return True
    if low == "null" or low.startswith(_ALLOWED_ORIGIN_SCHEMES):
        return True
    try:
        parsed = urllib.parse.urlsplit(low)
    except ValueError:
        return False
    return parsed.scheme in ("http", "https") and parsed.hostname in ("127.0.0.1", "localhost")

_NET = KoreNetworkEngine()
_bundle_lock = threading.Lock()
_bundle_cache: tuple[bytes, str] | None = None


def _bundle_with_etag() -> tuple[bytes, str]:
    """Build the 250 KB UI bundle once; reloads are answered with an ETag/304."""
    global _bundle_cache
    if _bundle_cache is None:
        with _bundle_lock:
            if _bundle_cache is None:
                raw = build_kore_bundle_js().encode("utf-8")
                _bundle_cache = (raw, hashlib.sha256(raw).hexdigest())
    return _bundle_cache


class _KoreHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    _cached_token: str | None = None

    @classmethod
    def _token(cls) -> str:
        if not cls._cached_token:
            cls._cached_token = daemon_token(create=True)
        return cls._cached_token

    def log_message(self, fmt: str, *args: object) -> None:
        return

    def _origin_ok(self) -> bool:
        host = (self.headers.get("Host") or "").strip().lower()
        if host:
            host_only = host.split(":", 1)[0]
            if host_only not in ("127.0.0.1", "localhost"):
                return False
        origin = (self.headers.get("Origin") or "").strip()
        if not origin:
            return True
        return _origin_allowed(origin)

    def _authorized(self, qs: dict[str, list[str]] | None = None) -> bool:
        expected = self._token()
        hdr = (self.headers.get("X-Kore-Token") or "").strip()
        if hdr and hmac.compare_digest(hdr, expected):
            return True
        if qs:
            qt = ((qs.get("t") or [""])[0] or "").strip()
            if qt and hmac.compare_digest(qt, expected):
                return True
        return False

    def _cors_headers(self, cache: str = "no-store") -> None:
        origin = (self.headers.get("Origin") or "").strip()
        if origin and _origin_allowed(origin):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-OpenNexus, X-Kore, X-Kore-Token")
        self.send_header("Cache-Control", cache)

    def _send_bytes(self, code: int, ctype: str, payload: bytes) -> None:
        self.send_response(code)
        self._cors_headers()
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _send_json(self, code: int, obj: Any) -> None:
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send_bytes(code, "application/json; charset=utf-8", raw)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > 30 * 1024 * 1024:
            return {}
        raw = self.rfile.read(length)
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else {}

    def do_OPTIONS(self) -> None:
        if not self._origin_ok():
            return self._send_json(403, {"ok": False, "error": "Origem ou Host não autorizado."})
        self.send_response(204)
        self._cors_headers()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        if not self._origin_ok():
            return self._send_json(403, {"ok": False, "error": "Origem ou Host não autorizado."})
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/health":
            if not self._authorized(qs):
                return self._send_json(403, {"ok": False, "error": "Token ausente ou inválido."})
            return self._send_json(200, {"ok": True, "product": "Kore", "version": VERSION})
        if path == "/kore.js":
            if not self._authorized(qs):
                return self._send_json(403, {"ok": False, "error": "Token ausente ou inválido."})
            js, digest = _bundle_with_etag()
            etag = '"' + digest + '"'
            if hmac.compare_digest((self.headers.get("If-None-Match") or "").strip(), etag):
                self.send_response(304)
                self._cors_headers("no-cache")
                self.send_header("ETag", etag)
                self.end_headers()
                return
            self.send_response(200)
            self._cors_headers("no-cache")
            self.send_header("ETag", etag)
            self.send_header("Content-Type", "application/javascript; charset=utf-8")
            self.send_header("Content-Length", str(len(js)))
            self.end_headers()
            self.wfile.write(js)
        if path == "/appearance":
            rev = (qs.get("rev") or [""])[0]
            return self._send_json(200, opennexus_themes.appearance(rev))
        if path in ("/wallpaper/image", "/themes/wallpaper"):
            result = opennexus_themes.wallpaper_bytes()
            raw, mime = result if result else (None, None)
            if not raw:
                return self._send_json(404, {"ok": False})
            return self._send_bytes(200, mime or "application/octet-stream", raw)
        if path == "/themes/state":
            rev = (qs.get("revision") or qs.get("rev") or [""])[0]
            return self._send_json(200, opennexus_themes.appearance(rev))
        if path == "/themes/ascii_scenes.js":
            # Compatibilidade com bundles em cache: o engine atual vem em /kore.js.
            return self._send_bytes(
                200, "application/javascript; charset=utf-8", opennexus_themes.ascii_scenes_bytes()
            )
        if path == "/usage/stats":
            force = (qs.get("force") or [""])[0] == "1"
            return self._send_json(200, opennexus_usage.stats(force=force))
        if path == "/spotify/state":
            return self._send_json(200, opennexus_spotify.dispatch("state", {
                "refresh": (qs.get("refresh") or [""])[0] == "1",
                "source": (qs.get("source") or ["auto"])[0],
            }))
        if path == "/api/themes":
            return self._send_json(200, opennexus_themes.catalog_state())
        if path == "/api/status":
            force = (qs.get("refresh") or [""])[0] == "1"
            gw = opennexus_gateway.status()
            gw["impersonate_available"] = bool(opennexus_impersonate.is_available())
            return self._send_json(200, {
                "ok": True,
                "version": VERSION,
                "network": _NET.status(refresh_ip=force),
                "gateway": gw,
                "settings": load_settings(),
                "asar": kore_asar.status(),
                "warp_embedded": warp_embedded.status(),
                "warp_aether": warp_aether.status(),
            })
        if path == "/api/warp-embedded":
            if not self._authorized(qs):
                return self._send_json(403, {"ok": False, "error": "Token ausente ou inválido."})
            return self._send_json(200, warp_embedded.status())
        if path == "/api/warp-aether":
            if not self._authorized(qs):
                return self._send_json(403, {"ok": False, "error": "Token ausente ou inválido."})
            return self._send_json(200, warp_aether.status())
        if path == "/api/memory":
            req_key = ((qs.get("key") or [""])[0] or "").strip() or None
            return self._send_json(200, opennexus_memory.listing(active_key=req_key))
        if path == "/api/gateway":
            gw = opennexus_gateway.status()
            gw["impersonate_available"] = bool(opennexus_impersonate.is_available())
            return self._send_json(200, gw)
        if path == "/api/logs":
            return self._send_json(200, _NET.recent_logs())
        if path == "/api/doctor":
            return self._send_json(200, _NET.run_doctor())
        if path == "/api/selftest":
            return self._send_json(200, kore_asar.run_selftest())
        if path == "/api/plugins":
            force = (qs.get("force") or [""])[0] == "1"
            return self._send_json(200, kore_plugins.catalog(force=force))
        if path == "/api/plugins/bundle":
            return self._send_json(200, kore_plugins.active_bundle())
        if path == "/api/providers":
            return self._send_json(200, kore_providers.status())
        return self._send_json(404, {"ok": False, "error": "Rota não encontrada."})

    def do_POST(self) -> None:
        if not self._origin_ok():
            return self._send_json(403, {"ok": False, "error": "Origem ou Host não autorizado."})
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)
        if not self._authorized(qs):
            return self._send_json(403, {"ok": False, "error": "Token ausente ou inválido."})
        try:
            body = self._read_json()
        except Exception:
            return self._send_json(400, {"ok": False, "error": "JSON inválido."})

        if path == "/spotify/action":
            res = opennexus_spotify.dispatch(str(body.get("action") or "state"), body.get("payload"))
            return self._send_json(200 if res.get("ok") else 400, res)
        if path == "/api/rotate":
            res = _NET.rotate_now(
                reason=str(body.get("reason") or ""),
                session_id=str(body.get("session_id") or body.get("sessionId") or ""),
            )
            return self._send_json(200 if res.get("ok") else 400, res)
        if path == "/api/shutdown":
            srv = getattr(self, "server", None)
            if srv is not None:
                threading.Thread(target=srv.shutdown, name="kore-shutdown", daemon=True).start()
            return self._send_json(200, {"ok": True, "message": "Encerrando daemon Kore para atualização."})
        if path == "/api/heal-warp":
            res = _NET.heal_warp()
            return self._send_json(200 if res.get("ok") else 400, res)
        if path == "/api/warp-embedded":
            act = str(body.get("action") or "status").strip().lower()
            if act == "start":
                res = warp_embedded.start()
                return self._send_json(200 if res.get("ok") else 400, {**res, "status": warp_embedded.status()})
            if act == "stop":
                res = warp_embedded.stop()
                return self._send_json(200 if res.get("ok") else 400, {**res, "status": warp_embedded.status()})
            if act == "rotate":
                res = warp_embedded.rotate()
                return self._send_json(200 if res.get("ok") else 400, {**res, "status": warp_embedded.status()})
            if act == "status":
                return self._send_json(200, {"ok": True, **warp_embedded.status()})
            return self._send_json(400, {"ok": False, "error": f"Ação desconhecida: {act}"})
        if path == "/api/warp-aether":
            act = str(body.get("action") or "status").strip().lower()
            if act == "start":
                res = warp_aether.start(tier=body.get("tier"), slot=body.get("slot"))
                return self._send_json(200 if res.get("ok") else 400, {**res, "status": warp_aether.status()})
            if act == "stop":
                res = warp_aether.stop()
                return self._send_json(200 if res.get("ok") else 400, {**res, "status": warp_aether.status()})
            if act == "rotate":
                res = warp_aether.rotate(reprovision=bool(body.get("reprovision", False)))
                return self._send_json(200 if res.get("ok") else 400, {**res, "status": warp_aether.status()})
            if act == "status":
                return self._send_json(200, {"ok": True, **warp_aether.status()})
            return self._send_json(400, {"ok": False, "error": f"Ação desconhecida: {act}"})
        if path == "/api/memory":
            act = str(body.get("action") or "").strip().lower()
            key = str(body.get("key") or "global").strip() or "global"
            if act == "add":
                name = str(body.get("name") or key).strip() or key
                mpath = str(body.get("path") or "").strip()
                res = opennexus_memory.add(key, name, mpath, str(body.get("text") or ""), source="ui")
                return self._send_json(200 if res.get("ok") else 400, res)
            if act == "delete":
                try:
                    idx = int(body.get("index"))
                except (TypeError, ValueError):
                    return self._send_json(400, {"ok": False, "error": "Índice inválido."})
                res = opennexus_memory.delete(key, idx)
                return self._send_json(200 if res.get("ok") else 400, res)
            if act == "clear_project":
                res = opennexus_memory.clear(key)
                return self._send_json(200 if res.get("ok") else 400, res)
            if act == "clear_all":
                res = opennexus_memory.clear(None)
                return self._send_json(200 if res.get("ok") else 400, res)
            return self._send_json(400, {"ok": False, "error": f"Ação de memória desconhecida: {act}"})
        if path == "/api/network":
            st = _NET.update_options(body)
            return self._send_json(200, {"ok": True, "network": st})
        if path == "/api/gateway":
            act = str(body.get("action") or "status")
            if act == "start":
                save_settings({"gateway_enabled": True})
                res = opennexus_gateway.start_for_mode()
                res["impersonate_available"] = bool(opennexus_impersonate.is_available())
                return self._send_json(200 if res.get("ok") else 400, res)
            if act == "stop":
                save_settings({"gateway_enabled": False})
                res = opennexus_gateway.stop_for_mode()
                return self._send_json(200, res)
            if act == "clear_cooldowns":
                opennexus_gateway.clear_cooldowns()
                return self._send_json(200, opennexus_gateway.status())
            if act == "reset_session":
                sid = str(body.get("session_id") or "").strip()
                ident = opennexus_gateway.reset_session(sid)
                return self._send_json(200, {"ok": True, "identity": ident, "gateway": opennexus_gateway.status()})
            if act == "probe_quota":
                model = str(body.get("model") or "").strip() or None
                force = bool(body.get("force", False))
                res = opennexus_gateway.probe_quota(model=model, force=force)
                return self._send_json(200, res)
            return self._send_json(200, opennexus_gateway.status())
        if path == "/api/providers":
            act = str(body.get("action") or "status").strip().lower()
            provider_id = str(body.get("id") or "").strip()
            if act == "clear_key":
                res = kore_providers.clear_key(provider_id)
            elif act == "set_key":
                res = kore_providers.set_key(provider_id, str(body.get("key") or ""))
            elif act == "test":
                res = kore_providers.test_provider(provider_id)
            elif act == "ensure":
                res = kore_providers.ensure_all()
            else:
                res = kore_providers.status()
            return self._send_json(200 if res.get("ok", True) else 400, res)
        if path == "/api/settings":
            updated = save_settings(body)
            if "start_with_windows" in body:
                set_windows_autostart(bool(updated["start_with_windows"]), daemon_launch_command())
            if "gateway_enabled" in body:
                try:
                    if updated.get("gateway_enabled"):
                        opennexus_gateway.start_for_mode()
                    else:
                        opennexus_gateway.stop_for_mode()
                except Exception as exc:
                    append_log(f"gateway toggle via settings error: {exc}", level="warn")
            _NET.update_options(body)
            return self._send_json(200, {"ok": True, "settings": updated})
        if path == "/api/themes/select":
            res = opennexus_themes.select(str(body.get("id") or "ascii:galaxy"))
            return self._send_json(200 if res.get("ok") else 400, res)
        if path == "/api/themes/custom":
            res = opennexus_themes.set_custom(body)
            return self._send_json(200 if res.get("ok") else 400, res)
        if path == "/api/themes/ascii":
            res = opennexus_themes.set_ascii_opts(body)
            return self._send_json(200 if res.get("ok") else 400, res)
        if path == "/api/themes/prism":
            res = opennexus_themes.save_prism(body)
            return self._send_json(200 if res.get("ok") else 400, res)
        if path == "/api/themes/wallpaper":
            if body.get("data_url"):
                res = opennexus_themes.save_wallpaper_data_url(str(body.get("data_url")), str(body.get("name") or "wallpaper.png"))
            else:
                res = opennexus_themes.set_wallpaper(body)
            return self._send_json(200 if res.get("ok") else 400, res)
        if path == "/api/themes/wallpaper-clear":
            res = opennexus_themes.clear_wallpaper()
            return self._send_json(200 if res.get("ok") else 400, res)
        if path == "/api/plugins/install":
            try:
                res = kore_plugins.install_from_repo(
                    repo=str(body.get("repo") or ""),
                    branch=str(body.get("branch") or "main"),
                    meta=body.get("meta") if isinstance(body.get("meta"), dict) else None,
                )
                return self._send_json(200, res)
            except Exception as exc:
                return self._send_json(400, {"ok": False, "error": str(exc)})
        if path == "/api/plugins/toggle":
            res = kore_plugins.set_enabled(str(body.get("id") or ""), bool(body.get("enabled", True)))
            return self._send_json(200 if res.get("ok") else 400, res)
        if path == "/api/plugins/uninstall":
            res = kore_plugins.uninstall(str(body.get("id") or ""))
            return self._send_json(200, res)
        if path == "/api/plugins/audit":
            pid = str(body.get("plugin_id") or body.get("id") or "unknown")[:80]
            perm = str(body.get("permission") or "")[:40]
            detail = str(body.get("detail") or "")[:240]
            append_log(
                f"plugin permission blocked: plugin={pid} perm={perm} detail={detail}",
                level="warn",
            )
            return self._send_json(200, {"ok": True})
        if path == "/api/open-url":
            url = str(body.get("url") or "").strip()
            if url.startswith(("https://", "http://")):
                if kore_platform.open_external_url(url):
                    return self._send_json(200, {"ok": True})
                return self._send_json(500, {"ok": False, "error": "Não foi possível abrir a URL no dispositivo."})
            return self._send_json(400, {"ok": False, "error": "URL inválida."})
        if path == "/api/uninstall":
            spawn_detached(kore_launch_argv("--uninstall", "--wait"))
            return self._send_json(200, {"ok": True, "message": "Desinstalação agendada: o OpenCode será fechado e restaurado ao original."})
        return self._send_json(404, {"ok": False, "error": "Rota não encontrada."})


def _acquire_daemon_mutex() -> int | None:
    """Single-instance guard: Win32 mutex on Windows, exclusive flock on Linux.

    Returns a handle (Windows handle int or lock file fd) if newly owned, else None.
    """
    if os.name != "nt":
        import fcntl
        lock_path = KORE_DIR / "run" / "daemon.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return None
        os.ftruncate(fd, 0)
        os.write(fd, str(os.getpid()).encode())
        return fd
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_bool
    ctypes.set_last_error(0)
    handle = kernel32.CreateMutexW(None, False, _DAEMON_MUTEX_NAME)
    err = ctypes.get_last_error()
    if not handle:
        return None
    if err == _ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return None
    return int(handle)


def _release_daemon_mutex(handle: int | None) -> None:
    if handle is None:
        return
    if os.name != "nt":
        try:
            os.close(handle)
        except OSError:
            pass
        return
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_bool
        kernel32.CloseHandle(ctypes.c_void_p(handle))
    except Exception:
        pass


def run_daemon() -> int:
    ensure_dirs()
    try:
        kore_providers.ensure_all()
    except Exception as exc:
        append_log(f"providers init error: {exc}", level="warn")
    mutex = _acquire_daemon_mutex()
    if mutex is None:
        append_log("daemon already running (mutex Local\\Kore-Daemon held); exiting", level="info")
        return 0
    server: ThreadingHTTPServer | None = None
    try:
        try:
            ouc_migrate.migrate_legacy_egress_from_settings()
        except Exception as exc:
            append_log(f"legacy egress migration error: {exc}", level="warn")
        _NET.start()

        # Watchdog: o keeper (:41987) pode morrer (ex.: túnel WARP isolado cai).
        # Sem isso, o lane fica fora para sempre — só o boot do daemon recriaria
        # os workers. Reavalia a cada 15s; ensure_workers_running é idempotente.
        def _workers_watchdog() -> None:
            while True:
                time.sleep(15)
                try:
                    ensure_workers_running()
                except Exception as exc:  # noqa: BLE001
                    append_log(f"workers watchdog error: {exc}", level="warn")

        threading.Thread(target=_workers_watchdog, daemon=True, name="kore-workers-watchdog").start()
        try:
            if load_settings().get("gateway_enabled"):
                opennexus_gateway.start_for_mode()
            else:
                opennexus_gateway.unregister_provider()
        except Exception as exc:
            append_log(f"gateway startup sync error: {exc}", level="warn")
        try:
            server = ThreadingHTTPServer((DAEMON_HOST, DAEMON_PORT), _KoreHandler)
        except OSError as exc:
            append_log(f"daemon already running or port {DAEMON_PORT} busy: {exc}", level="warn")
            return 0
        append_log(f"Kore daemon v{VERSION} listening on http://{DAEMON_HOST}:{DAEMON_PORT}")
        try:
            server.serve_forever(poll_interval=0.5)
        except KeyboardInterrupt:
            pass
    finally:
        try:
            win_job.terminate_all()
        except Exception:
            pass
        try:
            opennexus_gateway.stop()
        except Exception:
            pass
        try:
            import kore_bridge
            kore_bridge.stop()
        except Exception:
            pass
        try:
            warp_aether.stop()
        except Exception:
            pass
        try:
            warp_embedded.stop()
        except Exception:
            pass
        try:
            _NET.stop()
        except Exception:
            pass
        if server is not None:
            try:
                server.server_close()
            except Exception:
                pass
        _release_daemon_mutex(mutex)
    return 0


if __name__ == "__main__":
    raise SystemExit(run_daemon())
