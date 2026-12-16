"""Read-only SQLite watcher for OpenCode free-limit walls in opencode.db."""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import time
from typing import Any

from ouc_common import opencode_db_path

DEFAULT_LOOKBACK_SECONDS = 30 * 60
_WALL_QUERY = """
SELECT session_id, type, time_created, data
FROM session_message
WHERE time_created > ?
  AND (
    data LIKE '%provider.free-limit%'
    OR data LIKE '%FreeUsageLimitError%'
    OR data LIKE '%Free usage limit%'
    OR data LIKE '%mensagens gratuitas%'
    OR data LIKE '%serão redefinidas%'
    OR data LIKE '%free messages%'
    OR (type = 'idle' AND data LIKE '%"outcome":"failed"%')
  )
ORDER BY time_created ASC
"""


def _is_free_limit_row(msg_type: str, raw_data: str) -> bool:
    text = str(raw_data or "")
    low = text.lower()
    if (
        "provider.free-limit" in text
        or "freeusagelimiterror" in low
        or "free usage limit" in low
        or "mensagens gratuitas" in low
        or "serão redefinidas" in low
        or "free messages for today" in low
    ):
        return True
    if msg_type in ("idle", "assistant"):
        try:
            payload = json.loads(text)
            if isinstance(payload, dict):
                err = payload.get("error") or {}
                if isinstance(err, dict):
                    etype = str(err.get("type") or "").lower()
                    emsg = str(err.get("message") or "").lower()
                    if (
                        "free-limit" in etype
                        or "free usage limit" in emsg
                        or "mensagens gratuitas" in emsg
                        or "rate limit" in emsg
                    ):
                        return True
        except (ValueError, TypeError):
            pass
    return False


def _ignored_test_sessions() -> set[str]:
    try:
        import ip_probe
        return set(ip_probe.test_chats())
    except Exception:
        return set()


def poll_db_walls(
    state: dict[str, Any],
    *,
    db_path: Path | None = None,
    lookback_seconds: int = DEFAULT_LOOKBACK_SECONDS,
    now_ms: int | None = None,
    ignore_sessions: set[str] | None = None,
) -> tuple[bool, list[str], int]:
    """Scan opencode.db (read-only) for new free-limit walls since state['wall_seen_ms'].

    Updates state['wall_seen_ms'] and state['wall_seen_sessions'] in place.
    Returns (wall_found, session_ids, latest_wall_ms).
    """
    path = db_path if db_path is not None else opencode_db_path()
    if not path or not path.is_file():
        return False, [], int(state.get("wall_seen_ms", 0) or 0)

    current_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    since_ms = int(state.get("wall_seen_ms", 0) or 0)
    if since_ms <= 0:
        since_ms = max(0, current_ms - int(lookback_seconds) * 1000)

    ignored = ignore_sessions if ignore_sessions is not None else _ignored_test_sessions()
    seen_sessions = state.get("wall_seen_sessions")
    if not isinstance(seen_sessions, dict):
        seen_sessions = {}

    uri = f"file:{path.as_posix()}?mode=ro"
    rows: list[tuple[Any, Any, Any, Any]] = []
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=3.0)
        rows = conn.execute(_WALL_QUERY, (since_ms,)).fetchall()
    except sqlite3.Error:
        return False, [], since_ms
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    max_ms = since_ms
    hit_sessions: list[str] = []
    wall_found = False

    for sid_raw, msg_type_raw, created_raw, data_raw in rows:
        sid = str(sid_raw or "").strip()
        msg_type = str(msg_type_raw or "").strip()
        try:
            created_ms = int(created_raw or 0)
        except (TypeError, ValueError):
            created_ms = 0
        if created_ms > max_ms:
            max_ms = created_ms
        if not sid or sid in ignored:
            continue
        if not _is_free_limit_row(msg_type, str(data_raw or "")):
            continue
        last_sid_ms = int(seen_sessions.get(sid, 0) or 0)
        if created_ms <= last_sid_ms:
            continue
        seen_sessions[sid] = created_ms
        wall_found = True
        if sid not in hit_sessions:
            hit_sessions.append(sid)

    state["wall_seen_ms"] = max_ms
    # Keep seen_sessions bounded to recent 200 entries
    if len(seen_sessions) > 200:
        ordered = sorted(seen_sessions.items(), key=lambda kv: int(kv[1] or 0), reverse=True)[:200]
        seen_sessions = dict(ordered)
    state["wall_seen_sessions"] = seen_sessions
    if wall_found:
        state["last_wall_at"] = int(max_ms // 1000) if max_ms > 10_000_000_000 else int(max_ms)

    return wall_found, hit_sessions, max_ms
