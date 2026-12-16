"""Shared wire identity and frozen probe assets for Kore gateway and quota probes.

Both the local gateway (``opennexus_gateway.py``) and quota probes build their
headers, session IDs, project hashes, and probe payloads through this module so
they speak the exact same wire identity as the official OpenCode CLI client.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import string
import subprocess
import sys
import threading
import time
from typing import Any

import kore_common

DEFAULT_UA_VERSION = "2.3.0"
MIN_UA_VERSION = (1, 18, 0)
MIN_REAL_TOOLS = 298

_B62 = string.digits + string.ascii_uppercase + string.ascii_lowercase
_SEMVER_RE = re.compile(r"(?:^|\s)v?(\d+\.\d+\.\d+)\b")

_SID_LOCK = threading.Lock()
_LAST_MS = 0
_COUNTER = 0

_UA_LOCK = threading.Lock()
_UA_VERSION: str | None = None

_PROJ_LOCK = threading.Lock()
_PROJECT_ID: str | None = None

_ASSETS_LOCK = threading.Lock()
_ASSETS_CACHE: dict[str, Any] | None = None


def _parse_semver(ver: str) -> tuple[int, int, int] | None:
    m = _SEMVER_RE.search(str(ver or "").strip())
    if not m:
        return None
    parts = m.group(1).split(".")
    try:
        return (int(parts[0]), int(parts[1]), int(parts[2]))
    except (ValueError, IndexError):
        return None


def ua_version(*, force_refresh: bool = False) -> str:
    """Resolve OpenCode client version for User-Agent (>= 1.18.0, fallback 2.3.0)."""
    global _UA_VERSION
    if _UA_VERSION and not force_refresh:
        return _UA_VERSION
    with _UA_LOCK:
        if _UA_VERSION and not force_refresh:
            return _UA_VERSION
        ver = ""
        for env_key in ("KORE_OPENCODE_UA_VERSION", "OPENLUMORA_OPENCODE_UA_VERSION"):
            raw = os.environ.get(env_key, "").strip()
            if raw:
                parsed = _parse_semver(raw)
                if parsed and parsed >= MIN_UA_VERSION:
                    ver = f"{parsed[0]}.{parsed[1]}.{parsed[2]}"
                    break
        if not ver:
            cli = kore_common.find_kore_cli()
            if cli:
                try:
                    out = subprocess.run(
                        [cli, "--version"],
                        capture_output=True,
                        text=True,
                        timeout=5,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                    if out.returncode == 0:
                        parsed = _parse_semver(out.stdout)
                        if parsed and parsed >= MIN_UA_VERSION:
                            ver = f"{parsed[0]}.{parsed[1]}.{parsed[2]}"
                except Exception:  # noqa: BLE001
                    ver = ""
        _UA_VERSION = ver or DEFAULT_UA_VERSION
        return _UA_VERSION


def wire_session_id(*, now_ms: int | None = None) -> str:
    """Build official 30-char OpenCode descending SessionID.

    Format: ``ses_`` + 12 hex digits of the 48-bit bitwise complement of
    ``val = (ms_epoch << 12) | counter`` + 14 random ``[0-9A-Za-z]`` chars.
    Must be fresh per request; raw uncomplemented ms is rejected by the gateway.
    """
    global _LAST_MS, _COUNTER
    ms = int(now_ms) if now_ms is not None else int(time.time() * 1000)
    with _SID_LOCK:
        if ms <= _LAST_MS:
            ms = _LAST_MS
            _COUNTER = (_COUNTER % 0xFFF) + 1
        else:
            _LAST_MS = ms
            _COUNTER = 1
        cnt = _COUNTER
    val = ((ms << 12) | cnt) & 0xFFFFFFFFFFFF
    inv = (~val) & 0xFFFFFFFFFFFF
    tail = "".join(secrets.choice(_B62) for _ in range(14))
    return f"ses_{inv:012x}{tail}"


def project_id(directory: str | Path | None = None) -> str:
    """Return process-stable 40-char hex ``sha1('directory:<path>')``."""
    global _PROJECT_ID
    if directory is not None:
        raw_dir = str(directory)
        return hashlib.sha1(f"directory:{raw_dir}".encode("utf-8")).hexdigest()
    if _PROJECT_ID:
        return _PROJECT_ID
    with _PROJ_LOCK:
        if _PROJECT_ID:
            return _PROJECT_ID
        wire_dir = (
            os.environ.get("KORE_WIRE_DIRECTORY", "").strip()
            or os.environ.get("OPENLUMORA_WIRE_DIRECTORY", "").strip()
        )
        if not wire_dir:
            try:
                wire_dir = os.getcwd()
            except OSError:
                wire_dir = str(Path.home())
        _PROJECT_ID = hashlib.sha1(f"directory:{wire_dir}".encode("utf-8")).hexdigest()
        return _PROJECT_ID


def wire_headers(
    *,
    auth: str = "public",
    sid: str | None = None,
    project: str | None = None,
    include_opencode_identity: bool = True,
) -> dict[str, str]:
    """Build wire headers matching the official OpenCode CLI client."""
    hdrs: dict[str, str] = {
        "Content-Type": "application/json",
        "Accept": "*/*",
    }
    if include_opencode_identity:
        session = (sid or "").strip() or wire_session_id()
        proj = (project or "").strip() or project_id()
        hdrs["User-Agent"] = f"opencode/local/{ua_version()}/cli"
        hdrs["x-opencode-session-id"] = session
        hdrs["x-opencode-session"] = session
        hdrs["x-session-affinity"] = session
        hdrs["x-session-id"] = session
        hdrs["x-opencode-project"] = proj
        hdrs["x-opencode-client"] = "cli"
    if auth:
        clean_auth = auth.strip()
        if clean_auth.lower().startswith("bearer "):
            hdrs["Authorization"] = clean_auth
        else:
            hdrs["Authorization"] = f"Bearer {clean_auth}"
    return hdrs


# ---------------------------------------------------------------- frozen assets
def _assets_dir() -> Path:
    env_dir = os.environ.get("KORE_WIRE_ASSETS_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        frozen_dir = Path(sys._MEIPASS) / "wire_assets"
        if frozen_dir.is_dir():
            return frozen_dir
    return Path(__file__).resolve().parent / "wire_assets"


def clear_assets_cache() -> None:
    global _ASSETS_CACHE
    with _ASSETS_LOCK:
        _ASSETS_CACHE = None


def load_assets(*, force_reload: bool = False) -> dict[str, Any]:
    """Load and cache frozen wire probe assets (tools, system head, <env> block)."""
    global _ASSETS_CACHE
    if _ASSETS_CACHE is not None and not force_reload:
        return _ASSETS_CACHE
    with _ASSETS_LOCK:
        if _ASSETS_CACHE is not None and not force_reload:
            return _ASSETS_CACHE
        base = _assets_dir()
        tools_path = base / "assets_tools.json"
        head_path = base / "assets_head.txt"
        env_path = base / "assets_env.txt"

        tools: list[Any] = []
        if tools_path.is_file():
            try:
                parsed = json.loads(tools_path.read_text(encoding="utf-8"))
                if isinstance(parsed, list):
                    tools = parsed
            except (OSError, ValueError):
                tools = []

        head = ""
        if head_path.is_file():
            try:
                head = head_path.read_text(encoding="utf-8").strip()
            except OSError:
                head = ""

        env_block = ""
        if env_path.is_file():
            try:
                env_block = env_path.read_text(encoding="utf-8").strip()
            except OSError:
                env_block = ""

        _ASSETS_CACHE = {
            "dir": str(base),
            "tools": tools,
            "tools_count": len(tools),
            "head": head,
            "env": env_block,
            "complete": len(tools) >= MIN_REAL_TOOLS and bool(head) and bool(env_block),
        }
        return _ASSETS_CACHE


def assets_status() -> dict[str, Any]:
    """Return metadata about frozen probe assets without dumping the full tools list."""
    data = load_assets()
    return {
        "dir": data["dir"],
        "tools_count": data["tools_count"],
        "has_head": bool(data["head"]),
        "has_env": bool(data["env"]),
        "complete": bool(data["complete"]),
    }


def build_probe_payload(model: str) -> dict[str, Any]:
    """Build the validated quota probe payload (stream=true + official body shape)."""
    assets = load_assets()
    sys_parts = [p for p in (assets["head"], assets["env"]) if p]
    messages: list[dict[str, Any]] = []
    if sys_parts:
        messages.append({"role": "system", "content": "\n\n".join(sys_parts)})
    messages.append({"role": "user", "content": "hi"})
    payload: dict[str, Any] = {
        "model": model,
        "stream": True,
        "messages": messages,
    }
    if assets["tools"]:
        payload["tools"] = assets["tools"]
    return payload


def ensure_wire_body_shape(payload: dict[str, Any]) -> dict[str, Any]:
    """Ensure primary opencode.ai chat payloads preserve system head + <env> + frozen tools."""
    if not isinstance(payload, dict):
        return payload
    assets = load_assets()
    head = str(assets.get("head") or "").strip()
    env_block = str(assets.get("env") or "").strip()
    frozen_tools = assets.get("tools") if isinstance(assets.get("tools"), list) else []

    out = dict(payload)
    msgs = list(out.get("messages") or []) if isinstance(out.get("messages"), list) else []

    if head or env_block:
        if msgs and isinstance(msgs[0], dict) and str(msgs[0].get("role") or "").lower() in ("system", "developer"):
            m0 = dict(msgs[0])
            raw_content = m0.get("content")
            if isinstance(raw_content, str):
                txt = raw_content.lstrip()
                if head and not txt.startswith(head):
                    txt = f"{head}\n\n{txt}" if txt else head
                if env_block and ("<env>" not in txt or "</env>" not in txt):
                    txt = f"{txt}\n\n{env_block}" if txt else env_block
                m0["content"] = txt
                msgs[0] = m0
        else:
            sys_parts = [p for p in (head, env_block) if p]
            if sys_parts:
                msgs.insert(0, {"role": "system", "content": "\n\n".join(sys_parts)})
        out["messages"] = msgs

    cur_tools = out.get("tools")
    cur_count = len(cur_tools) if isinstance(cur_tools, list) else 0
    if len(frozen_tools) >= MIN_REAL_TOOLS and cur_count < MIN_REAL_TOOLS:
        out["tools"] = frozen_tools

    return out
