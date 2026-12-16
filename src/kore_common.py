"""Core paths, settings, atomic persistence, logging, and Kore runtime discovery."""
from __future__ import annotations

import json
import os
from pathlib import Path
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any

from kore_platform import (
    IS_ANDROID,
    IS_TERMUX,
    kore_data_home,
    opencode_cli_path,
    opencode_config_path as _platform_opencode_config_path,
    opencode_db_path as _platform_opencode_db_path,
)

APP_NAME = "Kore"
VERSION = "1.0.19"

DAEMON_HOST = "127.0.0.1"
DAEMON_PORT = int(os.environ.get("KORE_DAEMON_PORT") or 41990)
PROXY_PORT = int(os.environ.get("KORE_PROXY_PORT") or 41987)
EMBEDDED_RELAY_PORT = int(os.environ.get("KORE_EMBED_RELAY_PORT") or 41992)
EMBEDDED_USQUE_PORT = int(os.environ.get("KORE_EMBED_USQUE_PORT") or 41993)
AETHER_RELAY_PORT = int(os.environ.get("KORE_AETHER_RELAY_PORT") or 41994)
AETHER_PROXY_PORT = int(os.environ.get("KORE_AETHER_PROXY_PORT") or 41995)
BRIDGE_PORT = int(os.environ.get("KORE_BRIDGE_PORT") or 41996)

REGISTRY_URLS: tuple[str, ...] = (
    "https://kore-plugins.vercel.app/api/plugins",
    "https://kore-plugins.vercel.app/registry.json",
)
WARP_DOWNLOAD_URL = "https://1.1.1.1/"

# State root: %LOCALAPPDATA%\Kore on Windows, ~/.local/share/Kore on Linux (XDG).
if os.name == "nt":
    LOCAL_APPDATA = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    APPDATA = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
else:
    LOCAL_APPDATA = kore_data_home()
    APPDATA = Path.home() / ".config" if IS_ANDROID else Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))

KORE_DIR = LOCAL_APPDATA / "Kore"
LOGS_DIR = KORE_DIR / "logs"
BACKUPS_DIR = KORE_DIR / "backups"
PLUGINS_DIR = KORE_DIR / "plugins"
RUN_DIR = KORE_DIR / "run"
MEMORY_DIR = KORE_DIR / "memory"

SETTINGS_FILE = KORE_DIR / "settings.json"
STATE_FILE = RUN_DIR / "guard_state.json"
DAEMON_TOKEN_FILE = RUN_DIR / "daemon.token"
DAEMON_LOG = LOGS_DIR / "kore.log"

# State ownership map:
# - %LOCALAPPDATA%\Kore\settings.json         -> UI, daemon, gateway, and registry preferences (kore_common)
# - %LOCALAPPDATA%\Kore\app_settings.json     -> Guard automation flags: auto_tor, new_chat_on_limit (zen_guard)
# - %LOCALAPPDATA%\Kore\lane\egress_mode.json -> Canonical network egress mode, warp_scope, custom proxy (proxy_chain)
DEFAULT_SETTINGS: dict[str, Any] = {
    "auto_dismiss_modal": True,
    "start_with_windows": True,
    "kore_wordmark": True,
    "registry_url": REGISTRY_URLS[0],
    "gateway_enabled": True,
    "gateway_bridge_enabled": True,
    "gateway_allow_direct": False,
    "gateway_wait_egress_s": 12.0,
    "gateway_tls_impersonate": True,
    "gateway_context_sanitize": True,
    "gateway_keyless_fallback": True,
    "gateway_config_providers": False,
    "gateway_inplace_reset": True,
    "gateway_inplace_retries": 1,
    "gateway_persona": "",
    "warp_backend": "auto",          # auto | aether | cli | embedded
    "warp_embedded_http2": True,
    "aether_mode": "auto",           # auto | masque | mim | gool | tor
    "aether_h2": False,
    "aether_noize": "balanced",      # off | light | balanced | aggressive
    "memory_enabled": True,
    "memory_autolearn": False,
    "memory_max_entries": 25,
    "memory_max_injected": 15,
}

_CFG_LOCK = threading.RLock()
_LOG_LOCK = threading.Lock()
_LOG_LEVELS = {"debug": 10, "info": 20, "warn": 30, "error": 40}
LOG_MAX_BYTES = 5 * 1024 * 1024
LOG_BACKUPS = 2


def ensure_dirs() -> None:
    for d in (KORE_DIR, LOGS_DIR, BACKUPS_DIR, PLUGINS_DIR, RUN_DIR, MEMORY_DIR):
        d.mkdir(parents=True, exist_ok=True)


def _rotate_log_if_needed(path: Path) -> None:
    try:
        if not path.is_file() or path.stat().st_size < LOG_MAX_BYTES:
            return
        for idx in range(LOG_BACKUPS, 0, -1):
            src = path if idx == 1 else Path(f"{path}.{idx - 1}")
            dst = Path(f"{path}.{idx}")
            if src.is_file():
                if dst.is_file():
                    dst.unlink(missing_ok=True)
                os.replace(src, dst)
    except OSError:
        pass


def append_log(msg: str, path: Path = DAEMON_LOG, level: str = "info") -> None:
    lvl = str(level or "info").lower()
    min_lvl = str(os.environ.get("KORE_LOG_LEVEL", "info") or "info").lower()
    if _LOG_LEVELS.get(lvl, 20) < _LOG_LEVELS.get(min_lvl, 20):
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        tag = f"[{lvl.upper()}] " if lvl != "info" else ""
        line = f"[{ts}] {tag}{msg}\n"
        with _LOG_LOCK:
            _rotate_log_if_needed(path)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(line)
    except OSError:
        pass


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        try:
            Path(tmp).unlink(missing_ok=True)
        except OSError:
            pass


def atomic_write_json(path: Path, data: Any) -> None:
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def daemon_token(create: bool = True) -> str:
    """Return the local daemon auth token, generating and persisting it atomically if needed."""
    with _CFG_LOCK:
        try:
            if DAEMON_TOKEN_FILE.is_file():
                existing = DAEMON_TOKEN_FILE.read_text(encoding="utf-8").strip()
                if len(existing) >= 24:
                    return existing
        except OSError:
            pass
        if not create:
            return ""
        tok = secrets.token_urlsafe(32)
        atomic_write_text(DAEMON_TOKEN_FILE, tok + "\n")
        return tok


def load_settings() -> dict[str, Any]:
    with _CFG_LOCK:
        merged = dict(DEFAULT_SETTINGS)
        try:
            if SETTINGS_FILE.is_file() and SETTINGS_FILE.stat().st_size <= 65536:
                raw = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    for k, v in raw.items():
                        if k in DEFAULT_SETTINGS:
                            merged[k] = v
        except (OSError, ValueError):
            pass
        return merged


def save_settings(patch: dict[str, Any]) -> dict[str, Any]:
    with _CFG_LOCK:
        cur = load_settings()
        for k, v in (patch or {}).items():
            if k in DEFAULT_SETTINGS:
                cur[k] = v
        atomic_write_json(SETTINGS_FILE, cur)
        return cur


def is_port_open(host: str, port: int, timeout: float = 0.35) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _is_valid_desktop_candidate(p: Path) -> bool:
    if not p.is_file():
        return False
    if p.name.casefold() == "kore.exe":
        return (p.parent / "resources" / "app.asar").is_file()
    return True


def find_opencode_desktop(skip_shadow: bool = False) -> Path | None:
    """Compatibility name for callers that need the Kore desktop, never the CLI."""
    if os.name != "nt":
        if not skip_shadow:
            for name in ("KORE_DESKTOP_SHIM", "KORE_DESKTOP_ENTRY"):
                target = os.environ.get(name)
                if target and Path(target).is_file() and os.access(target, os.X_OK):
                    return Path(target)
        return None
    for base in (LOCAL_APPDATA / "Programs", Path(os.environ.get("ProgramFiles", r"C:\Program Files")),
                 Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))):
        for folder, filename in (("Kore", "Kore.exe"), ("Kore Dev", "Kore Dev.exe"), ("Kore Dev", "Kore.exe")):
            target = base / folder / filename
            if target.is_file() and (target.parent / "resources" / "app.asar").is_file():
                return target
    return None


def find_opencode_asar(skip_shadow: bool = False) -> Path | None:
    # 0. Explicit override (used by the flake, tests and read-only installs).
    for var in ("KORE_ASAR_PATH", "KORE_REAL_APP"):
        env_asar = os.environ.get(var, "").strip()
        if env_asar:
            p = Path(env_asar)
            if p.is_file():
                return p
    exe = find_opencode_desktop(skip_shadow=skip_shadow)
    if not exe:
        return None
    # 1. Kore's shadow copy (patched app.asar for read-only nix installs) wins when present.
    if not skip_shadow:
        shadow = KORE_DIR / "desktop" / "resources" / "app.asar"
        if shadow.is_file():
            return shadow
    asar = exe.parent / "resources" / "app.asar"
    if asar.is_file():
        return asar
    # 2. nix/flox layout: launcher in bin/, resources in opt/<app>/resources.
    try:
        root = Path(os.path.realpath(exe)).parent.parent
        for cand in (
            root / "opt" / "opencode-desktop" / "resources" / "app.asar",
            root / "libexec" / "opencode-desktop" / "resources" / "app.asar",
            root / "libexec" / "opencode2-desktop" / "resources" / "app.asar",
            root / "lib" / "opencode-desktop" / "resources" / "app.asar",
            root / "resources" / "app.asar",
        ):
            if cand.is_file():
                return cand
        for cand in sorted(root.glob("opt/*/resources/app.asar")) + \
                    sorted(root.glob("libexec/*/resources/app.asar")):
            return cand
    except OSError:
        pass
    return None


def find_kore_cli() -> str | None:
    name = "kore.exe" if os.name == "nt" else "kore"
    if not getattr(sys, "frozen", False):
        output = Path(__file__).resolve().parents[1] / "dist"
        source = output / "cli" / name if os.name == "nt" else output / name
        if source.is_file() and os.access(source, os.X_OK):
            return str(source)
    if os.name != "nt":
        for var in ("KORE_OPENCODE_CLI", "OUC_REAL_BIN"):
            explicit = os.environ.get(var)
            if explicit and Path(explicit).is_file() and os.access(explicit, os.X_OK):
                return explicit
    if IS_ANDROID:
        cli = opencode_cli_path()
        if cli:
            return cli
    bundled = os.environ.get("KORE_DESKTOP_CLI")
    if bundled and Path(bundled).name.lower() == "kore-cli.exe" and Path(bundled).is_file():
        return bundled
    candidates = [
        LOCAL_APPDATA / "Programs" / "Kore" / "resources" / "kore-cli.exe",
        LOCAL_APPDATA / "Programs" / "Kore Dev" / "resources" / "kore-cli.exe",
        KORE_DIR / "bin" / name,
    ]
    return next((str(p) for p in candidates if p.is_file() and os.access(p, os.X_OK)), None)


# Older backend modules import this name.
find_opencode_cli = find_kore_cli


def opencode_db_path() -> Path:
    return _platform_opencode_db_path()


def opencode_config_path() -> Path:
    return _platform_opencode_config_path()


def find_warp_cli() -> str | None:
    found = shutil.which("warp-cli")
    if found:
        return found
    for p in (
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Cloudflare" / "Cloudflare WARP" / "warp-cli.exe",
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Cloudflare" / "Cloudflare WARP" / "warp-cli.exe",
    ):
        if p.is_file():
            return str(p)
    return None


def _opencode_process_names() -> tuple[str, ...]:
    if os.name == "nt":
        return ("opencode.exe", "opencode desktop.exe")
    # Linux: the Electron desktop binary may be 'ai.opencode' (deb/rpm, nix libexec)
    # or 'opencode' (AppImage); 'opencode-desktop'/'opencode2-desktop' are the launchers.
    return ("opencode", "opencode-desktop", "opencode2-desktop", "ai.opencode", "kore-desktop")


def _is_opencode_cmdline(parts: list[str] | tuple[str, ...]) -> bool:
    """True when a process command line looks like the OpenCode Desktop runtime.

    Electron launches as 'electron <app.asar>': the process name alone doesn't
    mention OpenCode, so the command line is checked for an app.asar belonging
    to OpenCode or to Kore's shadow copy.
    """
    low = " ".join(parts).casefold()
    if "app.asar" not in low:
        return False
    return "kore" in low or "opencode" in low


def is_opencode_running() -> bool:
    try:
        import psutil
        wanted = _opencode_process_names()
        for proc in psutil.process_iter(["name", "exe", "cmdline"]):
            name = (proc.info.get("name") or "").casefold()
            if name in wanted:
                return True
            if name == "kore.exe":
                exe = proc.info.get("exe") or ""
                if exe and _is_valid_desktop_candidate(Path(exe)):
                    return True
            if _is_opencode_cmdline(proc.info.get("cmdline") or []):
                return True
    except Exception:
        pass
    return False


def stop_opencode_desktop(timeout: float = 6.0) -> bool:
    try:
        import psutil
        oc_exe = find_opencode_desktop()
        oc_dir = str(oc_exe.parent.resolve()).casefold() if oc_exe else ""
        wanted = _opencode_process_names() + ("opencode-cli",)
        procs = []
        for proc in psutil.process_iter(["name", "pid", "exe", "cmdline"]):
            name = (proc.info.get("name") or "").casefold()
            exe = (proc.info.get("exe") or "").casefold()
            if name in wanted or (oc_dir and exe.startswith(oc_dir)) or \
                    _is_opencode_cmdline(proc.info.get("cmdline") or []):
                procs.append(proc)
        for p in procs:
            try:
                p.terminate()
            except Exception:
                pass
        if procs:
            _, alive = psutil.wait_procs(procs, timeout=timeout)
            for p in alive:
                try:
                    p.kill()
                except Exception:
                    pass
            if alive:
                psutil.wait_procs(alive, timeout=2.0)
        return True
    except Exception:
        return False


def _autostart_desktop_path() -> Path:
    base = Path(os.environ["XDG_CONFIG_HOME"]) if os.environ.get("XDG_CONFIG_HOME") else (Path.home() / ".config")
    return base / "autostart" / "kore.desktop"


def _linux_autostart(enable: bool, target_cmd: str) -> tuple[bool, str]:
    desktop = _autostart_desktop_path()
    try:
        if not enable:
            desktop.unlink(missing_ok=True)
            return True, "Autostart atualizado."
        desktop.parent.mkdir(parents=True, exist_ok=True)
        desktop.write_text(
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Version=1.0\n"
            f"Name={APP_NAME}\n"
            "Comment=Kore background daemon\n"
            f"Exec={target_cmd}\n"
            "Terminal=false\n"
            "X-GNOME-Autostart-enabled=true\n",
            encoding="utf-8",
        )
        return True, "Autostart atualizado."
    except OSError as exc:
        return False, str(exc)


def _android_autostart(enable: bool, target_cmd: str) -> tuple[bool, str]:
    """Termux:Boot hook: start the mobile stack on device boot when available."""
    script = Path.home() / ".termux" / "boot" / "kore-mobile"
    try:
        if not enable:
            script.unlink(missing_ok=True)
            return True, "Autostart Termux atualizado."
        script.parent.mkdir(parents=True, exist_ok=True)
        launcher = shutil.which("kore-mobile")
        if launcher:
            command = f"{shlex.quote(launcher)} start"
            log_name = "mobile-boot.log"
        else:
            command = target_cmd
            log_name = "daemon-boot.log"
        shell = shutil.which("sh") or "/data/data/com.termux/files/usr/bin/sh"
        log_path = KORE_DIR / "logs" / log_name
        body = (
            f"#!{shell}\n"
            "termux-wake-lock >/dev/null 2>&1 || true\n"
            f"mkdir -p {shlex.quote(str(log_path.parent))}\n"
            f"nohup sh -c {shlex.quote(command)} >> {shlex.quote(str(log_path))} 2>&1 &\n"
        )
        script.write_text(body, encoding="utf-8")
        script.chmod(0o700)
        return True, "Autostart Termux (Termux:Boot) atualizado."
    except OSError as exc:
        return False, str(exc)


def set_autostart(enable: bool, target_cmd: str) -> tuple[bool, str]:
    """Start on login: HKCU Run on Windows, XDG on Linux, Termux:Boot on Android."""
    if os.name == "nt":
        return _windows_autostart(enable, target_cmd)
    if IS_ANDROID:
        return _android_autostart(enable, target_cmd)
    return _linux_autostart(enable, target_cmd)


# Kept for compatibility with existing callers (and the Windows registry path).
set_windows_autostart = set_autostart


def _windows_autostart(enable: bool, target_cmd: str) -> tuple[bool, str]:
    if os.name != "nt":
        return False, "Autostart disponível apenas no Windows."
    try:
        import winreg
        key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as key:
            if enable:
                winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, target_cmd)
            else:
                try:
                    winreg.DeleteValue(key, APP_NAME)
                except FileNotFoundError:
                    pass
        return True, "Autostart atualizado."
    except OSError as exc:
        return False, str(exc)


def _stable_kore_daemon() -> str | None:
    """A kore-daemon launcher that survives `nix run` GC (profile/system first)."""
    override = os.environ.get("KORE_DAEMON_BIN", "").strip()
    if override and Path(override).is_file():
        return override
    user = os.environ.get("USER", "")
    for c in (
        Path.home() / ".nix-profile" / "bin" / "kore-daemon",
        Path("/etc/profiles/per-user") / user / "bin" / "kore-daemon",
        Path("/run/current-system/sw/bin/kore-daemon"),
        Path.home() / ".local" / "state" / "nix" / "profiles" / "profile" / "bin" / "kore-daemon",
    ):
        if c.is_file() and os.access(c, os.X_OK):
            return str(c)
    return shutil.which("kore-daemon")


def kore_launch_argv(*args: str) -> list[str]:
    """Re-enter Kore with its packaged runtime, or with the source interpreter."""
    if os.name != "nt":
        wrapper = os.environ.get("KORE_SETUP_BIN", "")
        if wrapper and Path(wrapper).is_file():
            return [wrapper, *args]
    if getattr(sys, "frozen", False):
        installed = KORE_DIR / "Kore.exe" if os.name == "nt" else Path(sys.executable)
        exe = installed if installed.is_file() else Path(sys.executable).resolve()
        return [str(exe), *args]
    script = Path(__file__).resolve().parent / "kore_setup.py"
    pyw = Path(sys.executable).with_name("pythonw.exe") if os.name == "nt" else None
    py = pyw if pyw and pyw.is_file() else Path(sys.executable)
    return [str(py), str(script), *args]


def daemon_launch_argv() -> list[str]:
    """Command that starts the background daemon (no shell needed)."""
    if os.name != "nt":
        stable = _stable_kore_daemon()
        if stable:
            return [stable]
    return kore_launch_argv("--daemon")


def daemon_launch_command() -> str:
    argv = daemon_launch_argv()
    if os.name == "nt":
        return " ".join(f'"{a}"' if " " in a else a for a in argv)
    # XDG Exec quoting differs from shell quoting (Desktop Entry Specification §7).
    def quote(arg: str) -> str:
        if not any(c in arg for c in ' \t\n"\'\\><~|&;$*?#()`%'):
            return arg
        escaped = arg.replace('%', '%%')
        for char in ('\\', '"', '`', '$'):
            escaped = escaped.replace(char, '\\' + char)
        escaped = escaped.replace('\\', '\\\\').replace('\n', '\\n').replace('\t', '\\t')
        return '"' + escaped + '"'
    return " ".join(quote(a) for a in argv)


def spawn_detached(
    args: list[str],
    pdeathsig: bool = False,
    env: dict[str, str] | None = None,
) -> subprocess.Popen:
    kwargs: dict = dict(
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        close_fds=True,
    )
    if env is not None:
        kwargs["env"] = env
    if os.name == "nt":
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        kwargs["creationflags"] = flags
    else:
        kwargs["start_new_session"] = True
        # Only for workers that must die with the daemon (like the Windows Job Object).
        # Generic detached spawns (the daemon itself, OpenCode) must outlive the parent.
        if pdeathsig:
            try:
                import win_job
                fn = win_job.preexec_fn()
                if fn:
                    kwargs["preexec_fn"] = fn
            except Exception:
                pass
    return subprocess.Popen(args, **kwargs)
