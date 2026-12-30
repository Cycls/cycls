"""The guarded network path: only public addresses, only approved hosts, no redirects."""
import asyncio
import ipaddress
import re
import socket
from urllib.parse import urlparse

import httpx2

ANY_PUBLIC = "*"   # any public DNS name (a person's own instance), never an address literal
_PRIVATE_TAILS = (".local", ".localhost", ".internal", ".lan", ".home", ".corp", ".test", ".invalid")
_NAT64 = (ipaddress.ip_network("64:ff9b::/96"), ipaddress.ip_network("64:ff9b:1::/48"))
transport = None   # tests put a fake network here


class UnsafeEndpoint(ValueError):
    """A URL that must not be dialled. Never carries a secret."""


def public_address(value):
    """An IPv6 form that carries an IPv4 one (mapped, 6to4, Teredo, NAT64, compatible) is judged by both."""
    ip = ipaddress.ip_address(value.split("%")[0])
    seen = [ip]
    if ip.version == 6:
        seen += [a for a in (ip.ipv4_mapped, ip.sixtofour) if a] + list(ip.teredo or ())
        if any(ip in n for n in _NAT64) or int(ip) >> 32 == 0:
            seen.append(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
        if ip.ipv4_mapped:
            seen = seen[1:]
    return all(a.is_global and not (a.is_multicast or a.is_unspecified) for a in seen)


def host_ok(url, hosts):
    """https on the default port, no credentials, a DNS name matching `hosts` (exact, or ANY_PUBLIC)."""
    u = urlparse(str(url or ""))
    try:
        port = u.port
    except ValueError:
        return False
    host = (u.hostname or "").lower()
    if u.scheme != "https" or u.username or u.password or port not in (None, 443):
        return False
    if not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", host) or re.fullmatch(r"[0-9.]+", host):
        return False
    return any(host == h or (h == ANY_PUBLIC and not host.endswith(_PRIVATE_TAILS)) for h in hosts)


async def _resolve(host):
    return {str(i[4][0]) for i in await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)}


class PinnedTransport(httpx2.AsyncBaseTransport):
    """Connects to the address it just checked (so a name cannot be rebound in between), keeping the name for
    the Host header and the certificate."""

    def __init__(self, hosts):
        self.hosts = tuple(hosts)
        self.inner = transport or httpx2.AsyncHTTPTransport()

    async def handle_async_request(self, request):
        host = request.url.host
        if not host_ok(str(request.url), self.hosts):
            raise UnsafeEndpoint("endpoint is not on an approved https host")
        try:
            found = await _resolve(host)
        except OSError:
            raise UnsafeEndpoint("endpoint host did not resolve") from None
        if not found or not all(public_address(a) for a in found):
            raise UnsafeEndpoint("endpoint host resolves to a non-public address")
        request.url = request.url.copy_with(host=min(found, key=lambda a: ":" in a))   # IPv4 first
        request.extensions = {**request.extensions, "sni_hostname": host}
        return await self.inner.handle_async_request(request)

    async def aclose(self):
        await self.inner.aclose()


def client(hosts, *, headers=None, timeout=30.0):
    return httpx2.AsyncClient(transport=PinnedTransport(hosts), headers=headers, timeout=timeout,
                              follow_redirects=False)
