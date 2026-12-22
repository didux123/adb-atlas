"""Which Host headers a local page accepts (a DNS rebinding site sends its own)."""

from __future__ import annotations

import ipaddress

LOOPBACK = {"127.0.0.1", "localhost", "::1"}
ALL_INTERFACES = {"0.0.0.0", "::"}


def _hostport(host: str, port: int) -> str:
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"  # IPv6 literal
    return f"{host}:{port}"


def allowed_hosts(host: str, port: int) -> set[str]:
    """Host header values accepted: the bound host:port (any loopback name when
    bound to loopback). Anything else (DNS rebinding) is refused."""
    names = LOOPBACK if host in LOOPBACK else {host}
    return {_hostport(name, port) for name in names}


def _is_address(header: str, port: int) -> bool:
    name, _, sent_port = header.rpartition(":")
    try:
        ipaddress.ip_address(name.strip("[]"))
    except ValueError:
        return False
    return sent_port == str(port)


def host_allowed(header: str | None, host: str, port: int) -> bool:
    """`header` designates the page bound to host:port. Bound to every interface,
    any IP address is fine: a rebinding attack needs a name."""
    if not header:
        return False
    header = header.lower()
    if port == 80 and not header.endswith(":80"):  # browsers leave it out
        header += ":80"
    if host in ALL_INTERFACES:
        return header in allowed_hosts("localhost", port) or _is_address(header, port)
    return header in {h.lower() for h in allowed_hosts(host, port)}
