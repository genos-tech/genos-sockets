import os
import secrets
from datetime import timedelta

DJANGO_BASEURL = os.environ.get("DJANGO_BASEURL", "http://localhost:8890/api/v2")


def _parse_cors_origins(raw):
    if not raw:
        return ["http://localhost:3000"]
    if raw.strip() == "*":
        return "*"
    return [o.strip() for o in raw.split(",") if o.strip()]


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
    CORS_ORIGINS = _parse_cors_origins(os.environ.get("CORS_ORIGINS"))
