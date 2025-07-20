from datetime import timedelta

class Config:
    SECRET_KEY = "secret_key_must_be_hidden"
    SESSION_COOKIE_NAME = "chat_app_cookie"
    PERMANENT_SESSION_LIFETIME = timedelta(minutes=60)
    JWT_SECRET_KEY = "secret_key_must_be_hidden"
    CORS_ORIGINS = "*"
