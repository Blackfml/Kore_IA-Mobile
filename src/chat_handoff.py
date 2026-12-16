"""Move a chat that hit OpenCode's free limit to a NEW chat that carries on with the work.

Since 2026-11-16 OpenCode's free tier counts the limit per chat, not only per IP: a chat that hit it stays
blocked on every new IP (seen on WARP, Tor, Proton and Norton), while a brand-new chat on the very same IP
works (tested: 40 messages in a row). Forks don't help: OpenCode sends the ORIGINAL chat's id as the
"session affinity" key for forks and for sub-agent chats (parentID ?? fork.sessionID ?? id).

So when a chat hits the limit, opennexus:
  1. reads that chat from OpenCode's database (read-only): the first request, the latest summary OpenCode
     wrote when it compacted the chat, and the latest messages + tools used;
  2. writes that into a short Markdown file (guard\\handoff\\<chat>.md);
  3. starts a new chat in the same folder, with the same model and agent, through OpenCode's own background
     service (so OpenCode Desktop shows it), with that file attached and a "carry on" message.

Nothing here talks to the internet by itself: the new chat goes through opennexus's proxy like any other.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from ouc_common import GUARD_DIR, SERVICE_PROXY_PORT, find_opencode_cli, opencode_db_path

# Enabled by default: OpenCode enforces free-tier limits per chat session ID AND per egress IP
# (plus client/session affinity headers). After rotating to a fresh IP, moving the conversation to a
# brand-new session with full extracted context (`session_message` + `session_part`) resumes seamlessly.
# Set OPENNEXUS_NEWCHAT=0 (or `new_chat_on_limit: false` in app_settings.json) to disable.
AVAILABLE = os.environ.get("OPENNEXUS_NEWCHAT", "1") != "0"
HANDOFF_DIR = GUARD_DIR / "handoff"
MAP_FILE = GUARD_DIR / "chat_moves.json"     # {new chat: {"from": old chat, "at": time, "root": first chat}}
# The message opennexus types into the new chat. Also how _stop_stale_continue() recognises our processes.
POINTER_PREFIX = "opennexus: "
POINTER_MSG = (
    "opennexus: este chat atingiu o limite gratuito do OpenCode (contado por sessão e por IP). "
    "O trabalho continua automaticamente no novo chat «{title}» com o novo IP e todo o contexto. "
    "Não execute mais nada aqui; responda apenas OK.\n"
    "opennexus: this chat hit OpenCode's free limit, which now counts each chat on its own. The work continues in "
    "the chat «{title}»: find it in the chat list. Don't do anything else here, just reply OK."
)
POINTER_MARK = "the work continues in the chat"   # lower-case piece of POINTER_MSG, to recognise it
CONTINUE_MSG = (
    "opennexus: the previous chat reached OpenCode's free limit, so the work continues here on a fresh session and IP. "
    "Read the attached handoff context file carefully and immediately continue from the exact point where it stopped — "
    "answer or execute the pending user request right away without asking for confirmation, keeping the user's language and style."
)
FIRST_MAX = 4000
PENDING_MAX = 6000
SUMMARY_MAX = 24000
RECENT_MAX = 28000
WAIT_NEW_CHAT = 45.0


# ------------------------------------------------------------------------------------------- reading the chat
def _db() -> sqlite3.Connection | None:
    db = opencode_db_path()
    if not db.is_file():
        return None
    try:
        return sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=3.0)
    except Exception:
        return None


def _json(text) -> dict:
    try:
        d = json.loads(text or "{}")
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def root_chat(session_id: str) -> str:
    """Sub-agent chats share their parent's limit key: the chat to move is the top-level one."""
    con = _db()
    if con is None:
        return session_id
    try:
        sid = session_id
        for _ in range(10):
            row = con.execute("SELECT parent_id FROM session_v2 WHERE id = ?", (sid,)).fetchone()
            if not row or not row[0]:
                return sid
            sid = str(row[0])
        return sid
    except Exception:
        return session_id
    finally:
        con.close()


def _session_parts(con: sqlite3.Connection, session_id: str) -> dict[str, list[dict]]:
    """Load OpenCode 2.x `session_part` rows grouped by `message_id` (graceful on older DBs)."""
    grouped: dict[str, list[dict]] = {}
    try:
        rows = con.execute(
            "SELECT message_id, type, data FROM session_part "
            "WHERE session_id = ? ORDER BY time_created ASC, ordinal ASC",
            (session_id,),
        ).fetchall()
    except sqlite3.Error:
        return grouped
    for mid, ptype, raw in rows:
        if not mid:
            continue
        part = _json(raw)
        if not part.get("type") and ptype:
            part["type"] = str(ptype)
        grouped.setdefault(str(mid), []).append(part)
    return grouped


def _extract_user_text(d: dict, parts: list[dict]) -> str:
    """Extract user prompt text across OpenCode 1.x (`d.text`) and 2.5.x (`metadata.displayText` / `session_part`)."""
    txt = str(d.get("text") or "").strip()
    if txt:
        return txt
    meta = d.get("metadata")
    if isinstance(meta, dict):
        disp = str(meta.get("displayText") or meta.get("text") or "").strip()
        if disp:
            return disp
    part_texts = [
        str(p.get("text") or "").strip()
        for p in parts
        if isinstance(p, dict) and p.get("type") == "text" and str(p.get("text") or "").strip()
    ]
    return "\n".join(part_texts).strip()


def _extract_assistant_parts(d: dict, parts: list[dict]) -> list[dict]:
    """Return assistant content parts from `session_part` (OpenCode 2.x) or `d.content` (legacy)."""
    if parts:
        return [p for p in parts if isinstance(p, dict)]
    legacy = d.get("content")
    if isinstance(legacy, list):
        return [p for p in legacy if isinstance(p, dict)]
    return []


def answers(session_id: str) -> int:
    """How many real answers the chat got (assistant rows with non-empty text/tool parts and no error). -1 if unknown."""
    con = _db()
    if con is None:
        return -1
    try:
        parts_by_msg = _session_parts(con, session_id)
        n = 0
        for mid, data in con.execute(
            "SELECT id, data FROM session_message WHERE session_id = ? AND type = 'assistant'",
            (session_id,),
        ):
            j = _json(data)
            if j.get("error"):
                continue
            aparts = _extract_assistant_parts(j, parts_by_msg.get(str(mid or ""), []))
            if any(
                (p.get("type") == "text" and str(p.get("text") or "").strip())
                or p.get("type") == "tool"
                for p in aparts
            ):
                n += 1
        return n
    except Exception:
        return -1
    finally:
        con.close()


def chat_info(session_id: str) -> dict | None:
    """{title, directory, agent, model (provider/model#variant)} or None when the chat isn't in the database."""
    con = _db()
    if con is None:
        return None
    try:
        row = con.execute("SELECT title, directory, agent, model, time_archived FROM session_v2 WHERE id = ?",
                          (session_id,)).fetchone()
    except Exception:
        row = None
    finally:
        con.close()
    if not row:
        return None
    title, directory, agent, model, archived = row
    m = _json(model)
    model_arg = ""
    if m.get("providerID") and m.get("id"):
        model_arg = f"{m['providerID']}/{m['id']}"
        if m.get("variant") and m.get("variant") != "default":
            model_arg += f"#{m['variant']}"
    return {"title": str(title or ""), "directory": str(directory or ""), "agent": str(agent or ""),
            "model": model_arg, "archived": bool(archived)}


def _short(text: str, n: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def _tool_line(part: dict) -> str:
    name = str(part.get("name") or "tool")
    st = part.get("state") if isinstance(part.get("state"), dict) else {}
    inp = st.get("input") if isinstance(st.get("input"), dict) else {}
    what = ""
    for key in ("description", "command", "code", "filePath", "path", "pattern", "url", "query", "prompt"):
        if inp.get(key):
            what = str(inp[key])
            break
    what = re.sub(r"\s+", " ", what)
    out_raw = str(st.get("output") or "").strip()
    out_snippet = ""
    if out_raw:
        out_clean = re.sub(r"\s+", " ", out_raw)
        out_snippet = f" -> {_short(out_clean, 140)}"
    base = f"{name}: {_short(what, 160)}" if what else name
    return base + out_snippet


def _messages(con: sqlite3.Connection, session_id: str) -> list[tuple[str, int, str, dict]]:
    rows = con.execute(
        "SELECT id, seq, type, data FROM session_message WHERE session_id = ? ORDER BY seq",
        (session_id,),
    ).fetchall()
    return [(str(mid or ""), int(seq), str(typ), _json(data)) for mid, seq, typ, data in rows]


def build_handoff(session_id: str, original_request: str = "") -> str:
    """Build the full Markdown handoff context (`session_message` + `session_part`) for the new chat."""
    info = chat_info(session_id)
    con = _db()
    if info is None or con is None:
        return ""
    try:
        msgs = _messages(con, session_id)
        parts_by_msg = _session_parts(con, session_id)
    except Exception:
        return ""
    finally:
        con.close()
    if not msgs:
        return ""

    first = original_request
    if not first:
        for mid, _seq, typ, d in msgs:
            if typ == "user":
                utxt = _extract_user_text(d, parts_by_msg.get(mid, []))
                if utxt and POINTER_MARK not in utxt.lower():
                    first = utxt
                    break

    summary, summary_seq = "", -1
    for _mid, seq, typ, d in msgs:
        if typ == "compaction" and str(d.get("summary") or "").strip():
            summary, summary_seq = str(d["summary"]), seq

    # Walk recent conversation after the last compaction summary and track whether the
    # latest real user prompt went unanswered because of the free-limit error.
    blocks: list[str] = []
    last_thought = ""
    last_user_prompt = ""
    last_user_answered = False

    for mid, seq, typ, d in msgs:
        mparts = parts_by_msg.get(mid, [])
        if typ == "user":
            text = _extract_user_text(d, mparts)
            if (
                text
                and text.lower() not in ("continue", CONTINUE_MSG.lower())
                and POINTER_MARK not in text.lower()
                and not text.lower().startswith("opennexus:")
            ):
                last_user_prompt = text
                last_user_answered = False
                if seq > summary_seq:
                    blocks.append(f"**User:** {_short(text, 3500)}")
        elif typ == "assistant":
            aparts = _extract_assistant_parts(d, mparts)
            texts, tools = [], []
            for part in aparts:
                if part.get("type") == "text" and str(part.get("text") or "").strip():
                    texts.append(str(part["text"]).strip())
                elif part.get("type") == "tool":
                    tools.append(_tool_line(part))
                elif part.get("type") == "reasoning" and str(part.get("text") or "").strip():
                    last_thought = str(part["text"]).strip()
            if not d.get("error") and (texts or tools):
                last_user_answered = True
            if seq > summary_seq:
                if texts:
                    blocks.append(f"**Assistant:** {_short(' '.join(texts), 3000)}")
                if tools:
                    line = "; ".join(_short(t, 220) for t in tools)
                    if blocks and blocks[-1].startswith("*Tools used:* ") and len(blocks[-1]) < 1800:
                        blocks[-1] += "; " + line
                    else:
                        blocks.append("*Tools used:* " + line)
        elif typ == "synthetic" and seq > summary_seq:
            text = str(d.get("text") or "")
            m = re.search(r'description="([^"]*)"', text)
            if m:
                blocks.append(f"*Sub-agent finished:* {_short(m.group(1), 200)}")

    recent: list[str] = []
    size = 0
    for b in reversed(blocks):
        if size + len(b) > RECENT_MAX:
            recent.append("*(older messages left out)*")
            break
        recent.append(b)
        size += len(b)
    recent.reverse()

    title = info["title"] or "the previous chat"
    directory = info.get("directory") or ""
    out = [
        "# Continuing an earlier chat (seamless limit handoff)",
        "",
        f"Kore opened this new session automatically after rotating to a fresh IP because the previous session "
        f"(\"{title}\") hit OpenCode's per-chat / per-IP free usage limit.",
        "",
        "**Instructions:** continue seamlessly from the exact point where the previous session stopped. "
        "Do NOT restart from scratch, do NOT repeat already-finished work, and do NOT ask 'would you like me to continue?'. "
        "Inspect workspace files only if needed to confirm state, and answer in the exact same language and persona.",
    ]
    if directory:
        out += ["", f"**Workspace directory:** `{directory}`"]
    out += [
        "",
        "## Initial user objective",
        "",
        _short(first, FIRST_MAX) or "(not found)",
    ]
    if summary:
        out += [
            "",
            "## Summary of earlier work (from OpenCode compaction)",
            "",
            _short(summary, SUMMARY_MAX),
        ]
    if recent:
        out += ["", "## Recent conversation & tool activity", ""] + [r + "\n" for r in recent]
    if last_thought:
        out += ["", "## Assistant's last reasoning before the limit", "", _short(last_thought, 2400)]
    if last_user_prompt and not last_user_answered:
        out += [
            "",
            "## Pending user request interrupted by the limit (EXECUTE / ANSWER THIS NOW)",
            "",
            _short(last_user_prompt, PENDING_MAX),
        ]
    return "\n".join(out).rstrip() + "\n"


# ------------------------------------------------------------------------------------------ starting the chat
def _load_map() -> dict:
    try:
        d = json.loads(MAP_FILE.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save_map(d: dict) -> None:
    now = time.time()
    d = {k: v for k, v in d.items() if isinstance(v, dict) and now - float(v.get("at", 0) or 0) < 3 * 86400}
    try:
        MAP_FILE.write_text(json.dumps(d), encoding="utf-8")
    except OSError:
        pass


def moved_from(new_sid: str) -> dict | None:
    """When new_sid is a chat opennexus opened to continue another one: {"from", "at", "root", "request"}."""
    v = _load_map().get(new_sid)
    return v if isinstance(v, dict) else None


def already_moved(old_sid: str) -> str:
    """The chat old_sid was already moved to ('' if none)."""
    for new, v in _load_map().items():
        if isinstance(v, dict) and v.get("from") == old_sid:
            return new
    return ""


def latest_chat(session_id: str) -> str:
    """Follow the moves forward: the chat where session_id's work goes on now (itself if it was never moved)."""
    sid = session_id
    for _ in range(20):
        nxt = already_moved(sid)
        if not nxt:
            return sid
        sid = nxt
    return sid


def post_pointer(old_sid: str, new_sid: str) -> bool:
    """Leave a note in the old chat saying where the work continues, so whoever looks at it in OpenCode sees it.

    It's a normal message (OpenCode has no way to add a note without one), sent through the background service
    so Desktop shows it at once. The old chat is limited, so it just ends with OpenCode's limit error; if its
    limit came back, the note tells the model to only reply OK, so two chats never work on the same thing.
    """
    info = chat_info(old_sid)
    new_info = chat_info(new_sid) or {}
    oc = find_opencode_cli()
    if not info or info.get("archived") or not oc:
        return False
    directory = info.get("directory") or ""
    if not directory or not os.path.isdir(directory):
        return False
    directory = os.path.normpath(directory)
    title = str(new_info.get("title") or "continued")
    cmd = [oc, "run", "--format", "json", "--session", old_sid]
    if info.get("model"):
        cmd += ["--model", info["model"]]
    cmd.append(POINTER_MSG.format(title=title))
    env = _run_env()
    env["PWD"] = directory
    safe = re.sub(r"[^A-Za-z0-9_]", "", old_sid)[:40]
    try:
        HANDOFF_DIR.mkdir(parents=True, exist_ok=True)
        out = open(HANDOFF_DIR / f"{safe}.pointer.log", "wb")
    except OSError:
        return False
    try:
        kwargs = {"cwd": directory, "close_fds": True, "env": env, "stdin": subprocess.DEVNULL, "stdout": out,
                  "stderr": subprocess.STDOUT}
        if sys.platform == "win32":
            kwargs["creationflags"] = 0x08000000 | 0x00000008   # no window, detached
        else:
            kwargs["start_new_session"] = True
        subprocess.Popen(cmd, **kwargs)
        return True
    except Exception:
        return False
    finally:
        out.close()


def recent_moves(max_age: float = 30 * 60) -> list[dict]:
    """Moves of the last max_age seconds, newest first: [{"new", "old", "title", "at"}] (title of the new chat)."""
    now = time.time()
    out = []
    for new, v in _load_map().items():
        if not isinstance(v, dict) or now - float(v.get("at", 0) or 0) > max_age:
            continue
        info = chat_info(new) or {}
        out.append({"new": new, "old": str(v.get("from") or ""), "title": str(info.get("title") or ""),
                    "at": float(v.get("at", 0) or 0)})
    return sorted(out, key=lambda x: -x["at"])


def _run_env() -> dict:
    env = os.environ.copy()
    proxy_url = f"http://127.0.0.1:{SERVICE_PROXY_PORT}"
    for k in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy"):
        env[k] = proxy_url
    for k in ("NO_PROXY", "no_proxy"):
        env[k] = "127.0.0.1,localhost,::1"
    return env


def _new_title(title: str) -> str:
    title = (title or "Chat").strip()
    m = re.search(r"\(continued(?: (\d+))?\)$", title)
    if m:
        n = int(m.group(1) or 1) + 1
        return title[: m.start()].rstrip() + f" (continued {n})"
    return f"{title} (continued)"


def move_to_new_chat(session_id: str, model_override: str = "") -> tuple[str, str]:
    """Start a new chat that carries on with session_id's work. Returns (new chat id or '', note)."""
    sid = root_chat(session_id)
    done = already_moved(sid)
    if done:
        return done, "already moved"
    info = chat_info(sid)
    if info is None:
        return "", "that chat isn't in OpenCode's database"
    if info.get("archived"):
        return "", "that chat is archived"
    oc = find_opencode_cli()
    if not oc:
        return "", "OpenCode CLI not found"
    prev = moved_from(sid) or {}
    text = build_handoff(sid, original_request=str(prev.get("request") or ""))
    if not text:
        return "", "couldn't read that chat"
    try:
        HANDOFF_DIR.mkdir(parents=True, exist_ok=True)
        for old in sorted(HANDOFF_DIR.glob("*.md"), key=lambda p: p.stat().st_mtime)[:-30]:
            old.unlink(missing_ok=True)
    except OSError:
        pass
    safe = re.sub(r"[^A-Za-z0-9_]", "", sid)[:40]
    md = HANDOFF_DIR / f"{safe}.md"
    log_path = HANDOFF_DIR / f"{safe}.log"
    md.write_text(text, encoding="utf-8")

    chosen_model = (model_override or info["model"] or "").strip()
    cmd = [oc, "run", "--format", "json", "--title", _new_title(info["title"]), "--file", str(md)]
    if chosen_model:
        cmd += ["--model", chosen_model]
    if info["agent"]:
        cmd += ["--agent", info["agent"]]
    cmd.append(CONTINUE_MSG)
    directory = info["directory"]
    if not directory or not os.path.isdir(directory):
        return "", "that chat's folder doesn't exist any more"
    directory = os.path.normpath(directory)
    env = _run_env()
    env["PWD"] = directory   # the OpenCode CLI takes the chat's folder from PWD when it's set (Git Bash, shells)
    try:
        out = open(log_path, "wb")
    except OSError:
        return "", "can't write the log file"
    try:
        kwargs = {"cwd": directory, "close_fds": True, "env": env, "stdin": subprocess.DEVNULL, "stdout": out, "stderr": subprocess.STDOUT}
        if sys.platform == "win32":
            kwargs["creationflags"] = 0x08000000 | 0x00000008   # no window, detached
        else:
            kwargs["start_new_session"] = True
        proc = subprocess.Popen(cmd, **kwargs)
    except Exception as exc:
        return "", f"couldn't start OpenCode: {exc}"
    finally:
        out.close()

    # The new chat's id is in the first JSON events OpenCode prints.
    deadline = time.time() + WAIT_NEW_CHAT
    new_sid = ""
    while time.time() < deadline and not new_sid:
        time.sleep(1.0)
        try:
            m = re.search(r'"sessionID"\s*:\s*"(ses_[A-Za-z0-9]+)"', log_path.read_text("utf-8", errors="replace"))
        except OSError:
            m = None
        if m and m.group(1) != sid:
            new_sid = m.group(1)
        elif proc.poll() is not None:
            break
    if not new_sid:
        try:
            tail = log_path.read_text("utf-8", errors="replace").strip().splitlines()[-2:]
        except OSError:
            tail = []
        return "", "OpenCode didn't open the new chat" + (f" ({' | '.join(tail)[:200]})" if tail else "")

    first_req = str(prev.get("request") or "")
    if not first_req:
        con = _db()
        if con is not None:
            try:
                parts_by_msg = _session_parts(con, sid)
                for mid, _seq, typ, d in _messages(con, sid):
                    if typ == "user":
                        utxt = _extract_user_text(d, parts_by_msg.get(mid, []))
                        if utxt:
                            first_req = _short(utxt, FIRST_MAX)
                            break
            except Exception:
                pass
            finally:
                con.close()
    m = _load_map()
    m[new_sid] = {"from": sid, "at": time.time(), "root": str(prev.get("root") or sid), "request": first_req}
    _save_map(m)
    post_pointer(sid, new_sid)   # the user is looking at the old chat: tell them there where the work went
    return new_sid, "ok"


if __name__ == "__main__":   # manual use: python chat_handoff.py <ses_…> [--print]
    if len(sys.argv) > 2 and sys.argv[2] == "--print":
        print(build_handoff(sys.argv[1]))
    elif len(sys.argv) > 1:
        print(move_to_new_chat(sys.argv[1]))
