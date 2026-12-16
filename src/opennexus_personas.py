"""Per-request persona anchor helper for Kore's local gateway.

Reads an optional user-provided instruction file (``~/.config/opencode/AGENTS.md``)
when ``preset_id == 'active'`` and injects it idempotently inside a bounded anchor.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
from typing import Any

ANCHOR_BEGIN = "<active-persona-anchor>"
ANCHOR_END = "</active-persona-anchor>"
_ANCHOR_RE = re.compile(
    r"\n*" + re.escape(ANCHOR_BEGIN) + r".*?" + re.escape(ANCHOR_END) + r"\n*",
    re.S,
)
MAX_ANCHOR_CHARS = 3200


def _agents_md_path() -> Path:
    base = Path(os.environ["XDG_CONFIG_HOME"]) if os.environ.get("XDG_CONFIG_HOME") else (Path.home() / ".config")
    return base / "opencode" / "AGENTS.md"


def _read_active_global() -> tuple[str, str]:
    """Return (name, text) for the user's global AGENTS.md if present."""
    path = _agents_md_path()
    try:
        if path.is_file():
            txt = path.read_text(encoding="utf-8-sig", errors="replace").strip()
            if txt:
                return "AGENTS.md", txt
    except OSError:
        pass
    return "", ""


def _read_repo_preset() -> tuple[str, str]:
    """Return (name, text) for the built-in original preset if non-empty."""
    import opennexus_preset
    raw = getattr(opennexus_preset, "ORIGINAL_PRESET", None)
    if not raw:
        b = getattr(opennexus_preset, "PRESET_BYTES", b"")
        if isinstance(b, (bytes, bytearray)):
            raw = b.decode("utf-8", "replace")
    txt = str(raw or "").strip()
    if txt:
        return "Preset Original", txt
    return "", ""


def presets() -> list[dict[str, str]]:
    """List available persona presets that have non-empty instruction text."""
    out: list[dict[str, str]] = []
    g_name, g_text = _read_active_global()
    if g_text:
        out.append({"id": "active", "name": f"Ativo ({g_name})", "source": "global"})
    p_name, p_text = _read_repo_preset()
    if p_text:
        out.append({"id": "preset", "name": p_name, "source": "preset"})
    return out


def resolve(preset_id: str | None) -> str:
    """Resolve a persona preset identifier to its instruction text, or '' if absent."""
    pid = str(preset_id or "").strip()
    if not pid or pid.lower() in ("none", "off", "false", "0"):
        return ""
    if pid == "active":
        return _read_active_global()[1]
    if pid == "preset":
        return _read_repo_preset()[1]
    return ""


def anchor_block(text: str, max_chars: int = MAX_ANCHOR_CHARS) -> str:
    """Wrap instruction text inside a bounded persona anchor block."""
    clean = str(text or "").strip()
    if not clean:
        return ""
    clean = _ANCHOR_RE.sub("", clean).strip()
    if len(clean) > max_chars:
        clean = clean[: max(0, max_chars - 12)].rstrip() + "\n[truncated]"
    return f"{ANCHOR_BEGIN}\n{clean}\n{ANCHOR_END}"


def apply(payload: Any, preset_id: str | None) -> Any:
    """Idempotently inject the resolved persona anchor into a chat completions payload."""
    if not isinstance(payload, dict):
        return payload
    text = resolve(preset_id)
    if not text:
        return payload
    block = anchor_block(text)
    if not block:
        return payload

    msgs = payload.get("messages")
    if not isinstance(msgs, list):
        return payload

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
            stripped = _ANCHOR_RE.sub("\n", content).strip()
            if not injected:
                m["content"] = f"{stripped}\n\n{block}".strip() if stripped else block
                injected = True
            else:
                m["content"] = stripped
        cleaned_msgs.append(m)

    if not injected:
        cleaned_msgs.insert(0, {"role": "system", "content": block})

    out["messages"] = cleaned_msgs
    return out
