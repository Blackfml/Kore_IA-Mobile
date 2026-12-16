"""Per-project durable memory store and idempotent <learned_memory> gateway injector."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import threading
import time
from typing import Any
import unicodedata

import kore_common
import ouc_common

MEMORY_BEGIN = "<learned_memory>"
MEMORY_END = "</learned_memory>"
_MEMORY_BLOCK_RE = re.compile(
    r"\n*" + re.escape(MEMORY_BEGIN) + r".*?" + re.escape(MEMORY_END) + r"\n*",
    re.S,
)
_WORKDIR_RE = re.compile(r"^\s*Working directory:\s*(.+)$", re.M)
_DIRECTIVE_RE = re.compile(r"^\s*#(memoria|memory)\s*:\s*(.+)$", re.I)
_AUTOLEARN_RE = re.compile(r"<memory>\s*(.*?)\s*</memory>", re.I | re.S)

MAX_ENTRY_CHARS = 240
MAX_BLOCK_CHARS = 1800
_MAX_SCAN_BYTES = 65536
_MAX_AUTOLEARN_PER_TURN = 5
_MIN_AUTOLEARN_CHARS = 8
_HEADER_LINE = (
    "Contexto durável deste projeto "
    "(decisões e preferências já estabelecidas; use para ir direto ao ponto):"
)

_LOCK = threading.RLock()


def _memory_dir() -> Path:
    return kore_common.MEMORY_DIR


def _index_file() -> Path:
    return _memory_dir() / "index.json"


def _project_file(key: str) -> Path:
    safe = re.sub(r"[^a-zA-Z0-9_-]", "", str(key or "global"))[:32] or "global"
    return _memory_dir() / f"{safe}.json"


def _normalize_text(text: str) -> str:
    collapsed = " ".join(str(text or "").split())
    norm = unicodedata.normalize("NFC", collapsed).strip()
    if len(norm) > MAX_ENTRY_CHARS:
        norm = norm[: MAX_ENTRY_CHARS - 1].rstrip() + "…"
    return norm


def _project_key_and_name(path: str) -> tuple[str, str, str]:
    clean = str(path or "").strip().strip('"').strip("'").rstrip("/\\")
    if not clean:
        return "global", "global", ""
    # Caminhos Windows chegam ao gateway mesmo quando o daemon roda no Linux;
    # Path() usa semântica POSIX e não extrai o nome de "C:\\...\\Projeto".
    name = (PureWindowsPath(clean).name if "\\" in clean else Path(clean).name) or clean
    norm = clean.replace("\\", "/").casefold()
    key = hashlib.sha1(norm.encode("utf-8")).hexdigest()[:12]
    return key, name, clean


def _extract_text(content: Any, limit: int = _MAX_SCAN_BYTES) -> str:
    if isinstance(content, str):
        return content[:limit]
    if isinstance(content, list):
        parts: list[str] = []
        total = 0
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                chunk = item["text"]
                remain = limit - total
                if remain <= 0:
                    break
                parts.append(chunk[:remain])
                total += min(len(chunk), remain)
        return "\n".join(parts)
    return ""


def _write_debug_sample(sys_text: str) -> None:
    if os.environ.get("KORE_MEMORY_DEBUG") != "1":
        return
    try:
        sample_path = ouc_common.LANE_DIR / "memory_sample.txt"
        kore_common.atomic_write_text(sample_path, sys_text[:4096])
    except OSError:
        pass


def _project_info_from_payload(payload: dict[str, Any]) -> tuple[str, str, str]:
    if not isinstance(payload, dict):
        return "global", "global", ""

    meta = payload.get("metadata")
    if isinstance(meta, dict):
        directory = meta.get("directory")
        if isinstance(directory, str) and directory.strip():
            return _project_key_and_name(directory)

    msgs = payload.get("messages")
    if isinstance(msgs, list):
        for msg in msgs:
            if not isinstance(msg, dict):
                continue
            role = str(msg.get("role") or "").lower()
            if role in ("system", "developer"):
                text = _extract_text(msg.get("content"), limit=_MAX_SCAN_BYTES)
                if text:
                    _write_debug_sample(text)
                    m = _WORKDIR_RE.search(text)
                    if m:
                        return _project_key_and_name(m.group(1))
                break

    return "global", "global", ""


def project_from_payload(payload: dict[str, Any]) -> tuple[str, str]:
    """Extract (project_key, project_name) from payload metadata or first system message."""
    key, name, _path = _project_info_from_payload(payload)
    return key, name


def _load_project_raw(key: str) -> dict[str, Any]:
    pf = _project_file(key)
    try:
        if pf.is_file():
            raw = json.loads(pf.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                raw_entries = raw.get("entries")
                entries_list = [e for e in raw_entries if isinstance(e, dict) and e.get("text")] if isinstance(raw_entries, list) else []
                return {
                    "key": str(raw.get("key") or key),
                    "name": str(raw.get("name") or key),
                    "path": str(raw.get("path") or ""),
                    "entries": entries_list,
                }
    except (OSError, ValueError):
        pass
    return {"key": key, "name": key, "path": "", "entries": []}


def _sort_entries(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        items,
        key=lambda e: (-float(e.get("at") or 0.0), -int(e.get("hits") or 0)),
    )


def _rebuild_index_locked() -> dict[str, dict[str, Any]]:
    mdir = _memory_dir()
    idx: dict[str, dict[str, Any]] = {}
    if mdir.is_dir():
        for pf in sorted(mdir.glob("*.json")):
            if pf.name == "index.json":
                continue
            try:
                raw = json.loads(pf.read_text(encoding="utf-8"))
                if not isinstance(raw, dict):
                    continue
                key = str(raw.get("key") or pf.stem)
                ents = raw.get("entries") if isinstance(raw.get("entries"), list) else []
                updated = max((float(e.get("at") or 0.0) for e in ents if isinstance(e, dict)), default=pf.stat().st_mtime)
                idx[key] = {
                    "name": str(raw.get("name") or key),
                    "path": str(raw.get("path") or ""),
                    "updated": updated,
                }
            except (OSError, ValueError):
                continue
    try:
        kore_common.atomic_write_json(_index_file(), idx)
    except OSError:
        pass
    return idx


def _load_index_locked() -> dict[str, dict[str, Any]]:
    idx_file = _index_file()
    try:
        if idx_file.is_file():
            raw = json.loads(idx_file.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return {str(k): dict(v) for k, v in raw.items() if isinstance(v, dict)}
    except (OSError, ValueError):
        pass
    return _rebuild_index_locked()


def _save_project_and_index_locked(doc: dict[str, Any]) -> None:
    """Persist project file first, then index.json atomically."""
    key = doc["key"]
    kore_common.atomic_write_json(_project_file(key), doc)
    idx = _load_index_locked()
    ents = doc.get("entries") or []
    updated = max((float(e.get("at") or 0.0) for e in ents), default=time.time())
    idx[key] = {
        "name": doc.get("name") or key,
        "path": doc.get("path") or "",
        "updated": updated,
    }
    kore_common.atomic_write_json(_index_file(), idx)


def _max_entries_limit() -> int:
    try:
        val = int(kore_common.load_settings().get("memory_max_entries", 25))
        return max(1, min(val, 200))
    except (TypeError, ValueError):
        return 25


def _max_injected_limit() -> int:
    try:
        val = int(kore_common.load_settings().get("memory_max_injected", 15))
        return max(1, min(val, 100))
    except (TypeError, ValueError):
        return 15


def add(key: str, name: str, path: str, text: str, source: str = "manual") -> dict[str, Any]:
    """Add or refresh a durable memory entry for a project."""
    norm = _normalize_text(text)
    if not norm:
        return {"ok": False, "error": "Texto de memória vazio."}

    clean_key = str(key or "global").strip() or "global"
    clean_name = str(name or clean_key).strip() or clean_key
    clean_path = str(path or "").strip()
    now = time.time()
    cap = _max_entries_limit()

    with _LOCK:
        doc = _load_project_raw(clean_key)
        doc["key"] = clean_key
        if clean_name and (doc.get("name") in ("", clean_key) or clean_name != clean_key):
            doc["name"] = clean_name
        if clean_path:
            doc["path"] = clean_path

        ents = list(doc.get("entries") or [])
        target_cf = norm.casefold()
        deduped = False
        for e in ents:
            if str(e.get("text") or "").casefold() == target_cf:
                e["text"] = norm
                e["at"] = now
                deduped = True
                break

        if not deduped:
            ents.append({
                "text": norm,
                "at": now,
                "hits": 0,
                "source": str(source or "manual"),
            })

        ents = _sort_entries(ents)[:cap]
        doc["entries"] = ents
        _save_project_and_index_locked(doc)
        return {
            "ok": True,
            "deduped": deduped,
            "key": clean_key,
            "name": doc["name"],
            "count": len(ents),
        }


def entries(key: str) -> list[dict[str, Any]]:
    """Return sorted memory entries for a project."""
    with _LOCK:
        doc = _load_project_raw(key)
        return [dict(e) for e in _sort_entries(doc.get("entries") or [])]


def delete(key: str, index: int) -> dict[str, Any]:
    """Delete a memory entry by 0-based index from a project."""
    with _LOCK:
        doc = _load_project_raw(key)
        ents = _sort_entries(doc.get("entries") or [])
        if not isinstance(index, int) or index < 0 or index >= len(ents):
            return {"ok": False, "error": "Índice inválido."}
        removed = ents.pop(index)
        doc["entries"] = ents
        _save_project_and_index_locked(doc)
        return {"ok": True, "removed": removed.get("text", ""), "count": len(ents)}


def clear(key: str | None) -> dict[str, Any]:
    """Clear memory entries for one project, or all projects when key is None."""
    with _LOCK:
        if key is None:
            mdir = _memory_dir()
            if mdir.is_dir():
                for pf in list(mdir.glob("*.json")):
                    try:
                        pf.unlink(missing_ok=True)
                    except OSError:
                        pass
            kore_common.atomic_write_json(_index_file(), {})
            return {"ok": True, "cleared": "all"}

        pf = _project_file(key)
        try:
            pf.unlink(missing_ok=True)
        except OSError:
            pass
        idx = _load_index_locked()
        idx.pop(key, None)
        kore_common.atomic_write_json(_index_file(), idx)
        return {"ok": True, "cleared": key}


def _render_with_count(key: str, max_entries: int, max_chars: int) -> tuple[str, int]:
    with _LOCK:
        doc = _load_project_raw(key)
        ents = _sort_entries(doc.get("entries") or [])
        if not ents or max_entries <= 0:
            return "", 0

        proj_name = doc.get("name") or key
        prefix = f"{MEMORY_BEGIN}\n{_HEADER_LINE}\n"
        suffix = f"\n{MEMORY_END}"
        selected_lines: list[str] = []
        selected_indices: list[int] = []

        for idx_i, entry in enumerate(ents[:max_entries]):
            line = f"- [{proj_name}] {entry['text']}"
            candidate_body = "\n".join(selected_lines + [line])
            candidate_total = len(prefix) + len(candidate_body) + len(suffix)
            if candidate_total > max_chars:
                break
            selected_lines.append(line)
            selected_indices.append(idx_i)

        if not selected_lines:
            return "", 0

        for idx_i in selected_indices:
            ents[idx_i]["hits"] = int(ents[idx_i].get("hits") or 0) + 1
        doc["entries"] = ents
        try:
            kore_common.atomic_write_json(_project_file(doc["key"]), doc)
        except OSError:
            pass

        block = f"{prefix}" + "\n".join(selected_lines) + f"{suffix}"
        return block, len(selected_lines)


def render(key: str, max_entries: int = 15, max_chars: int = MAX_BLOCK_CHARS) -> str:
    """Render the bounded <learned_memory> block for a project and increment hit counters."""
    block, _count = _render_with_count(key, max_entries=max_entries, max_chars=max_chars)
    return block


def apply_with_meta(payload: dict[str, Any], key: str) -> tuple[dict[str, Any], int]:
    """Idempotently inject <learned_memory> into system messages, returning (new_payload, injected_count)."""
    if not isinstance(payload, dict):
        return payload, 0
    msgs = payload.get("messages")
    if not isinstance(msgs, list):
        return payload, 0

    block, count = _render_with_count(key, max_entries=_max_injected_limit(), max_chars=MAX_BLOCK_CHARS)
    if not block:
        return payload, 0

    out = dict(payload)
    cleaned_msgs: list[Any] = []
    injected = False

    for msg in msgs:
        if not isinstance(msg, dict):
            cleaned_msgs.append(msg)
            continue
        m = dict(msg)
        role = str(m.get("role") or "").lower()
        content = m.get("content")
        if role in ("system", "developer") and isinstance(content, str):
            stripped = _MEMORY_BLOCK_RE.sub("\n", content).strip()
            if not injected:
                m["content"] = f"{stripped}\n\n{block}".strip() if stripped else block
                injected = True
            else:
                m["content"] = stripped
        cleaned_msgs.append(m)

    if not injected:
        cleaned_msgs.insert(0, {"role": "system", "content": block})

    out["messages"] = cleaned_msgs
    return out, count


def apply(payload: dict[str, Any], key: str) -> dict[str, Any]:
    """Idempotently inject <learned_memory> into the first system message without touching non-system roles."""
    out, _count = apply_with_meta(payload, key)
    return out


def _strip_directives_from_text(text: str) -> tuple[str, list[str]]:
    captured: list[str] = []
    kept: list[str] = []
    for line in text.splitlines():
        m = _DIRECTIVE_RE.match(line)
        if m:
            fact = m.group(2).strip()
            if fact:
                captured.append(fact)
            continue
        kept.append(line)
    return "\n".join(kept).strip(), captured


def consume(payload: dict[str, Any], settings: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Capture #memoria:/#memory: directives from the last user message without mutating input payload."""
    key, name, path = _project_info_from_payload(payload)
    meta: dict[str, Any] = {"key": key, "project": name, "path": path, "captured": 0, "injected": 0}
    if not isinstance(payload, dict):
        return payload, meta
    msgs = payload.get("messages")
    if not isinstance(msgs, list) or not msgs:
        return payload, meta

    last_user_idx = -1
    for idx_i in range(len(msgs) - 1, -1, -1):
        msg = msgs[idx_i]
        if isinstance(msg, dict) and str(msg.get("role") or "").lower() == "user":
            last_user_idx = idx_i
            break

    if last_user_idx < 0:
        return payload, meta

    target_msg = msgs[last_user_idx]
    content = target_msg.get("content")
    facts: list[str] = []
    new_content: Any = content

    if isinstance(content, str):
        cleaned, found = _strip_directives_from_text(content)
        facts.extend(found)
        new_content = cleaned
    elif isinstance(content, list):
        new_parts: list[Any] = []
        for part in content:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                cleaned, found = _strip_directives_from_text(part["text"])
                facts.extend(found)
                if found:
                    p_copy = dict(part)
                    p_copy["text"] = cleaned
                    new_parts.append(p_copy)
                else:
                    new_parts.append(part)
            else:
                new_parts.append(part)
        new_content = new_parts

    if not facts:
        return payload, meta

    saved_count = 0
    for fact in facts:
        res = add(key, name, path, fact, source="directive")
        if res.get("ok"):
            saved_count += 1

    new_msgs = list(msgs)
    updated_msg = dict(target_msg)
    updated_msg["content"] = new_content
    new_msgs[last_user_idx] = updated_msg
    out = dict(payload)
    out["messages"] = new_msgs
    meta["captured"] = saved_count
    return out, meta


def capture_autolearn(response_bytes: bytes, key: str, name: str, path: str) -> int:
    """Extract up to 5 <memory>...</memory> tags (>= 8 chars) from a non-streaming assistant reply."""
    try:
        obj = json.loads(response_bytes.decode("utf-8", errors="replace"))
    except (ValueError, TypeError):
        return 0
    if not isinstance(obj, dict):
        return 0
    choices = obj.get("choices")
    if not isinstance(choices, list) or not choices:
        return 0
    msg = choices[0].get("message") if isinstance(choices[0], dict) else None
    if not isinstance(msg, dict) or not isinstance(msg.get("content"), str):
        return 0

    captured = 0
    for match in _AUTOLEARN_RE.finditer(msg["content"]):
        if captured >= _MAX_AUTOLEARN_PER_TURN:
            break
        fact = _normalize_text(match.group(1))
        if len(fact) < _MIN_AUTOLEARN_CHARS:
            continue
        res = add(key, name, path, fact, source="autolearn")
        if res.get("ok"):
            captured += 1
    return captured


def listing(active_key: str | None = None) -> dict[str, Any]:
    """Return index of all projects and full active project detail."""
    with _LOCK:
        idx = _load_index_locked()
        projects = []
        for k, meta in idx.items():
            doc = _load_project_raw(k)
            ents = _sort_entries(doc.get("entries") or [])
            projects.append({
                "key": k,
                "name": str(meta.get("name") or doc.get("name") or k),
                "path": str(meta.get("path") or doc.get("path") or ""),
                "updated": float(meta.get("updated") or 0.0),
                "count": len(ents),
            })
        projects.sort(key=lambda p: (-float(p["updated"]), p["name"].casefold()))

        chosen_key = active_key if active_key else (projects[0]["key"] if projects else "global")
        doc = _load_project_raw(chosen_key)
        doc["entries"] = _sort_entries(doc.get("entries") or [])
        return {
            "ok": True,
            "max_entries": _max_entries_limit(),
            "projects": projects,
            "active": doc,
        }
