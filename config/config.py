import os
from datetime import timedelta

DJANGO_BASEURL = os.environ.get("DJANGO_BASEURL", "http://localhost:8890/api/v2")


class Config:
    SECRET_KEY = os.environ.get("FLASK_SECRET_KEY", "dev-only-change-me")
    SESSION_COOKIE_NAME = "chat_app_cookie"
    PERMANENT_SESSION_LIFETIME = timedelta(minutes=60)
    JWT_SECRET_KEY = os.environ.get("JWT_SECRET_KEY", "dev-only-change-me")
    CORS_ORIGINS = os.environ.get("CORS_ORIGINS", "*")
