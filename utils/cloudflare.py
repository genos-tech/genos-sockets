"""Cloudflare's published ranges, for finding the visitor's address behind it (MIP-3088).

The same rule as genos-api's `origin/middleware/real_client_ip.py`: Cloudflare puts the
visitor's address in `CF-Connecting-IP`, and that header is believed only when the peer our own
proxy saw is inside a published Cloudflare range. Anything else leaves the address as it was, so
anyone who sends through Cloudflare could name any address. So it is off here unless
`TRUST_CLOUDFLARE_IP=1`: set that only when every connection comes through our own Cloudflare zone.

The list is https://www.cloudflare.com/ips-v4 and `ips-v6`; `scripts/check_cloudflare_ranges.py`
compares it with the live one. This module only judges the values it is given and logs nothing.
"""

import ipaddress
import os

CLOUDFLARE_RANGES = (
    # https://www.cloudflare.com/ips-v4
    "173.245.48.0/20",
    "103.21.244.0/22",
    "103.22.200.0/22",
    "103.31.4.0/22",
    "141.101.64.0/18",
    "108.162.192.0/18",
    "190.93.240.0/20",
    "188.114.96.0/20",
    "197.234.240.0/22",
    "198.41.128.0/17",
    "162.158.0.0/15",
    "104.16.0.0/13",
    "104.24.0.0/14",
    "172.64.0.0/13",
    "131.0.72.0/22",
    # https://www.cloudflare.com/ips-v6
    "2400:cb00::/32",
    "2606:4700::/32",
    "2803:f800::/32",
    "2405:b500::/32",
    "2405:8100::/32",
    "2a06:98c0::/29",
    "2c0f:f248::/32",
)

_NETWORKS = tuple(ipaddress.ip_network(r) for r in CLOUDFLARE_RANGES)


def _parse(value):
    try:
        return ipaddress.ip_address((value or "").strip())
    except ValueError:
        return None


def is_cloudflare_address(value):
    addr = _parse(value)
    if addr is None:
        return False
    if addr.version == 6 and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return any(addr.version == net.version and addr in net for net in _NETWORKS)


def _enabled():
    return os.environ.get("TRUST_CLOUDFLARE_IP", "").strip().lower() in {"1", "true", "yes", "on"}


def visitor_address(last_hop, connecting_ip):
    """The visitor's address when `last_hop` is Cloudflare, else None."""
    if not _enabled() or not is_cloudflare_address(last_hop):
        return None
    # One plain address only: a list, a port or a name is not what Cloudflare sends.
    visitor = _parse(connecting_ip)
    return str(visitor) if visitor else None
