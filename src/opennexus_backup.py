"""Backups nomeados do OpenNexus: cada gravação guarda nome, o que mudou e como reverter.

Um backup é uma pasta em ``%LOCALAPPDATA%\\OpenNexus\\backups`` com:

- ``payload.bin``  — o conteúdo do arquivo antes da alteração (quando ele existia);
- ``manifest.json`` — nome, caminho, motivo, lista do que mudou, passos de reversão,
  hashes de antes/depois e a data.

A escrita é atômica e o histórico é podado por caminho. O módulo nunca levanta exceção
para fora de ``record``/``dispatch``: quem chama decide se a falha do backup bloqueia a
gravação ou apenas vira aviso.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import threading
import time
import uuid
from pathlib import Path

from ouc_common import DEST_DIR

STORE = DEST_DIR / "backups"
LOCK = threading.RLock()

MAX_TOTAL = 500          # pastas de backup mantidas no total
KEEP_PER_PATH = 40       # pastas mantidas por arquivo
MAX_PAYLOAD = 8 * 1024 * 1024

_ID_RE = re.compile(r"^[0-9]{8}-[0-9]{6}-[a-f0-9]{8}$")
_SAFE_ID = re.compile(r"[^A-Za-z0-9._-]+")


def _sha(data: bytes | None) -> str:
    return hashlib.sha256(data).hexdigest() if data else ""


def _clean(value, limit: int = 400) -> str:
    text = str(value or "").replace("\r", " ").replace("\n", " ").strip()
    return text[:limit]


def _clean_list(values, limit: int = 20, item_limit: int = 600) -> list[str]:
    out = []
    if not isinstance(values, (list, tuple)):
        values = [values] if values else []
    for value in values:
        text = str(value or "").replace("\r", "").strip()
        if text:
            out.append(text[:item_limit])
        if len(out) >= limit:
            break
    return out


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(ts))


def _new_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]


def _folder(backup_id: str) -> Path | None:
    if not isinstance(backup_id, str) or not _ID_RE.match(backup_id):
        return None
    return STORE / backup_id


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".backup-", delete=False) as out:
            tmp = Path(out.name)
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
        tmp = None
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def _read_manifest(folder: Path) -> dict | None:
    try:
        data = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not data.get("id"):
        return None
    return data


def _public(manifest: dict) -> dict:
    """Manifesto sem o payload, no formato que a UI consome."""
    return {
        "id": manifest.get("id"),
        "name": manifest.get("name") or "Backup",
        "kind": manifest.get("kind") or "file",
        "path": manifest.get("path") or "",
        "created": int(manifest.get("created") or 0),
        "created_iso": manifest.get("created_iso") or "",
        "reason": manifest.get("reason") or "",
        "changes": manifest.get("changes") or [],
        "revert": manifest.get("revert") or [],
        "mode": manifest.get("mode") or "",
        "before": manifest.get("before") or {},
        "after": manifest.get("after") or {},
        "has_payload": bool(manifest.get("payload")),
        "restored_at": int(manifest.get("restored_at") or 0),
        "restored_count": int(manifest.get("restored_count") or 0),
    }


def record(
    *,
    name: str,
    path: Path | str,
    before: bytes | None,
    after: bytes | None = None,
    kind: str = "file",
    reason: str = "",
    changes=None,
    revert=None,
    mode: str = "",
) -> dict:
    """Guarda um backup nomeado. Retorna ``{ok, id, ...}``; nunca levanta por falha de I/O."""
    target = Path(path)
    payload = before if isinstance(before, (bytes, bytearray)) else b""
    payload = bytes(payload)
    if len(payload) > MAX_PAYLOAD:
        return {"ok": False, "error": "Backup maior que 8 MiB; não foi guardado."}
    backup_id = _new_id()
    folder = STORE / backup_id
    try:
        with LOCK:
            folder.mkdir(parents=True, exist_ok=False)
            if payload:
                _atomic_write(folder / "payload.bin", payload)
            manifest = {
                "id": backup_id,
                "name": _clean(name) or "Backup",
                "kind": _clean(kind, 40) or "file",
                "path": str(target),
                "created": int(time.time()),
                "created_iso": _iso(time.time()),
                "reason": _clean(reason, 800),
                "changes": _clean_list(changes),
                "revert": _clean_list(revert, limit=12),
                "mode": _clean(mode, 20),
                "before": {
                    "exists": bool(payload),
                    "size": len(payload),
                    "sha256": _sha(payload),
                },
                "after": {
                    "exists": after is not None,
                    "size": len(after or b""),
                    "sha256": _sha(after),
                },
                "payload": "payload.bin" if payload else "",
            }
            _atomic_write(folder / "manifest.json",
                          json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))
            prune()
            return {"ok": True, "id": backup_id, "folder": str(folder),
                    "name": manifest["name"], "path": manifest["path"]}
    except OSError as exc:
        try:
            folder.rmdir()
        except OSError:
            pass
        return {"ok": False, "error": f"Não foi possível guardar o backup: {exc}"}


def list_backups(limit: int = 100, path: str | None = None, kind: str | None = None) -> dict:
    """Backups mais recentes primeiro. ``path``/``kind`` filtram o resultado."""
    try:
        limit = max(1, min(int(limit or 100), MAX_TOTAL))
    except (TypeError, ValueError):
        limit = 100
    wanted_path = os.path.normcase(str(path)) if path else ""
    items = []
    try:
        folders = [f for f in STORE.iterdir() if f.is_dir() and _ID_RE.match(f.name)]
    except OSError:
        return {"ok": True, "items": [], "total": 0}
    folders.sort(key=lambda f: f.name, reverse=True)
    for folder in folders:
        manifest = _read_manifest(folder)
        if not manifest:
            continue
        if wanted_path and os.path.normcase(manifest.get("path") or "") != wanted_path:
            continue
        if kind and manifest.get("kind") != kind:
            continue
        items.append(_public(manifest))
        if len(items) >= limit:
            break
    return {"ok": True, "items": items, "total": len(folders), "store": str(STORE)}


def restore(backup_id: str) -> dict:
    """Devolve o arquivo ao estado do backup. Antes de reverter, guarda o estado atual."""
    folder = _folder(backup_id)
    if folder is None:
        return {"ok": False, "error": "Backup inválido."}
    manifest = _read_manifest(folder)
    if not manifest:
        return {"ok": False, "error": "Manifesto do backup não encontrado ou corrompido."}
    target = Path(str(manifest.get("path") or ""))
    if not str(manifest.get("path") or "").strip():
        return {"ok": False, "error": "O backup não registra o arquivo de destino."}
    payload_name = manifest.get("payload") or ""
    before_exists = bool((manifest.get("before") or {}).get("exists"))
    payload = b""
    if before_exists:
        if not payload_name:
            return {"ok": False, "error": "O backup não tem conteúdo guardado."}
        try:
            payload = (folder / payload_name).read_bytes()
        except OSError as exc:
            return {"ok": False, "error": f"Conteúdo do backup ilegível: {exc}"}
    try:
        with LOCK:
            current = target.read_bytes() if target.is_file() else b""
            record(
                name=f"Antes de reverter: {manifest.get('name') or 'backup'}",
                path=target,
                before=current,
                kind=str(manifest.get("kind") or "file"),
                reason=f"Revertendo o backup {backup_id}",
                changes=[f"Estado atual de {target} guardado antes da reversão."],
                revert=[f"Restaure este backup para desfazer a reversão."],
                mode=str(manifest.get("mode") or ""),
            )
            if before_exists:
                _atomic_write(target, payload)
            elif target.exists():
                target.unlink()
            manifest["restored_at"] = int(time.time())
            manifest["restored_count"] = int(manifest.get("restored_count") or 0) + 1
            _atomic_write(folder / "manifest.json",
                          json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))
    except OSError as exc:
        return {"ok": False, "error": f"Não foi possível reverter: {exc}"}
    return {"ok": True, "id": backup_id, "path": str(target),
            "message": f"Revertido: {manifest.get('name') or backup_id}."}


def delete(backup_id: str) -> dict:
    folder = _folder(backup_id)
    if folder is None:
        return {"ok": False, "error": "Backup inválido."}
    try:
        for child in folder.iterdir():
            if child.is_file():
                child.unlink()
        folder.rmdir()
    except OSError as exc:
        return {"ok": False, "error": f"Não foi possível apagar o backup: {exc}"}
    return {"ok": True, "id": backup_id, "message": "Backup apagado."}


def prune() -> None:
    """Mantém o histórico limitado: KEEP_PER_PATH por arquivo e MAX_TOTAL no total."""
    try:
        folders = [f for f in STORE.iterdir() if f.is_dir() and _ID_RE.match(f.name)]
    except OSError:
        return
    folders.sort(key=lambda f: f.name, reverse=True)
    seen: dict[str, int] = {}
    keep = []
    for folder in folders:
        manifest = _read_manifest(folder)
        key = os.path.normcase(str((manifest or {}).get("path") or folder.name))
        seen[key] = seen.get(key, 0) + 1
        if seen[key] <= KEEP_PER_PATH and len(keep) < MAX_TOTAL:
            keep.append(folder)
            continue
        try:
            for child in folder.iterdir():
                if child.is_file():
                    child.unlink()
            folder.rmdir()
        except OSError:
            pass


def open_store() -> dict:
    try:
        import subprocess
        STORE.mkdir(parents=True, exist_ok=True)
        subprocess.Popen(["explorer", str(STORE)])
        return {"ok": True, "path": str(STORE)}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


def dispatch(action: str, payload: dict | None = None) -> dict:
    payload = payload or {}
    if action in ("list", "state"):
        return list_backups(payload.get("limit") or 100,
                            payload.get("path") or None,
                            payload.get("kind") or None)
    if action == "restore":
        return restore(str(payload.get("id") or ""))
    if action == "delete":
        return delete(str(payload.get("id") or ""))
    if action == "prune":
        prune()
        return {"ok": True, "message": "Histórico ajustado."}
    if action == "open":
        return open_store()
    return {"ok": False, "error": f"Ação desconhecida: {action}"}
