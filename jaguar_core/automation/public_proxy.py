"""Loopback HTTP proxy that pins each outbound request to a public IP."""

from __future__ import annotations

import ipaddress
import select
import socket
import socketserver
import threading
from urllib.parse import urlsplit, urlunsplit

_MAX_HEADER_BYTES = 64 * 1024
_MAX_BODY_BYTES = 25 * 1024 * 1024


def _resolve_public_addresses(host: str, port: int):
    try:
        literal = ipaddress.ip_address(host)
        addresses = [literal]
    except ValueError:
        try:
            ascii_host = host.rstrip(".").encode("idna").decode("ascii")
            records = socket.getaddrinfo(
                ascii_host,
                port,
                type=socket.SOCK_STREAM,
            )
        except (UnicodeError, OSError) as error:
            raise ValueError("The website host could not be resolved.") from error
        addresses = list({
            ipaddress.ip_address(record[4][0].split("%", 1)[0])
            for record in records
        })

    if not addresses:
        raise ValueError("The website host has no usable address.")
    if any(not address.is_global for address in addresses):
        raise ValueError("Private, local, link-local, and reserved addresses are blocked.")
    return addresses


def validate_public_url(url: str) -> str:
    parsed = urlsplit(url)
    scheme = parsed.scheme.casefold()
    if scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Only public HTTP and HTTPS websites are allowed.")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("Credentials in website URLs are not allowed.")

    default_port = 443 if scheme == "https" else 80
    try:
        port = parsed.port or default_port
    except ValueError as error:
        raise ValueError("The website URL has an invalid port.") from error
    if port != default_port:
        raise ValueError("Only standard HTTP and HTTPS ports are allowed.")

    _resolve_public_addresses(parsed.hostname, port)
    return urlunsplit(parsed)


def _connect_public(host: str, port: int):
    addresses = _resolve_public_addresses(host, port)
    last_error = None
    for address in addresses:
        try:
            return socket.create_connection((str(address), port), timeout=10)
        except OSError as error:
            last_error = error
    raise OSError("Could not connect to the validated public website.") from last_error


class _ProxyHandler(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(30)
        try:
            request_line = self.rfile.readline(_MAX_HEADER_BYTES + 1)
            if not request_line or len(request_line) > _MAX_HEADER_BYTES:
                self._respond(400, "Invalid request.")
                return
            parts = request_line.decode("iso-8859-1").strip().split(" ", 2)
            if len(parts) != 3:
                self._respond(400, "Invalid request.")
                return
            method, target, version = parts
            headers = self._read_headers()
            if headers is None:
                self._respond(400, "Invalid headers.")
                return

            if method.upper() == "CONNECT":
                self._handle_connect(target)
                return
            self._handle_http(method, target, version, headers)
        except ValueError as error:
            self._respond(403, str(error))
        except (OSError, UnicodeError):
            self._respond(502, "The website connection failed.")

    def _read_headers(self):
        headers = []
        size = 0
        while True:
            line = self.rfile.readline(_MAX_HEADER_BYTES + 1)
            size += len(line)
            if not line or size > _MAX_HEADER_BYTES:
                return None
            if line in (b"\r\n", b"\n"):
                return headers
            try:
                name, value = line.decode("iso-8859-1").split(":", 1)
            except ValueError:
                return None
            headers.append((name.strip(), value.strip()))

    def _handle_connect(self, authority):
        host, port = _parse_authority(authority, 443)
        upstream = _connect_public(host, port)
        try:
            self.wfile.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            self.wfile.flush()
            _relay(self.connection, upstream)
        finally:
            upstream.close()

    def _handle_http(self, method, target, version, headers):
        parsed = urlsplit(target)
        if parsed.scheme.casefold() != "http" or not parsed.hostname:
            raise ValueError("Only public HTTP and HTTPS websites are allowed.")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("Credentials in website URLs are not allowed.")
        port = parsed.port or 80
        if port != 80:
            raise ValueError("Only standard HTTP and HTTPS ports are allowed.")

        upstream = _connect_public(parsed.hostname, port)
        try:
            origin_target = urlunsplit(("", "", parsed.path or "/", parsed.query, ""))
            upstream.sendall(
                f"{method} {origin_target} {version}\r\n".encode("iso-8859-1")
            )
            has_host = False
            content_length = 0
            chunked = False
            for name, value in headers:
                lowered = name.casefold()
                if lowered in {"proxy-authorization", "proxy-connection", "connection"}:
                    continue
                if lowered == "host":
                    has_host = True
                if lowered == "content-length":
                    try:
                        content_length = int(value)
                    except ValueError as error:
                        raise ValueError("Invalid request body length.") from error
                if lowered == "transfer-encoding" and value.casefold() == "chunked":
                    chunked = True
                upstream.sendall(
                    f"{name}: {value}\r\n".encode("iso-8859-1")
                )
            if not has_host:
                upstream.sendall(
                    f"Host: {parsed.hostname}\r\n".encode("iso-8859-1")
                )
            upstream.sendall(b"Connection: close\r\n\r\n")

            if chunked:
                self._forward_chunked_body(upstream)
            elif content_length:
                if content_length < 0 or content_length > _MAX_BODY_BYTES:
                    raise ValueError("The request body is too large.")
                self._forward_bytes(upstream, content_length)

            while True:
                chunk = upstream.recv(65536)
                if not chunk:
                    break
                self.wfile.write(chunk)
            self.wfile.flush()
        finally:
            upstream.close()

    def _forward_bytes(self, upstream, length):
        remaining = length
        while remaining:
            chunk = self.rfile.read(min(65536, remaining))
            if not chunk:
                raise OSError("Incomplete request body.")
            upstream.sendall(chunk)
            remaining -= len(chunk)

    def _forward_chunked_body(self, upstream):
        total = 0
        while True:
            line = self.rfile.readline(128)
            if not line:
                raise OSError("Incomplete chunked request body.")
            upstream.sendall(line)
            try:
                chunk_size = int(line.split(b";", 1)[0].strip(), 16)
            except ValueError as error:
                raise ValueError("Invalid chunked request body.") from error
            if chunk_size < 0 or total + chunk_size > _MAX_BODY_BYTES:
                raise ValueError("The request body is too large.")
            if chunk_size == 0:
                trailer = self.rfile.readline(_MAX_HEADER_BYTES + 1)
                while trailer not in (b"\r\n", b"\n", b""):
                    upstream.sendall(trailer)
                    trailer = self.rfile.readline(_MAX_HEADER_BYTES + 1)
                upstream.sendall(trailer)
                return
            self._forward_bytes(upstream, chunk_size + 2)
            total += chunk_size

    def _respond(self, status, message):
        body = message.encode("utf-8", errors="replace")
        try:
            self.wfile.write(
                f"HTTP/1.1 {status} Error\r\n"
                "Connection: close\r\n"
                "Content-Type: text/plain; charset=utf-8\r\n"
                f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
                + body
            )
            self.wfile.flush()
        except OSError:
            pass


def _parse_authority(authority: str, default_port: int):
    parsed = urlsplit("//" + authority)
    if not parsed.hostname or parsed.username is not None or parsed.password is not None:
        raise ValueError("Invalid website destination.")
    try:
        port = parsed.port or default_port
    except ValueError as error:
        raise ValueError("Invalid website port.") from error
    if port != default_port:
        raise ValueError("Only standard HTTP and HTTPS ports are allowed.")
    return parsed.hostname, port


def _relay(client, upstream):
    sockets = (client, upstream)
    while True:
        readable, _, exceptional = select.select(sockets, [], sockets, 30)
        if exceptional or not readable:
            return
        for source in readable:
            target = upstream if source is client else client
            data = source.recv(65536)
            if not data:
                return
            target.sendall(data)


class PublicEgressProxy:
    """Run a local proxy that blocks private destinations and pins DNS."""

    def __init__(self):
        self._server = socketserver.ThreadingTCPServer(
            ("127.0.0.1", 0),
            _ProxyHandler,
        )
        self._server.daemon_threads = True
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            daemon=True,
        )
        self._thread.start()

    @property
    def url(self) -> str:
        host, port = self._server.server_address
        return f"http://{host}:{port}"

    def close(self):
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2)
