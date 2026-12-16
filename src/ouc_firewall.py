"""Leak blocker that forces opencode through the local proxy.

Windows: Windows Defender Firewall outbound block rules for opencode-cli.exe.
Linux: rootless bubblewrap network namespace (see ``kore_sandbox``), enabled
by a flag file. No root, no iptables, no systemd scope: zen_lane launches the
CLI inside the namespace while the flag exists, so bypassing the local proxy
fails closed.

The Windows path is unchanged; the Linux path never calls netsh or iptables.
"""

from __future__ import annotations

import sys
from pathlib import Path

from ouc_common import (
    FW_RULE_PREFIX,
    IS_WINDOWS,
    L,
    LANE_DIR,
    OLD_FW_RULE_PREFIX,
    find_opencode_cli,
    is_admin,
    run_hidden,
)

CLI_RULE_NAME = f"{FW_RULE_PREFIX}CLI"
OLD_CLI_RULE_NAME = f"{OLD_FW_RULE_PREFIX}CLI"   # made by Opencode Unlimited (before 3.0)
_PUBLIC_RANGES = (
    "0.0.0.0-9.255.255.255,"
    "11.0.0.0-126.255.255.255,"
    "128.0.0.0-172.15.255.255,"
    "172.32.0.0-192.167.255.255,"
    "192.169.0.0-255.255.255.255,"
    "2000::/3"
)

# Linux backend: a flag file is the whole "installation". The actual
# enforcement happens in zen_lane via kore_sandbox (bubblewrap).
KILLSWITCH_FLAG = LANE_DIR / "killswitch.flag"


# ---------------------------------------------------------------------------

def _rule_exists(name: str) -> bool:
    try:
        res = run_hidden(["netsh", "advfirewall", "firewall", "show", "rule", f"name={name}"], timeout=6.0)
        return res.returncode == 0 and name in res.stdout
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Linux helpers (rootless: no iptables, no root)

def _install_linux_sandbox() -> tuple[bool, str]:
    try:
        from kore_sandbox import sandbox_supported
    except Exception as exc:  # noqa: BLE001
        return False, f"módulo do sandbox indisponível: {exc}"
    ok, detail = sandbox_supported()
    if not ok:
        return False, L(
            f"The rootless sandbox is not available: {detail}",
            f"El sandbox rootless no está disponible: {detail}",
        )
    try:
        KILLSWITCH_FLAG.parent.mkdir(parents=True, exist_ok=True)
        KILLSWITCH_FLAG.write_text("sandbox", encoding="utf-8")
    except OSError as exc:
        return False, str(exc)
    return True, L(
        "Leak blocker is on: the OpenCode CLI runs in a rootless bwrap sandbox and can't skip the local proxy.",
        "Bloqueo de fugas activado: la CLI de OpenCode corre en un sandbox bwrap rootless y ya no puede saltarse el proxy local.",
    )


def _remove_linux_sandbox() -> tuple[bool, str]:
    try:
        KILLSWITCH_FLAG.unlink(missing_ok=True)
    except OSError as exc:
        return False, str(exc)
    return True, L("Leak blocker is off.", "Bloqueo de fugas desactivado.")


# ---------------------------------------------------------------------------

def is_killswitch_installed() -> bool:
    """True when the leak blocker is enabled (flag on Linux, netsh rule on Windows)."""
    if not IS_WINDOWS:
        return KILLSWITCH_FLAG.is_file()
    return _rule_exists(CLI_RULE_NAME) or _rule_exists(OLD_CLI_RULE_NAME)


def install_killswitch() -> tuple[bool, str]:
    """Enable the leak blocker (Linux: rootless sandbox flag; Windows: netsh rule)."""
    if not IS_WINDOWS:
        return _install_linux_sandbox()

    if not is_admin():
        return False, L("The leak blocker needs administrator permission.",
                        "El bloqueo de fugas necesita permiso de administrador.")

    cli = find_opencode_cli()
    if not cli or not cli.lower().endswith(".exe"):
        return False, L("opencode-cli.exe wasn't found, so there's nothing to block.",
                        "No se encuentra opencode-cli.exe, así que no hay nada que bloquear.")

    remove_killswitch()
    res = run_hidden(
        [
            "netsh",
            "advfirewall",
            "firewall",
            "add",
            "rule",
            f"name={CLI_RULE_NAME}",
            "dir=out",
            "action=block",
            f"program={cli}",
            f"remoteip={_PUBLIC_RANGES}",
            "profile=any",
            "enable=yes",
            "description=opennexus: force opencode-cli through the local opennexus proxy",
        ],
        timeout=10.0,
    )
    if res.returncode == 0:
        return True, L("Leak blocker is on: the OpenCode CLI can't skip opennexus anymore.",
                       "Bloqueo de fugas activado: la CLI de OpenCode ya no puede saltarse opennexus.")
    return False, (res.stderr or res.stdout).strip() or "netsh failed"


def remove_killswitch() -> tuple[bool, str]:
    """Disable the leak blocker (Linux: clear flag; Windows: delete netsh rules)."""
    if not IS_WINDOWS:
        return _remove_linux_sandbox()

    if not is_admin():
        return False, L("Removing the leak blocker needs administrator permission.",
                        "Quitar el bloqueo de fugas necesita permiso de administrador.")
    for name in (CLI_RULE_NAME, OLD_CLI_RULE_NAME):
        run_hidden(["netsh", "advfirewall", "firewall", "delete", "rule", f"name={name}"], timeout=8.0)
    return True, L("Leak blocker is off.", "Bloqueo de fugas desactivado.")


def main() -> int:
    action = sys.argv[1].lower() if len(sys.argv) > 1 else "status"
    if action == "install":
        ok, msg = install_killswitch()
    elif action == "remove":
        ok, msg = remove_killswitch()
    elif action == "status":
        ok = is_killswitch_installed()
        msg = "installed" if ok else "not installed"
    else:
        print("Usage: ouc_firewall.py [install|remove|status]", file=sys.stderr)
        return 2
    print(msg)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
