"""User-space Cloudflare WARP backend powered by bundled Aether + fail-closed HTTP relay.

Supports tiered multi-hop escalation (masque -> mim -> gool -> tor) and a small
identity slot pool so rotations yield distinct Cloudflare egress IPs without
hammering the WARP device registration API.
"""
from __future__ import annotations

from contextlib import contextmanager
import ctypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import json
import os
from pathlib import Path
import re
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
_ROTATE_COOLDOWN_SECONDS = 15.0
_CONNECT_HEADER_LIMIT = 8192
_DOWN_BODY = b'{"error":"warp_aether_down"}'
_IDENTITY_SLOTS = 3
_ESCALATION_CHAIN: tuple[str, ...] = ("masque", "mim", "gool", "tor")
_VALID_MODES: tuple[str, ...] = ("auto", "masque", "mim", "gool", "tor")
_VALID_NOIZE: tuple[str, ...] = ("off", "light", "firewall", "balanced", "gfw", "aggressive")

_LOCK = threading.RLock()
_OP_TLS = threading.local()
_AETHER_MUTEX_NAME = "Local\\Kore-Aether-Op"
_RELAY_SERVER: ThreadingHTTPServer | None = None
_RELAY_THREAD: threading.Thread | None = None
_RELAY_BOUND_PORT: int | None = None
_RUNTIME_BLOCKED = False


@contextmanager
def _aether_op_lock(timeout: float = 35.0):
    """Re-entrant intra-process + cross-process mutex serializing keeper and daemon Aether ops."""
    depth = int(getattr(_OP_TLS, "depth", 0) or 0)
    if depth > 0:
        _OP_TLS.depth = depth + 1
        try:
            with _LOCK:
                yield
        finally:
            _OP_TLS.depth = depth
        return

    _OP_TLS.depth = 1
    try:
        with _LOCK:
            if os.name != "nt":
                import fcntl

                lock_dir = _run_dir()
                lock_dir.mkdir(parents=True, exist_ok=True)
                fd = os.open(str(lock_dir / "warp_aether.lock"), os.O_RDWR | os.O_CREAT, 0o600)
                owned = False
                try:
                    deadline = time.monotonic() + float(timeout)
                    while True:
                        try:
                            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                            owned = True
                            break
                        except OSError:
                            if time.monotonic() >= deadline:
                                break
                            time.sleep(0.05)
                    yield
                finally:
                    if owned:
                        try:
                            fcntl.flock(fd, fcntl.LOCK_UN)
                        except OSError:
                            pass
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                return

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
            kernel32.CreateMutexW.restype = ctypes.c_void_p
            kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
            kernel32.WaitForSingleObject.restype = ctypes.c_uint32
            kernel32.ReleaseMutex.argtypes = [ctypes.c_void_p]
            kernel32.ReleaseMutex.restype = ctypes.c_bool
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel32.CloseHandle.restype = ctypes.c_bool

            handle = kernel32.CreateMutexW(None, False, _AETHER_MUTEX_NAME)
            if not handle:
                yield
                return
            owned_w32 = False
            try:
                ms = max(100, int(float(timeout) * 1000))
                rc = kernel32.WaitForSingleObject(ctypes.c_void_p(handle), ms)
                owned_w32 = rc in (0, 0x80)
                yield
            finally:
                if owned_w32:
                    try:
                        kernel32.ReleaseMutex(ctypes.c_void_p(handle))
                    except Exception:
                        pass
                try:
                    kernel32.CloseHandle(ctypes.c_void_p(handle))
                except Exception:
                    pass
    finally:
        _OP_TLS.depth = 0


def _run_dir() -> Path:
    return kore_common.RUN_DIR


def _state_file() -> Path:
    return _run_dir() / "warp_aether.json"


def _identity_dir() -> Path:
    return _run_dir() / "aether"


def _config_file(slot: int = 0) -> Path:
    idx = int(slot) % _IDENTITY_SLOTS
    return _identity_dir() / f"aether-slot{idx}.toml"


def _relay_port() -> int:
    raw = os.environ.get("KORE_AETHER_RELAY_PORT")
    if raw:
        try:
            return int(raw)
        except ValueError:
            pass
    return int(kore_common.AETHER_RELAY_PORT)


def _proxy_port() -> int:
    raw = os.environ.get("KORE_AETHER_PROXY_PORT")
    if raw:
        try:
            return int(raw)
        except ValueError:
            pass
    return int(kore_common.AETHER_PROXY_PORT)


def _socks_port() -> int:
    return _proxy_port() + 100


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
    if os.name == "nt":
        return "aether.exe", "aether.sha256"
    if IS_ANDROID:
        return "aether-android-arm64", "aether-android.sha256"
    return "aether", "aether-linux.sha256"


def locate_binary() -> tuple[str, str]:
    """Locate the platform-specific bundled Aether binary and verify its SHA-256."""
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
        "proxy_port": None,
        "relay_port": None,
        "tier": "masque",
        "slot": 0,
        "h2": False,
        "verified_ip": None,
        "colo": None,
        "started_at": None,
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
    # auto: prefer bundled Aether when present and usable in this session;
    # otherwise fall back to warp-cli -> embedded usque.
    if not _RUNTIME_BLOCKED:
        bin_path, _err = locate_binary()
        if bin_path:
            return raw, "aether"
    try:
        from ouc_common import find_warp_cli
        if find_warp_cli():
            return raw, "cli"
    except Exception:
        pass
    return raw, "embedded"


def enabled() -> bool:
    _, resolved = _resolve_backend()
    return resolved == "aether"


def _configured_mode() -> str:
    env_raw = str(os.environ.get("KORE_AETHER_MODE") or "").strip().lower()
    if env_raw in _VALID_MODES:
        return env_raw
    cfg = kore_common.load_settings()
    raw = str(cfg.get("aether_mode") or "auto").strip().lower()
    return raw if raw in _VALID_MODES else "auto"


def _configured_noize() -> str:
    env_raw = str(os.environ.get("KORE_AETHER_NOIZE") or "").strip().lower()
    if env_raw in _VALID_NOIZE:
        return env_raw
    cfg = kore_common.load_settings()
    raw = str(cfg.get("aether_noize") or "balanced").strip().lower()
    return raw if raw in _VALID_NOIZE else "balanced"


def _configured_h2() -> bool:
    env_raw = str(os.environ.get("KORE_AETHER_H2") or "").strip().lower()
    if env_raw in ("1", "true", "yes", "on"):
        return True
    if env_raw in ("0", "false", "no", "off"):
        return False
    cfg = kore_common.load_settings()
    return bool(cfg.get("aether_h2", False))


def _port_open(port: int, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def _wait_port(port: int, timeout: float = 12.0) -> bool:
    deadline = time.monotonic() + float(timeout)
    while time.monotonic() < deadline:
        if _port_open(port, timeout=0.25):
            return True
        time.sleep(0.25)
    return _port_open(port, timeout=0.25)


def _proc_create_time(pid: int) -> float | None:
    try:
        import psutil
        return float(psutil.Process(int(pid)).create_time())
    except Exception:
        return None


def _inspect_tracked_aether(state: dict[str, Any]) -> tuple[str, Any]:
    """Return ('match', proc) | ('none', None) | ('mismatch', info)."""
    pid = state.get("pid")
    if not pid:
        return "none", None
    try:
        pid_int = int(pid)
    except (TypeError, ValueError):
        return "none", None
    if pid_int <= 0:
        return "none", None
    try:
        import psutil
        if not psutil.pid_exists(pid_int):
            return "none", None
        proc = psutil.Process(pid_int)
        name = (proc.name() or "").lower()
        try:
            exe = (proc.exe() or "").lower()
        except (psutil.AccessDenied, psutil.ZombieProcess):
            exe = ""
        expected_bin, _ = _binary_names()
        is_aether = name in ("aether.exe", "aether", expected_bin) or exe.endswith(f"\\{expected_bin}") or exe.endswith(f"/{expected_bin}")
        if not is_aether:
            return "mismatch", {"pid": pid_int, "name": name, "reason": "exe_mismatch"}
        stored_ct = state.get("create_time")
        if stored_ct is not None:
            try:
                actual_ct = float(proc.create_time())
                if abs(actual_ct - float(stored_ct)) > 2.0:
                    return "mismatch", {"pid": pid_int, "name": name, "reason": "create_time_mismatch"}
            except Exception:
                return "mismatch", {"pid": pid_int, "name": name, "reason": "create_time_unreadable"}
        return "match", proc
    except Exception:
        return "none", None


def _find_port_owner(port: int) -> dict[str, Any] | None:
    try:
        import kore_network
        return kore_network._find_tcp_listener_owner(int(port))
    except Exception:
        return None


def _is_our_kore_process(owner: dict[str, Any] | None) -> bool:
    """True when `owner` belongs to this Kore install (daemon, keeper, setup, or test runner)."""
    if not owner:
        return False
    if owner.get("pid") == os.getpid():
        return True
    exe_l = str(owner.get("exe") or "").lower()
    cmd_l = str(owner.get("cmdline") or "").lower()
    name_l = str(owner.get("name") or "").lower()
    if "tokencode" in exe_l or "tokencode" in cmd_l or "tokencode" in name_l:
        return False
    try:
        import kore_network
        if kore_network._is_our_proxy_owner(owner):
            return True
    except Exception:
        pass
    kore_dir_l = str(kore_common.KORE_DIR).lower()
    if exe_l and exe_l.startswith(kore_dir_l):
        return True
    exe_base = exe_l.rstrip("/\\").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    if exe_base in ("kore.exe", "koresetup.exe", "kore", "kore-daemon", "koresetup", "kore-setup") or name_l in (
        "kore.exe",
        "koresetup.exe",
        "kore",
        "kore-daemon",
    ):
        if ("--daemon" in cmd_l or "--worker keeper" in cmd_l or kore_dir_l in exe_l or "programs\\kore\\" in exe_l):
            return True
    if "python" in name_l and ("kore_daemon" in cmd_l or "warp_keeper" in cmd_l or "kore_setup" in cmd_l):
        return True
    return False


def _is_our_aether_process(owner: dict[str, Any] | None) -> bool:
    """True when `owner` is an `aether` binary spawned for this Kore installation's identity directory."""
    if not owner:
        return False
    name_l = str(owner.get("name") or "").lower()
    exe_l = str(owner.get("exe") or "").lower()
    cmd_l = str(owner.get("cmdline") or "").lower()
    expected_bin, _ = _binary_names()
    is_bin = (
        name_l in ("aether.exe", "aether", expected_bin)
        or exe_l.endswith(f"\\{expected_bin}")
        or exe_l.endswith(f"/{expected_bin}")
    )
    if not is_bin:
        return False
    if "tokencode" in cmd_l or "tokencode" in exe_l:
        return False
    ident_dir_l = str(_identity_dir()).lower().replace("/", "\\")
    kore_dir_l = str(kore_common.KORE_DIR).lower().replace("/", "\\")
    cmd_norm = cmd_l.replace("/", "\\")
    if ident_dir_l in cmd_norm:
        return True
    if "aether-slot" in cmd_norm and (kore_dir_l in cmd_norm or "\\kore\\run\\aether" in cmd_norm):
        return True
    tracked_pid = _read_state().get("pid")
    try:
        if tracked_pid and int(owner.get("pid") or 0) == int(tracked_pid):
            return True
    except (TypeError, ValueError):
        pass
    return False


def _parse_owner_tier_slot(owner: dict[str, Any] | None) -> tuple[str | None, int | None]:
    """Infer `(tier, slot)` from a live Aether process command line, if present."""
    if not owner:
        return None, None
    cmd_l = str(owner.get("cmdline") or "").lower()
    tier: str | None = None
    if "--tor" in cmd_l:
        tier = "tor"
    elif "--mim" in cmd_l:
        tier = "mim"
    elif "--gool" in cmd_l:
        tier = "gool"
    elif "--masque" in cmd_l:
        tier = "masque"
    slot: int | None = None
    m = re.search(r"aether-slot(\d+)\.toml", cmd_l)
    if m:
        try:
            slot = int(m.group(1)) % _IDENTITY_SLOTS
        except ValueError:
            slot = None
    return tier, slot


def _format_owner_err(port: int, owner: dict[str, Any]) -> str:
    pid = owner.get("pid")
    name = owner.get("name") or "?"
    exe = owner.get("exe") or "?"
    cmd = owner.get("cmdline") or ""
    return f"port_occupied:{port} pid={pid} exe={exe} name={name} cmd={cmd[:120]}"


def _check_port_owner(
    port: int,
    allow_self: bool = True,
    allow_aether_pid: int | None = None,
    allow_peer_kore: bool = False,
    allow_our_aether: bool = False,
) -> tuple[bool, str]:
    """Verify nobody foreign owns `port`. Returns (ok, error_detail)."""
    if not _port_open(port, timeout=0.2):
        return True, ""
    owner = _find_port_owner(port)
    if not owner:
        return True, ""
    pid = owner.get("pid")
    if allow_self and pid == os.getpid():
        return True, ""
    if allow_aether_pid and pid == allow_aether_pid:
        return True, ""
    if allow_peer_kore and _is_our_kore_process(owner):
        return True, ""
    if allow_our_aether and _is_our_aether_process(owner):
        return True, ""
    return False, _format_owner_err(port, owner)


# ---------------------------------------------------------------- fail-closed HTTP relay
def _read_http_head(sock: socket.socket, limit: int = _CONNECT_HEADER_LIMIT) -> bytes:
    buf = bytearray()
    while len(buf) < limit:
        chunk = sock.recv(min(2048, limit - len(buf)))
        if not chunk:
            break
        buf.extend(chunk)
        if b"\r\n\r\n" in buf:
            break
    return bytes(buf)


def _pipe_bidirectional(a: socket.socket, b: socket.socket) -> None:
    try:
        a.setblocking(False)
        b.setblocking(False)
        sockets = [a, b]
        while True:
            readable, _, exceptional = select.select(sockets, [], sockets, 30.0)
            if exceptional:
                break
            if not readable:
                continue
            for s in readable:
                other = b if s is a else a
                try:
                    data = s.recv(65536)
                except BlockingIOError:
                    continue
                except OSError:
                    return
                if not data:
                    return
                try:
                    other.setblocking(True)
                    other.sendall(data)
                    other.setblocking(False)
                except OSError:
                    return
    finally:
        for s in (a, b):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def _make_relay_handler(target_proxy_port: int):
    class _AetherRelayHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 30.0

        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _send_down(self) -> None:
            self.send_response(502, "Bad Gateway")
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(_DOWN_BODY)))
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                self.wfile.write(_DOWN_BODY)
                self.wfile.flush()
            except OSError:
                pass
            self.close_connection = True

        def do_CONNECT(self) -> None:  # noqa: N802
            target = (self.path or "").strip()
            if not target or ":" not in target:
                self.send_error(400, "Invalid CONNECT target")
                self.close_connection = True
                return
            upstream: socket.socket | None = None
            try:
                upstream = socket.create_connection(("127.0.0.1", target_proxy_port), timeout=3.0)
                req = f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\nProxy-Connection: Keep-Alive\r\n\r\n"
                upstream.sendall(req.encode("ascii", errors="ignore"))
                head = _read_http_head(upstream)
                first_line = head.split(b"\r\n", 1)[0].decode("latin1", errors="replace")
                parts = first_line.split(" ", 2)
                if len(parts) < 2 or parts[1] != "200":
                    upstream.close()
                    self._send_down()
                    return
                self.wfile.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                self.wfile.flush()
                sep = head.find(b"\r\n\r\n")
                if sep != -1 and sep + 4 < len(head):
                    self.connection.sendall(head[sep + 4:])
                _pipe_bidirectional(self.connection, upstream)
            except OSError:
                if upstream is not None:
                    try:
                        upstream.close()
                    except OSError:
                        pass
                try:
                    self._send_down()
                except OSError:
                    pass
                return
            finally:
                if upstream is not None:
                    try:
                        upstream.close()
                    except OSError:
                        pass
                self.close_connection = True

        def _forward_http(self) -> None:
            length = 0
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            body = self.rfile.read(length) if length > 0 else b""
            upstream: socket.socket | None = None
            try:
                upstream = socket.create_connection(("127.0.0.1", target_proxy_port), timeout=3.0)
                lines = [f"{self.command} {self.path} HTTP/1.1"]
                for k, v in self.headers.items():
                    if k.lower() in ("proxy-connection", "connection"):
                        continue
                    lines.append(f"{k}: {v}")
                lines.append("Connection: close")
                raw_req = ("\r\n".join(lines) + "\r\n\r\n").encode("latin1", errors="ignore") + body
                upstream.sendall(raw_req)
                while True:
                    chunk = upstream.recv(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                self.wfile.flush()
            except OSError:
                try:
                    self._send_down()
                except OSError:
                    pass
            finally:
                if upstream is not None:
                    try:
                        upstream.close()
                    except OSError:
                        pass
                self.close_connection = True

        do_GET = _forward_http
        do_POST = _forward_http
        do_PUT = _forward_http
        do_DELETE = _forward_http
        do_HEAD = _forward_http
        do_OPTIONS = _forward_http
        do_PATCH = _forward_http

    return _AetherRelayHandler


class _RelayServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def _start_relay_server(relay_port: int, target_proxy_port: int) -> tuple[bool, str]:
    global _RELAY_SERVER, _RELAY_THREAD, _RELAY_BOUND_PORT
    with _LOCK:
        if _RELAY_SERVER is not None and _RELAY_BOUND_PORT == relay_port:
            return True, "relay_reused"
        if _RELAY_SERVER is not None:
            _stop_relay_server()
        if _port_open(relay_port, timeout=0.2):
            owner = _find_port_owner(relay_port)
            if owner and _is_our_kore_process(owner) and owner.get("pid") != os.getpid():
                # Peer Kore process (e.g. `Kore.exe --worker keeper`) already hosts the relay on :41994!
                return True, "relay_reused_peer"
            if owner and owner.get("pid") != os.getpid():
                return False, _format_owner_err(relay_port, owner)
        try:
            srv = _RelayServer(("127.0.0.1", relay_port), _make_relay_handler(target_proxy_port))
        except OSError as exc:
            # Double-check if peer Kore bound the port right between our check and bind()
            owner = _find_port_owner(relay_port)
            if owner and _is_our_kore_process(owner) and owner.get("pid") != os.getpid():
                return True, "relay_reused_peer"
            return False, f"relay_bind_failed:{relay_port}:{exc}"
        t = threading.Thread(target=srv.serve_forever, name="kore-aether-relay", daemon=True)
        t.start()
        _RELAY_SERVER = srv
        _RELAY_THREAD = t
        _RELAY_BOUND_PORT = relay_port
        return True, "relay_started"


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
            srv.server_close()
        except Exception:
            pass


# ---------------------------------------------------------------- Aether argv & lifecycle
def build_aether_argv(
    bin_path: str,
    cfg_path: Path,
    proxy_port: int,
    socks_port: int,
    tier: str = "masque",
    *,
    use_h2: bool = False,
    noize: str = "balanced",
) -> list[str]:
    """Build deterministic 100%-headless CLI arguments for Aether (zero stdin prompts).

    Every interactive prompt in Aether's `prompt.rs` is explicitly satisfied:
    - protocol: `--masque` / `--mim` / `--gool`
    - MASQUE transport: `--h2` or `--h3`
    - scan mode: `--scan verified` on 2-hop (`mim`/`gool`) so outer & inner hops
      sit in distinct Cloudflare ranges and change the exit IP; `--scan turbo` on 1-hop
    - IP scan version: `--dual`
    - quick-reconnect prompt: `--no-quick-reconnect`
    - Tor exit proxy: `--tor-http` binds `proxy_port` on `tor` tier so HTTP CONNECT
      genuinely leaves via Tor rather than plain WARP (`cli.rs:265-280`).
    """
    clean_tier = tier if tier in _ESCALATION_CHAIN else "masque"
    clean_noize = noize if noize in _VALID_NOIZE else "balanced"
    scan_mode = "verified" if clean_tier in ("mim", "gool") else "turbo"
    argv = [
        bin_path,
        "--config", str(cfg_path),
        "--masque-config", str(cfg_path.with_name(cfg_path.stem + "-masque.toml")),
        "--wg-config", str(cfg_path.with_name(cfg_path.stem + "-wg.toml")),
        "--bind", f"127.0.0.1:{socks_port}",
        "--scan", scan_mode,
        "--dual",
        "--no-quick-reconnect",
        "--noize", clean_noize,
    ]
    if clean_tier == "tor":
        argv.extend([
            "--masque",
            "--tor",
            "--tor-bind", f"127.0.0.1:{socks_port + 1}",
            "--tor-http", f"127.0.0.1:{proxy_port}",
        ])
    else:
        argv.extend(["--http-proxy", f"127.0.0.1:{proxy_port}"])
        if clean_tier == "masque":
            argv.append("--masque")
        elif clean_tier == "mim":
            argv.append("--mim")
        elif clean_tier == "gool":
            argv.append("--gool")

    if clean_tier in ("masque", "mim", "tor"):
        argv.append("--h2" if use_h2 else "--h3")
    elif clean_tier == "gool":
        # gool's outer hop is MASQUE: explicitly pass --h2 or --h3 so select_masque_transport never asks.
        argv.append("--h2" if use_h2 else "--h3")
    return argv


def _ensure_pt_dir(cfg_dir: Path) -> None:
    """Expose Aether's pluggable-transport helpers beside its runtime config on Android."""
    if not IS_ANDROID:
        return
    source = _assets_dir() / "pt"
    target = cfg_dir / "pt"
    if not source.is_dir() or target.exists():
        return
    try:
        target.symlink_to(source, target_is_directory=True)
    except OSError:
        try:
            import shutil
            shutil.copytree(source, target)
        except OSError:
            pass


def _spawn_aether(
    bin_path: str,
    cfg_path: Path,
    proxy_port: int,
    socks_port: int,
    tier: str,
    *,
    use_h2: bool,
    noize: str,
) -> subprocess.Popen:
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    _ensure_pt_dir(cfg_path.parent)
    cmd = build_aether_argv(
        bin_path,
        cfg_path,
        proxy_port,
        socks_port,
        tier,
        use_h2=use_h2,
        noize=noize,
    )
    proc = subprocess.Popen(
        cmd,
        cwd=str(cfg_path.parent),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=_CREATE_NO_WINDOW,
    )
    try:
        win_job.assign(proc)
    except Exception:
        pass
    return proc


def _terminate_proc(proc: Any) -> None:
    try:
        proc.terminate()
    except Exception:
        pass
    try:
        proc.wait(timeout=3.0)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _probe_proxy_trace(proxy_port: int, timeout: float = 4.0) -> dict[str, str]:
    """Probe Cloudflare trace through Aether's local HTTP proxy (`127.0.0.1:proxy_port`).

    Because Aether binds `--http-proxy` before completing its tunnel handshake
    (`Listeners::bind` vs `Listeners::serve`), receiving an HTTP response proves
    `Listeners::serve` is active and traffic is genuinely flowing through the tunnel.
    """
    sock: socket.socket | None = None
    try:
        sock = socket.create_connection(("127.0.0.1", int(proxy_port)), timeout=min(2.0, timeout))
        sock.settimeout(timeout)
        req = (
            b"GET http://www.cloudflare.com/cdn-cgi/trace HTTP/1.1\r\n"
            b"Host: www.cloudflare.com\r\n"
            b"User-Agent: Kore-Aether-Probe/1.0\r\n"
            b"Connection: close\r\n\r\n"
        )
        sock.sendall(req)
        chunks: list[bytes] = []
        total = 0
        while total < 8192:
            ch = sock.recv(2048)
            if not ch:
                break
            chunks.append(ch)
            total += len(ch)
        raw = b"".join(chunks).decode("utf-8", errors="replace")
        if "\r\n\r\n" not in raw:
            return {}
        head, body = raw.split("\r\n\r\n", 1)
        first = head.splitlines()[0] if head else ""
        if " 200" not in first:
            return {}
        out: dict[str, str] = {}
        for line in body.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
        return out if out.get("ip") else {}
    except OSError:
        return {}
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


def _wait_tunnel_ready(
    proc: subprocess.Popen,
    proxy_port: int,
    timeout: float = 20.0,
) -> tuple[bool, dict[str, str], str]:
    """Wait until Aether's HTTP proxy is serving real tunnel traffic (or detect early crash)."""
    global _RUNTIME_BLOCKED
    deadline = time.monotonic() + float(timeout)
    while time.monotonic() < deadline:
        rc = proc.poll()
        if rc is not None:
            rc_u32 = rc & 0xFFFFFFFF
            if rc_u32 == 0xC0000142:
                # Windows USER32.dll DLL_PROCESS_ATTACH failure in headless/Session-0 sandbox:
                # mark Aether runtime-blocked so `auto` falls back cleanly to usque.exe.
                _RUNTIME_BLOCKED = True
            return False, {}, f"aether_exited:0x{rc_u32:08x}"
        if _port_open(proxy_port, timeout=0.25):
            remain = max(1.5, min(4.0, deadline - time.monotonic()))
            trace = _probe_proxy_trace(proxy_port, timeout=remain)
            if trace.get("ip"):
                return True, trace, ""
        time.sleep(0.3)
    rc = proc.poll()
    if rc is not None:
        rc_u32 = rc & 0xFFFFFFFF
        if rc_u32 == 0xC0000142:
            _RUNTIME_BLOCKED = True
        return False, {}, f"aether_exited:0x{rc_u32:08x}"
    return False, {}, f"aether_tunnel_timeout:{proxy_port}"


def _live_aether_pid(st: dict[str, Any], pport: int) -> int | None:
    """Resolve live PID of our Aether instance from state file or port ownership."""
    kind, proc = _inspect_tracked_aether(st)
    if kind == "match" and proc is not None:
        return int(proc.pid)
    if _port_open(pport, timeout=0.2):
        owner = _find_port_owner(pport)
        if _is_our_aether_process(owner) and owner and owner.get("pid"):
            return int(owner["pid"])
    return None


def ready() -> bool:
    st = _read_state()
    pport = int(st.get("proxy_port") or _proxy_port())
    rport = int(st.get("relay_port") or _relay_port())
    if not (_port_open(pport, timeout=0.25) and _port_open(rport, timeout=0.25)):
        return False
    return _live_aether_pid(st, pport) is not None


def ready_for_egress() -> bool:
    if not enabled():
        return False
    try:
        from proxy_chain import get_egress_config
        mode = str(get_egress_config().get("mode") or "warp").lower()
    except Exception:
        mode = "warp"
    if mode not in ("warp", "clean"):
        return False
    return ready()


def status() -> dict[str, Any]:
    cfg_backend, resolved = _resolve_backend()
    bin_path, bin_err = locate_binary()
    st = _read_state()
    rport = int(st.get("relay_port") or _relay_port())
    pport = int(st.get("proxy_port") or _proxy_port())
    pid = _live_aether_pid(st, pport)
    is_ready = bool(pid and _port_open(pport, timeout=0.2) and _port_open(rport, timeout=0.2))
    # Clear stale port_occupied self-collision error when our Aether is in fact live and ready
    raw_err = st.get("last_error")
    if is_ready and isinstance(raw_err, str) and raw_err.startswith("port_occupied:"):
        raw_err = None
    return {
        "backend": cfg_backend,
        "resolved_backend": resolved,
        "enabled": resolved == "aether",
        "ready": is_ready,
        "binary": bin_path,
        "binary_ok": bool(bin_path),
        "aether_pid": pid,
        "relay_port": rport,
        "proxy_port": pport,
        "tier": str(st.get("tier") or "masque"),
        "slot": int(st.get("slot") or 0),
        "h2": bool(st.get("h2", _configured_h2())),
        "noize": _configured_noize(),
        "verified_ip": st.get("verified_ip"),
        "colo": st.get("colo"),
        "runtime_blocked": _RUNTIME_BLOCKED,
        "last_error": raw_err or (bin_err if not bin_path else None),
        "last_rotate": st.get("last_rotate"),
    }


def _kill_pid_safely(pid_int: int) -> None:
    try:
        import psutil
        if psutil.pid_exists(pid_int):
            _terminate_proc(psutil.Process(pid_int))
    except Exception:
        pass


def start(tier: str | None = None, slot: int | None = None) -> dict[str, Any]:
    with _aether_op_lock():
        _run_dir().mkdir(parents=True, exist_ok=True)
        bin_path, bin_err = locate_binary()
        if not bin_path:
            _write_state({"last_error": bin_err})
            return {"ok": False, "msg": bin_err}

        st = _read_state()
        cfg_mode = _configured_mode()
        active_tier = tier or (cfg_mode if cfg_mode in _ESCALATION_CHAIN else str(st.get("tier") or "masque"))
        if active_tier not in _ESCALATION_CHAIN:
            active_tier = "masque"
        active_slot = (int(slot) if slot is not None else int(st.get("slot") or 0)) % _IDENTITY_SLOTS
        use_h2 = _configured_h2()
        noize = _configured_noize()

        pport = _proxy_port()
        sport = _socks_port()
        rport = _relay_port()

        # 1. Tracked Aether in state file
        kind, existing = _inspect_tracked_aether(st)
        if kind == "match" and existing is not None and _port_open(pport, timeout=0.25):
            cur_t = str(st.get("tier") or active_tier)
            cur_s = int(st.get("slot") or 0)
            if (tier is None or cur_t == active_tier) and (slot is None or cur_s == active_slot):
                ok_rel, rel_msg = _start_relay_server(rport, pport)
                if not ok_rel:
                    _write_state({"last_error": rel_msg})
                    return {"ok": False, "msg": rel_msg}
                _write_state({"relay_port": rport, "proxy_port": pport, "last_error": None})
                return {
                    "ok": True,
                    "msg": f"already_running:{cur_t}",
                    "ip": st.get("verified_ip") or "",
                    "colo": st.get("colo") or "",
                    "tier": cur_t,
                    "slot": cur_s,
                }
            _terminate_proc(existing)

        # 2. Check if our own Kore Aether already owns `pport` (e.g. spawned by keeper while state had pid=None)
        if _port_open(pport, timeout=0.2):
            owner = _find_port_owner(pport)
            if owner:
                if _is_our_aether_process(owner):
                    owner_pid = int(owner["pid"])
                    o_tier, o_slot = _parse_owner_tier_slot(owner)
                    adopt_tier = o_tier or str(st.get("tier") or active_tier)
                    adopt_slot = o_slot if o_slot is not None else int(st.get("slot") or active_slot)
                    same_target = (tier is None or adopt_tier == active_tier) and (
                        slot is None or adopt_slot == active_slot
                    )
                    if same_target:
                        ok_rel, rel_msg = _start_relay_server(rport, pport)
                        if not ok_rel:
                            _write_state({"last_error": rel_msg})
                            return {"ok": False, "msg": rel_msg}
                        vip = st.get("verified_ip")
                        vcolo = st.get("verified_ip") and st.get("colo")
                        if not vip:
                            tr = _probe_proxy_trace(pport, timeout=3.0)
                            vip = tr.get("ip") or None
                            vcolo = tr.get("colo") or None
                        _write_state({
                            "pid": owner_pid,
                            "create_time": _proc_create_time(owner_pid),
                            "proxy_port": pport,
                            "relay_port": rport,
                            "tier": adopt_tier,
                            "slot": adopt_slot,
                            "verified_ip": vip,
                            "colo": vcolo,
                            "last_error": None,
                        })
                        return {
                            "ok": True,
                            "msg": f"adopted_running:{adopt_tier}",
                            "ip": vip or "",
                            "colo": vcolo or "",
                            "tier": adopt_tier,
                            "slot": adopt_slot,
                        }
                    # Different tier/slot requested: terminate our previous Aether instance cleanly
                    _kill_pid_safely(owner_pid)
                    deadline_free = time.monotonic() + 2.5
                    while time.monotonic() < deadline_free and _port_open(pport, timeout=0.15):
                        time.sleep(0.15)
                else:
                    owner_err = _format_owner_err(pport, owner)
                    _write_state({"last_error": owner_err})
                    return {"ok": False, "msg": owner_err}

        wait_budget = 35.0 if active_tier == "tor" else (24.0 if active_tier in ("mim", "gool") else 18.0)
        cfg_path = _config_file(active_slot)
        proc = _spawn_aether(bin_path, cfg_path, pport, sport, active_tier, use_h2=use_h2, noize=noize)
        # Persist PID immediately so no peer reader sees `pid: null` while handshake runs.
        _write_state({
            "pid": int(proc.pid),
            "create_time": _proc_create_time(int(proc.pid)),
            "proxy_port": pport,
            "tier": active_tier,
            "slot": active_slot,
            "h2": use_h2,
            "last_error": None,
        })
        opened, trace, wait_err = _wait_tunnel_ready(proc, pport, timeout=wait_budget)

        # Fallback: if UDP/QUIC fails to establish (and binary didn't fail DLL init) retry once over TCP 443 (--h2).
        if not opened and not _RUNTIME_BLOCKED and not use_h2 and active_tier in ("masque", "mim", "gool", "tor"):
            _terminate_proc(proc)
            _write_state({"last_error": f"{active_tier} QUIC failed ({wait_err}); retrying with --h2"})
            use_h2 = True
            proc = _spawn_aether(bin_path, cfg_path, pport, sport, active_tier, use_h2=True, noize=noize)
            _write_state({
                "pid": int(proc.pid),
                "create_time": _proc_create_time(int(proc.pid)),
                "proxy_port": pport,
                "tier": active_tier,
                "slot": active_slot,
                "h2": True,
                "last_error": None,
            })
            opened, trace, wait_err = _wait_tunnel_ready(proc, pport, timeout=wait_budget)

        if not opened:
            _terminate_proc(proc)
            err = f"{wait_err}:{active_tier}"
            _write_state({"pid": None, "create_time": None, "verified_ip": None, "colo": None, "last_error": err})
            return {"ok": False, "msg": err}

        ok_rel, rel_msg = _start_relay_server(rport, pport)
        if not ok_rel:
            _terminate_proc(proc)
            _write_state({"pid": None, "create_time": None, "last_error": rel_msg})
            return {"ok": False, "msg": rel_msg}

        vip = trace.get("ip") or None
        vcolo = trace.get("colo") or None
        _write_state({
            "pid": int(proc.pid),
            "create_time": _proc_create_time(int(proc.pid)),
            "proxy_port": pport,
            "relay_port": rport,
            "tier": active_tier,
            "slot": active_slot,
            "h2": use_h2,
            "verified_ip": vip,
            "colo": vcolo,
            "started_at": time.time(),
            "last_error": None,
        })
        return {
            "ok": True,
            "msg": f"started:{active_tier}:slot{active_slot}",
            "ip": vip or "",
            "colo": vcolo or "",
            "tier": active_tier,
            "slot": active_slot,
        }


def stop() -> dict[str, Any]:
    with _aether_op_lock():
        _stop_relay_server()
        st = _read_state()
        kind, info = _inspect_tracked_aether(st)
        if kind == "mismatch":
            err = f"pid_mismatch: {info}"
            _write_state({"last_error": err})
            return {"ok": False, "msg": "pid_mismatch", "detail": info}
        if kind == "match" and info is not None:
            _terminate_proc(info)
        else:
            pport = int(st.get("proxy_port") or _proxy_port())
            if _port_open(pport, timeout=0.2):
                owner = _find_port_owner(pport)
                if _is_our_aether_process(owner) and owner and owner.get("pid"):
                    _kill_pid_safely(int(owner["pid"]))
        _write_state({
            "pid": None,
            "create_time": None,
            "relay_port": None,
            "proxy_port": None,
            "verified_ip": None,
            "colo": None,
            "last_error": None,
        })
        return {"ok": True, "msg": "stopped"}


def ensure() -> dict[str, Any]:
    if not enabled():
        return {"ok": False, "msg": "aether_disabled"}
    if ready():
        return {"ok": True, "msg": "ready"}
    return start()


def _next_escalation(cur_tier: str, cur_slot: int, cfg_mode: str) -> tuple[str, int]:
    """Compute the next (tier, slot) pair for rotation."""
    next_slot = (int(cur_slot) + 1) % _IDENTITY_SLOTS
    if cfg_mode in _ESCALATION_CHAIN:
        return cfg_mode, next_slot
    try:
        idx = _ESCALATION_CHAIN.index(cur_tier)
    except ValueError:
        idx = 0
    next_tier = _ESCALATION_CHAIN[(idx + 1) % len(_ESCALATION_CHAIN)]
    return next_tier, next_slot


def rotate(*, reprovision: bool = False, force: bool = False) -> dict[str, Any]:
    with _aether_op_lock():
        st = _read_state()
        now = time.time()
        last_rot = st.get("last_rotate")
        if not force and last_rot is not None:
            try:
                elapsed = now - float(last_rot)
                if elapsed < _ROTATE_COOLDOWN_SECONDS:
                    wait = round(_ROTATE_COOLDOWN_SECONDS - elapsed, 1)
                    return {"ok": False, "msg": f"cooldown:{wait}s", "cooldown": True}
            except (TypeError, ValueError):
                pass

        cur_tier = str(st.get("tier") or "masque")
        cur_slot = int(st.get("slot") or 0)
        next_tier, next_slot = _next_escalation(cur_tier, cur_slot, _configured_mode())

        stop_res = stop()
        if not stop_res.get("ok") and stop_res.get("msg") == "pid_mismatch":
            return {"ok": False, "msg": "pid_mismatch", "cooldown": False}

        if reprovision:
            cfg = _config_file(next_slot)
            for candidate in (
                cfg,
                cfg.with_name(cfg.stem + "-masque.toml"),
                cfg.with_name(cfg.stem + "-masque-secondary.toml"),
                cfg.with_name(cfg.stem + "-gool.toml"),
                cfg.with_name(cfg.stem + "-wg.toml"),
            ):
                try:
                    candidate.unlink(missing_ok=True)
                except OSError:
                    pass

        res = start(tier=next_tier, slot=next_slot)
        _write_state({"last_rotate": time.time()})
        return {
            "ok": bool(res.get("ok")),
            "msg": str(res.get("msg") or ""),
            "ip": str(res.get("ip") or ""),
            "colo": str(res.get("colo") or ""),
            "tier": next_tier,
            "slot": next_slot,
            "cooldown": False,
        }


def open_tunnel(host: str, port: int, timeout: float = 12.0) -> socket.socket:
    """Open a TCP tunnel to host:port through the local fail-closed Aether relay."""
    rport = _relay_port()
    sock = socket.create_connection(("127.0.0.1", rport), timeout=timeout)
    try:
        sock.settimeout(timeout)
        target = f"[{host}]:{int(port)}" if ":" in host and not host.startswith("[") else f"{host}:{int(port)}"
        req = f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n"
        sock.sendall(req.encode("ascii", errors="ignore"))
        head = _read_http_head(sock)
        first_line = head.split(b"\r\n", 1)[0].decode("latin1", errors="replace")
        parts = first_line.split(" ", 2)
        if len(parts) < 2 or parts[1] != "200":
            raise ConnectionError(f"aether relay refused CONNECT: {first_line or 'empty'}")
        sock.settimeout(None)
        return sock
    except Exception:
        try:
            sock.close()
        except OSError:
            pass
        raise
