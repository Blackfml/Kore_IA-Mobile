"""Optional TLS browser impersonation transport with silent http.client fallback.

Uses ``curl_cffi`` when available so outbound HTTPS requests carry a standard
browser TLS fingerprint. Falls back transparently to Python's stdlib
``http.client`` when ``curl_cffi`` is absent or disabled.
"""
from __future__ import annotations

import http.client
import socket
import ssl
import urllib.parse
from dataclasses import dataclass
from typing import Any, Iterator

try:
    from curl_cffi import requests as _curl_requests  # type: ignore[import-not-found]
    HAS_CURL_CFFI = True
except Exception:  # noqa: BLE001
    _curl_requests = None
    HAS_CURL_CFFI = False


@dataclass
class TransportResponse:
    """Uniform response wrapper for both curl_cffi and http.client transports."""

    status: int
    headers: dict[str, str]
    body: bytes = b""
    _stream_iter: Iterator[bytes] | None = None
    _closer: Any = None
    engine: str = "http.client"

    def iter_chunks(self, chunk_size: int = 8192) -> Iterator[bytes]:
        """Yield response body chunks, whether buffered or streamed."""
        if self._stream_iter is not None:
            try:
                for chunk in self._stream_iter:
                    if chunk:
                        yield chunk
            finally:
                self.close()
        elif self.body:
            yield self.body

    def read_all(self) -> bytes:
        """Read and return the complete response body."""
        if self._stream_iter is not None:
            parts = list(self.iter_chunks())
            self.body = b"".join(parts)
            self._stream_iter = None
        return self.body

    def close(self) -> None:
        """Release underlying network resources safely."""
        closer = self._closer
        self._closer = None
        if closer is not None:
            try:
                closer()
            except Exception:  # noqa: BLE001
                pass


def is_available() -> bool:
    """Return True when curl_cffi TLS impersonation is installed."""
    return HAS_CURL_CFFI


def _normalize_headers(raw_headers: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    if hasattr(raw_headers, "items"):
        for k, v in raw_headers.items():
            out[str(k).lower()] = str(v)
    elif isinstance(raw_headers, (list, tuple)):
        for k, v in raw_headers:
            out[str(k).lower()] = str(v)
    return out


def _post_curl_cffi(
    url: str,
    headers: dict[str, str],
    body: bytes,
    timeout: float,
    proxy: str | None,
    impersonate: str,
    stream: bool,
) -> TransportResponse:
    proxies = {"http": proxy, "https": proxy} if proxy else None
    kwargs: dict[str, Any] = {
        "headers": headers,
        "data": body,
        "timeout": timeout,
        "stream": stream,
    }
    if proxies:
        kwargs["proxies"] = proxies
    if impersonate:
        kwargs["impersonate"] = impersonate
    resp = _curl_requests.post(url, **kwargs)
    hdrs = _normalize_headers(resp.headers)
    if stream:
        return TransportResponse(
            status=int(resp.status_code),
            headers=hdrs,
            _stream_iter=resp.iter_content(chunk_size=8192),
            _closer=resp.close,
            engine="curl_cffi",
        )
    data = bytes(resp.content or b"")
    try:
        resp.close()
    except Exception:  # noqa: BLE001
        pass
    return TransportResponse(
        status=int(resp.status_code),
        headers=hdrs,
        body=data,
        engine="curl_cffi",
    )


def _recv_exact(sock: socket.socket, size: int) -> bytes:
    """Read exactly ``size`` bytes or raise, since SOCKS handshakes are framing-based."""
    buf = bytearray()
    while len(buf) < size:
        chunk = sock.recv(size - len(buf))
        if not chunk:
            raise OSError("socks5: connection closed during handshake")
        buf += chunk
    return bytes(buf)


def _socks5_connect(
    proxy_host: str,
    proxy_port: int,
    dest_host: str,
    dest_port: int,
    timeout: float,
) -> socket.socket:
    """Open a SOCKS5 CONNECT tunnel to dest (remote DNS, i.e. socks5h semantics)."""
    sock = socket.create_connection((proxy_host, proxy_port), timeout=timeout)
    try:
        sock.settimeout(timeout)
        sock.sendall(b"\x05\x01\x00")  # VER=5, NMETHODS=1, METHOD=no-auth
        ver_method = _recv_exact(sock, 2)
        if ver_method[0] != 5 or ver_method[1] != 0:
            raise OSError(f"socks5: proxy refused no-auth (method {ver_method[1]})")

        name = dest_host.encode("idna")
        if len(name) > 255:
            raise OSError("socks5: host name too long")
        req = b"\x05\x01\x00\x03" + bytes([len(name)]) + name + int(dest_port).to_bytes(2, "big")
        sock.sendall(req)

        head = _recv_exact(sock, 4)
        if head[0] != 5 or head[1] != 0:
            raise OSError(f"socks5: connect failed (reply {head[1]})")
        atyp = head[3]
        if atyp == 1:
            _recv_exact(sock, 4)
        elif atyp == 4:
            _recv_exact(sock, 16)
        elif atyp == 3:
            _recv_exact(sock, _recv_exact(sock, 1)[0])
        else:
            raise OSError(f"socks5: unknown address type {atyp}")
        _recv_exact(sock, 2)  # bound port
        return sock
    except Exception:
        try:
            sock.close()
        except OSError:
            pass
        raise


def _open_http_conn(parsed: urllib.parse.ParseResult, timeout: float, proxy: str | None) -> tuple[http.client.HTTPConnection, str]:
    scheme = (parsed.scheme or "https").lower()
    host = parsed.hostname or ""
    port = parsed.port or (443 if scheme == "https" else 80)
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"

    proxy_scheme = (proxy or "").lower().split("://", 1)[0]
    if proxy and proxy_scheme in ("socks5", "socks5h", "socks4", "socks4a"):
        pp = urllib.parse.urlparse(proxy)
        raw = _socks5_connect(pp.hostname or "127.0.0.1", pp.port or 1080, host, port, timeout)
        if scheme == "https":
            ctx = ssl.create_default_context()
            tls_sock = ctx.wrap_socket(raw, server_hostname=host)
            conn: http.client.HTTPConnection = http.client.HTTPSConnection(host, port, timeout=timeout)
            conn.sock = tls_sock
            return conn, path
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
        conn.sock = raw
        return conn, path

    if proxy and proxy_scheme in ("http", "https"):
        pp = urllib.parse.urlparse(proxy)
        phost = pp.hostname or "127.0.0.1"
        pport = pp.port or (443 if pp.scheme == "https" else 80)
        if scheme == "https":
            ctx = ssl.create_default_context()
            conn: http.client.HTTPConnection = http.client.HTTPSConnection(phost, pport, timeout=timeout, context=ctx)
            conn.set_tunnel(host, port)
            return conn, path
        conn = http.client.HTTPConnection(phost, pport, timeout=timeout)
        return conn, parsed.geturl()

    if scheme == "https":
        ctx = ssl.create_default_context()
        return http.client.HTTPSConnection(host, port, timeout=timeout, context=ctx), path
    return http.client.HTTPConnection(host, port, timeout=timeout), path


def _post_http_client(
    url: str,
    headers: dict[str, str],
    body: bytes,
    timeout: float,
    proxy: str | None,
    stream: bool,
) -> TransportResponse:
    parsed = urllib.parse.urlparse(url)
    conn, target = _open_http_conn(parsed, timeout, proxy)
    req_headers = dict(headers)
    req_headers.setdefault("Content-Length", str(len(body)))
    try:
        conn.request("POST", target, body=body, headers=req_headers)
        resp = conn.getresponse()
    except Exception:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass
        raise

    hdrs = _normalize_headers(resp.getheaders())
    if stream:
        def _gen() -> Iterator[bytes]:
            while True:
                chunk = resp.read(4096)
                if not chunk:
                    break
                yield chunk

        return TransportResponse(
            status=int(resp.status),
            headers=hdrs,
            _stream_iter=_gen(),
            _closer=conn.close,
            engine="http.client",
        )

    try:
        data = resp.read()
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass
    return TransportResponse(
        status=int(resp.status),
        headers=hdrs,
        body=data,
        engine="http.client",
    )


def post(
    url: str,
    headers: dict[str, str],
    body: bytes,
    timeout: float = 45.0,
    proxy: str | None = None,
    *,
    impersonate: str = "chrome124",
    stream: bool = False,
) -> TransportResponse:
    """Send an HTTP POST using curl_cffi when available, else http.client."""
    use_cffi = HAS_CURL_CFFI and bool(impersonate) and impersonate.lower() not in ("off", "none", "false", "0")
    if use_cffi:
        try:
            return _post_curl_cffi(url, headers, body, timeout, proxy, impersonate, stream)
        except Exception:  # noqa: BLE001
            pass
    return _post_http_client(url, headers, body, timeout, proxy, stream)
