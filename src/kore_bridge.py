"""Local Bun upstream bridge manager and plain-HTTP stdlib client.

The opencode.ai free gateway fingerprints TLS and rejects curl_cffi profiles
with a synthetic 429 even when payload and stream are valid. This module manages
the local Bun bridge (``kore_shim/upstream-bridge.ts`` or compiled
``kore-bridge`` binary) that terminates upstream TLS with Bun's native fetch(),
and speaks plain local HTTP via Python stdlib ``http.client`` (no CONNECT
between gateway and bridge; egress proxy is passed in the
``x-openlumora-upstream-proxy`` header).
"""
from __future__ import annotations

import http.client
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Iterator

import kore_common
import opennexus_impersonate

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = int(os.environ.get("KORE_BRIDGE_PORT") or 41996)

_LOCK = threading.RLock()
_PROC: subprocess.Popen[bytes] | None = None
_HOST = DEFAULT_HOST
_PORT = DEFAULT_PORT
_STARTED_AT = 0.0
_LAST_ERROR = ""
_COMMAND_DESC = ""
_HEALTH_CACHE_TS = 0.0
_HEALTH_CACHE_VAL = False
_HEALTH_CACHE_TTL = 3.0


def _repo_root() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parents[1]


def _bridge_binary_name() -> str:
    return "kore-bridge.exe" if os.name == "nt" else "kore-bridge"


def locate_bridge_command() -> tuple[list[str], str]:
    """Locate compiled kore-bridge binary or ``bun run kore_shim/upstream-bridge.ts``."""
    env_bin = os.environ.get("KORE_BRIDGE_BIN", "").strip()
    if env_bin and Path(env_bin).is_file():
        return [env_bin], f"env:{env_bin}"

    root = _repo_root()
    bin_name = _bridge_binary_name()
    candidates = [
        root / "assets" / bin_name,
        root / "dist" / bin_name,
        root / "bin" / bin_name,
        Path(sys.executable).resolve().parent / bin_name,
        Path(sys.executable).resolve().parent / "assets" / bin_name,
    ]
    for cand in candidates:
        if cand.is_file():
            return [str(cand)], f"binary:{cand.name}"

    script = root / "kore_shim" / "upstream-bridge.ts"
    if not script.is_file():
        alt = Path(__file__).resolve().parents[1] / "kore_shim" / "upstream-bridge.ts"
        if alt.is_file():
            script = alt
    if script.is_file():
        bun = shutil.which("bun")
        if not bun and os.name == "nt":
            for extra in (
                Path.home() / ".bun" / "bin" / "bun.exe",
                Path(os.environ.get("APPDATA", "")) / "npm" / "bun.cmd",
                Path(os.environ.get("LOCALAPPDATA", "")) / "bun" / "bun.exe",
            ):
                if extra.is_file():
                    bun = str(extra)
                    break
        if bun:
            return [bun, "run", str(script)], f"bun:{script.name}"

    return [], "bridge_not_found"


def bridge_port() -> int:
    with _LOCK:
        return _PORT


def health_ok(timeout: float = 0.5, port: int | None = None, host: str | None = None) -> bool:
    """Return True when the local Bun bridge responds 200 OK on /health."""
    p = port if port is not None else bridge_port()
    h = host or _HOST
    conn = None
    try:
        conn = http.client.HTTPConnection(h, p, timeout=timeout)
        conn.request("GET", "/health")
        resp = conn.getresponse()
        raw = resp.read()
        if resp.status != 200:
            return False
        data = json.loads(raw.decode("utf-8", "replace"))
        return bool(isinstance(data, dict) and data.get("ok") and data.get("engine") == "bun-bridge")
    except Exception:  # noqa: BLE001
        return False
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass


def is_running(timeout: float = 0.35) -> bool:
    """Return True when the bridge process is alive (or an external bridge is healthy on the port)."""
    global _HEALTH_CACHE_TS, _HEALTH_CACHE_VAL
    now = time.monotonic()
    with _LOCK:
        proc = _PROC
        port = _PORT
        host = _HOST
        if proc is not None and proc.poll() is None:
            if (now - _HEALTH_CACHE_TS) < _HEALTH_CACHE_TTL and _HEALTH_CACHE_VAL:
                return True
        elif (now - _HEALTH_CACHE_TS) < _HEALTH_CACHE_TTL:
            return _HEALTH_CACHE_VAL
    alive = health_ok(timeout=timeout, port=port, host=host)
    with _LOCK:
        _HEALTH_CACHE_TS = time.monotonic()
        _HEALTH_CACHE_VAL = alive
    return alive


def start(
    port: int | None = None,
    host: str = DEFAULT_HOST,
    *,
    wait_seconds: float = 4.0,
) -> dict[str, Any]:
    """Ensure the Bun upstream bridge is running on ``host:port``."""
    global _PROC, _HOST, _PORT, _STARTED_AT, _LAST_ERROR, _COMMAND_DESC

    target_port = int(port if port is not None else (os.environ.get("KORE_BRIDGE_PORT") or DEFAULT_PORT))
    with _LOCK:
        _HOST = host
        _PORT = target_port
        if health_ok(timeout=0.4, port=target_port, host=host):
            _LAST_ERROR = ""
            return status()

        if _PROC is not None and _PROC.poll() is None:
            try:
                _PROC.terminate()
                _PROC.wait(timeout=2.0)
            except Exception:  # noqa: BLE001
                try:
                    _PROC.kill()
                except Exception:  # noqa: BLE001
                    pass
            _PROC = None

        cmd, desc = locate_bridge_command()
        if not cmd:
            _LAST_ERROR = "Ponte Bun indisponível (nem kore-bridge nem bun + upstream-bridge.ts encontrados)."
            _COMMAND_DESC = desc
            return {**status(), "ok": False, "error": _LAST_ERROR}

        full_cmd = [*cmd, "--host", host, "--port", str(target_port)]
        env = dict(os.environ)
        env["KORE_BRIDGE_HOST"] = host
        env["KORE_BRIDGE_PORT"] = str(target_port)
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            proc = subprocess.Popen(
                full_cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=env,
                creationflags=creationflags,
            )
            try:
                import win_job
                win_job.assign(proc)
            except Exception:  # noqa: BLE001
                pass
            _PROC = proc
            _STARTED_AT = time.time()
            _COMMAND_DESC = desc
            _LAST_ERROR = ""
        except Exception as exc:  # noqa: BLE001
            _LAST_ERROR = f"Falha ao iniciar ponte Bun: {exc}"
            _COMMAND_DESC = desc
            return {**status(), "ok": False, "error": _LAST_ERROR}

    deadline = time.monotonic() + max(0.5, float(wait_seconds))
    while time.monotonic() < deadline:
        if health_ok(timeout=0.35, port=target_port, host=host):
            with _LOCK:
                global _HEALTH_CACHE_TS, _HEALTH_CACHE_VAL
                _HEALTH_CACHE_TS = time.monotonic()
                _HEALTH_CACHE_VAL = True
            return status()
        with _LOCK:
            if _PROC is not None and _PROC.poll() is not None:
                _LAST_ERROR = f"Ponte Bun encerrou prematuramente (exit {_PROC.returncode})."
                _PROC = None
                return {**status(), "ok": False, "error": _LAST_ERROR}
        time.sleep(0.08)

    stop()
    with _LOCK:
        _LAST_ERROR = f"Ponte Bun não respondeu /health em {wait_seconds:.1f}s."
    return {**status(), "ok": False, "error": _LAST_ERROR}


def stop() -> dict[str, Any]:
    """Terminate the managed Bun bridge process cleanly."""
    global _PROC, _STARTED_AT, _HEALTH_CACHE_TS, _HEALTH_CACHE_VAL
    with _LOCK:
        proc = _PROC
        _PROC = None
        _STARTED_AT = 0.0
        _HEALTH_CACHE_TS = time.monotonic()
        _HEALTH_CACHE_VAL = False
    if proc is not None:
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=2.5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=1.5)
        except Exception:  # noqa: BLE001
            pass
    return status()


def status() -> dict[str, Any]:
    """Return live status of the Bun upstream bridge."""
    with _LOCK:
        proc = _PROC
        host = _HOST
        port = _PORT
        started = _STARTED_AT
        err = _LAST_ERROR
        desc = _COMMAND_DESC
    pid = proc.pid if (proc is not None and proc.poll() is None) else None
    alive = health_ok(timeout=0.3, port=port, host=host)
    return {
        "ok": True,
        "running": alive,
        "managed": pid is not None,
        "pid": pid,
        "host": host,
        "port": port,
        "url": f"http://{host}:{port}",
        "command": desc,
        "uptime_seconds": round(time.time() - started, 1) if (alive and started) else 0.0,
        "error": err,
    }


def post(
    url: str,
    headers: dict[str, str],
    body: bytes,
    timeout: float = 45.0,
    proxy: str | None = None,
    *,
    stream: bool = False,
    port: int | None = None,
    host: str | None = None,
) -> opennexus_impersonate.TransportResponse:
    """Send an HTTP POST through the local Bun bridge using stdlib http.client (no CONNECT)."""
    target_host = host or _HOST
    target_port = port if port is not None else bridge_port()

    req_headers: dict[str, str] = {}
    for k, v in headers.items():
        if k.lower() not in ("host", "content-length", "connection"):
            req_headers[k] = v
    req_headers["x-kore-upstream-url"] = url
    req_headers["x-kore-upstream-timeout-ms"] = str(int(max(1.0, float(timeout)) * 1000))
    if proxy:
        req_headers["x-openlumora-upstream-proxy"] = proxy
        req_headers["x-kore-upstream-proxy"] = proxy
    req_headers["Content-Length"] = str(len(body))
    req_headers["Connection"] = "close"

    conn = http.client.HTTPConnection(target_host, target_port, timeout=float(timeout) + 5.0)
    try:
        conn.request("POST", "/proxy", body=body, headers=req_headers)
        resp = conn.getresponse()
    except Exception:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass
        raise

    hdrs = opennexus_impersonate._normalize_headers(resp.getheaders())
    if stream:
        def _gen() -> Iterator[bytes]:
            while True:
                chunk = resp.read(4096)
                if not chunk:
                    break
                yield chunk

        return opennexus_impersonate.TransportResponse(
            status=int(resp.status),
            headers=hdrs,
            _stream_iter=_gen(),
            _closer=conn.close,
            engine="bun-bridge",
        )

    try:
        data = resp.read()
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass
    return opennexus_impersonate.TransportResponse(
        status=int(resp.status),
        headers=hdrs,
        body=data,
        engine="bun-bridge",
    )
