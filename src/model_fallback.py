"""Per-model free-quota fallback.

OpenCode Zen's free limit is **per model, per address, with a fixed daily reset**. A shared WARP /64 or Tor
exit often arrives with the DeepSeek quota already used up by somebody else while another free model on the
very same address still has quota. Rotating the address alone therefore cannot always unblock a chat.

When the address test (ip_probe) says the current model is spent, this module tests one or two other free
models on that same address. If one answers, zen_guard resumes the waiting chats with that model instead of
burning through dozens of shared exits. Every probe is a real OpenCode message through OpenNexus's proxy,
so the real IP is never used.

Settings (app_settings.json):
    "model_fallback": true|false          default true
    "fallback_models": ["opencode/..."]    optional override of the candidate list
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path

from ouc_common import DEST_DIR, L, append_log, opencode_db_path

SETTINGS_FILE = DEST_DIR / "app_settings.json"
LOG_FILE = DEST_DIR / "logs" / "model_fallback.log"

# Known free OpenCode models. Order = preference: the cheapest/fastest first. The model that failed is
# removed at call time, so it is never probed twice.
DEFAULT_MODELS = (
    "opencode/hy4-flash-free",
    "opencode/big-pickle",
    "opencode/deepseek-v4.1-flash-free",
)
PROBE_WAIT = 20.0          # seconds per probe; short enough to keep the guard responsive
MAX_PROBES = 4             # alternatives tried per address (the quota is per model: 10 free models today)
DISCOVER_TTL = 3600.0      # the free list is re-read from OpenCode at most once an hour
DISCOVER_EMPTY_TTL = 600.0  # when the CLI lists nothing, retry at most every 10 min (keeps /health cheap)
_DISCOVERED: dict = {"at": 0.0, "models": []}
_DISCOVERY_LOCK = threading.Lock()
def _draft_db_paths() -> list[Path]:
    """Locate drafts.sqlite across Kore (com.kore.desktop*) and OpenCode (ai.opencode.desktop*) installs."""
    appdata = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    roots = [appdata, Path.home() / ".config"]
    out: list[Path] = []
    seen: set[str] = set()
    for root in roots:
        if not root.is_dir():
            continue
        for pattern in ("com.kore.desktop*", "ai.opencode.desktop*"):
            try:
                for entry in root.glob(pattern):
                    if entry.is_dir():
                        cand = entry / "drafts.sqlite"
                        key = str(cand).lower()
                        if key not in seen:
                            seen.add(key)
                            out.append(cand)
            except OSError:
                pass

    # No Linux o OpenCode grava em $XDG_DATA_HOME/opencode (ou ~/.local/share/opencode).
    # auto_resume já limpa esse caminho; a troca de modelo também deve alcançá-lo.
    xdg_data = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    cand = Path(xdg_data) / "opencode" / "drafts.sqlite"
    key = str(cand).lower()
    if key not in seen:
        seen.add(key)
        out.append(cand)
    return out


def _settings() -> dict:
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def enabled() -> bool:
    """On unless the user turned it off in Advanced settings."""
    return _settings().get("model_fallback", True) is not False


def _is_free(model: str) -> bool:
    mid = model.partition("/")[2].lower()
    return model.lower().startswith("opencode/") and (mid.endswith("-free") or mid == "big-pickle")


def discover_free_models() -> list[str]:
    """Every free OpenCode model the installed CLI knows ('opencode models'), cached for an hour.

    OpenCode adds and retires free models often (beam, flint, iceman, mimo, nemotron, tidepool ... today), so a
    fixed list leaves chats on a newer free model without any fallback. Empty when the CLI can't be asked."""
    # Health requests can overlap while the CLI starts. Serve the current cache
    # without blocking those requests or starting another standalone server.
    if not _DISCOVERY_LOCK.acquire(blocking=False):
        return list(_DISCOVERED["models"])
    try:
        now = time.time()
        if _DISCOVERED["models"] and now - _DISCOVERED["at"] < DISCOVER_TTL:
            return list(_DISCOVERED["models"])
        if not _DISCOVERED["models"] and _DISCOVERED["at"] and now - _DISCOVERED["at"] < DISCOVER_EMPTY_TTL:
            return []
        import re
        import subprocess
        from ouc_common import NO_WINDOW_FLAGS, find_opencode_cli
        oc = find_opencode_cli()
        if not oc:
            return list(_DISCOVERED["models"])
        _DISCOVERED["at"] = now
        # Listing models needs no chat database. A private in-memory DB avoids
        # racing the desktop's first-run migrations (OpenCode 2.5.1 OPENCODE_DB).
        res = subprocess.run([oc, "models", "--standalone"], capture_output=True, timeout=30, creationflags=NO_WINDOW_FLAGS,
                             stdin=subprocess.DEVNULL, env=os.environ | {"OPENCODE_DB": ":memory:"})
        text = re.sub(r"\x1b\[[0-9;]*m", "", res.stdout.decode("utf-8", errors="replace"))
        found = [ln.strip() for ln in text.splitlines() if _is_free(ln.strip())]
        # Cache both outcomes: the discovered list (1h) and the empty one (10 min), so
        # hot paths like the gateway /health never re-run the CLI on every request.
        _DISCOVERED.update(at=now, models=sorted(set(found)))
    except Exception as exc:
        append_log(LOG_FILE, f"couldn't list the free models: {exc}")
    finally:
        _DISCOVERY_LOCK.release()
    return list(_DISCOVERED["models"])


def models() -> list[str]:
    raw = _settings().get("fallback_models")
    picked = [str(m).strip() for m in raw] if isinstance(raw, list) else []
    picked = [m for m in picked if m and "/" in m]
    # Configured order first, then the built-ins, then every other free model OpenCode lists.
    out = list(dict.fromkeys(picked))
    for m in list(DEFAULT_MODELS) + discover_free_models():
        if m not in out:
            out.append(m)
    return out[:16]


def alternatives(failed_model: str) -> list[str]:
    """Candidate models to try on the current address, excluding the one that just failed."""
    failed = (failed_model or "").strip().lower()
    return [m for m in models() if m.lower() != failed][:MAX_PROBES]


def probe(model: str) -> tuple[str, str]:
    """(WORKS | SPENT | UNKNOWN, note) from ip_probe for one alternative model."""
    try:
        import ip_probe
        return ip_probe.check_ip(model, wait=PROBE_WAIT)
    except Exception as exc:
        return "unknown", f"probe unavailable: {exc}"


def pick_working(failed_model: str) -> tuple[str, str]:
    """Return (model, note) of the first alternative that answers on this address; ('', reason) otherwise."""
    if not enabled():
        return "", "model fallback is off"
    tried: list[str] = []
    for model in alternatives(failed_model):
        tried.append(model)
        verdict, note = probe(model)
        if verdict == "works":
            return model, f"free quota left on {model} on this address"
        append_log(LOG_FILE, f"{model}: {verdict} ({note})")
    return "", "no alternative free model has quota on this address" if tried else "no alternative model configured"


def set_session_model(session_ids: list[str], model: str) -> int:
    """Persist the model switch in OpenCode Desktop's so the next typed message keeps using it.

    Best effort: the CLI '--model' override on the 'continue' is what actually unblocks the chat; this only
    updates the UI's stored choice. Returns how many rows changed.
    """
    if not model or "/" not in model:
        return 0
    provider, _, mid = model.partition("/")
    sids = set(str(s) for s in session_ids if s)
    if not sids:
        return 0
    changed = 0
    for db_path in _draft_db_paths():
        if not db_path.is_file():
            continue
        try:
            conn = sqlite3.connect(str(db_path), timeout=3.0)
            try:
                rows = conn.execute(
                    "SELECT rowid, value FROM state WHERE key = 'workspace:model-selection'"
                ).fetchall()
                for rowid, value in rows:
                    try:
                        data = json.loads(value or "{}")
                    except Exception:
                        continue
                    sessions = data.get("session") or {}
                    hit = False
                    for sid in sids:
                        entry = sessions.get(sid)
                        if not isinstance(entry, dict):
                            continue
                        choice = entry.get("choice") or {}
                        if not isinstance(choice, dict):
                            continue
                        choice["providerID"] = provider
                        choice["modelID"] = mid
                        variant = choice.get("variant")
                        if isinstance(variant, dict):
                            variant["type"] = "default"
                        entry["choice"] = choice
                        sessions[sid] = entry
                        hit = True
                    if hit:
                        data["session"] = sessions
                        conn.execute(
                            "UPDATE state SET value = ? WHERE rowid = ?",
                            (json.dumps(data, separators=(",", ":")), rowid),
                        )
                        changed += 1
                # Make the new model the composer's recent/favourite too.
                row = conn.execute("SELECT rowid, value FROM state WHERE key = 'model'").fetchone()
                if row:
                    try:
                        data = json.loads(row[1] or "{}")
                        recent = [r for r in (data.get("recent") or [])
                                  if not (isinstance(r, dict) and r.get("modelID") == mid)]
                        data["recent"] = [{"providerID": provider, "modelID": mid}] + recent
                        conn.execute("UPDATE state SET value = ? WHERE rowid = ?",
                                     (json.dumps(data, separators=(",", ":")), row[0]))
                    except Exception:
                        pass
                conn.commit()
            finally:
                conn.close()
        except Exception:
            pass
    return changed
