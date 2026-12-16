"""Kore lane (Windows and Linux): launches opencode through an ephemeral local proxy.

On Linux with the leak blocker enabled, the CLI runs inside a rootless
bubblewrap network namespace: the only reachable endpoint is the local relay,
so bypassing the proxy fails closed without root or iptables.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time

from ouc_common import (
    find_opencode_cli,
    find_opencode_desktop,
    find_warp_cli,
    get_warp_local_v6,
    run_warp,
)
from zen_proxy import start_proxy_server

_NO_STANDALONE_CMDS = {
    "service",
    "upgrade",
    "update",
    "uninstall",
    "debug",
}
_INFO_FLAGS = {"--help", "-h", "--version", "-v", "--completions"}


def _needs_tunnel(args: list[str]) -> bool:
    if any(a in _INFO_FLAGS or a.startswith("--completions=") for a in args):
        return False
    for a in args:
        if not a.startswith("-"):
            return a not in _NO_STANDALONE_CMDS
    return True


def _should_add_standalone(args: list[str]) -> bool:
    if any(
        a in ("--standalone", "--server") or a.startswith("--server=")
        for a in args
    ):
        return False
    return _needs_tunnel(args)


def _ensure_tunnel_up() -> bool:
    """Ensure upstream network lane (WARP, Tor, or Custom Proxy) is accessible."""
    try:
        from proxy_chain import get_egress_config
        cfg = get_egress_config()
        mode = cfg.get("mode", "warp")
        if mode in ("tor", "custom"):
            return True
        from ouc_common import current_warp_scope
        scope = current_warp_scope()
        if scope == "isolated":
            import socket
            try:
                with socket.create_connection(("127.0.0.1", 40000), timeout=0.5):
                    return True
            except OSError:
                pass
    except Exception:
        pass

    v6 = get_warp_local_v6()
    if v6:
        return True

    warp = find_warp_cli()
    if not warp:
        return True  # zen-proxy provides seamless dual-stack fallback

    from ouc_common import LANE_DIR
    is_strict = os.environ.get("OUC_STRICT_PROXY") == "1" or (LANE_DIR / "strict_proxy.flag").is_file()
    if not is_strict:
        return True  # zen-proxy auto-routes with resilient direct fallback

    return False


def _print_cli_banner(port: int) -> None:
    """Show the OpenNexus CLI header with a subtle blue tint on 'nexus'."""
    try:
        if os.name == "nt":
            import ctypes
            ctypes.windll.kernel32.SetConsoleTitleW("OpenNexus · OpenCode CLI")
    except Exception:
        pass
    try:
        if not sys.stdout.isatty():
            return
        g = "\x1b[38;2;156;163;175m"   # neutral 'open'
        b = "\x1b[38;2;126;200;248m"   # subtle blue 'nexus'
        m = "\x1b[38;2;110;122;138m"   # muted meta
        r = "\x1b[0m"
        lines = (
            f"\x1b]0;OpenNexus · OpenCode CLI\x07"
            f"\n"
            f"  {g}█▀▀█ █▀▀█ █▀▀ █▀▀▄ {b}█▀▀▄ █▀▀ █░█ █░░█ █▀▀{r}\n"
            f"  {g}█░░█ █░░█ █▀▀ █░░█ {b}█░░█ █▀▀ ▄▀▄ █░░█ ▀▀█{r}\n"
            f"  {g}▀▀▀▀ █▀▀▀ ▀▀▀ ▀░░▀ {b}▀░░▀ ▀▀▀ ▀░▀ ░▀▀▀ ▀▀▀{r}\n"
            f"  {m}OpenCode CLI · proxy 127.0.0.1:{port} · protegido{r}\n\n"
        )
        sys.stdout.write(lines)
        sys.stdout.flush()
    except Exception:
        pass


def main() -> int:
    args = sys.argv[1:]

    desktop_mode = False
    if args and args[0] == "--ouc-desktop":
        desktop_mode = True
        args = args[1:]

    if desktop_mode:
        target = find_opencode_desktop()
        if not target:
            print("OpenCode Desktop not found.", file=sys.stderr)
            return 1
    else:
        target = find_opencode_cli()
        if not target:
            print(
                "opencode CLI binary not found — set KORE_OPENCODE_CLI (or OUC_REAL_BIN) "
                "or reinstall OpenCode.",
                file=sys.stderr,
            )
            return 1

    if not _needs_tunnel(args) and not desktop_mode:
        cmd = [target, *args]
        if target.lower().endswith((".cmd", ".bat")):
            cmd = [os.environ.get("COMSPEC", "cmd.exe"), "/c", *cmd]
        return subprocess.run(cmd).returncode

    if not _ensure_tunnel_up():
        print(
            "[zen-lane] Network tunnel is not accessible (fail-closed strict mode is active).\n"
            "Disable Strict Mode or run: opennexus-doctor",
            file=sys.stderr,
        )
        return 1

    srv, port, _edge = start_proxy_server(0)
    proxy_url = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["HTTPS_PROXY"] = proxy_url
    env["HTTP_PROXY"] = proxy_url
    env["https_proxy"] = proxy_url
    env["http_proxy"] = proxy_url
    env["NO_PROXY"] = "127.0.0.1,localhost,::1"
    env["no_proxy"] = "127.0.0.1,localhost,::1"

    # Complex mode opt-in: inject gateway provider env only when healthy and not standalone/server.
    is_standalone_or_server = any(
        a in ("--standalone", "--server") or a.startswith("--server=") for a in args
    )
    if not is_standalone_or_server:
        try:
            from kore_common import load_settings
            if load_settings().get("gateway_enabled"):
                import opennexus_gateway
                if opennexus_gateway.health_ok(timeout=0.35):
                    env.update(opennexus_gateway.env_overrides())
                else:
                    from ouc_common import DEST_DIR, append_log
                    append_log(DEST_DIR / "logs" / "gateway.log",
                               "zen_lane: gateway_enabled active but gateway /health unreachable; launching without injection")
        except Exception:  # noqa: BLE001
            pass

    launch_args = list(args)
    if desktop_mode:
        launch_args = [f"--proxy-server={proxy_url}", *launch_args]
    else:
        _print_cli_banner(port)
        if _should_add_standalone(launch_args):
            launch_args = ["--standalone", *launch_args]

    cmd = [target, *launch_args]
    if target.lower().endswith((".cmd", ".bat")):
        cmd = [os.environ.get("COMSPEC", "cmd.exe"), "/c", *cmd]

    # Linux + leak blocker: run the CLI inside a rootless network namespace.
    # Outside the proxy there is only loopback, so no root/iptables is needed.
    if sys.platform.startswith("linux"):
        try:
            from ouc_firewall import is_killswitch_installed
            from kore_sandbox import launch_sandboxed, sandbox_supported
            if is_killswitch_installed():
                if is_standalone_or_server:
                    print(
                        "[zen-lane] killswitch ignorado em modo --server/--standalone: "
                        "o host precisa alcançar o servidor. Use o proxy explicitamente.",
                        file=sys.stderr,
                    )
                else:
                    ok, detail = sandbox_supported()
                    if not ok:
                        if os.environ.get("KORE_SANDBOX_FALLBACK") == "1":
                            print(
                                f"[zen-lane] aviso: sandbox indisponível ({detail}); "
                                "executando apenas com proxy cooperativo (fallback habilitado).",
                                file=sys.stderr,
                            )
                        else:
                            print(
                                f"[zen-lane] killswitch ativo, mas o sandbox rootless não está "
                                f"disponível ({detail}).\n"
                                "Recusando executar sem isolamento de rede (fail-closed).\n"
                                "Desative o killswitch ou instale/ajuste o bubblewrap; "
                                "KORE_SANDBOX_FALLBACK=1 permite o modo apenas-proxy.",
                                file=sys.stderr,
                            )
                            return 1
                    else:
                        try:
                            return launch_sandboxed(cmd, proxy_port=port, env=env)
                        except Exception as exc:  # noqa: BLE001
                            print(f"[zen-lane] falha ao iniciar o sandbox: {exc}", file=sys.stderr)
                            return 1
                        finally:
                            srv.shutdown()
                            srv.server_close()
        except Exception as exc:  # noqa: BLE001
            print(f"[zen-lane] checagem do sandbox falhou: {exc}", file=sys.stderr)
            return 1

    try:
        proc = subprocess.run(cmd, env=env)
        return proc.returncode
    except KeyboardInterrupt:
        return 130
    finally:
        srv.shutdown()
        srv.server_close()


if __name__ == "__main__":
    raise SystemExit(main())
