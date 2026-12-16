"""Safe, reversible app.asar injector for Kore inside OpenCode Desktop.

Injects a tiny <script id="kore-loader"> tag into out/renderer/index.html that loads
the live Kore UI and active plugins from http://127.0.0.1:41990/kore.js.
Because the payload is served dynamically by the local daemon, plugin installs and
Kore updates take effect without re-patching app.asar.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import threading
import time
from typing import Any

from kore_common import (
    BACKUPS_DIR,
    DAEMON_HOST,
    DAEMON_PORT,
    LOGS_DIR,
    RUN_DIR,
    append_log,
    atomic_write_json,
    daemon_token,
    find_opencode_asar,
    find_opencode_desktop,
    is_opencode_running,
)
from ouc_common import SHADOW_ASAR, SHADOW_DESKTOP_LAUNCHER

INDEX_PATH = ("out", "renderer", "index.html")
LOADER_MARKER = "kore-loader"
BACKUP_ASAR = BACKUPS_DIR / "app.asar.orig"
BACKUP_META = BACKUPS_DIR / "asar_backup.json"
PATCH_STATE_FILE = RUN_DIR / "asar_patch.json"

_FUSE_SENTINEL = b"dL7pKGdnNz796PbbjQWNKmHXBZaB9tsX"
_ASAR_INTEGRITY_FUSE = 4
_HEALTHY_SECONDS = 15.0
_AUTO_REPATCHED = False
_WATCHER_STARTED = False
_WATCHER_LOCK = threading.Lock()
_LOADER_TAG_RE = re.compile(
    r'<script\b[^>]*\bid=["\']' + re.escape(LOADER_MARKER) + r'["\'][^>]*>.*?</script>\s*',
    re.I | re.S,
)
_LEGACY_TAG_RE = re.compile(
    r'<(script|style)\b[^>]*\bid=["\'](?:opennexus-extras|opennexus-wordmark|opennexus-banner)["\'][^>]*>.*?</\1>\s*',
    re.I | re.S,
)


def _has_legacy_tags(html: str) -> bool:
    return bool(_LEGACY_TAG_RE.search(html))


_ELECTRON_RE = re.compile(rb"/nix/store/[a-z0-9.\-]+-electron[^'\"\\\s]*/bin/electron")
_NIX_BIN_RE = re.compile(rb"/nix/store/[a-z0-9.\-]+[a-zA-Z0-9._/+\-]*")
_LOADER_TEMPLATE = Path(__file__).with_name("kore_loader.js")


def _electron_bin(desktop_exe: Path | None) -> Path | None:
    """Discover the electron/runtime binary behind a nix-style launcher wrapper.

    Wrappers either exec an external electron (makeCWrapper '<electron>') or the
    package's own electron runtime (e.g. libexec/opencode2-desktop/ai.opencode).
    """
    override = os.environ.get("KORE_DESKTOP_RUNTIME", "").strip()
    if override:
        p = Path(override)
        if p.is_file() and os.access(p, os.X_OK):
            return p
    if desktop_exe is not None:
        try:
            data = Path(desktop_exe).read_bytes()
        except OSError:
            data = b""
        m = _ELECTRON_RE.search(data)
        if m:
            p = Path(m.group(0).decode("ascii", "ignore"))
            if p.is_file():
                return p
        # Fall back to any store binary in the same package that has resources/ beside it.
        asar = find_opencode_asar(skip_shadow=True)
        for m in _NIX_BIN_RE.finditer(data):
            p = Path(m.group(0).decode("ascii", "ignore"))
            if p.is_file() and os.access(p, os.X_OK) and (p.parent / "resources" / "app.asar").is_file():
                if asar is None or str(asar).startswith(str(p.parent)):
                    return p
    found = shutil.which("electron")
    return Path(found) if found else None


def _asar_writable(p: Path) -> bool:
    try:
        with p.open("r+b"):
            return True
    except OSError:
        return False


def _remove_shadow() -> None:
    try:
        SHADOW_DESKTOP_LAUNCHER.unlink(missing_ok=True)
        if SHADOW_ASAR.parent.is_dir():
            shutil.rmtree(SHADOW_ASAR.parent)
    except OSError:
        pass


def _shim_launcher() -> Path | None:
    """Launcher 'opencode-desktop-kore' do flake nix (shim Electron), se no PATH.

    Diferente do shadow launcher (~/.local/share/Kore/bin, cópia patcheada):
    o shim não modifica o app.asar — injeta o loader em runtime.
    """
    override = os.environ.get("KORE_DESKTOP_SHIM", "").strip()
    candidates = [override] if override else []
    # Wrappers do flake exportam estas envs; o daemon as herda do kore-setup,
    # mas o autostart pode subir o kore-daemon sem elas.
    for name in ("KORE_DESKTOP_ENTRY", "KORE_DESKTOP_RUNTIME"):
        value = os.environ.get(name, "").strip()
        if value:
            candidates.append(value)
    candidates.extend([
        str(Path.home() / ".nix-profile" / "bin" / "opencode-desktop-kore"),
        "/run/current-system/sw/bin/opencode-desktop-kore",
    ])
    for candidate in candidates:
        p = Path(candidate)
        if not (p.is_file() and os.access(p, os.X_OK)):
            continue
        try:
            if p.resolve() == SHADOW_DESKTOP_LAUNCHER.resolve():
                continue
        except OSError:
            if str(p) == str(SHADOW_DESKTOP_LAUNCHER):
                continue
        return p
    try:
        found = shutil.which("opencode-desktop-kore")
    except Exception:
        found = ""
    if found:
        p = Path(found)
        try:
            if p.resolve() != SHADOW_DESKTOP_LAUNCHER.resolve():
                return p
        except OSError:
            if str(p) != str(SHADOW_DESKTOP_LAUNCHER):
                return p
    return None


def integration_mode() -> str:
    """Como o Kore se integra ao OpenCode Desktop nesta máquina."""
    if os.name == "nt":
        return "patch"
    if _shim_launcher():
        return "shim"
    return "patch"


def _ensure_shadow(original_asar: Path, desktop_exe: Path | None) -> tuple[Path | None, str]:
    """Create (or rebuild) a writable shadow copy of app.asar plus a launcher for it.

    Needed when the installed app.asar is read-only (nix store, system dirs):
    the Kore loader tag embeds the per-machine daemon token, so the patched
    asar must be produced at runtime on the user's machine.
    """
    electron = _electron_bin(desktop_exe)
    if not electron:
        return None, "Não encontrei o binário do Electron para criar a cópia integrada do OpenCode."
    try:
        SHADOW_ASAR.parent.mkdir(parents=True, exist_ok=True)
        unpacked = original_asar.parent / "app.asar.unpacked"
        link = SHADOW_ASAR.parent / "app.asar.unpacked"
        if link.is_symlink() or link.is_file():
            link.unlink()
        elif link.is_dir():
            shutil.rmtree(link)
        if unpacked.is_dir():
            os.symlink(unpacked, link)
        shutil.copy2(original_asar, SHADOW_ASAR)
        os.chmod(SHADOW_ASAR, 0o644)
        SHADOW_DESKTOP_LAUNCHER.parent.mkdir(parents=True, exist_ok=True)
        SHADOW_DESKTOP_LAUNCHER.write_text(
            "#!/usr/bin/env bash\nexec '" + str(electron) + "' '" + str(SHADOW_ASAR) + "' \"$@\"\n",
            encoding="utf-8",
        )
        os.chmod(SHADOW_DESKTOP_LAUNCHER, 0o755)
    except OSError as exc:
        return None, f"Falha ao criar a cópia integrada do OpenCode: {exc}"
    return SHADOW_ASAR, ""


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _exe_file_version(exe_path: Path | None) -> str:
    """Read Windows PE FileVersion string via GetFileVersionInfoW; empty string on failure."""
    if os.name != "nt" or not exe_path or not exe_path.is_file():
        return ""
    try:
        version_dll = ctypes.windll.version
        path_s = str(exe_path)
        dummy = ctypes.c_uint32(0)
        size = version_dll.GetFileVersionInfoSizeW(path_s, ctypes.byref(dummy))
        if not size:
            return ""
        buf = ctypes.create_string_buffer(size)
        if not version_dll.GetFileVersionInfoW(path_s, 0, size, buf):
            return ""
        ptr = ctypes.c_void_p()
        length = ctypes.c_uint(0)
        if not version_dll.VerQueryValueW(buf, "\\", ctypes.byref(ptr), ctypes.byref(length)):
            return ""
        if length.value < 52:
            return ""
        # VS_FIXEDFILEINFO: dwSignature(0), dwStrucVersion(4), dwFileVersionMS(8), dwFileVersionLS(12)
        raw = ctypes.string_at(ptr.value, 16)
        _, _, ms, ls = struct.unpack("<IIII", raw)
        ver = f"{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}.{ls & 0xFFFF}"
        return re.sub(r"[^0-9A-Za-z._-]", "_", ver)
    except Exception:
        return ""


def _opencode_version_tag(asar_path: Path | None = None) -> str:
    ver = _exe_file_version(find_opencode_desktop())
    if ver:
        return ver
    if asar_path and asar_path.is_file():
        return _sha256_file(asar_path)[:12]
    return "unknown"


def _versioned_backup_path(ver_tag: str) -> Path:
    safe = re.sub(r"[^0-9A-Za-z._-]", "_", ver_tag or "unknown")[:48] or "unknown"
    return BACKUPS_DIR / safe / "app.asar.orig"


def _read_patch_state() -> dict[str, Any]:
    if not PATCH_STATE_FILE.is_file():
        return {}
    try:
        data = json.loads(PATCH_STATE_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_patch_state(state: dict[str, Any]) -> None:
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    atomic_write_json(PATCH_STATE_FILE, state)


def asar_integrity_enforced() -> bool:
    exe = find_opencode_desktop()
    if not exe or not exe.is_file():
        return False
    try:
        data = exe.read_bytes()
        idx = data.find(_FUSE_SENTINEL)
        if idx < 0:
            return False
        fuse_off = idx + len(_FUSE_SENTINEL) + 2 + _ASAR_INTEGRITY_FUSE
        if fuse_off < len(data):
            return data[fuse_off] == ord("1")
    except OSError:
        pass
    return False


def _read_header(fh) -> tuple[dict, int]:
    fh.seek(0)
    raw = fh.read(16)
    if len(raw) < 16:
        raise ValueError("Arquivo app.asar inválido.")
    _, header_size, _, json_len = struct.unpack("<IIII", raw)
    if json_len <= 0 or json_len > 64 * 1024 * 1024:
        raise ValueError("Cabeçalho app.asar inválido.")
    header = json.loads(fh.read(json_len).decode("utf-8"))
    return header, 8 + header_size


def _header_bytes(header: dict) -> bytes:
    js = json.dumps(header, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    pad = (4 - len(js) % 4) % 4
    payload = 4 + len(js) + pad
    return struct.pack("<IIII", 4, payload + 4, payload, len(js)) + js + b"\0" * pad


def _get_entry(header: dict, parts: tuple[str, ...]) -> dict:
    node = header
    for part in parts:
        node = node["files"][part]
    return node


def _read_index_html(asar_path: Path) -> str:
    with asar_path.open("rb") as fh:
        header, data_start = _read_header(fh)
        entry = _get_entry(header, INDEX_PATH)
        fh.seek(data_start + int(entry["offset"]))
        return fh.read(int(entry["size"])).decode("utf-8", "replace")


def loader_js(base: str, token: str) -> str:
    """Render the shared loader template (src/kore_loader.js) for a base/token.

    The template is a runtime asset: PyInstaller bundles it (Kore.spec) and the
    flake installs it next to the Python sources. A missing file is a packaging
    bug, so fail loudly instead of falling back to a divergent inline loader.
    """
    try:
        template = _LOADER_TEMPLATE.read_text(encoding="utf-8")
    except OSError as exc:
        raise RuntimeError(
            f"kore loader asset missing: {_LOADER_TEMPLATE} (reinstall Kore)"
        ) from exc
    return (
        template.replace("__KORE_BASE__", json.dumps(base))
        .replace("__KORE_TOKEN__", json.dumps(token))
    )


def _loader_tag() -> str:
    base = f"http://{DAEMON_HOST}:{DAEMON_PORT}"
    tok = daemon_token(create=True)
    return f'<script id="{LOADER_MARKER}">{loader_js(base, tok)}</script>'


def _inject_html(html: str, enable: bool) -> str:
    cleaned = _LOADER_TAG_RE.sub("", html)
    # Remove any legacy OpenNexus tags (even with extra attributes like data-v="...") completely and idempotently
    cleaned = _LEGACY_TAG_RE.sub("", cleaned)
    if not enable:
        return cleaned
    if "</head>" in cleaned:
        return cleaned.replace("</head>", _loader_tag() + "\n  </head>", 1)
    return cleaned + "\n" + _loader_tag()


def _rewrite_asar(asar_path: Path, new_html: str) -> None:
    new_bytes = new_html.encode("utf-8")
    tmp_path = asar_path.with_suffix(".asar.kore.tmp")
    with asar_path.open("rb") as src:
        header, old_data_start = _read_header(src)
        src.seek(0, os.SEEK_END)
        old_data_len = src.tell() - old_data_start

        entry = _get_entry(header, INDEX_PATH)
        entry["offset"] = str(old_data_len)
        entry["size"] = len(new_bytes)
        if "integrity" in entry and isinstance(entry["integrity"], dict):
            h = hashlib.sha256(new_bytes).hexdigest()
            entry["integrity"]["hash"] = h
            entry["integrity"]["blocks"] = [h]

        new_header = _header_bytes(header)
        with tmp_path.open("wb") as dst:
            dst.write(new_header)
            src.seek(old_data_start)
            remaining = old_data_len
            while remaining > 0:
                chunk = src.read(min(1024 * 1024, remaining))
                if not chunk:
                    break
                dst.write(chunk)
                remaining -= len(chunk)
            dst.write(new_bytes)
            dst.flush()
            os.fsync(dst.fileno())

    # Sanity-check rewritten archive before replacing original
    with tmp_path.open("rb") as verify:
        vh, vstart = _read_header(verify)
        ve = _get_entry(vh, INDEX_PATH)
        verify.seek(vstart + int(ve["offset"]))
        if verify.read(int(ve["size"])) != new_bytes:
            tmp_path.unlink(missing_ok=True)
            raise RuntimeError("Verificação do app.asar falhou.")

    try:
        os.chmod(asar_path, 0o666)
    except OSError:
        pass
    last_err: OSError | None = None
    for _ in range(14):
        try:
            os.replace(tmp_path, asar_path)
            last_err = None
            break
        except PermissionError as exc:
            last_err = exc
            time.sleep(0.35)
    if last_err is not None:
        tmp_path.unlink(missing_ok=True)
        raise last_err


def status() -> dict[str, Any]:
    mode = integration_mode()
    shim = _shim_launcher() if mode == "shim" else None
    if shim is not None:
        pstate = _read_patch_state()
        return {
            "installed": True,
            "patched": True,
            "legacy_patch": False,
            "backup_exists": BACKUP_ASAR.is_file(),
            "asar_path": "",
            "shim_launcher": str(shim),
            "shadow_leftover": SHADOW_ASAR.is_file() or SHADOW_DESKTOP_LAUNCHER.is_file(),
            "integrity_locked": False,
            "restored_by_guard": bool(pstate.get("restored_by_guard", False)),
            "auto_repatch": _AUTO_REPATCHED,
            "opencode_version": "",
            "mode": mode,
        }
    asar = find_opencode_asar()
    pstate = _read_patch_state()
    restored_by_guard = bool(pstate.get("restored_by_guard", False))
    if not asar:
        return {
            "installed": False,
            "patched": False,
            "legacy_patch": False,
            "backup_exists": BACKUP_ASAR.is_file(),
            "asar_path": "",
            "integrity_locked": False,
            "restored_by_guard": restored_by_guard,
            "auto_repatch": _AUTO_REPATCHED,
            "opencode_version": "",
            "mode": mode,
        }
    patched = False
    legacy_patch = False
    try:
        html = _read_index_html(asar)
        patched = bool(_LOADER_TAG_RE.search(html))
        legacy_patch = _has_legacy_tags(html)
    except Exception:
        patched = False
        legacy_patch = False
    ver_tag = _opencode_version_tag(asar)
    vbackup = _versioned_backup_path(ver_tag)
    return {
        "installed": True,
        "patched": patched,
        "legacy_patch": legacy_patch,
        "backup_exists": vbackup.is_file() or BACKUP_ASAR.is_file(),
        "asar_path": str(asar),
        "integrity_locked": asar_integrity_enforced(),
        "restored_by_guard": restored_by_guard,
        "auto_repatch": _AUTO_REPATCHED,
        "opencode_version": ver_tag,
        "mode": mode,
    }


def apply_patch() -> tuple[bool, str, bool]:
    """Patch app.asar with kore-loader and strip legacy OpenNexus blocks.

    Returns (ok, message, wrote) where wrote is True only when app.asar was actually rewritten.
    On read-only installs (nix store, system dirs) a writable shadow copy under
    the Kore data dir is patched instead, with its own launcher.
    """
    original = find_opencode_asar(skip_shadow=True)
    if not original:
        if _shim_launcher():
            return True, "Kore integrado via launcher Kore (opencode-desktop-kore).", False
        return False, "OpenCode Desktop não encontrado neste computador.", False
    if os.name != "nt" and _shim_launcher():
        # Modo shim: o launcher do Kore injeta a UI em runtime, sem modificar o asar.
        if SHADOW_ASAR.is_file() or SHADOW_DESKTOP_LAUNCHER.is_file():
            if not is_opencode_running():
                _remove_shadow()
                append_log("removed stale shadow app.asar (shim launcher in use)")
        return True, "Kore integrado via launcher Kore (opencode-desktop-kore); o app.asar original não é modificado.", False
    if asar_integrity_enforced():
        return False, "Esta build do OpenCode exige integridade assinada do app.asar.", False
    if is_opencode_running():
        return False, "Feche o OpenCode Desktop antes de aplicar o Kore.", False

    pstate = _read_patch_state()
    asar = original
    orig_sha: str | None = None
    if os.name != "nt":
        if _asar_writable(original):
            # Writable install: patch in place and drop any now-stale shadow copy.
            if SHADOW_ASAR.is_file() or SHADOW_DESKTOP_LAUNCHER.is_file():
                _remove_shadow()
        else:
            orig_sha = _sha256_file(original)
            up_to_date = (
                SHADOW_ASAR.is_file()
                and SHADOW_DESKTOP_LAUNCHER.is_file()
                and pstate.get("path") == str(SHADOW_ASAR)
                and pstate.get("source_sha256") == orig_sha
            )
            if not up_to_date:
                exe = find_opencode_desktop(skip_shadow=True)
                shadow, err = _ensure_shadow(original, Path(exe) if exe else None)
                if err or not shadow:
                    return False, err or "Falha ao criar a cópia integrada do OpenCode.", False
                append_log(f"created shadow app.asar from {original}")
                # A freshly copied asar is unpatched; reset stale launch tracking.
                pstate = {}
            asar = SHADOW_ASAR

    BACKUPS_DIR.mkdir(parents=True, exist_ok=True)
    ver_tag = _opencode_version_tag(asar)
    vbackup = _versioned_backup_path(ver_tag)
    html = _read_index_html(asar)
    if not _LOADER_TAG_RE.search(html):
        vbackup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(asar, vbackup)
        shutil.copy2(asar, BACKUP_ASAR)
        atomic_write_json(BACKUP_META, {
            "asar_path": str(asar),
            "opencode_version": ver_tag,
            "versioned_backup": str(vbackup),
            "sha256": _sha256_file(asar),
            "saved_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "size": asar.stat().st_size,
        })

    new_html = _inject_html(html, enable=True)
    if new_html == html:
        return True, "Kore já está integrado ao OpenCode Desktop.", False

    try:
        _rewrite_asar(asar, new_html)
        patched_sha = _sha256_file(asar)
        state = {
            "path": str(asar),
            "opencode_version": ver_tag,
            "sha256": patched_sha,
            "applied_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "launches": 0,
            "app_started": False,
            "restored_by_guard": False,
        }
        if orig_sha is not None:
            state["source_path"] = str(original)
            state["source_sha256"] = orig_sha
        _write_patch_state(state)
        append_log(f"patched OpenCode app.asar ({ver_tag}) at {asar}")
        return True, "Kore integrado ao OpenCode Desktop com sucesso.", True
    except Exception as exc:
        src_bak = vbackup if vbackup.is_file() else BACKUP_ASAR
        if src_bak.is_file():
            try:
                shutil.copy2(src_bak, asar)
            except OSError:
                pass
        append_log(f"app.asar patch failed: {exc}", level="error")
        return False, f"Falha ao integrar no OpenCode: {exc}", False


def _best_backup_for(asar: Path, ver_tag: str | None = None) -> Path | None:
    v = ver_tag or _opencode_version_tag(asar)
    vb = _versioned_backup_path(v)
    if vb.is_file():
        return vb
    if BACKUP_ASAR.is_file():
        return BACKUP_ASAR
    return None


def check_boot_rollback() -> dict[str, Any]:
    """Track unconfirmed patch launches; rollback to backup after 2 failed boots."""
    state = _read_patch_state()
    if not state or state.get("app_started") or state.get("restored_by_guard"):
        return {"action": "none", "state": state}

    asar = Path(str(state.get("path") or "")) if state.get("path") else find_opencode_asar()
    if not asar or not asar.is_file():
        return {"action": "none", "state": state}

    expected_sha = str(state.get("sha256") or "")
    current_sha = _sha256_file(asar)
    if expected_sha and current_sha != expected_sha:
        # app.asar changed externally (e.g. OpenCode update); do not rollback the new build.
        return {"action": "external_change", "state": state}

    launches = int(state.get("launches", 0)) + 1
    state["launches"] = launches
    if launches >= 2:
        if is_opencode_running():
            _write_patch_state(state)
            return {"action": "deferred_running", "state": state}
        bak = _best_backup_for(asar, str(state.get("opencode_version") or ""))
        if bak and bak.is_file():
            try:
                shutil.copy2(bak, asar)
                state["restored_by_guard"] = True
                state["restored_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
                _write_patch_state(state)
                append_log(
                    f"auto-rollback triggered after {launches} unconfirmed launches; restored {bak} -> {asar}",
                    level="warn",
                )
                return {"action": "rolled_back", "state": state}
            except Exception as exc:
                append_log(f"auto-rollback failed: {exc}", level="error")
        _write_patch_state(state)
        return {"action": "rollback_failed", "state": state}

    _write_patch_state(state)
    append_log(f"unconfirmed asar patch boot count={launches}", level="info")
    return {"action": "incremented", "state": state}


def start_health_watcher(healthy_seconds: float = _HEALTHY_SECONDS) -> None:
    """Mark asar_patch.json app_started=True once OpenCode stays alive continuously for healthy_seconds."""
    global _WATCHER_STARTED
    with _WATCHER_LOCK:
        if _WATCHER_STARTED:
            return
        _WATCHER_STARTED = True

    def _loop() -> None:
        alive_since: float | None = None
        while True:
            try:
                state = _read_patch_state()
                if state and not state.get("app_started") and not state.get("restored_by_guard"):
                    if is_opencode_running():
                        now = time.monotonic()
                        if alive_since is None:
                            alive_since = now
                        elif (now - alive_since) >= healthy_seconds:
                            state["app_started"] = True
                            state["confirmed_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
                            _write_patch_state(state)
                            append_log(
                                f"OpenCode remained alive for {int(healthy_seconds)}s; patch confirmed healthy",
                                level="info",
                            )
                            alive_since = None
                    else:
                        alive_since = None
                else:
                    alive_since = None
            except Exception as exc:
                append_log(f"health watcher error: {exc}", level="debug")
            time.sleep(1.0)

    threading.Thread(target=_loop, name="kore-asar-health", daemon=True).start()


def auto_repatch_on_boot() -> tuple[bool, str]:
    """Re-apply Kore loader automatically when OpenCode updates and replaces app.asar."""
    global _AUTO_REPATCHED
    st = status()
    if not st["installed"]:
        return False, "OpenCode não encontrado."
    if st["patched"] and not st["legacy_patch"]:
        return False, "Já integrado."
    if st["integrity_locked"]:
        append_log("auto-repatch skipped: OpenCode build enforces asar integrity fuse", level="warn")
        return False, "Build exige integridade assinada do app.asar."
    if st["restored_by_guard"]:
        append_log("auto-repatch skipped: previous patch was rolled back by guard", level="warn")
        return False, "Patch anterior foi revertido pelo guard."
    if is_opencode_running():
        return False, "OpenCode em execução."
    ok, msg, wrote = apply_patch()
    if ok and wrote:
        _AUTO_REPATCHED = True
        append_log(f"auto-repatched OpenCode app.asar ({st['opencode_version']})", level="info")
        return True, msg
    return False, msg


def _walk_asar_entries(node: dict, data_start: int, total_size: int) -> int:
    """Verify every file entry in an asar header points inside the file bounds."""
    count = 0
    for item in (node.get("files") or {}).values():
        if not isinstance(item, dict):
            continue
        if "files" in item:
            count += _walk_asar_entries(item, data_start, total_size)
        elif "offset" in item and "size" in item and not item.get("unpacked"):
            off = int(item["offset"])
            sz = int(item["size"])
            if off < 0 or sz < 0 or (data_start + off + sz) > total_size:
                raise ValueError(f"Entrada fora dos limites: offset={off}, size={sz}")
            count += 1
    return count


def _selftest_mark(phase: str, detail: str = "") -> None:
    """Append phase marker to %LOCALAPPDATA%\\Kore\\logs\\selftest.log."""
    try:
        log_path = LOGS_DIR / "selftest.log"
        suffix = f" {detail}" if detail else ""
        append_log(f"phase={phase}{suffix}", path=log_path, level="info")
    except Exception:
        pass


def run_selftest() -> dict[str, Any]:
    """Run non-destructive 5-step injection & auth selftest without touching the real app.asar."""
    import tempfile
    import urllib.error
    import urllib.request

    results: list[dict[str, Any]] = []
    exit_code = 0
    _selftest_mark("start", f"pid={os.getpid()}")

    def record(code: int, name: str, ok: bool, detail: str) -> None:
        nonlocal exit_code
        results.append({"code": code, "name": name, "ok": ok, "detail": detail})
        if not ok and exit_code == 0:
            exit_code = code

    # 1. Discover OpenCode Desktop exe + app.asar
    _selftest_mark("discover")
    exe = find_opencode_desktop()
    asar = find_opencode_asar()
    if exe and asar:
        record(11, "discover_opencode", True, f"exe={exe} asar={asar}")
    else:
        record(11, "discover_opencode", False, f"OpenCode Desktop/app.asar não encontrado (exe={exe})")
        _selftest_mark("done", f"exit_code={exit_code}")
        return {"ok": False, "exit_code": exit_code, "items": results}

    tmp_dir = Path(tempfile.mkdtemp(prefix="kore-selftest-"))
    tmp_asar = tmp_dir / "app.asar"
    try:
        shutil.copy2(asar, tmp_asar)

        # 2. Inject kore-loader on temporary copy and verify reread HTML hash
        _selftest_mark("inject")
        try:
            orig_html = _read_index_html(tmp_asar)
            injected_html = _inject_html(orig_html, enable=True)
            expected_hash = hashlib.sha256(injected_html.encode("utf-8")).hexdigest()
            _rewrite_asar(tmp_asar, injected_html)
            reread_html = _read_index_html(tmp_asar)
            reread_hash = hashlib.sha256(reread_html.encode("utf-8")).hexdigest()
            ok2 = (f'id="{LOADER_MARKER}"' in reread_html) and (reread_hash == expected_hash)
            record(12, "inject_copy_and_hash", ok2, f"sha256={reread_hash[:16]} marker={LOADER_MARKER in reread_html}")
        except Exception as exc:
            record(12, "inject_copy_and_hash", False, str(exc))

        # 3. Validate all header entries & byte-for-byte index.html
        try:
            total_sz = tmp_asar.stat().st_size
            with tmp_asar.open("rb") as fh:
                hdr, data_start = _read_header(fh)
                entry_count = _walk_asar_entries(hdr, data_start, total_sz)
                idx_entry = _get_entry(hdr, INDEX_PATH)
                fh.seek(data_start + int(idx_entry["offset"]))
                raw_idx = fh.read(int(idx_entry["size"]))
            ok3 = raw_idx == injected_html.encode("utf-8") and entry_count > 0
            record(13, "header_integrity", ok3, f"entries={entry_count} index_bytes={len(raw_idx)}")
        except Exception as exc:
            record(13, "header_integrity", False, str(exc))

        # 4. Restore (enable=False) on temporary copy and verify marker removed
        _selftest_mark("restore")
        try:
            cur_html = _read_index_html(tmp_asar)
            restored_html = _inject_html(cur_html, enable=False)
            _rewrite_asar(tmp_asar, restored_html)
            after_restore = _read_index_html(tmp_asar)
            ok4 = f'id="{LOADER_MARKER}"' not in after_restore
            record(14, "restore_copy", ok4, f"marker_removed={ok4}")
        except Exception as exc:
            record(14, "restore_copy", False, str(exc))
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    # 5. Verify daemon_token() + /health auth (200 with token, 403 without)
    _selftest_mark("auth")
    try:
        tok = daemon_token(create=True)
        if not tok:
            raise RuntimeError("daemon_token vazio")
        base_url = f"http://{DAEMON_HOST}:{DAEMON_PORT}"
        ephemeral = None
        try:
            urllib.request.urlopen(f"{base_url}/health", timeout=1.0)
        except urllib.error.HTTPError:
            pass  # Daemon is running and responded (e.g. 403)
        except Exception:
            # Daemon not running on 41990: spin up an ephemeral in-process handler to verify auth logic
            from http.server import ThreadingHTTPServer
            from kore_daemon import _KoreHandler
            ephemeral = ThreadingHTTPServer((DAEMON_HOST, 0), _KoreHandler)
            base_url = f"http://{DAEMON_HOST}:{ephemeral.server_port}"
            threading.Thread(target=ephemeral.serve_forever, daemon=True).start()

        try:
            no_tok_code = 0
            try:
                with urllib.request.urlopen(f"{base_url}/health", timeout=3.0) as r:
                    no_tok_code = r.status
            except urllib.error.HTTPError as e:
                no_tok_code = e.code

            req_ok = urllib.request.Request(f"{base_url}/health", headers={"X-Kore-Token": tok})
            with urllib.request.urlopen(req_ok, timeout=3.0) as r:
                ok_code = r.status

            ok5 = (no_tok_code == 403) and (ok_code == 200)
            record(15, "daemon_auth", ok5, f"no_token={no_tok_code} with_token={ok_code}")
        finally:
            if ephemeral is not None:
                ephemeral.shutdown()
                ephemeral.server_close()
    except Exception as exc:
        record(15, "daemon_auth", False, str(exc))

    _selftest_mark("done", f"exit_code={exit_code}")
    return {"ok": exit_code == 0, "exit_code": exit_code, "items": results}


def restore_original() -> tuple[bool, str]:
    if os.name != "nt" and _shim_launcher():
        # Modo shim: nada foi modificado no OpenCode; remover o pacote Kore (nix)
        # já devolve o app original. Limpa sobras do antigo modo shadow.
        if not is_opencode_running() and (SHADOW_ASAR.is_file() or SHADOW_DESKTOP_LAUNCHER.is_file()):
            _remove_shadow()
        PATCH_STATE_FILE.unlink(missing_ok=True)
        append_log("shim mode: nothing to restore in OpenCode")
        return True, "Integração via launcher Kore — o app.asar original nunca foi modificado; nada a restaurar."
    if os.name != "nt" and (SHADOW_ASAR.is_file() or SHADOW_DESKTOP_LAUNCHER.is_file()):
        # Shadow-copy mode: deleting the shadow restores the pristine read-only install.
        if is_opencode_running():
            return False, "Feche o OpenCode Desktop antes de restaurar o original."
        _remove_shadow()
        PATCH_STATE_FILE.unlink(missing_ok=True)
        append_log("removed Kore shadow desktop copy")
        return True, "Cópia integrada removida; o OpenCode Desktop original volta a ser usado."
    asar = find_opencode_asar()
    if not asar:
        return True, "OpenCode Desktop não está instalado."
    if is_opencode_running():
        return False, "Feche o OpenCode Desktop antes de restaurar o original."
    bak = _best_backup_for(asar)
    if bak and bak.is_file():
        shutil.copy2(bak, asar)
        PATCH_STATE_FILE.unlink(missing_ok=True)
        append_log(f"restored app.asar from backup {bak}")
        return True, "OpenCode Desktop restaurado a partir do backup original."
    try:
        html = _read_index_html(asar)
        cleaned = _inject_html(html, enable=False)
        if cleaned != html:
            _rewrite_asar(asar, cleaned)
        PATCH_STATE_FILE.unlink(missing_ok=True)
        return True, "Hook do Kore removido do OpenCode Desktop."
    except Exception as exc:
        return False, f"Não foi possível restaurar o app.asar: {exc}"
