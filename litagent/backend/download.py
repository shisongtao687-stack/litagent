import http.client
import ipaddress
import socket
import ssl
from urllib.parse import urljoin, urlsplit, urlunsplit

from .errors import BadRequestError


def public_target(url):
    try:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None:
            raise ValueError
        port = parts.port or (443 if parts.scheme == "https" else 80)
        addresses = socket.getaddrinfo(parts.hostname, port, type=socket.SOCK_STREAM)
        for _, _, _, _, address in addresses:
            ip = ipaddress.ip_address(address[0])
            if not ip.is_global or ip.is_multicast:
                raise ValueError
        return parts, port, addresses[0][4][0]
    except (OSError, ValueError, IndexError) as exc:
        raise BadRequestError("Invalid PDF download target") from exc


def download(url, *, headers, timeout, retries):
    for _ in range(6):
        parts, port, address = public_target(url)
        conn = http.client.HTTPConnection(parts.hostname, port, timeout=timeout)
        try:
            # Connect to the checked address while retaining the hostname for TLS and Host.
            conn.sock = socket.create_connection((address, port), timeout)
            if parts.scheme == "https":
                conn.sock = ssl.create_default_context().wrap_socket(conn.sock, server_hostname=parts.hostname)
            conn.request("GET", urlunsplit(("", "", parts.path or "/", parts.query, "")), headers=headers)
            response = conn.getresponse()
            if response.status in (301, 302, 303, 307, 308) and response.getheader("Location"):
                url = urljoin(url, response.getheader("Location"))
                continue
            if response.status != 200:
                raise OSError("PDF download failed")
            return response.read(), {k.lower(): v for k, v in response.getheaders()}
        finally:
            conn.close()
    raise OSError("Too many PDF redirects")

