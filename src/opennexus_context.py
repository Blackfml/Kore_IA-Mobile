"""Pure, idempotent request context sanitization for the local OpenAI gateway.

Every public function returns a sanitized copy and never raises on malformed
input — unexpected payloads are returned unchanged.
"""
from __future__ import annotations

import copy
import json
from typing import Any

DEFAULT_CAPS: dict[str, int] = {
    "max_tokens": 4096,
    "tool_arg_chars": 16_000,
    "system_chars": 64_000,
}

_REASONING_KEYS = (
    "reasoning_effort",
    "reasoning",
    "reasoning_summary",
    "thinking",
    "thinking_budget",
)


def strip_reasoning(payload: Any) -> Any:
    """Remove reasoning-only parameters that free upstream models often reject."""
    if not isinstance(payload, dict):
        return payload
    out = dict(payload)
    for k in _REASONING_KEYS:
        out.pop(k, None)
    return out


def clamp_max_tokens(payload: Any, cap: int = DEFAULT_CAPS["max_tokens"]) -> Any:
    """Clamp max_tokens / max_completion_tokens to a safe positive upper bound."""
    if not isinstance(payload, dict):
        return payload
    try:
        limit = max(64, int(cap))
    except (TypeError, ValueError):
        return payload
    out = dict(payload)
    for key in ("max_tokens", "max_completion_tokens"):
        if key in out:
            try:
                val = int(out[key])
                if val > limit:
                    out[key] = limit
                elif val <= 0:
                    out[key] = limit
            except (TypeError, ValueError):
                out[key] = limit
    if "max_tokens" not in out and "max_completion_tokens" not in out:
        out["max_tokens"] = limit
    return out


def _truncate_str(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    suffix = "\n[truncated]"
    keep = max(0, max_chars - len(suffix))
    return text[:keep] + suffix


def _truncate_system_preserving_markers(text: str, max_chars: int) -> str:
    """Truncate oversized system text while preserving line 1 and any <env>...</env> block."""
    if len(text) <= max_chars:
        return text
    env_start = text.find("<env>")
    env_end = text.find("</env>", env_start) if env_start >= 0 else -1
    if env_start >= 0 and env_end > env_start:
        env_block = text[env_start : env_end + len("</env>")]
        marker = "\n[truncated]\n"
        budget = max_chars - len(env_block) - len(marker)
        if budget > 64:
            head_keep = min(budget, env_start)
            return text[:head_keep].rstrip() + marker + env_block
    return _truncate_str(text, max_chars)


def limit_tool_arguments(payload: Any, max_chars: int = DEFAULT_CAPS["tool_arg_chars"]) -> Any:
    """Truncate oversized tool call arguments and tool result strings in messages."""
    if not isinstance(payload, dict):
        return payload
    msgs = payload.get("messages")
    if not isinstance(msgs, list):
        return payload
    try:
        limit = max(256, int(max_chars))
    except (TypeError, ValueError):
        return payload

    out = dict(payload)
    new_msgs: list[Any] = []
    for msg in msgs:
        if not isinstance(msg, dict):
            new_msgs.append(msg)
            continue
        m = dict(msg)
        role = str(m.get("role") or "").lower()
        if role == "tool" and isinstance(m.get("content"), str) and len(m["content"]) > limit:
            m["content"] = _truncate_str(m["content"], limit)
        tcalls = m.get("tool_calls")
        if isinstance(tcalls, list):
            new_tcalls = []
            for tc in tcalls:
                if not isinstance(tc, dict):
                    new_tcalls.append(tc)
                    continue
                tc_copy = dict(tc)
                fn = tc_copy.get("function")
                if isinstance(fn, dict):
                    fn_copy = dict(fn)
                    args = fn_copy.get("arguments")
                    if isinstance(args, str) and len(args) > limit:
                        fn_copy["arguments"] = _truncate_str(args, limit)
                    elif isinstance(args, (dict, list)):
                        encoded = json.dumps(args, ensure_ascii=False)
                        if len(encoded) > limit:
                            fn_copy["arguments"] = _truncate_str(encoded, limit)
                    tc_copy["function"] = fn_copy
                new_tcalls.append(tc_copy)
            m["tool_calls"] = new_tcalls
        new_msgs.append(m)
    out["messages"] = new_msgs
    return out


def dedupe_catalog(items: Any) -> Any:
    """Deduplicate a list of model dicts or tool definitions preserving order."""
    if not isinstance(items, list):
        return items
    seen: set[str] = set()
    out: list[Any] = []
    for item in items:
        key: str | None = None
        if isinstance(item, str):
            key = item.strip().lower()
        elif isinstance(item, dict):
            if isinstance(item.get("id"), str) and item["id"].strip():
                key = "id:" + item["id"].strip().lower()
            elif isinstance(item.get("function"), dict) and isinstance(item["function"].get("name"), str):
                key = "fn:" + item["function"]["name"].strip().lower()
            elif isinstance(item.get("name"), str) and item["name"].strip():
                key = "name:" + item["name"].strip().lower()
        if key is not None:
            if key in seen:
                continue
            seen.add(key)
        out.append(item)
    return out


def cap_system(payload: Any, max_chars: int = DEFAULT_CAPS["system_chars"]) -> Any:
    """Cap combined system/developer prompt text to max_chars without dropping order."""
    if not isinstance(payload, dict):
        return payload
    msgs = payload.get("messages")
    if not isinstance(msgs, list):
        return payload
    try:
        limit = max(512, int(max_chars))
    except (TypeError, ValueError):
        return payload

    out = dict(payload)
    remaining = limit
    new_msgs: list[Any] = []
    for msg in msgs:
        if not isinstance(msg, dict):
            new_msgs.append(msg)
            continue
        role = str(msg.get("role") or "").lower()
        if role not in ("system", "developer"):
            new_msgs.append(msg)
            continue
        m = dict(msg)
        content = m.get("content")
        if isinstance(content, str):
            if len(content) > remaining:
                m["content"] = _truncate_system_preserving_markers(content, remaining) if remaining > 32 else ""
                remaining = 0
            else:
                remaining -= len(content)
        new_msgs.append(m)
    out["messages"] = new_msgs
    return out


def strip_tools_for_fallback(payload: Any) -> Any:
    """Remove tool schemas/calls before keyless fallbacks with small prompt limits."""
    if not isinstance(payload, dict):
        return payload
    out = dict(payload)
    for key in ("tools", "tool_choice", "parallel_tool_calls", "functions", "function_call"):
        out.pop(key, None)
    msgs = out.get("messages")
    if isinstance(msgs, list):
        clean: list[Any] = []
        for msg in msgs:
            if not isinstance(msg, dict):
                clean.append(msg)
                continue
            m = dict(msg)
            m.pop("tool_calls", None)
            clean.append(m)
        out["messages"] = clean
    return out


def compact_for_small_context(payload: Any, max_chars: int = 14_000) -> Any:
    """Fit a payload into keyless backends with small prompt limits (e.g. Pollinations)."""
    if not isinstance(payload, dict):
        return payload
    out = strip_tools_for_fallback(payload)
    out = cap_system(out, min(6_000, max(1_000, max_chars // 2)))
    msgs = out.get("messages")
    if not isinstance(msgs, list):
        return out

    def _content_len(msg: Any) -> int:
        if not isinstance(msg, dict):
            return 0
        c = msg.get("content")
        if isinstance(c, str):
            return len(c)
        if isinstance(c, list):
            return sum(len(str(p.get("text", ""))) if isinstance(p, dict) else 0 for p in c)
        return 0

    filtered: list[Any] = []
    for msg in msgs:
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role") or "").lower()
        if role == "tool":
            continue
        m = dict(msg)
        content = m.get("content")
        if isinstance(content, str) and len(content) > 4_000:
            m["content"] = _truncate_str(content, 4_000)
        filtered.append(m)

    def _size() -> int:
        return len(json.dumps({**out, "messages": filtered}, ensure_ascii=False))

    while _size() > max_chars and len(filtered) > 1:
        last_user = max((i for i, m in enumerate(filtered) if str(m.get("role") or "").lower() == "user"), default=-1)
        drop = next((i for i, m in enumerate(filtered) if i != last_user and str(m.get("role") or "").lower() not in ("system", "developer")), None)
        if drop is None:
            break
        filtered.pop(drop)

    if _size() > max_chars:
        last_user = next((m for m in reversed(filtered) if str(m.get("role") or "").lower() == "user"), None)
        if last_user is not None and _content_len(last_user) > 2_000:
            last_user["content"] = _truncate_str(str(last_user.get("content") or ""), max(1_000, max_chars // 2))

    out["messages"] = filtered
    return out


def degrade_images(payload: Any) -> Any:
    """Convert multimodal image_url parts into plain text notes for text-only fallback."""
    if not isinstance(payload, dict):
        return payload
    msgs = payload.get("messages")
    if not isinstance(msgs, list):
        return payload
    out = copy.deepcopy(payload)
    for msg in out["messages"]:
        if not isinstance(msg, dict):
            continue
        content = msg.get("content")
        if not isinstance(content, list):
            continue
        parts: list[str] = []
        changed = False
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict):
                ptype = str(part.get("type") or "").lower()
                if ptype in ("text", "input_text", "output_text") and isinstance(part.get("text"), str):
                    parts.append(part["text"])
                elif ptype in ("image_url", "input_image", "image"):
                    parts.append("[image omitted in fallback mode]")
                    changed = True
        if changed:
            msg["content"] = "\n".join(p for p in parts if p).strip() or "[image omitted in fallback mode]"
    return out


def sanitize(payload: Any, caps: dict[str, Any] | None = None) -> Any:
    """Apply the full idempotent context sanitization pipeline to a chat payload."""
    if not isinstance(payload, dict):
        return payload
    cfg = dict(DEFAULT_CAPS)
    if isinstance(caps, dict):
        for k in DEFAULT_CAPS:
            if k in caps:
                try:
                    cfg[k] = int(caps[k])
                except (TypeError, ValueError):
                    pass
    try:
        out = strip_reasoning(payload)
        out = clamp_max_tokens(out, cfg["max_tokens"])
        out = limit_tool_arguments(out, cfg["tool_arg_chars"])
        out = cap_system(out, cfg["system_chars"])
        if isinstance(out.get("tools"), list):
            out = dict(out)
            out["tools"] = dedupe_catalog(out["tools"])
        return out
    except Exception:  # noqa: BLE001
        return payload
