"""Which local user opened a connection to the backend (credential boundary).

WARP spec 05 A2.6: with the boundary on (:mod:`app.agent_boundary`), coding
agents run as a second Unix user (``agent`` by default) with no sudo and no
read access to the token.
A request is then an agent's because of *who sent it*, not because it says so:
the ``X-LoomAI-Actor`` marker can only add the agent label, never remove it.

On Linux every TCP socket in this network namespace is listed in
``/proc/net/tcp`` and ``/proc/net/tcp6`` with the uid that owns it. For a
connection that starts inside the container, the client's address and port
find that socket and so its owner.

A request can reach the backend three ways:

- Directly, from inside the container (an agent's ``curl``, the MCP server,
  the CLI): the peer address is local and the socket's owner decides.
- Through nginx (the combined image and the split frontend container). nginx
  sets ``X-LoomAI-Peer: <client addr>:<client port>`` (replacing any value a
  client sent). When that client address is local to this container, its
  socket's owner decides; an agent cannot hide behind nginx.
- From outside (the browser through the published port or the hub proxy):
  the address is not local and the request is a person's as before.

A local connection whose owner cannot be found is treated as an agent's (fail
closed). With the boundary off the module answers "not an agent" for every
request and the marker alone decides, as before.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import time

logger = logging.getLogger(__name__)

PEER_HEADER = b"x-loomai-peer"
_PROC_TCP = ("/proc/net/tcp", "/proc/net/tcp6")
_LOCAL_TTL = 30.0
_local_cache: tuple[float, frozenset] = (0.0, frozenset())


def agent_uid() -> int | None:
    """The agent user's uid, or None when the boundary is off (:mod:`app.agent_boundary`)."""
    from app.agent_boundary import agent_uid as _uid
    return _uid()


def _ip(text: str):
    try:
        addr = ipaddress.ip_address(text.strip().strip("[]"))
    except ValueError:
        return None
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        return addr.ipv4_mapped
    return addr


def _proc_addr(hex_addr: str):
    """Decode a /proc/net/tcp{,6} ``ADDR:PORT`` field."""
    addr_hex, port_hex = hex_addr.split(":")
    raw = bytes.fromhex(addr_hex)
    if len(raw) == 4:
        addr = ipaddress.IPv4Address(raw[::-1])
    else:
        # Four 32-bit words, each in host (little-endian) order
        words = b"".join(raw[i:i + 4][::-1] for i in range(0, 16, 4))
        addr = ipaddress.IPv6Address(words)
        if addr.ipv4_mapped:
            addr = addr.ipv4_mapped
    return addr, int(port_hex, 16)


def _sockets():
    """Yield (local addr, local port, uid) for every TCP socket in this namespace."""
    for path in _PROC_TCP:
        try:
            with open(path) as f:
                next(f, None)
                for line in f:
                    fields = line.split()
                    if len(fields) < 8:
                        continue
                    try:
                        addr, port = _proc_addr(fields[1])
                        yield addr, port, int(fields[7])
                    except ValueError:
                        continue
        except OSError:
            continue


def local_addresses() -> frozenset:
    """This container's own addresses: every address a socket here is bound to, plus loopback."""
    global _local_cache
    now = time.monotonic()
    if now - _local_cache[0] < _LOCAL_TTL:
        return _local_cache[1]
    found = {ipaddress.ip_address("127.0.0.1"), ipaddress.ip_address("::1")}
    try:
        with open("/proc/net/fib_trie") as f:
            lines = f.read().splitlines()
        for i, line in enumerate(lines):
            if "/32 host LOCAL" in line and i > 0:
                addr = _ip(lines[i - 1].split()[-1])
                if addr is not None:
                    found.add(addr)
    except OSError:
        pass
    try:
        with open("/proc/net/if_inet6") as f:
            for line in f:
                addr = _ip(":".join(line.split()[0][i:i + 4] for i in range(0, 32, 4)))
                if addr is not None:
                    found.add(addr)
    except OSError:
        pass
    _local_cache = (now, frozenset(found))
    return _local_cache[1]


def is_local(addr) -> bool:
    return addr is not None and (addr.is_loopback or addr in local_addresses())


def socket_owner(addr, port: int) -> int | None:
    """The uid owning the TCP socket bound to ``addr:port`` here, if any."""
    for local, local_port, uid in _sockets():
        if local_port == port and local == addr:
            return uid
    return None


def _judge(addr, port: int) -> bool | None:
    """Whether the socket at ``addr:port`` is the agent's.

    True or False when the socket belongs to this network namespace; None when
    the address is someone else's (a browser, the hub proxy). The socket table
    decides first, so a local address missing from :func:`local_addresses`
    cannot pass for an outside one. A local address whose socket is not found
    counts as the agent's (fail closed).
    """
    if addr is None:
        return None
    uid = socket_owner(addr, port)
    if uid is not None:
        return uid == agent_uid()
    if is_local(addr):
        logger.warning("No owner found for local connection %s:%s; treating it as an agent's", addr, port)
        return True
    return None


def _forwarded(scope) -> tuple | None:
    for name, raw in scope.get("headers") or []:
        if name == PEER_HEADER:
            text = raw.decode("latin-1").strip()
            host, sep, port = text.rpartition(":")
            if not sep or not port.isdigit():
                return None
            addr = _ip(host)
            return (addr, int(port)) if addr is not None else None
    return None


def is_agent_peer(scope) -> bool:
    """True when this HTTP or WebSocket request was opened by the agent user's process."""
    if agent_uid() is None:
        return False
    client = scope.get("client")
    if not client:
        return False
    if _judge(_ip(str(client[0])), int(client[1])):
        return True
    # A local connection owned by another user (nginx, the person's terminal),
    # or one from outside (the split frontend's nginx): if the proxy says who
    # its client was, judge that client. The header can only add the agent
    # label: a direct agent connection was already caught above.
    forwarded = _forwarded(scope)
    if forwarded is not None:
        return bool(_judge(*forwarded))
    return False


class ForwardedSchemeMiddleware:
    """Take the scheme from nginx's ``X-Forwarded-Proto``, and nothing else.

    With the credential boundary on, uvicorn runs with ``--no-proxy-headers``
    so the client address it reports is the real transport peer (it would
    otherwise take ``X-Forwarded-For`` from any loopback caller, an agent
    included). The scheme still matters for redirects behind TLS, so it is
    taken here, only from a loopback peer (the in-container nginx). A forged
    scheme changes no identity.
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] in ("http", "websocket"):
            client = scope.get("client")
            addr = _ip(str(client[0])) if client else None
            if addr is not None and addr.is_loopback:
                for name, raw in scope.get("headers") or []:
                    if name == b"x-forwarded-proto":
                        proto = raw.decode("latin-1").split(",")[0].strip().lower()
                        if proto in ("http", "https"):
                            secure = proto == "https"
                            scheme = ("wss" if secure else "ws") if scope["type"] == "websocket" else proto
                            scope = {**scope, "scheme": scheme}
                        break
        await self.app(scope, receive, send)
