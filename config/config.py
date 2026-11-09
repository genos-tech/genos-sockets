import os
import secrets

DJANGO_BASEURL = os.environ.get("DJANGO_BASEURL", "http://localhost:8890/api/v2")

# Local debugging only: the Werkzeug dev server, and MIP-621's boot
# refusals (CORS below, missing gevent in app.py) switched off.
# Nothing deployed sets it, and the compose stack doesn't need it.
DEBUG = os.environ.get("FLASK_DEBUG", "false").lower() == "true"


def validate_cors_origins(raw, origins, *, debug):
    """Refuse a CORS config that is unset or has a wildcard, outside debug
    (MIP-621). Both used to only be warned about by the boot log.

    Unset (or whitespace/commas only) falls back to `http://localhost:3000`,
    so every real browser origin is refused. `*` alone is allow-all for both
    consumers, and flask-cors compiles any entry containing `*` as an
    unanchored regex, with credentials allowed (see utils/cors_boot_log.py).
    engineio already refuses an entry that isn't an exact origin, so nothing
    that works today needs one. An explicit localhost value is allowed: that
    is a choice, and it fails closed.
    """
    if debug:
        return
    if not raw or not raw.replace(",", "").strip():
        raise RuntimeError(
            "CORS_ORIGINS is unset or blank with FLASK_DEBUG off, so every browser "
            "origin would be refused. List the frontend's exact origins."
        )
    entries = [origins] if isinstance(origins, str) else origins
    bad = [o for o in entries if "*" in o]
    if bad:
        raise RuntimeError(
            f"CORS_ORIGINS contains a wildcard ({bad!r}) with FLASK_DEBUG off. "
            "List the frontend's exact origins."
        )


def _parse_cors_origins(raw):
    if not raw:
        return ["http://localhost:3000"]
    if raw.strip() == "*":
        return "*"
    # A whitespace- or comma-only value used to come out as [], which
    # python-engineio reads as "CORS handling disabled": /socket.io/ then
    # accepted ANY origin. Treat it as unset instead (MIP-719), so it fails
    # closed — every real origin is refused, and the boot log says why.
    return [o.strip() for o in raw.split(",") if o.strip()] or ["http://localhost:3000"]


class Config:
    # No SESSION_COOKIE_* / PERMANENT_SESSION_LIFETIME here on purpose
    # (MIP-856): this service issues no session cookie. It used to name one
    # `chat_app_cookie` and mark every response's session permanent, which
    # made Flask send it, without Secure or SameSite, on every request.
    # If a handler ever needs `flask.session`, set SESSION_COOKIE_SECURE
    # (off under DEBUG so http dev works) and SESSION_COOKIE_SAMESITE with it.
    #
    # Fallbacks are per-process randoms, never known constants: this
    # service makes no authorization decision from Flask sessions or
    # local JWT verification (every event forwards the client's bearer
    # token to Django, which is the authoritative authz boundary — see
    # socketio_events_v3/_http.py), so nothing needs these to be stable.
    # A public string here would only be an attack surface if the env
    # vars ever went missing.
    SECRET_KEY = os.environ.get("FLASK_SECRET_KEY") or secrets.token_urlsafe(32)
    # Kept next to the parsed list purely for the boot diagnostic in app.py:
    # the raw string is what shows stray quotes/whitespace/trailing slashes
    # (invisible once split), and it is the only way to tell "CORS_ORIGINS
    # unset -> localhost fallback" (a production outage) apart from an explicit
    # localhost value (correct in dev). Read once at import, like everything
    # else here — a change needs a process restart to take effect.
    CORS_ORIGINS_RAW = os.environ.get("CORS_ORIGINS")
    CORS_ORIGINS = _parse_cors_origins(CORS_ORIGINS_RAW)
    # Signs genos-api's calls to the `/internal/*` routes (internal_routes.py,
    # utils/internal_auth.py). Its own secret: not the user-token key and not
    # genos-collab's. Unset = those routes answer 503 and relay nothing.
    SOCKETS_INTERNAL_SECRET = os.environ.get("SOCKETS_INTERNAL_SECRET", "")
