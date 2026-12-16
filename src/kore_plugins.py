"""Kore Plugin Manager: Vercel registry client, GitHub repo installer, and live JS/CSS bundle."""
from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import re
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from typing import Any

from kore_common import (
    PLUGINS_DIR,
    REGISTRY_URLS,
    append_log,
    atomic_write_json,
    load_settings,
)

MAX_ZIP_BYTES = 15 * 1024 * 1024
MAX_ASSET_BYTES = 512 * 1024
ALLOWED_PERMISSIONS = frozenset({"ui.inject", "ui.network", "storage.read"})
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_LOCK = threading.RLock()
_STATE_FILE = PLUGINS_DIR / "_installed.json"
_REGISTRY_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}


def _slugify(value: str) -> str:
    s = re.sub(r"[^a-z0-9_-]+", "-", str(value or "").strip().lower()).strip("-_")
    return s[:64] or "plugin"


def _load_installed() -> dict[str, dict[str, Any]]:
    try:
        if _STATE_FILE.is_file():
            raw = json.loads(_STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return raw
    except (OSError, ValueError):
        pass
    return {}


def _save_installed(data: dict[str, dict[str, Any]]) -> None:
    PLUGINS_DIR.mkdir(parents=True, exist_ok=True)
    atomic_write_json(_STATE_FILE, data)


def _http_get(url: str, timeout: float = 10.0, max_bytes: int = MAX_ZIP_BYTES) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "Kore/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise ValueError("Arquivo excede o limite máximo de 15 MB.")
        return data


def fetch_registry(force: bool = False) -> dict[str, Any]:
    now = time.monotonic()
    if not force and _REGISTRY_CACHE["data"] is not None and (now - _REGISTRY_CACHE["ts"]) < 45.0:
        return dict(_REGISTRY_CACHE["data"])

    cfg_url = str(load_settings().get("registry_url") or "").strip()
    urls = [cfg_url] if cfg_url else []
    for u in REGISTRY_URLS:
        if u not in urls:
            urls.append(u)

    last_err = ""
    for url in urls:
        try:
            raw = _http_get(url, timeout=8.0, max_bytes=2 * 1024 * 1024)
            parsed = json.loads(raw.decode("utf-8"))
            if not isinstance(parsed, dict) or parsed.get("schema") != 1 or not isinstance(parsed.get("plugins"), list):
                raise ValueError("Formato de registry inválido (esperado schema: 1).")
            out = {"ok": True, "source": url, "schema": 1, "plugins": parsed["plugins"]}
            _REGISTRY_CACHE["data"] = out
            _REGISTRY_CACHE["ts"] = now
            return dict(out)
        except Exception as exc:
            last_err = str(exc)
            continue
    return {"ok": False, "source": urls[0] if urls else "", "schema": 1, "plugins": [], "error": last_err or "Registry indisponível."}


def _repo_to_zip_url(repo_url: str, branch: str = "main") -> str:
    url = str(repo_url or "").strip().rstrip("/")
    if not url:
        raise ValueError("URL de repositório vazia.")
    if url.lower().endswith(".zip"):
        return url
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("https", "http"):
        raise ValueError("Apenas links HTTP/HTTPS são permitidos.")
    host = (parsed.hostname or "").lower()
    path = parsed.path.rstrip("/")
    if path.endswith(".git"):
        path = path[:-4]
    br = re.sub(r"[^A-Za-z0-9._/-]", "", str(branch or "main").strip()) or "main"
    if host in ("github.com", "www.github.com"):
        parts = [p for p in path.split("/") if p]
        if len(parts) < 2:
            raise ValueError("Link do GitHub inválido (esperado github.com/autor/repo).")
        return f"https://github.com/{parts[0]}/{parts[1]}/archive/refs/heads/{br}.zip"
    if host in ("gitlab.com", "www.gitlab.com"):
        parts = [p for p in path.split("/") if p]
        if len(parts) < 2:
            raise ValueError("Link do GitLab inválido.")
        repo_name = parts[-1]
        return f"https://gitlab.com/{'/'.join(parts)}/-/archive/{br}/{repo_name}-{br}.zip"
    raise ValueError("Informe um repositório GitHub/GitLab ou link direto .zip.")


def _safe_extract_zip(zip_bytes: bytes, dest: Path) -> Path:
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest.resolve()

    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        infos = zf.infolist()
        if not infos:
            raise ValueError("Arquivo ZIP vazio.")
        # Detect single top-level wrapper folder (standard GitHub archive layout)
        top_dirs = {i.filename.split("/", 1)[0] for i in infos if "/" in i.filename}
        strip_prefix = (next(iter(top_dirs)) + "/") if len(top_dirs) == 1 else ""

        total = 0
        for info in infos:
            rel = info.filename
            if strip_prefix and rel.startswith(strip_prefix):
                rel = rel[len(strip_prefix):]
            if not rel or rel.endswith("/"):
                continue
            target = (dest / rel).resolve()
            if dest_resolved not in target.parents:
                raise ValueError("ZIP contém caminho inválido (path traversal bloqueado).")
            total += info.file_size
            if total > MAX_ZIP_BYTES * 2:
                raise ValueError("Conteúdo extraído excede o limite de segurança.")
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, target.open("wb") as out:
                shutil.copyfileobj(src, out)
    return dest


def _read_manifest(plugin_dir: Path, fallback: dict[str, Any]) -> dict[str, Any]:
    manifest: dict[str, Any] = {}
    for name in ("kore.json", "manifest.json"):
        p = plugin_dir / name
        if p.is_file() and p.stat().st_size <= 65536:
            try:
                raw = json.loads(p.read_text(encoding="utf-8-sig"))
                if isinstance(raw, dict):
                    manifest = raw
                    break
            except (OSError, ValueError):
                pass
    pid = _slugify(manifest.get("id") or fallback.get("id") or plugin_dir.name)
    entry_js = str(manifest.get("entry_js") or ("index.js" if (plugin_dir / "index.js").is_file() else "")).strip()
    entry_css = str(manifest.get("entry_css") or ("style.css" if (plugin_dir / "style.css").is_file() else "")).strip()
    raw_perms = manifest.get("permissions")
    if raw_perms is None:
        perms = ["ui.inject"]
    elif isinstance(raw_perms, list):
        perms = [str(p).strip() for p in raw_perms if str(p).strip()]
        unknown = [p for p in perms if p not in ALLOWED_PERMISSIONS]
        if unknown:
            raise ValueError(
                f"Permissão desconhecida declarada no kore.json: {', '.join(unknown)}. "
                f"Permitidas: {', '.join(sorted(ALLOWED_PERMISSIONS))}."
            )
    else:
        raise ValueError("Campo 'permissions' no kore.json deve ser uma lista.")
    return {
        "id": pid,
        "name": str(manifest.get("name") or fallback.get("name") or pid),
        "version": str(manifest.get("version") or fallback.get("version") or "1.0.0"),
        "author": str(manifest.get("author") or fallback.get("author") or "comunidade"),
        "description": str(manifest.get("description") or fallback.get("description") or ""),
        "category": str(manifest.get("category") or fallback.get("category") or "appearance"),
        "entry_js": entry_js,
        "entry_css": entry_css,
        "permissions": perms,
        "repo": str(fallback.get("repo") or manifest.get("repo") or ""),
        "branch": str(fallback.get("branch") or manifest.get("branch") or "main"),
    }


def install_from_repo(repo: str, branch: str = "main", meta: dict[str, Any] | None = None) -> dict[str, Any]:
    meta = dict(meta or {})
    zip_url = _repo_to_zip_url(repo, branch)
    zip_bytes = _http_get(zip_url, timeout=20.0)
    pid = _slugify(meta.get("id") or Path(urllib.parse.urlparse(repo).path).stem)
    if not _ID_RE.match(pid):
        raise ValueError("ID de plugin inválido.")

    with _LOCK:
        target = PLUGINS_DIR / pid
        _safe_extract_zip(zip_bytes, target)
        try:
            info = _read_manifest(target, {**meta, "id": pid, "repo": repo, "branch": branch})
        except Exception:
            shutil.rmtree(target, ignore_errors=True)
            raise
        info["id"] = pid
        info["enabled"] = True
        info["installed_at"] = int(time.time())
        installed = _load_installed()
        installed[pid] = info
        _save_installed(installed)
        append_log(f"installed plugin {pid} v{info['version']} from {repo}@{branch}")
        return {"ok": True, "plugin": info}


def set_enabled(plugin_id: str, enabled: bool) -> dict[str, Any]:
    pid = _slugify(plugin_id)
    with _LOCK:
        installed = _load_installed()
        if pid not in installed:
            return {"ok": False, "error": "Plugin não está instalado."}
        installed[pid]["enabled"] = bool(enabled)
        _save_installed(installed)
        append_log(f"plugin {pid} enabled={bool(enabled)}")
        return {"ok": True, "plugin": installed[pid]}


def uninstall(plugin_id: str) -> dict[str, Any]:
    pid = _slugify(plugin_id)
    with _LOCK:
        installed = _load_installed()
        installed.pop(pid, None)
        _save_installed(installed)
        target = PLUGINS_DIR / pid
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
        append_log(f"uninstalled plugin {pid}")
        return {"ok": True, "id": pid}


def catalog(force: bool = False) -> dict[str, Any]:
    reg = fetch_registry(force=force)
    with _LOCK:
        installed = _load_installed()

    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for p in reg.get("plugins", []):
        if not isinstance(p, dict):
            continue
        pid = _slugify(p.get("id") or p.get("name") or "")
        if not pid:
            continue
        seen.add(pid)
        inst = installed.get(pid)
        items.append({
            "id": pid,
            "name": str(p.get("name") or pid),
            "author": str(p.get("author") or "comunidade"),
            "description": str(p.get("description") or ""),
            "category": str(p.get("category") or "appearance"),
            "repo": str(p.get("repo") or ""),
            "branch": str(p.get("branch") or "main"),
            "version": str(p.get("version") or "1.0.0"),
            "installed": bool(inst),
            "enabled": bool(inst and inst.get("enabled", True)),
            "installed_version": str(inst.get("version") or "") if inst else "",
        })

    # Include locally/custom-installed plugins not currently in remote registry
    for pid, inst in installed.items():
        if pid in seen:
            continue
        items.append({
            "id": pid,
            "name": str(inst.get("name") or pid),
            "author": str(inst.get("author") or "local"),
            "description": str(inst.get("description") or ""),
            "category": str(inst.get("category") or "appearance"),
            "repo": str(inst.get("repo") or ""),
            "branch": str(inst.get("branch") or "main"),
            "version": str(inst.get("version") or "1.0.0"),
            "installed": True,
            "enabled": bool(inst.get("enabled", True)),
            "installed_version": str(inst.get("version") or "1.0.0"),
        })

    return {
        "ok": True,
        "registry_ok": bool(reg.get("ok")),
        "registry_error": str(reg.get("error") or ""),
        "source": str(reg.get("source") or ""),
        "plugins": items,
    }


def _read_plugin_file(plugin_dir: Path, rel: str) -> str:
    if not rel:
        return ""
    p = (plugin_dir / rel).resolve()
    root = plugin_dir.resolve()
    if root not in p.parents or not p.is_file() or p.stat().st_size > MAX_ASSET_BYTES:
        return ""
    try:
        return p.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return ""


def active_bundle() -> dict[str, Any]:
    """Return CSS and JS payloads for all enabled plugins plus a revision hash."""
    with _LOCK:
        installed = _load_installed()
    css_parts: list[str] = []
    scripts: list[dict[str, str]] = []
    for pid, info in sorted(installed.items()):
        if not info.get("enabled", True):
            continue
        pdir = PLUGINS_DIR / pid
        if not pdir.is_dir():
            continue
        css = _read_plugin_file(pdir, str(info.get("entry_css") or ""))
        js = _read_plugin_file(pdir, str(info.get("entry_js") or ""))
        if css:
            css_parts.append(f"/* plugin:{pid} */\n{css}")
        if js:
            perms = info.get("permissions") if isinstance(info.get("permissions"), list) else ["ui.inject"]
            scripts.append({"id": pid, "name": str(info.get("name") or pid), "js": js, "permissions": perms})
    combined_css = "\n\n".join(css_parts)
    rev_src = combined_css + json.dumps(scripts, sort_keys=True)
    revision = hashlib.sha256(rev_src.encode("utf-8")).hexdigest()[:16]
    return {"ok": True, "revision": revision, "css": combined_css, "scripts": scripts}
