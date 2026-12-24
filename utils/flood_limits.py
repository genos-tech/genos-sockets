"""Server-side flood limits for the Socket.IO handlers (MIP-2233).

Three small in-memory guards, all per process (this service runs one gevent
process; a restart clears them, which only ever loosens a limit):

* a token bucket per (socket id, namespace, event type): `typing`,
  `presence.ping` and `heartbeat` are re-broadcast to a whole room, and the
  client-side debounce is only a request, so a script could otherwise make
  every teammate's browser redraw as fast as it can emit;
* a cap on open connections per user and per client IP;
* a short cache of tokens Django just refused, so a script replaying one junk
  token stops costing a Django call per connect.

Every limit is tunable by environment variable and has a default well above
what the real client does. A refused hint event is dropped silently (typing
and presence are best-effort); a refused connection is closed with a logged
reason. Nothing here logs a token or an IP; the cache keeps only a hash.
"""

import hashlib
import os
import re
import threading
import time

from flask_socketio import ConnectionRefusedError

from utils import cloudflare
from utils.custom_logger import CustomLogger

logger = CustomLogger.setup_logger()

# `burst:per_second` per event. Defaults sit far above the real client:
# typing is debounced to one emit per couple of seconds, presence.ping and
# heartbeat come about once a minute.
DEFAULT_RATES = {
    "typing": "6:1",
    "presence.ping": "3:0.1",
    "heartbeat": "5:0.2",
    # Sent once per token renewal, about every 30 minutes (MIP-2781).
    "rebind_token": "3:0.02",
}
ENV_RATE_PREFIX = "SOCKETS_RATE_"  # SOCKETS_RATE_TYPING, SOCKETS_RATE_PRESENCE_PING, ...
ENV_MAX_CONN_PER_USER = "SOCKETS_MAX_CONNECTIONS_PER_USER"
ENV_MAX_CONN_PER_IP = "SOCKETS_MAX_CONNECTIONS_PER_IP"
ENV_BAD_TOKEN_TTL = "SOCKETS_BAD_TOKEN_TTL_SECONDS"
ENV_TRUSTED_PROXY_HOPS = "SOCKETS_TRUSTED_PROXY_HOPS"

DEFAULT_MAX_CONN_PER_USER = 20  # many tabs and devices, but not hundreds
DEFAULT_MAX_CONN_PER_IP = 100  # an office behind one NAT
DEFAULT_BAD_TOKEN_TTL = 30
DEFAULT_TRUSTED_PROXY_HOPS = 1  # Railway's edge is the one proxy in front

# A refused hint is logged once per socket and event, not once per drop.
_now = time.monotonic

_lock = threading.Lock()
_buckets = {}  # (sid, namespace, event) -> [tokens, last_refill, already_logged]
_conns = {}  # (sid, namespace) -> {"ip": str, "user": str | None}
_per_ip = {}  # ip -> count
_per_user = {}  # user_id -> count
_bad_tokens = {}  # sha256(token) -> expiry on the `_now` clock
_BAD_TOKENS_MAX = 5_000


def _env_number(name, default, cast=int):
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = cast(raw)
    except ValueError:
        logger.warning(f"flood_limits: {name} is not a number, using the default")
        return default
    return value if value >= 0 else default


def _rate_for(event):
    env_name = ENV_RATE_PREFIX + event.upper().replace(".", "_")
    raw = os.environ.get(env_name) or DEFAULT_RATES[event]
    try:
        burst, per_second = raw.split(":")
        burst, per_second = float(burst), float(per_second)
        if burst < 1 or per_second < 0:
            raise ValueError
    except ValueError:
        logger.warning(f"flood_limits: {env_name} must look like '6:1', using the default")
        burst, per_second = (float(x) for x in DEFAULT_RATES[event].split(":"))
    return burst, per_second


def allow_event(sid, namespace, event):
    """Take one token from this socket's bucket for `event`; False = drop it."""
    burst, per_second = _rate_for(event)
    key = (sid, namespace, event)
    now = _now()
    with _lock:
        bucket = _buckets.get(key)
        if bucket is None:
            bucket = _buckets[key] = [burst, now, False]
        tokens = min(burst, bucket[0] + (now - bucket[1]) * per_second)
        bucket[1] = now
        if tokens >= 1:
            bucket[0] = tokens - 1
            return True
        bucket[0] = tokens
        first_drop = not bucket[2]
        bucket[2] = True
    if first_drop:
        logger.warning(f"flood_limits: dropping `{event}` over its rate limit sid={sid}")
    return False


def client_ip(request):
    """The client address as the trusted proxy saw it.

    `X-Forwarded-For` is a list each proxy appends to, and the client can write
    the front of it; only the entries our own proxy added are trustworthy. With
    N trusted hops the real client is the Nth entry from the right.

    With Cloudflare in front, the last entry is a Cloudflare edge shared by many
    visitors, so the address Cloudflare reports is used instead.
    """
    hops = _env_number(ENV_TRUSTED_PROXY_HOPS, DEFAULT_TRUSTED_PROXY_HOPS)
    forwarded = request.headers.get("X-Forwarded-For", "")
    parts = [p.strip() for p in forwarded.split(",") if p.strip()]
    if hops > 0 and len(parts) >= hops:
        visitor = cloudflare.visitor_address(parts[-1], request.headers.get("CF-Connecting-IP"))
        return visitor or parts[-hops][:64]
    return (request.remote_addr or "unknown")[:64]


def try_open(sid, namespace, ip):
    """Count a new connection against its IP. Returns a refusal reason or None."""
    limit = _env_number(ENV_MAX_CONN_PER_IP, DEFAULT_MAX_CONN_PER_IP)
    with _lock:
        if limit and _per_ip.get(ip, 0) >= limit:
            reason = f"too many connections from one address (limit {limit})"
            logger.warning(f"flood_limits: connect refused sid={sid}: {reason}")
            return reason
        _conns[(sid, namespace)] = {"ip": ip, "user": None}
        _per_ip[ip] = _per_ip.get(ip, 0) + 1
    return None


def bind_user(sid, namespace, user_id):
    """Count a verified connection against its user. Returns a refusal reason or None."""
    limit = _env_number(ENV_MAX_CONN_PER_USER, DEFAULT_MAX_CONN_PER_USER)
    user_id = str(user_id)
    with _lock:
        entry = _conns.get((sid, namespace))
        if entry is None or entry["user"] is not None:
            return None
        if limit and _per_user.get(user_id, 0) >= limit:
            reason = f"too many connections for one user (limit {limit})"
            logger.warning(f"flood_limits: connect refused sid={sid}: {reason}")
            return reason
        entry["user"] = user_id
        _per_user[user_id] = _per_user.get(user_id, 0) + 1
    return None


def bound_user(sid, namespace):
    """The verified user of a connection, or None."""
    with _lock:
        entry = _conns.get((sid, namespace))
        return entry["user"] if entry else None


def release(sid, namespace):
    """Forget a connection and its buckets. Safe to call twice."""
    with _lock:
        entry = _conns.pop((sid, namespace), None)
        if entry is not None:
            _decrement(_per_ip, entry["ip"])
            if entry["user"] is not None:
                _decrement(_per_user, entry["user"])
        for key in [k for k in _buckets if k[0] == sid and k[1] == namespace]:
            del _buckets[key]


def _decrement(counter, key):
    left = counter.get(key, 0) - 1
    if left > 0:
        counter[key] = left
    else:
        counter.pop(key, None)


def _token_key(access_token):
    return hashlib.sha256(str(access_token).encode()).hexdigest()


def token_recently_refused(access_token):
    key = _token_key(access_token)
    with _lock:
        expires = _bad_tokens.get(key)
        if expires is None:
            return False
        if expires <= _now():
            del _bad_tokens[key]
            return False
        return True


def remember_refused_token(access_token):
    """Remember a token Django answered 401/403 for. Only the hash is kept."""
    ttl = _env_number(ENV_BAD_TOKEN_TTL, DEFAULT_BAD_TOKEN_TTL)
    if not ttl:
        return
    now = _now()
    with _lock:
        if len(_bad_tokens) >= _BAD_TOKENS_MAX:
            for stale in [k for k, exp in _bad_tokens.items() if exp <= now]:
                del _bad_tokens[stale]
            if len(_bad_tokens) >= _BAD_TOKENS_MAX:
                return  # a flood of distinct junk: stop growing, keep serving
        _bad_tokens[_token_key(access_token)] = now + ttl


def is_auth_refusal(message):
    """Whether an error string is Django saying the token itself is bad.

    A timeout or a 5xx is not: caching it would lock a real user out for the
    cache window just because Django blinked.
    """
    text = str(message or "")
    return (
        text.startswith(("401", "403")) or "401 Client Error" in text or "403 Client Error" in text
    )


# What a failed Django call reads like when asking again can work: a timeout or no
# connection (either HTTP client's wording), a 5xx, or a 429.
_TRANSIENT = re.compile(
    r"^Network error contacting Django|^(429|5\d\d):|\b429 Client Error|\b5\d\d Server Error"
    r"|Read timed out|Max retries exceeded|Connection aborted"
)


def is_transient_failure(message):
    """Whether Django failed to answer, as opposed to refusing the caller (MIP-2883)."""
    return bool(_TRANSIENT.search(str(message or ""))) and not is_auth_refusal(message)


def try_again_refusal():
    """Refuse a connect so the client knows to try again: it gets `connect_error` with
    `data.retry`. socket.io does not reconnect by itself after a refused connect."""
    return ConnectionRefusedError("The server is busy, try again.", {"retry": True})


def reset_for_tests():
    with _lock:
        _buckets.clear()
        _conns.clear()
        _per_ip.clear()
        _per_user.clear()
        _bad_tokens.clear()
