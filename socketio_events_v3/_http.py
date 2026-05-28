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

import requests

from django_request_handlers.main_handler import methodType
from socketio_events_v3._helpers import BackendError, logger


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


def django_call(
    access_token,
    method,
    url,
    data=None,
    queries=None,
):
    """Make an HTTP call to Django and return its parsed JSON body.

    Raises `BackendError` on any non-2xx response, network error, or
    a `{"error": ...}`-shaped success body.

    Args:
      access_token: JWT bearer string (the `"Bearer xxx"` header value or
                    just the raw token — we forward as-is to Django).
      method:       methodType enum (GET/POST/PUT/DELETE).
      url:          path relative to DJANGO_HOST (e.g. "api/v3/channels/").
                    Leading slash is fine, will be stripped.
      data:         optional JSON body.
      queries:      optional dict for the querystring.

    Returns:
      Parsed JSON body (dict or list).
    """
    path = url.lstrip("/")
    full_url = f"{DJANGO_HOST}/{path}"
    headers = {
        "Authorization": (
            access_token if access_token.startswith("Bearer ") else f"Bearer {access_token}"
        ),
        "Content-Type": "application/json",
    }

    try:
        match method:
            case methodType.GET:
                response = _session.get(
                    full_url, params=queries or {}, headers=headers, timeout=DEFAULT_TIMEOUT
                )
            case methodType.POST:
                response = _session.post(
                    full_url,
                    json=data or {},
                    params=queries or {},
                    headers=headers,
                    timeout=DEFAULT_TIMEOUT,
                )
            case methodType.PUT:
                response = _session.put(
                    full_url,
                    json=data or {},
                    params=queries or {},
                    headers=headers,
                    timeout=DEFAULT_TIMEOUT,
                )
            case methodType.DELETE:
                response = _session.delete(
                    full_url,
                    json=data or {},
                    params=queries or {},
                    headers=headers,
                    timeout=DEFAULT_TIMEOUT,
                )
            case _:
                raise BackendError(f"Unsupported method: {method}")
    except requests.exceptions.RequestException as e:
        # Network-level failure (timeout, DNS, connection refused).
        logger.warning(f"v3 django_call network error {method.value} {full_url}: {e}")
        raise BackendError(f"Network error contacting Django: {e}") from e

    # 4xx/5xx — Django returned, but with a failure status. Try to extract
    # the structured error message before raising.
    if not response.ok:
        try:
            body = response.json()
        except ValueError:
            body = {"detail": response.text}
        msg = body.get("error") or body.get("detail") or f"HTTP {response.status_code}"
        raise BackendError(f"{response.status_code}: {msg}")

    # 2xx — parse and return.
    try:
        payload = response.json()
    except ValueError as e:
        raise BackendError(f"Django returned non-JSON 2xx: {e}") from e

    # Even on 2xx, Django sometimes packs validation errors as
    # `{"error": "..."}` (see request_validators.py). Catch the
    # unambiguous "sole error key" shape.
    if isinstance(payload, dict) and "error" in payload and len(payload) == 1:
        raise BackendError(str(payload["error"]))

    return payload


# Convenience re-exports so handlers only import from one place.
get = methodType.GET
post = methodType.POST
put = methodType.PUT
delete = methodType.DELETE
