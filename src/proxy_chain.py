"""Multi-egress proxy router: supports Cloudflare WARP, Tor Network, and Custom SOCKS5/HTTP."""

from __future__ import annotations

import http.client
import ssl
import json
import os
import socket
from pathlib import Path
from typing import Literal

from ouc_common import DEFAULT_WARP_SCOPE, LANE_DIR, L, ensure_dirs
from tor_manager import (
    get_active_tor_target,
    open_socks5_tunnel,
    start_portable_tor,
)

import sys

EgressType = Literal["warp", "tor", "custom", "vpn"]
# Kept across every set_egress_config() call: they're preferences, not part of one connection type.
STICKY_KEYS = ("vpn_id",)
EGRESS_CONFIG_FILE = LANE_DIR / "egress_mode.json"


def get_default_warp_scope() -> str:
    return DEFAULT_WARP_SCOPE


def get_egress_config() -> dict:
    """Read the active egress routing configuration."""
    default_scope = get_default_warp_scope()
    if EGRESS_CONFIG_FILE.is_file():
        try:
            cfg = json.loads(EGRESS_CONFIG_FILE.read_text(encoding="utf-8"))
            if "warp_scope" not in cfg:
                cfg["warp_scope"] = default_scope
            return cfg
        except Exception:
            pass
    return {
        "mode": "warp",
        "warp_scope": default_scope,
        "custom_proxy": "127.0.0.1:10808",
        "custom_type": "socks5",
    }


AUTO_TOR_KEYS = ("auto_tor_until", "auto_tor_since")


def set_egress_config(
    mode: EgressType,
    custom_proxy: str = "127.0.0.1:10808",
    custom_type: str = "socks5",
    warp_scope: str | None = None,
    extra: dict | None = None,
) -> dict:
    """Save the active egress configuration.

    Any other key (e.g. the auto-Tor mark) is dropped unless passed in `extra`, so a connection type the
    user picks by hand is never treated as one opennexus picked by itself.
    """
    ensure_dirs()
    if warp_scope is None or not warp_scope.strip():
        chosen_scope = get_default_warp_scope()
    else:
        chosen_scope = "tun" if warp_scope.lower().strip() == "tun" else "isolated"
    cfg = {
        "mode": mode,
        "warp_scope": chosen_scope,
        "custom_proxy": custom_proxy.strip(),
        "custom_type": custom_type.lower().strip(),
    }
    old = get_egress_config()
    for key in STICKY_KEYS:
        if key in old:
            cfg[key] = old[key]
    if extra:
        cfg.update(extra)
    EGRESS_CONFIG_FILE.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    try:
        (LANE_DIR / "custom_proxy_index.txt").write_text("0", encoding="utf-8")
    except Exception:
        pass
    return cfg


def switch_to_tor(wait: bool = False, auto_until: float = 0.0) -> tuple[bool, str]:
    """Send OpenCode through Tor. One code path for the app's "Try Tor" fix and Zen Guard's automatic switch.

    wait=True: start Tor first and change nothing if it can't start (Zen Guard then stays on WARP).
    wait=False: switch now and start Tor in the background (the app's button must not block).
    auto_until > 0 marks the switch as automatic: Zen Guard goes back to WARP after that time.
    The custom proxy list and the WARP scope are kept.
    """
    import threading
    import time

    from ouc_common import bump_egress_epoch

    msg = ""
    if wait:
        ok, msg = start_portable_tor()
        if not ok:
            return False, msg
    cfg = get_egress_config()
    extra = {"auto_tor_until": float(auto_until), "auto_tor_since": time.time()} if auto_until else None
    set_egress_config("tor", str(cfg.get("custom_proxy", "127.0.0.1:10808")), str(cfg.get("custom_type", "socks5")),
                      cfg.get("warp_scope"), extra=extra)
    if not wait and not get_active_tor_target():
        threading.Thread(target=start_portable_tor, daemon=True).start()
    bump_egress_epoch()   # close OpenCode's open connections so they reconnect through Tor
    return True, msg


def switch_to_warp_lane() -> bool:
    """Tor's exits are used up too: send OpenCode through WARP again, right now (Zen Guard's lane swap).

    Only for an automatic Tor switch (auto_tor_until set): a Tor mode the user picked is never undone.
    Open connections are closed (epoch bump) so a chat still holding a Tor tunnel reconnects through WARP.
    """
    from ouc_common import bump_egress_epoch

    cfg = get_egress_config()
    if cfg.get("mode") != "tor" or not float(cfg.get("auto_tor_until", 0) or 0):
        return False
    set_egress_config("warp", str(cfg.get("custom_proxy", "127.0.0.1:10808")), str(cfg.get("custom_type", "socks5")),
                      cfg.get("warp_scope"))
    bump_egress_epoch()
    return True


def switch_back_from_auto_tor(now: float | None = None) -> bool:
    """Back to WARP after an automatic Tor switch, once its time is up. Never touches a Tor mode the user picked.

    Open connections are left to finish on Tor (no epoch bump): nothing is being fixed, so a reply that is
    still streaming shouldn't be cut; new connections go through WARP.
    """
    import time

    now = time.time() if now is None else now
    cfg = get_egress_config()
    until = float(cfg.get("auto_tor_until", 0) or 0)
    if cfg.get("mode") != "tor" or not until or now < until:
        return False
    set_egress_config("warp", str(cfg.get("custom_proxy", "127.0.0.1:10808")), str(cfg.get("custom_type", "socks5")),
                      cfg.get("warp_scope"))
    return True


PROXY_INDEX_FILE = LANE_DIR / "custom_proxy_index.txt"


MAX_PROXIES = 5000
_SCHEMES = {"socks5": "socks5", "socks5h": "socks5", "socks": "socks5", "http": "http", "https": "http"}


def _parse_proxy_item(item: str) -> dict | None:
    """One proxy in any of the usual list formats (paid providers hand out the first three):
        host:port                   host:port:user:password          user:password@host:port
        user:password:host:port     socks5://user:password@host:port http://host:port    [ipv6]:port    port
    Returns {"host", "port", "user", "password", "scheme"} (scheme "" = use the list's type), or None."""
    import re
    clean = item.strip().strip("/")
    if not clean or clean.startswith("#"):
        return None
    scheme = ""
    head, sep, rest = clean.partition("://")
    if sep:
        scheme = _SCHEMES.get(head.lower(), "")
        if not scheme:
            return None
        clean = rest.strip("/")
    user = password = ""
    if "@" in clean:
        creds, _, clean = clean.rpartition("@")
        user, _, password = creds.partition(":")
    if clean.startswith("["):                       # [ipv6]:port
        host, _, port_s = clean[1:].partition("]")
        port_s = port_s.lstrip(":")
    else:
        parts = clean.split(":")
        ipv6 = "::" in clean or (len(parts) >= 5 and all(re.fullmatch(r"[0-9A-Fa-f]{0,4}", p) for p in parts))
        if len(parts) == 1 and parts[0].isdigit():
            host, port_s = "127.0.0.1", parts[0]
        elif len(parts) == 2:
            host, port_s = parts
        elif ipv6 or user or len(parts) < 4:        # a bare IPv6 address with the port last
            host, _, port_s = clean.rpartition(":")
        elif parts[1].isdigit() and not (parts[3].isdigit() and "." in parts[2]):
            host, port_s, user, password = parts[0], parts[1], parts[2], ":".join(parts[3:])
        else:                                       # user:password:host:port
            user, password, host, port_s = parts[0], ":".join(parts[1:-2]), parts[-2], parts[-1]
    host = host.strip()
    if not host or not port_s.isdigit() or not 0 < int(port_s) < 65536:
        return None
    return {"host": host, "port": int(port_s), "user": user, "password": password, "scheme": scheme}


def parse_proxy_entries(raw: str) -> list[dict]:
    """Every proxy in a pasted or imported list (one per line, or separated by commas, semicolons or spaces)."""
    import re
    results = []
    for item in re.split(r"[,;\s]+", (raw or "").strip()):
        entry = _parse_proxy_item(item)
        if entry:
            results.append(entry)
            if len(results) >= MAX_PROXIES:
                break
    return results or [{"host": "127.0.0.1", "port": 10808, "user": "", "password": "", "scheme": ""}]


def parse_proxy_list(raw: str) -> list[tuple[str, int]]:
    """Parse comma, semicolon, space, or newline delimited proxies."""
    return [(s["host"], s["port"]) for s in parse_proxy_specs(raw)]


def proxy_label(entry: dict) -> str:
    """host:port for the screen and the logs. Never the password."""
    host = entry["host"]
    return f"[{host}]:{entry['port']}" if ":" in host else f"{host}:{entry['port']}"


def _current_index(total: int) -> int:
    try:
        return int(PROXY_INDEX_FILE.read_text(encoding="utf-8").strip()) % total
    except Exception:
        return 0


def get_current_custom_entry() -> tuple[dict, int, int]:
    cfg = get_egress_config()
    specs = parse_proxy_specs(str(cfg.get("custom_proxy", "127.0.0.1:10808")), str(cfg.get("custom_type", "socks5")))
    idx = _current_index(len(specs))
    spec = specs[idx]
    entry = {"host": spec["host"], "port": spec["port"], "user": spec["username"], "password": spec["password"], "scheme": spec["type"]}
    return entry, idx, len(specs)


def get_current_custom_proxy() -> tuple[str, int, int, int]:
    """Return (host, port, current_index, total_count)."""
    entry, idx, total = get_current_custom_entry()
    return entry["host"], entry["port"], idx, total


def rotate_custom_proxy() -> tuple[bool, str]:
    """Rotate the active exit: a fresh relay block, or the next pool node."""
    ensure_dirs()
    cfg = get_egress_config()
    default_type = str(cfg.get("custom_type", "socks5")).lower()
    specs = parse_proxy_specs(
        cfg.get("custom_proxy", "127.0.0.1:10808"), default_type
    )
    original = _proxy_index(len(specs))
    current = specs[original]
    if len(specs) == 1 and current.get("type") != "relay":
        return False, (
            f"Only one proxy is configured ({current['host']}:{current['port']}); "
            "add another node to rotate exits."
        )

    from ouc_common import bump_egress_epoch, get_egress_ip

    failures: list[str] = []
    # A relay rotates its own block, so the same node is reused before the pool
    # advances; that is the whole point of the sticky assignment.
    for step in range(len(specs)):
        new_idx = (original + step) % len(specs)
        spec = specs[new_idx]
        if spec.get("type") == "relay":
            ok, msg = _rotate_relay_spec(spec)
            if ok:
                PROXY_INDEX_FILE.write_text(str(new_idx), encoding="utf-8")
                bump_egress_epoch()
                return True, msg
            failures.append(msg)
            continue
        if step == 0:
            continue
        PROXY_INDEX_FILE.write_text(str(new_idx), encoding="utf-8")
        exit_ip = get_egress_ip(timeout=5.0)
        if exit_ip:
            bump_egress_epoch()
            return True, (
                f"Switched to proxy #{new_idx + 1}/{len(specs)}: "
                f"{spec['host']}:{spec['port']} (exit {exit_ip})"
            )
        failures.append(f"{spec['host']}:{spec['port']} did not answer")

    PROXY_INDEX_FILE.write_text(str(original), encoding="utf-8")
    detail = failures[-1] if failures else "no candidate answered"
    return False, (
        f"Could not rotate away from {current['host']}:{current['port']} "
        f"(#{original + 1}/{len(specs)}): {detail}"
    )


def open_http_proxy_tunnel(
    dest_host: str,
    dest_port: int,
    proxy_host: str,
    proxy_port: int,
    timeout: float = 12.0,
    username: str = "",
    password: str = "",
    use_tls: bool = False,
) -> socket.socket:
    """Connect to an upstream HTTP proxy and negotiate CONNECT tunnel.

    ``use_tls`` wraps the hop to the proxy itself in TLS (that is what a
    ``relay://`` entry asks for); the tunnel payload stays untouched, so the
    client's own TLS session to the destination is end-to-end.
    """
    raw = socket.create_connection((proxy_host, proxy_port), timeout=timeout)
    s = raw
    try:
        if use_tls:
            s = _relay_ssl_context().wrap_socket(raw, server_hostname=proxy_host)
            s.settimeout(timeout)
        auth = _basic_auth_header(username, password) if username else ""
        req = (
            f"CONNECT {dest_host}:{dest_port} HTTP/1.1\r\n"
            f"Host: {dest_host}:{dest_port}\r\n"
            f"{auth}"
            f"Proxy-Connection: Keep-Alive\r\n\r\n"
        )
        s.sendall(req.encode("utf-8"))
        resp = b""
        while b"\r\n\r\n" not in resp:
            # Bytes following the header belong to the tunnel, including an
            # early server greeting. Leave them for the caller's first recv.
            chunk = s.recv(1)
            if not chunk:
                raise ConnectionError("Upstream HTTP proxy closed connection.")
            resp += chunk
            if len(resp) > 65536:
                raise ConnectionError("Upstream HTTP proxy reply is too large.")
        status_line = resp.split(b"\r\n", 1)[0].decode("latin-1")
        if " 200 " not in status_line:
            raise ConnectionError(
                f"Upstream HTTP proxy rejected CONNECT: {status_line}"
            )
        s.settimeout(None)
        return s
    except Exception:
        try:
            s.close()
        except Exception:
            pass
        if s is not raw:
            try:
                raw.close()
            except Exception:
                pass
        raise


def open_multi_egress_upstream(host: str, port: int, warp_fallback_fn) -> socket.socket:
    """Route an outbound connection according to the active egress mode with auto-healing and failover."""
    cfg = get_egress_config()
    mode = cfg.get("mode", "warp")

    if mode == "tor":
        from tor_manager import is_tor_bootstrapped
        ready, _ = is_tor_bootstrapped()
        if not ready:
            ok, msg = start_portable_tor()
            if not ok:
                if warp_fallback_fn and not (os.environ.get("OUC_STRICT_PROXY") == "1" or (LANE_DIR / "strict_proxy.flag").is_file()):
                    return warp_fallback_fn(host, port)
                raise ConnectionError(f"Could not connect via Tor: {msg}")
        target = get_active_tor_target() or ("127.0.0.1", 9050)
        try:
            return open_socks5_tunnel(host, port, socks_host=target[0], socks_port=target[1], timeout=20.0)
        except Exception:
            if warp_fallback_fn and not (os.environ.get("OUC_STRICT_PROXY") == "1" or (LANE_DIR / "strict_proxy.flag").is_file()):
                return warp_fallback_fn(host, port)
            raise

    if mode == "custom":
        specs = parse_proxy_specs(
            cfg.get("custom_proxy", "127.0.0.1:10808"),
            str(cfg.get("custom_type", "socks5")).lower(),
        )
        tries = max(1, min(len(specs), 10))
        last_err = None

        for _ in range(tries):
            spec = get_current_proxy_spec()
            phost = spec["host"]
            pport = int(spec["port"])
            ptype = spec["type"]
            puser = spec.get("username", "")
            ppass = spec.get("password", "")
            if ptype == "relay":
                # Blind tunnel to the block relay.  No plaintext retry and no
                # WARP fallback: falling back would spend the address the relay
                # exists to replace, and would hide a dead relay.
                return open_http_proxy_tunnel(
                    host,
                    port,
                    phost,
                    pport,
                    timeout=12.0,
                    username=puser,
                    password=ppass,
                    use_tls=bool(spec.get("tls")),
                )
            if ptype == "http":
                try:
                    return open_http_proxy_tunnel(
                        host,
                        port,
                        phost,
                        pport,
                        timeout=8.0,
                        username=puser,
                        password=ppass,
                    )
                except Exception as e:
                    last_err = e
            else:
                try:
                    return open_socks5_tunnel(
                        host,
                        port,
                        socks_host=phost,
                        socks_port=pport,
                        timeout=6.0,
                        username=puser,
                        password=ppass,
                    )
                except Exception as e:
                    last_err = e
                    # Some proxies are configured with the wrong scheme.
                    try:
                        return open_http_proxy_tunnel(
                            host,
                            port,
                            phost,
                            pport,
                            timeout=5.0,
                            username=puser,
                            password=ppass,
                        )
                    except Exception:
                        pass
            # If current node failed and we have more nodes, advance pool to next node
            if len(specs) > 1:
                advance_custom_proxy()

        if warp_fallback_fn and not (
            os.environ.get("OUC_STRICT_PROXY") == "1"
            or (LANE_DIR / "strict_proxy.flag").is_file()
        ):
            try:
                return warp_fallback_fn(host, port)
            except Exception:
                pass
        raise ConnectionError(f"All proxies in pool failed (last error: {last_err})")

    if mode == "vpn":
        from vpn_detect import open_via_vpn
        return open_via_vpn(host, port, str(cfg.get("vpn_id") or ""))

    # Default: Cloudflare WARP IPv6 socket binding
    return warp_fallback_fn(host, port)


RELAY_INSECURE_FLAG = LANE_DIR / "relay_insecure.flag"

def relay_tls_insecure() -> bool:
    """True when the operator opted into unverified relay certificates."""
    return os.environ.get("OUC_RELAY_INSECURE") == "1" or RELAY_INSECURE_FLAG.is_file()

def _relay_ssl_context() -> ssl.SSLContext:
    if relay_tls_insecure():
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    return ssl.create_default_context()

def _parse_proxy_entry(raw: str, default_type: str = "socks5") -> dict | None:
    """Parse one ``[scheme://][user:pass@]host:port`` proxy entry."""
    from urllib.parse import unquote

    text = raw.strip()
    if not text:
        return None
    scheme = ""
    if "://" in text:
        scheme, text = text.split("://", 1)
        scheme = scheme.lower().strip()
    text = text.strip().rstrip("/")
    username = ""
    password = ""
    if "@" in text:
        userinfo, text = text.rsplit("@", 1)
        if ":" in userinfo:
            username, password = userinfo.split(":", 1)
        else:
            username = userinfo
        username = unquote(username)
        password = unquote(password)

    host = ""
    port = 0
    if text.startswith("["):
        end = text.find("]")
        if end != -1:
            host = text[1:end]
            rest = text[end + 1 :].lstrip(":")
            if rest.isdigit():
                port = int(rest)
    else:
        phost, sep, pport = text.rpartition(":")
        if sep and pport.isdigit():
            host = phost.strip("[] ")
            port = int(pport)
        elif text.isdigit():
            host, port = "127.0.0.1", int(text)
    if not host or not 0 < port < 65536:
        return None
    tls = False
    if scheme in ("relay", "relaytls", "relay+tls"):
        proxy_type = "relay"
        tls = True
    elif scheme in ("relayplain", "relay+tcp", "relay-insecure"):
        proxy_type = "relay"
    elif scheme == "https":
        # Legacy: `https://` has always meant "plaintext CONNECT to an HTTP
        # proxy" here.  Relay users spell the scheme `relay://` instead, so
        # existing configs keep working untouched.
        proxy_type = "http"
    else:
        if scheme in ("socks5", "socks5h"):
            proxy_type = "socks5"
        elif scheme in ("http", "relay"):
            proxy_type = scheme
        else:
            proxy_type = default_type
            if proxy_type == "https":
                proxy_type = "http"
            if proxy_type not in ("socks5", "http", "relay"):
                proxy_type = "socks5"
    return {
        "host": host,
        "port": port,
        "type": proxy_type,
        "tls": tls,
        "username": username,
        "password": password,
    }

def _proxy_index(total: int) -> int:
    idx = 0
    if PROXY_INDEX_FILE.is_file():
        try:
            idx = int(PROXY_INDEX_FILE.read_text(encoding="utf-8").strip())
        except Exception:
            idx = 0
    return idx % max(1, total)

def get_current_proxy_spec() -> dict:
    """Return the active custom proxy entry with type and credentials."""
    cfg = get_egress_config()
    default_type = str(cfg.get("custom_type", "socks5")).lower()
    specs = parse_proxy_specs(
        cfg.get("custom_proxy", "127.0.0.1:10808"), default_type
    )
    return specs[_proxy_index(len(specs))]

def advance_custom_proxy() -> dict:
    """Move to the next proxy node without a blocking reachability test.

    Request-path failover has to stay fast. ``rotate_custom_proxy`` keeps the
    verification that the Next Node button needs; routers use this instead.
    """
    ensure_dirs()
    cfg = get_egress_config()
    default_type = str(cfg.get("custom_type", "socks5")).lower()
    specs = parse_proxy_specs(
        cfg.get("custom_proxy", "127.0.0.1:10808"), default_type
    )
    idx = _proxy_index(len(specs))
    new_idx = (idx + 1) % len(specs)
    try:
        PROXY_INDEX_FILE.write_text(str(new_idx), encoding="utf-8")
    except Exception:
        pass
    return specs[new_idx]

def _basic_auth_header(username: str, password: str) -> str:
    import base64

    token = base64.b64encode(
        f"{username}:{password}".encode("utf-8")
    ).decode("ascii")
    return f"Proxy-Authorization: Basic {token}\r\n"

def relay_api_request(
    spec: dict,
    method: str,
    path: str,
    payload: dict | None = None,
    timeout: float = 20.0,
) -> dict:
    """Call the relay control API (``/api/state``, ``/api/rotate``).

    The control API is separate from the tunnel: same port, no CONNECT.  It is
    reached directly, not through the proxy pool, because a broken tunnel must
    not take the rotation endpoint down with it.
    """
    host = spec["host"]
    port = int(spec["port"])
    if spec.get("tls"):
        conn: http.client.HTTPConnection = http.client.HTTPSConnection(
            host, port, timeout=timeout, context=_relay_ssl_context()
        )
    else:
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    token = str(spec.get("password", ""))
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        conn.request(method.upper(), path, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read(65536)
        status = resp.status
    finally:
        try:
            conn.close()
        except Exception:
            pass
    try:
        data = json.loads(raw.decode("utf-8", "replace"))
    except Exception:
        data = {"ok": False, "error": f"relay returned {status} with a non-JSON body"}
    if not isinstance(data, dict):
        data = {"ok": False, "error": "relay returned an unexpected payload"}
    data.setdefault("ok", False)
    data["status"] = status
    return data

def relay_state(spec: dict, timeout: float = 10.0) -> dict:
    """Return the relay's view of this client's block, or an error payload."""
    if spec.get("type") != "relay":
        return {"ok": False, "error": "not a relay entry"}
    try:
        return relay_api_request(spec, "GET", "/api/state", timeout=timeout)
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

def _probe_relay_spec(spec: dict, timeout: float = 8.0) -> str:
    """Confirm the exit address of one specific relay entry."""
    from ouc_common import probe_proxy_egress, _proxy_url

    url = _proxy_url(
        spec["host"],
        int(spec["port"]),
        "relay",
        str(spec.get("username", "")),
        str(spec.get("password", "")),
        bool(spec.get("tls")),
    )
    return probe_proxy_egress(
        url, timeout=timeout, insecure=bool(spec.get("tls")) and relay_tls_insecure()
    )

def _rotate_relay_spec(spec: dict) -> tuple[bool, str]:
    """Ask the relay for a fresh /64 and report the block it handed back."""
    where = f"{spec['host']}:{spec['port']}"
    try:
        data = relay_api_request(spec, "POST", "/api/rotate")
    except Exception as exc:
        return False, f"relay {where} unreachable for rotation ({type(exc).__name__}: {exc})"

    if not data.get("ok"):
        return False, f"relay {where} could not rotate: {data.get('error', 'unknown error')}"

    block = str(data.get("block", ""))
    relay_egress = str(data.get("egress_ip", ""))
    verified = bool(data.get("verified"))
    if not verified and relay_egress:
        return False, (
            f"relay rotated to {block or '?'} but its own probe saw {relay_egress}, "
            "outside that block"
        )
    exit_ip = _probe_relay_spec(spec)
    if not exit_ip and verified and relay_egress:
        # The relay proved the block dials out; the local probe can fail on a
        # cold tunnel and still be healthy.
        exit_ip = relay_egress
    if not exit_ip:
        return False, (
            f"relay rotated to {block or '?'} but no egress could be confirmed; "
            "check the relay host allowlist and TLS certificate"
        )
    suffix = "" if relay_egress else " (relay-side probe unavailable)"
    return True, f"relay {where} -> {block} (exit {exit_ip}){suffix}"

def is_relay_mode(cfg: dict | None = None) -> bool:
    """True when the active custom pool is a block relay.

    The relay is a device-hygiene lane, not a privacy lane: if it is selected
    and unavailable, traffic must fail loudly instead of leaking out over the
    burnt WARP address.
    """
    if cfg is None:
        cfg = get_egress_config()
    if str(cfg.get("mode", "warp")) != "custom":
        return False
    specs = parse_proxy_specs(
        cfg.get("custom_proxy", "127.0.0.1:10808"),
        str(cfg.get("custom_type", "socks5")).lower(),
    )
    return all(s.get("type") == "relay" for s in specs)

def parse_proxy_specs(raw: str, default_type: str = "socks5") -> list[dict]:
    """Relay URLs plus all existing OpenNexus authenticated proxy formats."""
    import re
    from urllib.parse import unquote
    specs = []
    for item in re.split(r"[,;\s]+", (raw or "").strip()):
        if item.lower().startswith(("relay://", "relaytls://", "relay+tls://", "relayplain://", "relay+tcp://", "relay-insecure://")):
            spec = _parse_proxy_entry(item, default_type)
        else:
            entry = _parse_proxy_item(item)
            spec = None if not entry else {
                "host": entry["host"], "port": entry["port"],
                "type": entry["scheme"] or default_type, "tls": False,
                "username": unquote(entry["user"]), "password": unquote(entry["password"]),
            }
        if spec:
            specs.append(spec)
            if len(specs) >= MAX_PROXIES:
                break
    return specs or [{"host": "127.0.0.1", "port": 10808, "type": "socks5", "tls": False, "username": "", "password": ""}]
