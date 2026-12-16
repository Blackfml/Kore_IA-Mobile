"""Offline diagnostics for the portable Linux distribution, without starting services."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

from kore_common import VERSION


def check() -> int:
    import curl_cffi
    import psutil
    from PIL import Image
    import kore_asar
    import kore_ui_js
    import opennexus_themes
    import warp_embedded

    root = Path(os.environ.get("KORE_BUNDLE_ROOT", ""))
    binary, error = warp_embedded.locate_binary()
    files = ["AppRun", "usr/lib/electron/kore-desktop", "usr/lib/opencode/resources/app.asar",
             "usr/lib/opencode/resources/opencode-cli", "usr/lib/electron/resources/opencode-cli",
             "usr/bin/tor", "usr/bin/bwrap"]
    missing = [name for name in files if not (root / name).is_file()]
    tools = {}
    for name, path in [("cli", root / "usr/lib/electron/resources/opencode-cli"),
                       *[(name, root / "usr/bin" / name) for name in ("tor", "bwrap", "curl", "pactl")]]:
        try:
            result = subprocess.run([str(path), "--version"], text=True, capture_output=True, timeout=10)
            tools[name] = {"ok": result.returncode == 0,
                           "version": result.stdout.splitlines()[0] if result.stdout else "",
                           "error": result.stderr[:300] if result.returncode else ""}
        except (OSError, subprocess.TimeoutExpired) as exc:
            tools[name] = {"ok": False, "error": str(exc)}
    result = {
        "ok": not missing and not error and all(tool["ok"] for tool in tools.values()),
        "version": VERSION,
        "python": sys.version.split()[0],
        "frozen": bool(getattr(sys, "frozen", False)),
        "bundle_root": str(root),
        "missing": missing,
        "native_tools": tools,
        "usque_verified": bool(binary) and not error,
        "usque_error": error,
        "loader_bytes": len(kore_asar.loader_js("http://127.0.0.1:41990", "offline-check")),
        "ui_bytes": len(kore_ui_js.build_kore_bundle_js()),
        "ascii_bytes": len(opennexus_themes.ascii_scenes_bytes()),
        "sqlite": sqlite3.sqlite_version,
        "curl_cffi": curl_cffi.__version__,
        "psutil": psutil.__version__,
        "pillow": Image.__version__,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1
