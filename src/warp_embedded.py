"""Embedded Cloudflare WARP backend powered by bundled usque + fail-closed HTTP relay (Windows e Linux)."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import json
import os
from pathlib import Path
import select
import socket
import subprocess
import sys
import threading
import time
from typing import Any

import kore_common
from kore_platform import IS_ANDROID
import win_job

_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
_ROTATE_COOLDOWN_SECONDS = 20.0
_CONNECT_HEADER_LIMIT = 8192
_DOWN_BODY = b'{"error":"warp_embedded_down"}'

_LOCK = threading.RLock()
_RELAY_SERVER: ThreadingHTTPServer | None = None
_RELAY_THREAD: threading.Thread | None = None
_RELAY_BOUND_PORT: int | None = None


def _run_dir() -> Path:
    return kore_common.RUN_DIR


def _state_file() -> Path:
    return _run_dir() / "warp_embedded.json"


def _config_file() -> Path:
    return _run_dir() / "usque-config.json"


def _relay_port() -> int:
    raw = os.environ.get("KORE_EMBED_RELAY_PORT")
    if raw:
        try:
            return int(raw)
        except ValueError:
            pass
    return int(kore_common.EMBEDDED_RELAY_PORT)


def _usque_port() -> int:
    raw = os.environ.get("KORE_EMBED_USQUE_PORT")
    if raw:
        try:
            return int(raw)
        except ValueError:
            pass
    return int(kore_common.EMBEDDED_USQUE_PORT)


def _assets_dir() -> Path:
    if getattr(sys, "frozen", False) and getattr(sys, "_MEIPASS", None):
        return Path(sys._MEIPASS) / "assets"
    return Path(__file__).resolve().parent.parent / "assets"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest().lower()


def _parse_expected_sha256(sha_file: Path) -> str | None:
    try:
        for line in sha_file.read_text(encoding="utf-8", errors="replace").splitlines():
            clean = line.strip()
            if not clean or clean.startswith("#"):
                continue
            token = clean.split()[0].strip().lower()
            if len(token) == 64 and all(c in "0123456789abcdef" for c in token):
                return token
    except OSError:
        return None
    return None


def _binary_names() -> tuple[str, str]:
    """(binary, checksum) names for the current platform; upstream ships both usque builds."""
    if os.name == "nt":
        return "usque.exe", "usque.sha256"
    if IS_ANDROID:
        return "usque-android-arm64", "usque-android.sha256"
    return "usque", "usque-linux.sha256"


def locate_binary() -> tuple[str, str]:
    """Locate the platform-specific bundled usque and verify its SHA-256."""
    assets = _assets_dir()
    binary_name, checksum_name = _binary_names()
    exe = assets / binary_name
    if not exe.is_file():
        return "", f"binary_missing: {exe}"

    sha_file = assets / checksum_name
    if sha_file.is_file():
        expected = _parse_expected_sha256(sha_file)
        if not expected:
            return "", f"sha256_invalid: {sha_file}"
        try:
            actual = _sha256_file(exe)
        except OSError as exc:
            return "", f"binary_unreadable: {exc}"
        if actual != expected:
            return "", f"sha256_mismatch: expected {expected[:12]} got {actual[:12]}"

    return str(exe), ""


def _read_state() -> dict[str, Any]:
    base: dict[str, Any] = {
        "pid": None,
        "create_time": None,
        "usque_port": None,
        "relay_port": None,
        "registered_at": None,
        "last_rotate": None,
        "last_error": None,
    }
    sf = _state_file()
    try:
        if sf.is_file():
            raw = json.loads(sf.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for k in base:
                    if k in raw:
                        base[k] = raw[k]
    except (OSError, ValueError):
        pass
    return base


def _write_state(patch: dict[str, Any]) -> dict[str, Any]:
    cur = _read_state()
    for k, v in patch.items():
        if k in cur:
            cur[k] = v
    try:
        kore_common.atomic_write_json(_state_file(), cur)
    except OSError:
        pass
    return cur


def _resolve_backend() -> tuple[str, str]:
    """Return (configured_backend, resolved_backend) where resolved is 'aether', 'cli', or 'embedded'."""
    cfg = kore_common.load_settings()
    raw = str(cfg.get("warp_backend") or "auto").strip().lower()
    if raw not in ("auto", "aether", "cli", "embedded"):
        raw = "auto"
    if raw == "aether":
        return raw, "aether"
    if raw == "cli":
        return raw, "cli"
    if raw == "embedded":
        return raw, "embedded"
    try:
        import warp_aether
        if not getattr(warp_aether, "_RUNTIME_BLOCKED", False):
            a_bin, _ = warp_aether.locate_binary()
            if a_bin:
                return raw, "aether"
    except Exception:
        pass
    return raw, ("cli" if kore_common.find_warp_cli() else "embedded")


def enabled() -> bool:
    """Return True when the resolved WARP backend permits the embedded usque tunnel."""
    _, resolved = _resolve_backend()
    return resolved == "embedded"


def _http2_enabled() -> bool:
    return bool(kore_common.load_settings().get("warp_embedded_http2", True))


def _egress_mode() -> str:
    try:
        import proxy_chain
        return str(proxy_chain.get_egress_config().get("mode") or "warp").strip().lower()
    except Exception:
        return "warp"


def _wait_port(port: int, timeout: float = 10.0, proc: subprocess.Popen[Any] | None = None) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc is not None and proc.poll() is not None:
            return False
        if kore_common.is_port_open("127.0.0.1", port, timeout=0.25):
            return True
        time.sleep(0.25)
    return kore_common.is_port_open("127.0.0.1", port, timeout=0.25)


def _inspect_tracked_usque(state: dict[str, Any]) -> tuple[str, Any]:
    """Classify tracked usque PID as ('alive', proc), ('dead', None), or ('mismatch', proc)."""
    pid = state.get("pid")
    if not isinstance(pid, int) or pid <= 0:
        return "dead", None
    try:
        import psutil
        if not psutil.pid_exists(pid):
            return "dead", None
        proc = psutil.Process(pid)
        if not proc.is_running() or proc.status() == psutil.STATUS_ZOMBIE:
            return "dead", None
        name = (proc.name() or "").casefold()
        expected_name = _binary_names()[0].casefold()
        if name not in ("usque.exe", "usque", expected_name):
            return "mismatch", proc
        expected_ct = state.get("create_time")
        if expected_ct is not None:
            actual_ct = proc.create_time()
            if abs(float(actual_ct) - float(expected_ct)) > 2.0:
                return "mismatch", proc
        return "alive", proc
    except Exception:
        return "dead", None


def _find_port_owner(port: int) -> dict[str, Any] | None:
    try:
        import kore_network
        return kore_network._find_tcp_listener_owner(port)
    except Exception:
        return None


def _is_our_relay_owner(owner: dict[str, Any] | None) -> bool:
    if not owner:
        return False
    pid = int(owner.get("pid") or 0)
    if pid == os.getpid():
        return True
    try:
        import kore_network
        if kore_network._is_our_proxy_owner(owner):
            return True
    except Exception:
        pass
    name = str(owner.get("name") or "").lower()
    cmd = str(owner.get("cmdline") or "").lower()
    if name in ("kore.exe", "koresetup.exe", "kore", "kore-daemon", "kore-setup") and (
        "--daemon" in cmd or "--worker keeper" in cmd
    ):
        return True
    if "python" in name and (
        "kore_daemon" in cmd or "kore-daemon" in cmd or "kore_setup" in cmd or "warp_keeper" in cmd
    ):
        return True
    return False


def _pipe_sockets(a: socket.socket, b: socket.socket) -> None:
    a.setblocking(False)
    b.setblocking(False)
    sockets = [a, b]
    try:
        while len(sockets) == 2:
            readable, _, exceptional = select.select(sockets, [], sockets, 30.0)
            if exceptional:
                break
            if not readable:
                continue
            for src in readable:
                dst = b if src is a else a
                try:
                    data = src.recv(32768)
                except BlockingIOError:
                    continue
                except OSError:
                    data = b""
                if not data:
                    try:
                        dst.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass
                    return
                dst.setblocking(True)
                try:
                    dst.sendall(data)
                finally:
                    dst.setblocking(False)
    except OSError:
        pass
    finally:
        for sock in (a, b):
            try:
                sock.close()
            except OSError:
                pass


def _read_http_head(sock: socket.socket, limit: int = _CONNECT_HEADER_LIMIT) -> bytes:
    buf = bytearray()
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(min(4096, limit - len(buf)))
        if not chunk:
            break
        buf.extend(chunk)
        if len(buf) >= limit:
            break
    return bytes(buf)


def _make_relay_handler(usque_port: int):
    class _EmbeddedRelayHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: object) -> None:
            return

        def _send_down(self) -> None:
            try:
                self.close_connection = True
                self.send_response(502, "Bad Gateway")
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(_DOWN_BODY)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(_DOWN_BODY)
                self.wfile.flush()
            except OSError:
                pass

        def do_CONNECT(self) -> None:  # noqa: N802
            target = self.path.strip()
            if not target or ":" not in target:
                self.send_error(400, "Invalid CONNECT target")
                return
            try:
                upstream = socket.create_connection(("127.0.0.1", usque_port), timeout=10.0)
            except OSError as exc:
                kore_common.append_log(f"warp_embedded relay CONNECT failed (usque down): {exc}", level="warn")
                self._send_down()
                return

            try:
                req = f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\nProxy-Connection: keep-alive\r\n\r\n".encode("latin-1")
                upstream.settimeout(12.0)
                upstream.sendall(req)
                head = _read_http_head(upstream)
                first_line = head.split(b"\r\n", 1)[0].decode("latin-1", errors="replace")
                parts = first_line.split()
                if len(parts) < 2 or parts[1] != "200":
                    upstream.close()
                    kore_common.append_log(f"warp_embedded relay CONNECT rejected: {first_line[:120]}", level="warn")
                    self._send_down()
                    return
                self.wfile.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                self.wfile.flush()
                extra_idx = head.find(b"\r\n\r\n")
                if extra_idx != -1 and extra_idx + 4 < len(head):
                    self.connection.sendall(head[extra_idx + 4:])
                upstream.settimeout(None)
                self.connection.settimeout(None)
                _pipe_sockets(self.connection, upstream)
            except OSError as exc:
                try:
                    upstream.close()
                except OSError:
                    pass
                kore_common.append_log(f"warp_embedded relay tunnel error: {exc}", level="warn")
                self._send_down()

        def _forward_http(self) -> None:
            content_len = 0
            raw_len = self.headers.get("Content-Length")
            if raw_len:
                try:
                    content_len = max(0, int(raw_len))
                except ValueError:
                    content_len = 0
            body = self.rfile.read(content_len) if content_len > 0 else b""

            try:
                upstream = socket.create_connection(("127.0.0.1", usque_port), timeout=12.0)
            except OSError as exc:
                kore_common.append_log(f"warp_embedded relay HTTP failed (usque down): {exc}", level="warn")
                self._send_down()
                return

            try:
                upstream.settimeout(20.0)
                lines = [f"{self.command} {self.path} HTTP/1.1\r\n".encode("latin-1")]
                has_conn = False
                for k, v in self.headers.items():
                    kl = k.lower()
                    if kl == "proxy-connection":
                        continue
                    if kl == "connection":
                        has_conn = True
                        lines.append(b"Connection: close\r\n")
                        continue
                    lines.append(f"{k}: {v}\r\n".encode("latin-1"))
                if not has_conn:
                    lines.append(b"Connection: close\r\n")
                lines.append(b"\r\n")
                upstream.sendall(b"".join(lines) + body)

                while True:
                    chunk = upstream.recv(32768)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except OSError as exc:
                kore_common.append_log(f"warp_embedded relay HTTP upstream error: {exc}", level="warn")
                self._send_down()
            finally:
                try:
                    upstream.close()
                except OSError:
                    pass

        do_GET = _forward_http
        do_POST = _forward_http
        do_PUT = _forward_http
        do_DELETE = _forward_http
        do_HEAD = _forward_http
        do_PATCH = _forward_http
        do_OPTIONS = _forward_http

    return _EmbeddedRelayHandler


class _RelayServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def _start_relay_server(relay_port: int, usque_port: int) -> tuple[bool, str]:
    """Start (or reuse) the fail-closed HTTP relay on 127.0.0.1:relay_port."""
    global _RELAY_SERVER, _RELAY_THREAD, _RELAY_BOUND_PORT
    with _LOCK:
        if _RELAY_SERVER is not None and _RELAY_BOUND_PORT == relay_port and kore_common.is_port_open("127.0.0.1", relay_port, timeout=0.25):
            return True, "reused"

        if kore_common.is_port_open("127.0.0.1", relay_port, timeout=0.25):
            owner = _find_port_owner(relay_port)
            if _is_our_relay_owner(owner):
                return True, "reused_kore"
            if owner:
                return False, (
                    f"port_busy: relay port {relay_port} occupied by "
                    f"pid={owner.get('pid')} exe={owner.get('exe') or owner.get('name')} cmd={owner.get('cmdline')}"
                )
            return False, f"port_busy: relay port {relay_port} occupied"

        try:
            srv = _RelayServer(("127.0.0.1", relay_port), _make_relay_handler(usque_port))
        except OSError as exc:
            return False, f"relay_bind_failed: {exc}"

        th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.4}, name="kore-warp-relay", daemon=True)
        th.start()
        _RELAY_SERVER = srv
        _RELAY_THREAD = th
        _RELAY_BOUND_PORT = relay_port
        return True, "started"


def _stop_relay_server() -> None:
    global _RELAY_SERVER, _RELAY_THREAD, _RELAY_BOUND_PORT
    with _LOCK:
        srv = _RELAY_SERVER
        _RELAY_SERVER = None
        _RELAY_THREAD = None
        _RELAY_BOUND_PORT = None
    if srv is not None:
        try:
            srv.shutdown()
        except Exception:
            pass
        try:
            srv.server_close()
        except Exception:
            pass


def _ensure_registered(bin_path: str) -> tuple[bool, str]:
    cfg = _config_file()
    if cfg.is_file() and cfg.stat().st_size > 0:
        return True, "existing"

    _run_dir().mkdir(parents=True, exist_ok=True)
    cmd = [bin_path, "-c", str(cfg), "register", "--accept-tos"]
    try:
        res = subprocess.run(
            cmd,
            cwd=str(_run_dir()),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=20.0,
            creationflags=_CREATE_NO_WINDOW,
            preexec_fn=win_job.preexec_fn(),
        )
    except subprocess.TimeoutExpired:
        msg = "register_timeout: usque register exceeded 20s"
        kore_common.append_log(f"warp_embedded: {msg}", level="warn")
        return False, msg
    except OSError as exc:
        msg = f"register_spawn_failed: {exc}"
        kore_common.append_log(f"warp_embedded: {msg}", level="warn")
        return False, msg

    if res.returncode != 0 or not cfg.is_file() or cfg.stat().st_size <= 0:
        err_head = (res.stderr or b"").decode("utf-8", errors="replace").strip()[:200]
        msg = f"register_failed (rc={res.returncode}): {err_head}" if err_head else f"register_failed (rc={res.returncode})"
        kore_common.append_log(f"warp_embedded: {msg}", level="warn")
        return False, msg

    _write_state({"registered_at": time.time()})
    kore_common.append_log("warp_embedded: registered new usque device config", level="info")
    return True, "registered"


def _spawn_usque(bin_path: str, usque_port: int, use_http2: bool) -> tuple[subprocess.Popen[Any] | None, str]:
    cfg = _config_file()
    cmd = [
        bin_path,
        "-c",
        str(cfg),
        "http-proxy",
        "-b",
        "127.0.0.1",
        "-p",
        str(usque_port),
        "--always-reconnect",
    ]
    if use_http2:
        cmd.append("--http2")
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(_run_dir()),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=_CREATE_NO_WINDOW,
            preexec_fn=win_job.preexec_fn(),
        )
    except OSError as exc:
        return None, f"usque_spawn_failed: {exc}"
    win_job.assign(proc)
    return proc, ""


def _kill_proc(proc: subprocess.Popen[Any]) -> None:
    try:
        proc.terminate()
        proc.wait(timeout=3.0)
    except Exception:
        try:
            proc.kill()
            proc.wait(timeout=2.0)
        except Exception:
            pass


def ready() -> bool:
    """Return True when relay port, usque port, and tracked usque PID are all alive."""
    rport = _relay_port()
    uport = _usque_port()
    if not kore_common.is_port_open("127.0.0.1", rport, timeout=0.25):
        return False
    if not kore_common.is_port_open("127.0.0.1", uport, timeout=0.25):
        return False
    st = _read_state()
    kind, _ = _inspect_tracked_usque(st)
    return kind == "alive"


def ready_for_egress() -> bool:
    """Return True when current egress mode is WARP, embedded backend is active, and tunnel is ready."""
    return _egress_mode() in ("warp", "clean") and enabled() and ready()


def status() -> dict[str, Any]:
    """Return embedded WARP status snapshot (never leaks config contents)."""
    configured, _resolved = _resolve_backend()
    bin_path, bin_err = locate_binary()
    st = _read_state()
    kind, _ = _inspect_tracked_usque(st)
    usque_pid = st["pid"] if kind == "alive" else None
    cfg = _config_file()
    registered = bool(cfg.is_file() and cfg.stat().st_size > 0)
    last_err = st.get("last_error") or (bin_err or None)
    return {
        "backend": configured,
        "enabled": enabled(),
        "ready": ready(),
        "binary": bin_path,
        "binary_ok": bool(bin_path and not bin_err),
        "usque_pid": usque_pid,
        "relay_port": _relay_port(),
        "usque_port": _usque_port(),
        "registered": registered,
        "last_error": last_err,
        "last_rotate": st.get("last_rotate"),
        "http2": _http2_enabled(),
    }


def start() -> dict[str, Any]:
    """Register (if needed), start the platform usque binary, and start the fail-closed HTTP relay."""
    with _LOCK:
        if ready():
            return {"ok": True, "msg": "WARP embutido já está ativo."}

        bin_path, bin_err = locate_binary()
        if not bin_path:
            _write_state({"last_error": bin_err})
            kore_common.append_log(f"warp_embedded start blocked: {bin_err}", level="warn")
            return {"ok": False, "msg": bin_err}

        rport = _relay_port()
        uport = _usque_port()
        st = _read_state()
        kind, _ = _inspect_tracked_usque(st)

        # Check usque port ownership before spawning
        if kind != "alive" and kore_common.is_port_open("127.0.0.1", uport, timeout=0.25):
            owner = _find_port_owner(uport)
            if owner:
                msg = (
                    f"port_busy: usque port {uport} occupied by "
                    f"pid={owner.get('pid')} exe={owner.get('exe') or owner.get('name')} cmd={owner.get('cmdline')}"
                )
            else:
                msg = f"port_busy: usque port {uport} occupied"
            _write_state({"last_error": msg})
            kore_common.append_log(f"warp_embedded: {msg}", level="warn")
            return {"ok": False, "msg": msg}

        if kind != "alive":
            ok_reg, reg_msg = _ensure_registered(bin_path)
            if not ok_reg:
                _write_state({"last_error": reg_msg})
                return {"ok": False, "msg": reg_msg}

            want_h2 = _http2_enabled()
            proc, sp_err = _spawn_usque(bin_path, uport, use_http2=want_h2)
            if proc is None:
                _write_state({"last_error": sp_err})
                return {"ok": False, "msg": sp_err}

            opened = _wait_port(uport, timeout=10.0, proc=proc)
            h2_note: str | None = None
            if not opened and want_h2:
                _kill_proc(proc)
                h2_note = "http2_fallback: usque port did not open with --http2, retried without --http2"
                kore_common.append_log(f"warp_embedded: {h2_note}", level="warn")
                _write_state({"last_error": h2_note})
                proc, sp_err = _spawn_usque(bin_path, uport, use_http2=False)
                if proc is None:
                    _write_state({"last_error": sp_err})
                    return {"ok": False, "msg": sp_err}
                opened = _wait_port(uport, timeout=10.0, proc=proc)

            if not opened:
                _kill_proc(proc)
                msg = f"usque_port_timeout: 127.0.0.1:{uport} did not open within 10s"
                _write_state({"pid": None, "create_time": None, "last_error": msg})
                stop()
                kore_common.append_log(f"warp_embedded: {msg}", level="warn")
                return {"ok": False, "msg": msg}

            ctime: float | None = None
            try:
                import psutil
                ctime = float(psutil.Process(proc.pid).create_time())
            except Exception:
                ctime = None

            _write_state({
                "pid": int(proc.pid),
                "create_time": ctime,
                "usque_port": uport,
                "relay_port": rport,
                "last_error": h2_note,
            })

        ok_relay, relay_msg = _start_relay_server(rport, uport)
        if not ok_relay:
            _write_state({"last_error": relay_msg})
            stop()
            kore_common.append_log(f"warp_embedded: {relay_msg}", level="warn")
            return {"ok": False, "msg": relay_msg}

        kore_common.append_log(
            f"warp_embedded started: relay=127.0.0.1:{rport} usque=127.0.0.1:{uport} ({relay_msg})",
            level="info",
        )
        return {"ok": True, "msg": f"WARP embutido ativo na porta {rport}."}


def stop() -> dict[str, Any]:
    """Stop the HTTP relay and terminate our verified usque process."""
    with _LOCK:
        _stop_relay_server()
        st = _read_state()
        kind, proc = _inspect_tracked_usque(st)
        if kind == "mismatch":
            msg = "pid_mismatch"
            _write_state({"last_error": msg})
            kore_common.append_log(
                f"warp_embedded stop refused: pid_mismatch for pid={st.get('pid')}",
                level="warn",
            )
            return {"ok": False, "msg": msg, "error": msg}

        if kind == "alive" and proc is not None:
            try:
                proc.terminate()
                try:
                    proc.wait(timeout=3.0)
                except Exception:
                    proc.kill()
                    proc.wait(timeout=2.0)
            except Exception as exc:
                kore_common.append_log(f"warp_embedded stop kill warning: {exc}", level="warn")

        _write_state({"pid": None, "create_time": None})
        kore_common.append_log("warp_embedded stopped", level="info")
        return {"ok": True, "msg": "WARP embutido parado."}


def ensure() -> dict[str, Any]:
    """Start embedded WARP if resolved backend enables it and it is not already ready."""
    if not enabled():
        return {"ok": True, "msg": "WARP embutido desabilitado pelo backend atual."}
    if ready():
        return {"ok": True, "msg": "WARP embutido ativo."}
    return start()


def rotate() -> dict[str, Any]:
    """Rotate embedded WARP identity (stop -> delete usque-config.json -> register + start)."""
    with _LOCK:
        st = _read_state()
        last_rot = st.get("last_rotate")
        now = time.time()
        if isinstance(last_rot, (int, float)) and (now - float(last_rot)) < _ROTATE_COOLDOWN_SECONDS:
            rem = _ROTATE_COOLDOWN_SECONDS - (now - float(last_rot))
            return {
                "ok": False,
                "msg": f"Cooldown ativo: aguarde {rem:.0f}s para rotacionar novamente.",
                "cooldown": True,
            }

        stop_res = stop()
        if not stop_res.get("ok") and stop_res.get("msg") == "pid_mismatch":
            return {"ok": False, "msg": "pid_mismatch", "cooldown": False}

        try:
            _config_file().unlink(missing_ok=True)
        except OSError as exc:
            return {"ok": False, "msg": f"Falha ao remover config anterior: {exc}", "cooldown": False}

        res = start()
        if res.get("ok"):
            _write_state({"last_rotate": time.time(), "registered_at": time.time()})
            kore_common.append_log("warp_embedded rotated identity successfully", level="info")
        return {"ok": bool(res.get("ok")), "msg": str(res.get("msg") or ""), "cooldown": False}


def open_tunnel(host: str, port: int, timeout: float = 12.0) -> socket.socket:
    """Open an HTTP CONNECT tunnel to host:port exclusively through the embedded WARP relay."""
    rport = _relay_port()
    try:
        sock = socket.create_connection(("127.0.0.1", rport), timeout=timeout)
    except OSError as exc:
        raise ConnectionError(f"warp_embedded relay unreachable on 127.0.0.1:{rport}: {exc}") from exc

    try:
        sock.settimeout(timeout)
        target = f"[{host}]:{port}" if ":" in host and not host.startswith("[") else f"{host}:{port}"
        req = f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\nProxy-Connection: keep-alive\r\n\r\n".encode("latin-1")
        sock.sendall(req)
        head = _read_http_head(sock)
        first_line = head.split(b"\r\n", 1)[0].decode("latin-1", errors="replace")
        parts = first_line.split()
        if len(parts) < 2 or parts[1] != "200":
            raise ConnectionError(f"warp_embedded relay rejected CONNECT to {target}: {first_line[:120]}")
        sock.settimeout(None)
        return sock
    except Exception:
        try:
            sock.close()
        except OSError:
            pass
        raise
