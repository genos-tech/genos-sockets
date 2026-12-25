"""
Django HTTP shim for v3 socketio handlers.

Calls Django directly (using a fresh `requests` session) instead of going
through the legacy `http_request_with_token` for two reasons:

  1. The legacy wrapper bakes `/api/v2/` into `DJANGO_BASEURL`, so a
     `url="api/v3/channels/"` would land at `/api/v2/api/v3/...`.
     Going direct lets the v3 layer own its URL convention.
  2. The legacy wrapper returns `{"error": "..."}` on any failure,
     which handlers must remember to check — and historically didn't,
     causing the silent-failure class of bugs this rewrite eliminates.
     `django_call` raises `BackendError` instead so `with_ack` catches
     it and surfaces a structured `err_ack` to the client. The error
     is structurally surfaceable; it cannot be ignored.
"""

import os
import re

import requests

from config.config import Config
from socketio_events_v3._helpers import BackendError, logger
from utils.internal_auth import relay_headers
from utils.refusal import refusal_of


# Default to the legacy DJANGO_BASEURL host portion in case the dedicated
# DJANGO_HOST env var isn't set in dev. We strip the `/api/vN` suffix so
# the v3 path can be appended cleanly.
def _derive_django_host():
    explicit = os.environ.get("DJANGO_HOST")
    if explicit:
        return explicit.rstrip("/")
    legacy = os.environ.get("DJANGO_BASEURL", "http://localhost:8890/api/v2")
    # Remove a trailing `/api/v<digits>` if present.
    for suffix in ("/api/v2", "/api/v3", "/api/v1"):
        if legacy.endswith(suffix):
            return legacy[: -len(suffix)]
    return legacy.rstrip("/")


DJANGO_HOST = _derive_django_host()

# Reuse a single connection-pooled session for efficiency. Matches the
# legacy module's pattern (it also keeps a module-level session).
_session = requests.Session()
DEFAULT_TIMEOUT = (3, 10)

# The only addresses this service asks for: plain segments, each closed by a slash. The ids in
# them come from the client, so anything else (a dot, a query, an encoded character) is refused
# here, once for every handler.
_PATH_RE = re.compile(r"(?:[A-Za-z0-9_-]+/)+")

# Sent on a call whose result THIS service announces to the room itself (MIP-1719): it tells
# genos-api not to announce the same thing a second time. Not a credential, and not trusted for
# anything else: a client that sets it on a plain REST call only silences the live notice of
# its OWN write.
RELAY_HEADER = "X-Genos-Relay"
RELAY_VALUE = "sockets"


def _is_api_refusal(body):
    """Is `body`, the parsed JSON of a failed answer, a refusal genos-api writes?

    It refuses with `{"detail": "<text>"}` and nothing else, or with a text under
    `error` (at times with more beside it, such as a `code`). A proxy or a hosting
    platform answers with a page, nothing, or JSON of another shape. A `detail`
    with a `code` beside it is about the address asked, not about the request.
    """
    if not isinstance(body, dict):
        return False
    if isinstance(body.get("error"), str):
        return True
    return set(body) == {"detail"} and isinstance(body["detail"], str)


def _refusal_text(body):
    """The text of a failed answer that is meant to be read: what genos-api writes under
    `error` or `detail`, or as a list of sentences. None for anything else."""
    if isinstance(body, dict):
        text = body.get("error") or body.get("detail")
        return text if isinstance(text, str) else None
    if isinstance(body, list) and all(isinstance(line, str) for line in body):
        return " ".join(body)
    return None


def django_call(
    access_token,
    method,
    url,
    data=None,
    queries=None,
    extra_headers=None,
):
    """Make an HTTP call to Django and return its parsed JSON body.

    Raises `BackendError` on any non-2xx response, network error, or
    a `{"error": ...}`-shaped success body. The client that sent the event
    reads its message: the status and genos-api's own text, or a fixed
    sentence. Anything else about a failure goes to the log.

    Args:
      access_token: JWT bearer string (the `"Bearer xxx"` header value or
                    just the raw token — we forward as-is to Django).
      method:       methodType enum (GET/POST/PUT/DELETE).
      url:          path relative to DJANGO_HOST (e.g. "api/v3/channels/").
                    Leading slash is fine, will be stripped. Only letters,
                    digits, `_` and `-` between the slashes, and a slash at
                    the end; a query goes in `queries`.
      data:         optional JSON body.
      queries:      optional dict for the querystring.
      extra_headers: optional dict of additional request headers.

    Returns:
      Parsed JSON body (dict or list).
    """
    path = url.lstrip("/")
    if not _PATH_RE.fullmatch(path):
        logger.warning(f"v3 django_call refused an address: {path[:200]!r}")
        raise BackendError("400: Invalid id.")
    full_url = f"{DJANGO_HOST}/{path}"
    headers = {
        "Authorization": (
            access_token if access_token.startswith("Bearer ") else f"Bearer {access_token}"
        ),
        "Content-Type": "application/json",
        **relay_headers(Config.SOCKETS_INTERNAL_SECRET, access_token),
        **(extra_headers or {}),
    }

    # We dispatch by HTTP verb string rather than the legacy `methodType`
    # enum because the enum doesn't include PATCH (the v3 REST surface
    # uses PATCH for message edit). Callers pass `get`/`post`/`put`/
    # `delete`/`patch` which are plain string constants re-exported below.
    verb = method.value if hasattr(method, "value") else str(method).upper()
    try:
        if verb == "GET":
            response = _session.get(
                full_url, params=queries or {}, headers=headers, timeout=DEFAULT_TIMEOUT
            )
        elif verb in {"POST", "PUT", "PATCH", "DELETE"}:
            response = _session.request(
                verb,
                full_url,
                json=data or {},
                params=queries or {},
                headers=headers,
                timeout=DEFAULT_TIMEOUT,
            )
        else:
            raise BackendError(f"Unsupported method: {method}")
    except requests.exceptions.RequestException as e:
        # Network-level failure (timeout, DNS, connection refused).
        logger.warning(f"v3 django_call network error {method.value} {full_url}: {e}")
        # `flood_limits.is_transient_failure` reads this sentence.
        raise BackendError("Network error contacting Django") from e

    # 4xx/5xx — Django returned, but with a failure status. Try to extract
    # the structured error message before raising.
    if not response.ok:
        try:
            body = response.json()
        except ValueError:
            body = None
            logger.warning(
                f"v3 django_call {response.status_code} {verb} {full_url}: {response.text[:300]!r}"
            )
        # Only a 403 or 404 is told apart: a client reads it before it gives up on a request.
        api_refusal = _is_api_refusal(body) if response.status_code in (403, 404) else None
        msg = _refusal_text(body) or f"HTTP {response.status_code}"
        raise BackendError(
            f"{response.status_code}: {msg}",
            api_refusal=api_refusal,
            refusal=refusal_of(response.status_code, body),
        )

    # 204 No Content and other empty 2xx responses are valid — DELETE
    # endpoints return them. Treat as success with no body.
    if response.status_code == 204 or not response.content:
        return None

    # 2xx with a body — parse JSON.
    try:
        payload = response.json()
    except ValueError as e:
        logger.warning(f"v3 django_call non-JSON 2xx {verb} {full_url}: {e}")
        raise BackendError("Django returned non-JSON 2xx") from e

    # Even on 2xx, Django sometimes packs validation errors as
    # `{"error": "..."}` (see request_validators.py). Catch the
    # unambiguous "sole error key" shape.
    if isinstance(payload, dict) and "error" in payload and len(payload) == 1:
        raise BackendError(str(payload["error"]))

    return payload


# Convenience constants so handlers only import from one place. These
# are plain strings (not methodType — see the dispatch comment in
# `django_call` for why) so we can add PATCH alongside the four verbs
# the legacy enum knows about.
class _Verb:
    """String-valued sentinel; `.value` matches `methodType.X.value`."""

    __slots__ = ("value",)

    def __init__(self, v):
        self.value = v

    def __repr__(self):
        return f"<verb:{self.value}>"


get = _Verb("GET")
post = _Verb("POST")
put = _Verb("PUT")
patch = _Verb("PATCH")
delete = _Verb("DELETE")
