"""Authentication of calls from genos-api to this service's `/internal/*` routes.

genos-sockets is reachable from the internet (browsers connect to it), so an
internal route needs a credential only genos-api holds. It is its own secret,
`SOCKETS_INTERNAL_SECRET`: not the user-token key, which this service never
holds, and not genos-collab's, so a leak of one is not a leak of the others.

The request carries a timestamp and `sha256=HMAC(secret, "<timestamp>.<raw body>")`.
Signing the timestamp with the body means a captured request cannot be replayed
after `MAX_SKEW_SECONDS`, or re-aimed at another project by editing its body.
Nothing here needs a JWT library, which this service does not depend on.
"""

from __future__ import annotations

import hashlib
import hmac
import time

TIMESTAMP_HEADER = "X-Genos-Timestamp"
SIGNATURE_HEADER = "X-Genos-Signature"
SIGNATURE_PREFIX = "sha256="
MAX_SKEW_SECONDS = 60


def sign(secret: str, timestamp: str, body: bytes) -> str:
    """The `X-Genos-Signature` value for `body` sent at `timestamp`."""
    digest = hmac.new(
        secret.encode("utf-8"), timestamp.encode("utf-8") + b"." + body, hashlib.sha256
    ).hexdigest()
    return SIGNATURE_PREFIX + digest


def relay_headers(secret: str, authorization: str | None) -> dict:
    """The headers that tell genos-api a call was made by this service (MIP-3628).

    They sign the person's own token, not the body, over `relay:` so that no signature of an
    `/internal/*` body can stand in for one. genos-api then adds private keys to its answer (all
    start with `_`), which say who in a room an event is for. Empty with no secret configured:
    genos-api answers as it does to any client.
    """
    if not secret or not authorization:
        return {}
    token = authorization.removeprefix("Bearer ")
    timestamp = str(int(time.time()))
    return {
        TIMESTAMP_HEADER: timestamp,
        SIGNATURE_HEADER: sign(secret, timestamp, b"relay:" + token.encode("utf-8")),
    }


def verify(
    secret: str,
    timestamp: str | None,
    signature: str | None,
    body: bytes,
    *,
    now: float | None = None,
) -> bool:
    """Whether `signature` is `sign(secret, timestamp, body)` and `timestamp` is fresh.

    False for anything missing, malformed, stale (or from the future), or
    signed with another secret. An empty `secret` never verifies: a deploy
    that forgot to set it must refuse every call, not accept one signed with "".
    """
    if not secret or not timestamp or not signature:
        return False
    try:
        sent_at = int(timestamp)
    except ValueError:
        return False
    current = time.time() if now is None else now
    if abs(current - sent_at) > MAX_SKEW_SECONDS:
        return False
    return hmac.compare_digest(sign(secret, timestamp, body), signature)
