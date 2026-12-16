"""Local IPv6-pinning HTTP/CONNECT proxy bound to Cloudflare WARP on Windows."""

from __future__ import annotations

import errno
import json
from pathlib import Path
import os
import random
import select
import socket
import socketserver
import sys
import threading
import time
import urllib.parse

from ouc_common import (
    EGRESS_EPOCH_FILE,
    KEEPER_LOG_FILE,
    LANE_DIR,
    append_log,
    ensure_dirs,
    fetch_opencode_aaaa_pool,
    get_warp_local_v6,
    is_keeper_paused,
    normalize_v6_64,
)

PINNED_HOSTS = {
    "opencode.ai",
    "www.opencode.ai",
    "api.opencode.ai",
    "opencode.com",
    "www.opencode.com",
    "api.opencode.com",
    "inference.opencode.ai",
}


# Bumped (via EGRESS_EPOCH_FILE) whenever the exit IP changes. OpenCode tunnels opened before that are
# closed, so the next request goes out on the new IP instead of reusing a connection on the old one.
_EPOCH = {"v": 0.0}


def _file_epoch() -> float:
    try:
        return EGRESS_EPOCH_FILE.stat().st_mtime
    except OSError:
        return 0.0


def _is_opencode(host: str) -> bool:
    host = (host or "").strip("[]").lower()
    return host in PINNED_HOSTS or host.endswith(".opencode.ai") or host.endswith(".opencode.com")


PROXY_LOG_FILE = LANE_DIR / "proxy.log"
PROXY_STATUS_FILE = LANE_DIR / "proxy_status.json"
FALLBACK_FLAG = LANE_DIR / "fallback.flag"

# Three quick attempts beat one long stall: OpenCode shows a network error long
# before a 12-second connect timeout per address finishes.
EDGE_CONNECT_TIMEOUT = 3.0
EDGE_TRY_LIMIT = 3
EDGE_FAILURE_COOLDOWN = 120.0
# A WARP reconnect replaces the tunnel address; give the adapter a short,
# bounded window to publish the new one before declaring the route dead.
STALE_ADDRESS_WAIT = 6.0
STALE_ADDRESS_POLL = 0.25
# A rotation closes the tunnel for a few seconds. Holding the request beats
# handing OpenCode a connection error it cannot retry, but the wait is capped so
# a wedged rotation cannot pin a request open forever.
ROTATION_HOLD_SECONDS = 30.0
ROTATION_POLL_SECONDS = 0.4
# The keeper pause file is created before a rotation and deleted after it. A
# guard killed mid-rotation leaves it behind until its own lease runs out, which
# can be minutes, so only a freshly written pause is trusted as "rotating now".
ROTATION_FRESH_SECONDS = 120.0
STATUS_LOCK = threading.Lock()
_LAST_FALLBACK_NOTE = 0.0
_RESET_LOCK = threading.Lock()
_LAST_RESET_NOTE = 0.0
_STREAM_RESET_LOCK = threading.Lock()
_LAST_STREAM_RESET_NOTE = 0.0
_TUNNEL_LOCK = threading.Lock()
_ACTIVE_TUNNELS = 0

# Kinds that describe a failed route rather than a lifecycle note.
ERROR_KINDS = {
    "error",
    "reset",
    "stream_reset",
    "connect_fail",
    "edge_fail",
    "fallback",
    "bind_fail",
}
LOG_KINDS = ERROR_KINDS | {"repair", "start", "hold"}



def _read_proxy_status() -> dict:
    try:
        data = json.loads(PROXY_STATUS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}

def _write_proxy_status(data: dict) -> None:
    try:
        tmp = PROXY_STATUS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
        tmp.replace(PROXY_STATUS_FILE)
    except Exception:
        pass

def _record_event(kind: str, detail: str, host: str = "", edge: str = "") -> None:
    """Keep a small, bounded trail of route failures for health checks and logs."""
    now = int(time.time())
    entry = {
        "ts": now,
        "kind": kind,
        "detail": str(detail)[:400],
        "host": host[:120],
        "edge": edge[:120],
    }
    try:
        with STATUS_LOCK:
            data = _read_proxy_status()
            recent = [e for e in data.get("recent", []) if now - int(e.get("ts", 0)) <= 900]
            recent.append(entry)
            data["recent"] = recent[-30:]
            data["last_event"] = entry
            if kind in ERROR_KINDS:
                data["last_error"] = entry["detail"]
                data["last_error_ts"] = now
            if edge:
                data["edge"] = edge
            if kind == "fallback":
                data["fallback_ts"] = now
            if kind == "edge_fail" and edge:
                data["last_bad_edge"] = edge
            _write_proxy_status(data)
    except Exception:
        pass
    if kind in LOG_KINDS:
        append_log(
            PROXY_LOG_FILE,
            f"{kind}: {entry['detail']}"
            + (f" host={entry['host']}" if entry["host"] else "")
            + (f" edge={entry['edge']}" if entry["edge"] else ""),
        )

def _mark_fallback(host: str, reason: str) -> None:
    """Record that a request left through the normal network instead of WARP."""
    global _LAST_FALLBACK_NOTE
    now = time.monotonic()
    if now - _LAST_FALLBACK_NOTE >= 30.0:
        _LAST_FALLBACK_NOTE = now
        try:
            FALLBACK_FLAG.write_text(str(int(time.time())), encoding="utf-8")
        except Exception:
            pass
        _record_event("fallback", reason, host)

def _record_reset(host: str, detail: str) -> None:
    """One line per ten seconds is enough; a dropped stream resets in bursts."""
    global _LAST_RESET_NOTE
    now = time.monotonic()
    with _RESET_LOCK:
        if now - _LAST_RESET_NOTE < 10.0:
            return
        _LAST_RESET_NOTE = now
    _record_event("reset", detail, host)

def _record_stream_reset(host: str, detail: str, edge: str = "") -> None:
    """Record a reset after response bytes started; those are visible to the user."""
    global _LAST_STREAM_RESET_NOTE
    now = time.monotonic()
    with _STREAM_RESET_LOCK:
        if now - _LAST_STREAM_RESET_NOTE < 5.0:
            return
        _LAST_STREAM_RESET_NOTE = now
    _record_event("stream_reset", detail, host, edge)

def _active_tunnels() -> int:
    with _TUNNEL_LOCK:
        return _ACTIVE_TUNNELS

def _publish_tunnel_count() -> None:
    """Mirror the live tunnel count into proxy_status for the guard and dashboard."""
    try:
        with STATUS_LOCK:
            data = _read_proxy_status()
            data["active_tunnels"] = _active_tunnels()
            data["active_tunnels_ts"] = int(time.time())
            data["proxy_pid"] = os.getpid()
            _write_proxy_status(data)
    except Exception:
        pass

def _enter_tunnel() -> None:
    global _ACTIVE_TUNNELS
    with _TUNNEL_LOCK:
        _ACTIVE_TUNNELS += 1
    _publish_tunnel_count()

def _leave_tunnel() -> None:
    global _ACTIVE_TUNNELS
    with _TUNNEL_LOCK:
        _ACTIVE_TUNNELS = max(0, _ACTIVE_TUNNELS - 1)
    _publish_tunnel_count()

def _clear_fallback() -> None:
    try:
        if FALLBACK_FLAG.is_file():
            FALLBACK_FLAG.unlink()
    except Exception:
        pass

def proxy_status() -> dict:
    """Return a compact snapshot for the dashboard and doctor."""
    with STATUS_LOCK:
        data = _read_proxy_status()
    now = time.time()
    recent = [e for e in data.get("recent", []) if now - float(e.get("ts", 0)) <= 300]
    data["recent"] = recent
    data["errors_5m"] = sum(
        1
        for e in recent
        if e.get("kind")
        in ("error", "reset", "stream_reset", "connect_fail", "edge_fail")
    )
    data["stream_resets_5m"] = sum(1 for e in recent if e.get("kind") == "stream_reset")
    data["fallbacks_5m"] = sum(1 for e in recent if e.get("kind") == "fallback")
    fallback_ts = float(data.get("fallback_ts", 0) or 0)
    data["fallback_age"] = max(0, int(now - fallback_ts)) if fallback_ts else None
    if data.get("proxy_pid") == os.getpid():
        data["active_tunnels"] = _active_tunnels()
    elif now - float(data.get("active_tunnels_ts", 0) or 0) > 10.0:
        data["active_tunnels"] = 0
    return data

def _note_stream_reset(
    host: str,
    detail: str,
    warp_state: _WarpState | None,
    edge: str,
) -> None:
    """Report a mid-stream reset and retire a repeatedly failing pinned edge."""
    replacement = ""
    if warp_state is not None:
        replacement = warp_state.note_stream_reset(edge)
    if replacement:
        detail = f"{detail}; moved to {replacement}"
    _record_stream_reset(host, detail, edge)

def _client_gone(sock: socket.socket, closed: set, seconds: float = 0.15) -> bool:
    """Return True when the client already closed, including a pending EOF.

    A reset after the client stopped reading is not a cut stream the user can
    see. Waiting briefly for a pending EOF keeps completed responses from
    being reported as failures when the server closes with RST.
    """
    if sock in closed:
        return True
    try:
        readable, _, _ = select.select([sock], [], [], seconds)
        if not readable:
            return False
        return sock.recv(1, socket.MSG_PEEK) == b""
    except OSError:
        return True

def _read_exact(stream, size: int) -> bytes:
    """Read exactly ``size`` bytes from an unbuffered socket stream."""
    chunks: list[bytes] = []
    remaining = size
    while remaining > 0:
        chunk = stream.read(remaining)
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)

def _drain_client(sock: socket.socket, seconds: float = 0.25) -> None:
    """Consume trailing client bytes so Windows closes with FIN instead of RST."""
    try:
        sock.setblocking(False)
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            readable, _, _ = select.select([sock], [], [], 0.05)
            if not readable:
                continue
            if not sock.recv(65536):
                break
    except OSError:
        pass

def _local_address_stale(exc: OSError) -> bool:
    """Return True when the bound WARP address disappeared mid-flight."""
    return getattr(exc, "winerror", None) == 10049 or exc.errno == errno.EADDRNOTAVAIL

def _wait_for_new_local_v6(
    warp_state: _WarpState, previous: str, deadline: float
) -> str:
    """Poll for the address WARP assigns after a reconnect.

    WARP drops the old tunnel address and adds the new one a moment later, so a
    single immediate re-read usually still sees the stale value and the proxy
    reports a dead route for a tunnel that is seconds from working again.
    """
    while True:
        warp_state.invalidate()
        fresh, _ = warp_state.get(wait_if_rotating=False)
        if fresh and fresh != previous:
            return fresh
        if time.monotonic() >= deadline:
            return ""
        time.sleep(STALE_ADDRESS_POLL)

def _open_pinned_any(
    label: str,
    port: int,
    warp_state: _WarpState,
) -> tuple[socket.socket, str]:
    """Try the current pinned address, then a few alternatives, before declaring the route dead.

    A WARP reconnect replaces the local IPv6 address. Binding the old one fails
    on every edge, so refresh the cached address once instead of reporting the
    whole route as dead.
    """
    local_v6, _ = warp_state.get(wait_if_rotating=True)
    if not local_v6:
        raise ConnectionRefusedError("WARP tunnel has no IPv6 address")

    last: Exception | None = None
    attempts = 0
    deadline = time.monotonic() + STALE_ADDRESS_WAIT
    while attempts < 2:
        attempts += 1
        stale_local = False
        for edge in warp_state.edges_to_try():
            try:
                sock = _open_pinned_v6(
                    edge, port, local_v6, timeout=EDGE_CONNECT_TIMEOUT
                )
                warp_state.mark_edge_ok(edge)
                return sock, edge
            except Exception as exc:
                last = exc
                if isinstance(exc, OSError) and _local_address_stale(exc):
                    stale_local = True
                    break
                warp_state.mark_edge_failed(edge)
                _record_event("edge_fail", f"{type(exc).__name__}: {exc}", label, edge)

        if not stale_local:
            break
        fresh = _wait_for_new_local_v6(warp_state, local_v6, deadline)
        if not fresh:
            break
        local_v6 = fresh
        _record_event("repair", "local WARP address changed; retrying", label)

    raise ConnectionRefusedError(f"No Cloudflare edge answered ({last})") from last

class _WarpState:
    """Thread-safe cache for active WARP IPv6 and auto-rotated pinned edge."""

    def __init__(self, pool: list[str], initial_edge: str, ttl: float = 1.5) -> None:
        self._ttl = ttl
        self._lock = threading.Lock()
        self._ts = 0.0
        self._v6: str | None = None
        self._last_prefix: str = ""
        self._pool = pool
        self._edge = initial_edge
        self._reroll_mtime = 0.0
        self._bad_edges: dict[str, float] = {}
        self._stream_fails: dict[str, list[float]] = {}

    def _apply_edge_controls(self) -> None:
        override_file = LANE_DIR / "edge_override.txt"
        reroll_file = LANE_DIR / "edge_reroll"
        if not os.environ.get("OUC_PIN_EDGE") and override_file.is_file():
            try:
                val = override_file.read_text(encoding="utf-8").strip()
                if val and val.lower() != "auto" and ":" in val:
                    self._edge = val
                    (LANE_DIR / "last_edge.txt").write_text(val + "\n", encoding="utf-8")
                    return
            except Exception:
                pass
        if reroll_file.is_file():
            try:
                mtime = reroll_file.stat().st_mtime
                if mtime > self._reroll_mtime:
                    self._reroll_mtime = mtime
                    fresh_pool = fetch_opencode_aaaa_pool() or self._pool
                    self._pool = fresh_pool
                    choices = [c for c in fresh_pool if c != self._edge] or fresh_pool
                    self._edge = random.choice(choices)
                    (LANE_DIR / "last_edge.txt").write_text(self._edge + "\n", encoding="utf-8")
            except Exception:
                pass

    def poll_controls(self) -> None:
        """Refresh edge override / reroll state immediately without waiting for traffic."""
        with self._lock:
            self._apply_edge_controls()

    def _pick_edge_locked(self, exclude: str = "") -> str:
        now = time.monotonic()
        bad = {
            edge
            for edge, failed_at in self._bad_edges.items()
            if now - failed_at < EDGE_FAILURE_COOLDOWN
        }
        choices = [e for e in self._pool if e != exclude and e not in bad]
        if not choices:
            choices = [e for e in self._pool if e != exclude]
        if not choices:
            choices = list(self._pool)
        return random.choice(choices) if choices else self._edge

    def edges_to_try(self) -> list[str]:
        """Current edge first, then healthy alternatives instead of one long stall."""
        with self._lock:
            now = time.monotonic()
            bad = {
                edge
                for edge, failed_at in self._bad_edges.items()
                if now - failed_at < EDGE_FAILURE_COOLDOWN
            }
            primary = self._edge
            healthy = [e for e in self._pool if e != primary and e not in bad]
            if primary in bad and healthy:
                choices = healthy
            else:
                choices = [primary, *healthy]
            if not healthy:
                # Every edge is cooling down: keep trying rather than failing
                # outright, but still don't repeat the same address first.
                choices = [e for e in self._pool if e != primary] or [primary]
            return choices[:EDGE_TRY_LIMIT]

    def mark_edge_ok(self, edge: str) -> None:
        with self._lock:
            self._bad_edges.pop(edge, None)
            if edge and edge != self._edge:
                self._edge = edge
                try:
                    (LANE_DIR / "last_edge.txt").write_text(edge + "\n", encoding="utf-8")
                except Exception:
                    pass
        _clear_fallback()

    def mark_edge_failed(self, edge: str) -> None:
        with self._lock:
            self._bad_edges[edge] = time.monotonic()
            if edge == self._edge:
                self._edge = self._pick_edge_locked(exclude=edge)
                try:
                    (LANE_DIR / "last_edge.txt").write_text(self._edge + "\n", encoding="utf-8")
                except Exception:
                    pass

    def current_edge(self) -> str:
        with self._lock:
            return self._edge

    def note_stream_reset(self, edge: str) -> str:
        """Move away from an edge that keeps cutting live response streams.

        A single reset can be the provider closing a finished stream, so the
        edge is only retired after a second reset inside five minutes.
        """
        if not edge:
            return ""
        now = time.monotonic()
        with self._lock:
            stamps = [
                t for t in self._stream_fails.get(edge, []) if now - t < 300.0
            ]
            stamps.append(now)
            self._stream_fails[edge] = stamps
            if len(stamps) < 2 or edge != self._edge:
                return ""
            replacement = self._pick_edge_locked(exclude=edge)
            if not replacement or replacement == edge:
                return ""
            self._edge = replacement
            self._bad_edges[edge] = now
            try:
                (LANE_DIR / "last_edge.txt").write_text(
                    replacement + "\n", encoding="utf-8"
                )
            except Exception:
                pass
            return replacement

    def invalidate(self) -> None:
        """Drop the cached tunnel address after WARP reconnects."""
        with self._lock:
            self._ts = 0.0
            self._v6 = None

    def get(self, wait_if_rotating: bool = True) -> tuple[str | None, str]:
        deadline = time.monotonic() + (18.0 if wait_if_rotating else 0.0)
        while True:
            now = time.monotonic()
            with self._lock:
                if now - self._ts < self._ttl and self._v6:
                    return self._v6, self._edge
            v6 = get_warp_local_v6()
            with self._lock:
                self._ts = time.monotonic()
                self._v6 = v6
                if v6:
                    prefix = normalize_v6_64(v6)
                    if prefix and self._last_prefix and prefix != self._last_prefix:
                        if not os.environ.get("OUC_PIN_EDGE"):
                            fresh_pool = fetch_opencode_aaaa_pool() or self._pool
                            self._pool = fresh_pool
                            self._edge = random.choice(fresh_pool)
                            try:
                                (LANE_DIR / "last_edge.txt").write_text(
                                    self._edge + "\n", encoding="utf-8"
                                )
                            except Exception:
                                pass
                    if prefix:
                        self._last_prefix = prefix
                self._apply_edge_controls()
                edge = self._edge
            if v6:
                return v6, edge
            if not wait_if_rotating or not is_keeper_paused() or time.monotonic() >= deadline:
                return None, edge
            time.sleep(0.75)


class _ThreadedTCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    # On Windows SO_REUSEADDR lets a second process bind the same port and silently
    # steal connections, so use an exclusive bind there instead.
    allow_reuse_address = sys.platform != "win32"
    daemon_threads = True

    def server_bind(self) -> None:
        if sys.platform == "win32" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            try:
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            except OSError:
                pass
        super().server_bind()


_last_err_log: dict[str, float] = {}


class NoRealIpError(ConnectionRefusedError):
    """The only way out for OpenCode would be the user's own IP. Never fall back to a direct connection."""


NO_REAL_IP_REASON = (
    "Kore: WARP indisponivel no momento — conecte o Cloudflare WARP ou mude para Tor em Configuracoes > Kore"
)


def _is_strict() -> bool:
    return os.environ.get("OUC_STRICT_PROXY") == "1" or (LANE_DIR / "strict_proxy.flag").is_file()


def _friendly_reason(host: str, exc: BaseException, strict: bool) -> str:
    """Short, human-readable 503 reason shown by OpenCode (raw details go to the keeper log)."""
    now = time.monotonic()
    if now - _last_err_log.get(host, 0.0) > 30.0:
        _last_err_log[host] = now
        try:
            append_log(KEEPER_LOG_FILE, f"proxy: could not reach {host}: {type(exc).__name__}: {exc}")
        except Exception:
            pass
    if strict:
        return "Kore: WARP indisponivel com modo estrito ativo — reconecte o WARP ou mude para Tor"
    return f"Kore: nao foi possivel conectar a {host} — verifique sua internet ou o modo de saida"


def _relay(
    a: socket.socket,
    b: socket.socket,
    host: str = "",
    warp_state: _WarpState | None = None,
    edge: str = "",
    watch_epoch: bool = False,
) -> None:
    """Bidirectionally forward bytes between two sockets with TCP keepalive and resilient streaming."""
    start_epoch = _EPOCH["v"]
    sockets = [a, b]
    closed = set()
    seen_data = set()
    for s in (a, b):
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            if hasattr(socket, "TCP_NODELAY"):
                s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            # Windows TCP keepalive parameters: idle 15s, interval 5s
            if hasattr(socket, "SIO_KEEPALIVE_VALS"):
                s.ioctl(socket.SIO_KEEPALIVE_VALS, (1, 15000, 5000))
            # Linux TCP keepalive parameters: idle 15s, interval 5s, 5 probes
            if hasattr(socket, "TCP_KEEPIDLE"):
                s.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE, 15)
            if hasattr(socket, "TCP_KEEPINTVL"):
                s.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, 5)
            if hasattr(socket, "TCP_KEEPCNT"):
                s.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT, 5)
        except Exception:
            pass

    last_active = time.monotonic()
    try:
        while sockets:
            if watch_epoch and _EPOCH["v"] != start_epoch:
                break
            readable, _, exceptional = select.select(sockets, [], sockets, 5.0)
            if exceptional:
                break
            if not readable:
                # Generous 15-minute idle ceiling for long-thinking models.
                if time.monotonic() - last_active > 900.0:
                    break
                continue

            last_active = time.monotonic()
            for src in readable:
                dst = b if src is a else a
                try:
                    data = src.recv(65536)
                except (ConnectionResetError, ConnectionAbortedError) as exc:
                    # Many servers end a completed response with a reset instead
                    # of a clean FIN. A reset before the upstream sent anything
                    # is a route failure; one after data started is a cut stream.
                    if src is b and src in seen_data:
                        if not _client_gone(a, closed):
                            _note_stream_reset(
                                host,
                                f"{type(exc).__name__} after response",
                                warp_state,
                                edge,
                            )
                    elif not closed and src not in seen_data:
                        _record_reset(host, f"{type(exc).__name__} before response")
                    data = b""
                except OSError as exc:
                    # Windows reports a peer reset as plain OSError/WSAECONNRESET.
                    winerror = getattr(exc, "winerror", None)
                    if src is b and src in seen_data:
                        if not _client_gone(a, closed):
                            _note_stream_reset(
                                host,
                                f"winsock {winerror} after response"
                                if winerror
                                else f"{type(exc).__name__} after response",
                                warp_state,
                                edge,
                            )
                    elif not closed and src not in seen_data and winerror in (10053, 10054):
                        _record_reset(host, f"winsock {winerror} before response")
                    data = b""

                if data:
                    seen_data.add(src)
                    try:
                        dst.sendall(data)
                    except (OSError, ConnectionResetError) as exc:
                        # A failed write toward the client means the client went
                        # away; only a write toward the upstream host says
                        # anything about the route.
                        if not closed and dst is b:
                            if b in seen_data:
                                _note_stream_reset(
                                    host,
                                    f"send failed after response: {type(exc).__name__}",
                                    warp_state,
                                    edge,
                                )
                            else:
                                _record_reset(
                                    host,
                                    f"send to upstream failed: {type(exc).__name__}",
                                )
                        return
                else:
                    # EOF from src -> send TCP FIN to dst (half-close)
                    closed.add(src)
                    if src in sockets:
                        sockets.remove(src)
                    try:
                        dst.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass
                    if src is b:
                        # The upstream cannot send anything else on this tunnel.
                        # Drain the client briefly so Windows emits FIN, not RST.
                        _drain_client(a)
                        return
                    if len(closed) >= 2:
                        return
    except Exception:
        pass


def _open_pinned_v6(dest_ip: str, port: int, local_v6: str, timeout: float = 12.0) -> socket.socket:
    """Open an IPv6 TCP socket explicitly bound to the WARP tunnel IPv6 address."""
    sock = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.bind((local_v6, 0))
        sock.connect((dest_ip, port))
        sock.settimeout(None)
        return sock
    except Exception:
        sock.close()
        raise


def _open_warp_direct(
    clean_host: str,
    port: int,
    warp_state: _WarpState,
) -> socket.socket:
    from ouc_common import current_warp_scope
    scope = current_warp_scope()

    is_strict = os.environ.get("OUC_STRICT_PROXY") == "1" or (LANE_DIR / "strict_proxy.flag").is_file()
    is_opencode_host = (
        clean_host in PINNED_HOSTS
        or clean_host.endswith(".opencode.ai")
        or clean_host.endswith(".opencode.com")
    )

    # 1. Isolated (App-Only) mode: tunnel via local WARP SOCKS5 proxy (port 40000).
    # Wait if a rotation is currently in flight so requests don't hit 503 during a 3-6s reconnect.
    if scope == "isolated":
        from ouc_common import find_warp_cli
        from tor_manager import open_socks5_tunnel

        warp_installed = find_warp_cli() is not None
        if warp_installed:
            if is_opencode_host:
                # Hold briefly if WARP is mid-rotation instead of failing immediately.
                warp_state.get(wait_if_rotating=True)
            last_exc: Exception | None = None
            for attempt in range(3 if is_opencode_host else 1):
                try:
                    return open_socks5_tunnel(
                        clean_host,
                        port,
                        socks_host="127.0.0.1",
                        socks_port=40000,
                        timeout=10.0 if is_opencode_host else 4.0,
                    )
                except Exception as exc:
                    last_exc = exc
                    if attempt < 2:
                        time.sleep(1.0)
            # Port 40000 unavailable: fall through to TUN adapter, active Tor, or direct
            # (strict mode still fails closed below).
            now = time.monotonic()
            if now - _last_err_log.get("warp_40000_fallback", 0.0) > 60.0:
                _last_err_log["warp_40000_fallback"] = now
                try:
                    append_log(
                        KEEPER_LOG_FILE,
                        f"proxy: WARP SOCKS5 :40000 unavailable ({type(last_exc).__name__}); falling back",
                    )
                except Exception:
                    pass
        else:
            now = time.monotonic()
            if now - _last_err_log.get("warp_not_installed", 0.0) > 300.0:
                _last_err_log["warp_not_installed"] = now
                try:
                    append_log(
                        KEEPER_LOG_FILE,
                        "proxy: Cloudflare WARP not installed; using active Tor or direct egress",
                    )
                except Exception:
                    pass

    # 2. TUN mode or fallback: bind explicitly to the WARP adapter's IPv6
    if is_opencode_host:
        local_v6, pinned_edge = warp_state.get(wait_if_rotating=True)
        if local_v6:
            try:
                return _open_pinned_any(clean_host, port, warp_state)[0]
            except Exception:
                pass

        # Try local WARP SOCKS5 if TUN socket bind failed
        try:
            from tor_manager import open_socks5_tunnel
            return open_socks5_tunnel(clean_host, port, socks_host="127.0.0.1", socks_port=40000, timeout=2.0)
        except Exception:
            pass

    local_v6, _ = warp_state.get(wait_if_rotating=False)
    if local_v6:
        try:
            infos = socket.getaddrinfo(clean_host, port, socket.AF_INET6, socket.SOCK_STREAM)
            if infos:
                return _open_pinned_v6(infos[0][4][0], port, local_v6)
        except Exception:
            pass

    # 3. Resilient failover: If WARP is down or not installed, try active Tor before direct
    try:
        from tor_manager import get_active_tor_target, open_socks5_tunnel
        tor_target = get_active_tor_target()
        if tor_target:
            return open_socks5_tunnel(clean_host, port, socks_host=tor_target[0], socks_port=tor_target[1], timeout=6.0)
    except Exception:
        pass

    # 4. Strict fail-closed privacy mode: only refuse direct egress when explicitly enabled by user.
    # Otherwise never brick the app with 503 loops when WARP isn't installed or isn't running yet.
    if is_strict:
        if is_opencode_host:
            raise NoRealIpError("WARP unavailable and strict fail-closed mode is enabled")
        raise ConnectionRefusedError("Cloudflare WARP tunnel unavailable (fail-closed strict mode)")

    # 6. Direct path. For OpenCode this only runs while WARP's adapter is up (Full TUN: still through WARP).
    if is_opencode_host:
        try:
            _, pinned_edge = warp_state.get(wait_if_rotating=False)
            if pinned_edge and ":" in pinned_edge:
                sock = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
                sock.settimeout(3.0)
                sock.connect((pinned_edge, port))
                sock.settimeout(None)
                return sock
        except Exception:
            pass

    # Direct standard dual-stack connection (IPv4/IPv6)
    sock = socket.create_connection((clean_host, port), timeout=8.0)
    sock.settimeout(None)
    return sock


def _open_upstream(
    host: str,
    port: int,
    warp_state: _WarpState,
) -> socket.socket:
    """Connect upstream: supports WARP IPv6, Tor, and Custom SOCKS5/HTTP with resilient fallback."""
    clean_host = host.strip("[]").lower()
    if clean_host in ("127.0.0.1", "localhost", "::1"):
        sock = socket.create_connection((clean_host, port), timeout=10.0)
        sock.settimeout(None)
        return sock

    try:
        import warp_aether
        if warp_aether.ready_for_egress():
            return warp_aether.open_tunnel(clean_host, port)
    except Exception as exc:
        _record_event("repair", f"aether warp tunnel: {exc}", host=clean_host)
        raise

    try:
        import warp_embedded
        if warp_embedded.ready_for_egress():
            return warp_embedded.open_tunnel(clean_host, port)
    except Exception as exc:
        _record_event("repair", f"embedded warp tunnel: {exc}", host=clean_host)
        raise

    from proxy_chain import is_relay_mode, open_multi_egress_upstream
    if is_relay_mode():
        return open_multi_egress_upstream(host, port, None)

    try:
        from proxy_chain import get_egress_config
        vpn_cfg = get_egress_config()
    except Exception:
        vpn_cfg = {}
    if vpn_cfg.get("mode") == "vpn":
        # A VPN app the user has (Norton, Proton VPN, ...). Outside the try below on purpose: its
        # "except Exception: pass" would turn the refusal into a WARP connection.
        try:
            from proxy_chain import open_multi_egress_upstream
            return open_multi_egress_upstream(host, port, None)
        except Exception as exc:
            if (clean_host in PINNED_HOSTS or clean_host.endswith(".opencode.ai")
                    or clean_host.endswith(".opencode.com")):
                # The VPN is off or changing server: don't send OpenCode out with the user's own IP
                # (that IP is the one that hit the limit). It works again as soon as the VPN is back.
                raise NoRealIpError(f"VPN '{vpn_cfg.get('vpn_id')}' isn't connected ({exc}); "
                                    "not sending OpenCode out with your own IP")
            sock = socket.create_connection((clean_host, port), timeout=8.0)
            sock.settimeout(None)
            return sock

    try:
        from proxy_chain import get_egress_config, open_multi_egress_upstream
        cfg = get_egress_config()
        if cfg.get("mode") in ("tor", "custom"):
            try:
                return open_multi_egress_upstream(
                    host,
                    port,
                    lambda h, p: _open_warp_direct(h, p, warp_state),
                )
            except NoRealIpError:
                raise
            except Exception as exc:
                is_strict = os.environ.get("OUC_STRICT_PROXY") == "1" or (LANE_DIR / "strict_proxy.flag").is_file()
                if is_strict:
                    raise ConnectionRefusedError(f"Multi-egress ({cfg.get('mode')}) upstream error: {exc}")
                # Fall back to resilient direct path if upstream proxy dropped
                return _open_warp_direct(clean_host, port, warp_state)
    except Exception:
        pass

    return _open_warp_direct(clean_host, port, warp_state)


def _selected_relay() -> bool:
    from proxy_chain import is_relay_mode
    return is_relay_mode()


def _tracked_relay(client, upstream, host: str, state: _WarpState) -> None:
    _enter_tunnel()
    try:
        edge = state.current_edge() if hasattr(state, "current_edge") else ""
        _relay(client, upstream, host=host, warp_state=state, edge=edge, watch_epoch=_is_opencode(host))
    finally:
        _leave_tunnel()


def _make_handler(warp_state: _WarpState):
    class ProxyHandler(socketserver.StreamRequestHandler):
        rbufsize = 0
        wbufsize = 0
        disable_nagle_algorithm = True
        def handle(self) -> None:
            try:
                raw_line = self.rfile.readline(65536)
            except OSError:
                return
            if not raw_line:
                return
            parts = raw_line.decode("latin-1").strip().split()
            if len(parts) < 3:
                return
            method, target, proto = parts[0].upper(), parts[1], parts[2]

            headers: list[bytes] = []
            content_len = 0
            while True:
                line = self.rfile.readline(65536)
                if not line or line in (b"\r\n", b"\n"):
                    break
                low = line.decode("latin-1").lower()
                if low.startswith("proxy-connection:"):
                    continue
                if low.startswith("content-length:"):
                    try:
                        content_len = int(low.split(":", 1)[1].strip())
                    except ValueError:
                        pass
                headers.append(line)

            if method == "CONNECT":
                host, _, port_s = target.rpartition(":")
                if not host:
                    host, port = target, 443
                else:
                    try:
                        port = int(port_s)
                    except ValueError:
                        self._send_err(400, "Bad Request")
                        return
                try:
                    upstream = _open_upstream(host, port, warp_state)
                except Exception as exc:
                    if isinstance(exc, NoRealIpError):
                        _friendly_reason(host, exc, strict=True)  # logs it
                        self._send_err(503, NO_REAL_IP_REASON)
                        return
                    if _is_opencode(host):
                        # Never retry OpenCode on a plain direct socket: that's the user's own IP.
                        _friendly_reason(host, exc, strict=True)  # logs it
                        self._send_err(503, NO_REAL_IP_REASON)
                        return
                    if _is_strict() or _selected_relay():
                        self._send_err(503, _friendly_reason(host, exc, strict=True))
                        return
                    # Seamless direct fallback (not OpenCode) so other requests don't get 502/503 errors
                    try:
                        upstream = socket.create_connection((host, port), timeout=8.0)
                        upstream.settimeout(None)
                    except Exception as exc2:
                        self._send_err(503, _friendly_reason(host, exc2, strict=False))
                        return

                try:
                    self.wfile.write(f"{proto} 200 Connection Established\r\n\r\n".encode("ascii"))
                    self.wfile.flush()
                    _tracked_relay(self.connection, upstream, host, warp_state)
                finally:
                    upstream.close()
                return

            parsed = urllib.parse.urlsplit(target)
            host = parsed.hostname or ""
            if not host:
                self._send_err(400, "Bad Request")
                return
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
            path = parsed.path or "/"
            if parsed.query:
                path = f"{path}?{parsed.query}"

            try:
                upstream = _open_upstream(host, port, warp_state)
            except Exception as exc:
                if isinstance(exc, NoRealIpError):
                    _friendly_reason(host, exc, strict=True)  # logs it
                    self._send_err(503, NO_REAL_IP_REASON)
                    return
                if _is_opencode(host):
                    # Never retry OpenCode on a plain direct socket: that's the user's own IP.
                    _friendly_reason(host, exc, strict=True)  # logs it
                    self._send_err(503, NO_REAL_IP_REASON)
                    return
                if _is_strict() or _selected_relay():
                    self._send_err(503, _friendly_reason(host, exc, strict=True))
                    return
                # Seamless direct fallback (not OpenCode) so other requests don't get 502/503 errors
                try:
                    upstream = socket.create_connection((host, port), timeout=8.0)
                    upstream.settimeout(None)
                except Exception as exc2:
                    self._send_err(503, _friendly_reason(host, exc2, strict=False))
                    return

            try:
                req_head = f"{method} {path} {proto}\r\n".encode("latin-1")
                upstream.sendall(req_head)
                for h in headers:
                    upstream.sendall(h)
                upstream.sendall(b"\r\n")
                if content_len > 0:
                    body = _read_exact(self.rfile, content_len)
                    if body:
                        upstream.sendall(body)
                _tracked_relay(self.connection, upstream, host, warp_state)
            finally:
                upstream.close()

        def _send_err(self, code: int, reason: str) -> None:
            try:
                reason = " ".join(str(reason).split())[:220]
                msg = f"HTTP/1.1 {code} {reason}\r\nConnection: close\r\nContent-Length: 0\r\n\r\n"
                self.wfile.write(msg.encode("ascii", errors="replace"))
                self.wfile.flush()
            except OSError:
                pass

    return ProxyHandler


def _active_warp_scope() -> str:
    """Return the configured WARP scope, defaulting to the platform's safe mode."""
    default_scope = "tun" if sys.platform == "win32" else "isolated"
    try:
        from proxy_chain import get_egress_config

        return str(get_egress_config().get("warp_scope", default_scope))
    except Exception:
        return default_scope


def start_proxy_server(port: int = 0) -> tuple[_ThreadedTCPServer, int, str]:
    """Start the local CONNECT proxy in a background thread and return (server, port, edge)."""
    pinned_edge = os.environ.get("OUC_PIN_EDGE", "").strip()
    pool = [] if _active_warp_scope() == "isolated" and not pinned_edge else fetch_opencode_aaaa_pool()
    chosen_edge = pinned_edge or (random.choice(pool) if pool else "")
    try:
        ensure_dirs()
        (LANE_DIR / "last_edge.txt").write_text(chosen_edge + "\n", encoding="utf-8")
    except Exception:
        pass

    warp_state = _WarpState(pool=pool, initial_edge=chosen_edge, ttl=1.5)
    handler = _make_handler(warp_state)
    srv = _ThreadedTCPServer(("127.0.0.1", port), handler)
    actual_port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()

    _publish_tunnel_count()
    _record_event("start", f"listening on 127.0.0.1:{actual_port}")
    _EPOCH["v"] = _file_epoch()  # an old bump must not close the first tunnels

    def _watch_controls() -> None:
        while True:
            time.sleep(1.0)
            try:
                warp_state.poll_controls()
                _publish_tunnel_count()
            except Exception:
                pass
            epoch = _file_epoch()
            if epoch and epoch != _EPOCH["v"]:
                _EPOCH["v"] = epoch

    threading.Thread(target=_watch_controls, daemon=True).start()
    return srv, actual_port, chosen_edge


if __name__ == "__main__":
    bind_port = int(sys.argv[1]) if len(sys.argv) > 1 else 0
    server, listening_port, edge = start_proxy_server(bind_port)
    print(f"zen-proxy listening on 127.0.0.1:{listening_port} (edge={edge})", flush=True)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        server.shutdown()
        server.server_close()
