"""Rootless network sandbox for the Kore lane (bubblewrap + UNIX relay).

The OpenCode CLI runs inside a private network namespace created by
``bwrap`` (an unprivileged user-namespace tool: no root, no setuid, no
iptables). Inside the namespace only loopback exists, so a program that
ignores the proxy env has nowhere to go: the kernel returns
``ENETUNREACH``. The local Kore proxy on the host is exposed through a
UNIX socket, bridged by this module to the proxy's TCP port.

    opencode (netns)                     host
    HTTP_PROXY=127.0.0.1:41987
          │                                 │
    relay (kore_sandbox --sandbox-child) ── UNIX socket ── ProxyBridge
                                                          │
                                               127.0.0.1:<proxy_port>

The sandbox isolates the network only. The filesystem is shared with the
host (``--bind / /``) so the app keeps working with ``$HOME``, the nix
store, GPU/audio sockets and the user's configuration.
"""

from __future__ import annotations

import errno
import os
from pathlib import Path
import shutil
import signal
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time

from ouc_common import LANE_DIR

# Port used *inside* the network namespace. It is independent from the host
# port: the namespace has its own loopback, so 41987 can be reused there.
DEFAULT_SANDBOX_PORT = int(os.environ.get("KORE_SANDBOX_PORT") or 41987)
DEFAULT_DNS_MODE = os.environ.get("KORE_SANDBOX_DNS", "host").strip().lower()
_SANDBOX_PROBE: tuple[bool, str] | None = None
_PROBE_LOCK = threading.Lock()


def find_bwrap() -> str | None:
    """Locate bubblewrap, honouring the flake-provided override."""
    override = os.environ.get("KORE_BWRAP", "").strip()
    if override and Path(override).is_file():
        return override
    return shutil.which("bwrap")


def _userns_enabled() -> tuple[bool, str]:
    """Check the kernel switches that unprivileged user namespaces need."""
    clone = Path("/proc/sys/kernel/unprivileged_userns_clone")
    try:
        if clone.is_file() and clone.read_text(encoding="utf-8").strip() == "0":
            return False, "kernel.unprivileged_userns_clone=0"
    except OSError:
        pass
    maximum = Path("/proc/sys/user/max_user_namespaces")
    try:
        if maximum.is_file() and int(maximum.read_text(encoding="utf-8").strip() or "0") <= 0:
            return False, "user.max_user_namespaces=0"
    except (OSError, ValueError):
        pass
    return True, ""


def _probe_bwrap(exe: str) -> tuple[bool, str]:
    """Actually ask bwrap to create the namespaces; this catches hardened kernels."""
    cmd = [
        exe,
        "--unshare-net",
        "--unshare-pid",
        "--dev-bind",
        "/dev",
        "/dev",
        "--proc",
        "/proc",
        "--bind",
        "/",
        "/",
        "--",
        "true",
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=12.0)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)
    if res.returncode == 0:
        return True, ""
    detail = ((res.stderr or "") + (res.stdout or "")).strip()
    return False, detail or f"bwrap exited with {res.returncode}"


def sandbox_supported(force: bool = False) -> tuple[bool, str]:
    """Return ``(ok, detail)`` for a rootless network sandbox on this machine.

    Cached because the probe costs a bwrap start; ``force=True`` re-probes
    after a package/profile update.
    """
    global _SANDBOX_PROBE
    with _PROBE_LOCK:
        if _SANDBOX_PROBE is not None and not force:
            return _SANDBOX_PROBE
        exe = find_bwrap()
        if not exe:
            _SANDBOX_PROBE = (False, "bubblewrap (bwrap) não encontrado no PATH")
            return _SANDBOX_PROBE
        enabled, why = _userns_enabled()
        if not enabled:
            _SANDBOX_PROBE = (False, f"user namespaces desabilitados ({why})")
            return _SANDBOX_PROBE
        ok, detail = _probe_bwrap(exe)
        if not ok:
            _SANDBOX_PROBE = (False, f"bwrap não conseguiu criar o sandbox: {detail}")
        else:
            _SANDBOX_PROBE = (True, f"bubblewrap pronto ({exe})")
        return _SANDBOX_PROBE


def sandbox_active() -> bool:
    """True when the current process is already running inside the Kore sandbox."""
    return os.environ.get("KORE_SANDBOX_ACTIVE") == "1"


def _relay_bidirectional(a: socket.socket, b: socket.socket) -> None:
    """Pump bytes both ways until both directions are done."""

    def _pump(src: socket.socket, dst: socket.socket) -> None:
        try:
            while True:
                chunk = src.recv(65536)
                if not chunk:
                    try:
                        dst.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass
                    return
                dst.sendall(chunk)
        except OSError:
            try:
                dst.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    back = threading.Thread(target=_pump, args=(b, a), daemon=True)
    back.start()
    _pump(a, b)
    back.join(timeout=2.0)


class _UnixToTCPHandler(socketserver.BaseRequestHandler):
    """Turn one accepted UNIX-socket connection into a TCP connection upstream."""

    upstream_host = "127.0.0.1"
    upstream_port = 0
    timeout = 15.0

    def handle(self) -> None:
        try:
            upstream = socket.create_connection(
                (self.upstream_host, self.upstream_port), timeout=self.timeout
            )
        except OSError:
            return
        upstream.settimeout(None)
        try:
            _relay_bidirectional(self.request, upstream)
        finally:
            try:
                upstream.close()
            except OSError:
                pass


class _ThreadingUnixServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    allow_reuse_address = True


class ProxyBridge:
    """Host side: UNIX socket -> local TCP proxy."""

    def __init__(
        self,
        proxy_host: str,
        proxy_port: int,
        socket_path: str | Path | None = None,
    ) -> None:
        self.proxy_host = proxy_host
        self.proxy_port = int(proxy_port)
        self._explicit_path = Path(socket_path) if socket_path else None
        self._server: _ThreadingUnixServer | None = None
        self._thread: threading.Thread | None = None
        self.path: Path | None = None
        self._temp_dir: str | None = None

    def start(self) -> Path:
        if self._explicit_path is not None:
            path = self._explicit_path
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        else:
            # Keep the socket path short: AF_UNIX paths are limited to ~108 bytes.
            base = LANE_DIR / "sandbox"
            base.mkdir(parents=True, exist_ok=True, mode=0o700)
            try:
                os.chmod(base, 0o700)
            except OSError:
                pass
            self._temp_dir = None
            path = base / f"bridge-{os.getpid()}-{int(time.time() * 1000)}.sock"
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass

        handler = type(
            "KoreUnixHandler",
            (_UnixToTCPHandler,),
            {"upstream_host": self.proxy_host, "upstream_port": self.proxy_port},
        )
        server = _ThreadingUnixServer(str(path), handler)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        self._server = server
        self.path = path
        self._thread = threading.Thread(
            target=server.serve_forever,
            name="kore-sandbox-bridge",
            daemon=True,
        )
        self._thread.start()
        return path

    def stop(self) -> None:
        if self._server is not None:
            try:
                self._server.shutdown()
                self._server.server_close()
            except Exception:
                pass
            self._server = None
        if self.path is not None:
            try:
                self.path.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                pass
            self.path = None

    def __enter__(self) -> "ProxyBridge":
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()


def build_bwrap_command(
    target: list[str],
    socket_path: str | Path,
    *,
    listen_port: int = DEFAULT_SANDBOX_PORT,
    listen_host: str = "127.0.0.1",
    dns_mode: str | None = None,
    bwrap: str | None = None,
    python: str | None = None,
) -> list[str]:
    """Build the full bwrap command line that runs *target* sandboxed.

    ``listen_port`` is the port the target sees inside the namespace (the
    relay). It is unrelated to the host proxy port: the bridge connects the
    relay's UNIX socket to the real proxy on the host.
    """
    exe = bwrap or find_bwrap()
    if not exe:
        raise FileNotFoundError("bubblewrap (bwrap) não encontrado")
    py = python or sys.executable
    entry = [py, "--sandbox"] if getattr(sys, "frozen", False) else [py, str(Path(__file__).resolve())]
    mode = (dns_mode or DEFAULT_DNS_MODE or "host").lower()
    proxy_url = f"http://{listen_host}:{int(listen_port)}"
    cmd = [
        exe,
        "--unshare-net",
        "--unshare-pid",
        "--die-with-parent",
        "--dev-bind",
        "/dev",
        "/dev",
        "--proc",
        "/proc",
        "--bind",
        "/",
        "/",
    ]
    if mode == "blocked":
        # Hide the host resolver varlink socket and make /etc/resolv.conf empty:
        # DNS names are then resolved by the upstream proxy, never by the host.
        cmd += ["--ro-bind-try", "/dev/null", "/etc/resolv.conf"]
        if Path("/run/systemd/resolve").is_dir():
            cmd += ["--tmpfs", "/run/systemd/resolve"]
    cmd += [
        "--setenv",
        "KORE_SANDBOX_ACTIVE",
        "1",
        "--setenv",
        "KORE_SANDBOX_DNS",
        mode,
        "--setenv",
        "HTTP_PROXY",
        proxy_url,
        "--setenv",
        "HTTPS_PROXY",
        proxy_url,
        "--setenv",
        "http_proxy",
        proxy_url,
        "--setenv",
        "https_proxy",
        proxy_url,
        "--setenv",
        "NO_PROXY",
        "127.0.0.1,localhost,::1",
        "--setenv",
        "no_proxy",
        "127.0.0.1,localhost,::1",
        "--",
        *entry,
        "--sandbox-child",
        "--socket",
        str(socket_path),
        "--listen",
        f"{listen_host}:{int(listen_port)}",
        "--",
        *target,
    ]
    return cmd


def _accept_loop(server: socket.socket, socket_path: str) -> None:
    while True:
        try:
            client, _ = server.accept()
        except OSError:
            return
        threading.Thread(
            target=_serve_client,
            args=(client, socket_path),
            daemon=True,
        ).start()


def _serve_client(client: socket.socket, socket_path: str) -> None:
    try:
        upstream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        upstream.settimeout(15.0)
        upstream.connect(socket_path)
        upstream.settimeout(None)
    except OSError:
        try:
            client.close()
        except OSError:
            pass
        return
    try:
        _relay_bidirectional(client, upstream)
    finally:
        for sock in (client, upstream):
            try:
                sock.close()
            except OSError:
                pass


def _sandbox_child(socket_path: str, listen: str, argv: list[str]) -> int:
    """Inside the network namespace: expose the relay on loopback and run the target."""
    host, _, port_s = listen.partition(":")
    try:
        port = int(port_s or DEFAULT_SANDBOX_PORT)
    except ValueError:
        port = DEFAULT_SANDBOX_PORT
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind((host or "127.0.0.1", port))
    server.listen(64)
    threading.Thread(
        target=_accept_loop,
        args=(server, socket_path),
        name="kore-sandbox-relay",
        daemon=True,
    ).start()

    proc: subprocess.Popen | None = None

    def _forward(signum: int, _frame: object) -> None:
        if proc is not None and proc.poll() is None:
            try:
                proc.send_signal(signum)
            except OSError:
                pass

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        try:
            signal.signal(sig, _forward)
        except (OSError, ValueError):
            pass

    try:
        proc = subprocess.Popen(argv, close_fds=True)
        return proc.wait()
    except FileNotFoundError:
        print(f"kore-sandbox: comando não encontrado: {argv[0]}", file=sys.stderr)
        return 127
    except OSError as exc:
        print(f"kore-sandbox: falha ao executar {argv[0]}: {exc}", file=sys.stderr)
        return 126
    finally:
        try:
            server.close()
        except OSError:
            pass


def _supervise(socket_path: str, proxy_port: int, argv: list[str]) -> int:
    """Host side detached supervisor: bridge + bwrap child."""
    bridge = ProxyBridge("127.0.0.1", proxy_port, socket_path=socket_path)
    bridge.start()
    try:
        cmd = build_bwrap_command(argv, socket_path)
        return subprocess.run(cmd).returncode
    finally:
        bridge.stop()


def launch_sandboxed(
    argv: list[str],
    *,
    proxy_port: int,
    env: dict[str, str] | None = None,
    detached: bool = False,
    dns_mode: str | None = None,
    socket_path: str | Path | None = None,
) -> int:
    """Run *argv* inside the rootless sandbox.

    Foreground: the bridge lives in this process while the child runs (used by
    the CLI lane). Detached: a small supervisor process keeps the bridge alive
    (used by the desktop launch).
    """
    if not argv:
        raise ValueError("argv vazio")
    if detached:
        base = Path(socket_path) if socket_path else (LANE_DIR / "sandbox" / f"desktop-{os.getpid()}.sock")
        base.parent.mkdir(parents=True, exist_ok=True)
        cmd = [
            *([sys.executable, "--sandbox"] if getattr(sys, "frozen", False)
              else [sys.executable, str(Path(__file__).resolve())]),
            "--supervise",
            "--socket",
            str(base),
            "--proxy-port",
            str(int(proxy_port)),
            "--",
            *argv,
        ]
        proc = subprocess.Popen(
            cmd,
            env=env or os.environ.copy(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
        return proc.pid

    bridge = ProxyBridge("127.0.0.1", proxy_port, socket_path=socket_path)
    path = bridge.start()
    try:
        cmd = build_bwrap_command(argv, path, dns_mode=dns_mode)
        return subprocess.run(cmd, env=env or os.environ.copy()).returncode
    finally:
        bridge.stop()


def _split_argv(args: list[str]) -> list[str]:
    try:
        return args[args.index("--") + 1:]
    except ValueError:
        return []


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print(
            "Usage: kore_sandbox.py --sandbox-child --socket PATH --listen HOST:PORT -- CMD...\n"
            "       kore_sandbox.py --supervise --socket PATH --proxy-port PORT -- CMD...",
            file=sys.stderr,
        )
        return 2
    mode = args[0]
    target = _split_argv(args)

    def _opt(name: str, default: str = "") -> str:
        try:
            return args[args.index(name) + 1]
        except (ValueError, IndexError):
            return default

    if mode == "--sandbox-child":
        if not target:
            print("kore-sandbox: nenhum comando alvo", file=sys.stderr)
            return 2
        return _sandbox_child(_opt("--socket"), _opt("--listen"), target)

    if mode == "--supervise":
        if not target:
            print("kore-sandbox: nenhum comando alvo", file=sys.stderr)
            return 2
        try:
            port = int(_opt("--proxy-port", str(DEFAULT_SANDBOX_PORT)))
        except ValueError:
            port = DEFAULT_SANDBOX_PORT
        return _supervise(_opt("--socket"), port, target)

    print(f"kore-sandbox: modo desconhecido: {mode}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
