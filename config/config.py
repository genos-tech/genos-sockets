import os
from datetime import timedelta

DJANGO_BASEURL = os.environ.get("DJANGO_BASEURL", "http://localhost:8890/api/v2")


def _parse_cors_origins(raw):
    if not raw:
        return ["http://localhost:3000"]
    if raw.strip() == "*":
        return "*"
    return [o.strip() for o in raw.split(",") if o.strip()]


class Config:
    SECRET_KEY = os.environ.get("FLASK_SECRET_KEY", "dev-only-change-me")
    SESSION_COOKIE_NAME = "chat_app_cookie"
    PERMANENT_SESSION_LIFETIME = timedelta(minutes=60)
    JWT_SECRET_KEY = os.environ.get("JWT_SECRET_KEY", "dev-only-change-me")
    CORS_ORIGINS = _parse_cors_origins(os.environ.get("CORS_ORIGINS"))
