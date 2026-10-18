import os
import secrets
from datetime import timedelta

DJANGO_BASEURL = os.environ.get("DJANGO_BASEURL", "http://localhost:8890/api/v2")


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
    # Fallbacks are per-process randoms, never known constants: this
    # service makes no authorization decision from Flask sessions or
    # local JWT verification (every event forwards the client's bearer
    # token to Django, which is the authoritative authz boundary — see
    # socketio_events_v3/_http.py), so nothing needs these to be stable.
    # A public string here would only be an attack surface if the env
    # vars ever went missing.
    SECRET_KEY = os.environ.get("FLASK_SECRET_KEY") or secrets.token_urlsafe(32)
    SESSION_COOKIE_NAME = "chat_app_cookie"
    PERMANENT_SESSION_LIFETIME = timedelta(minutes=60)
    # Consumed only by the (unused) flask_jwt_extended init in app.py —
    # no handler calls jwt_required/decode_token; kept for parity with
    # the env contract until that extension is removed outright.
    JWT_SECRET_KEY = os.environ.get("JWT_SECRET_KEY") or secrets.token_urlsafe(32)
    # Kept next to the parsed list purely for the boot diagnostic in app.py:
    # the raw string is what shows stray quotes/whitespace/trailing slashes
    # (invisible once split), and it is the only way to tell "CORS_ORIGINS
    # unset -> localhost fallback" (a production outage) apart from an explicit
    # localhost value (correct in dev). Read once at import, like everything
    # else here — a change needs a process restart to take effect.
    CORS_ORIGINS_RAW = os.environ.get("CORS_ORIGINS")
    CORS_ORIGINS = _parse_cors_origins(CORS_ORIGINS_RAW)
