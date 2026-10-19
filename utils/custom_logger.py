import datetime
import json
import logging
import os
import sys

import pytz

from utils.log_redaction import RedactingFormatter, redact

# LOG_FORMAT=json emits single-line JSON so Railway (and any external log
# dashboard) classify each line by its real level instead of stamping every
# stdout line "info". Unset, local dev keeps the readable JST text format.
_LOG_FORMAT = os.environ.get("LOG_FORMAT", "text").lower()

# Railway lowercases the level and matches the closest of debug/info/warn/error;
# map explicitly so WARNING -> "warn" and CRITICAL -> "error".
_LEVEL_MAP = {
    "DEBUG": "debug",
    "INFO": "info",
    "WARNING": "warn",
    "ERROR": "error",
    "CRITICAL": "error",
}

# Railway injects these at runtime; include them when present so a line is
# self-describing for a cross-service dashboard (omitted locally).
_RAILWAY_CONTEXT = {
    "service": "RAILWAY_SERVICE_NAME",
    "deployment": "RAILWAY_DEPLOYMENT_ID",
    "replica": "RAILWAY_REPLICA_ID",
}


# Define a custom logging format with JST time. Redacting, like the JSON
# one: both mask secrets and emails (utils/log_redaction.py).
class JSTFormatter(RedactingFormatter):
    def formatTime(self, record, datefmt=None):
        jst = pytz.timezone("Asia/Tokyo")
        dt = datetime.datetime.fromtimestamp(record.created, jst)
        return dt.strftime(datefmt if datefmt else "%Y-%m-%d %H:%M:%S")


class RailwayJSONFormatter(logging.Formatter):
    """Render each record as one line of JSON Railway can classify by level.

    Fields: ``level`` (Railway's severity axis), ``message``, ``logger`` (the
    record name — queryable as ``@logger:`` and the reason framework loggers
    keep their identity here, which the plain JSTFormatter dropped), and a UTC
    ISO-8601 ``timestamp``. Tracebacks are folded into ``message`` and their
    newlines JSON-escaped so the whole object stays on the single physical line
    Railway needs to parse it. Mirrors genos-api's formatter so both services
    land in one dashboard with the same shape.
    """

    def format(self, record):
        message = record.getMessage()
        if record.exc_info:
            message = f"{message}\n{self.formatException(record.exc_info)}"
        elif record.exc_text:
            message = f"{message}\n{record.exc_text}"
        if record.stack_info:
            message = f"{message}\n{self.formatStack(record.stack_info)}"

        payload = {
            "level": _LEVEL_MAP.get(record.levelname, "info"),
            "message": message,
            "logger": record.name,
            "timestamp": datetime.datetime.fromtimestamp(
                record.created, datetime.timezone.utc
            ).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        }
        for field, env_var in _RAILWAY_CONTEXT.items():
            value = os.environ.get(env_var)
            if value:
                payload[field] = value
        # Redacted before encoding, so the patterns see the text rather than
        # its JSON escapes.
        payload["message"] = redact(message)
        return json.dumps(payload, ensure_ascii=False, default=str)


def _make_formatter():
    if _LOG_FORMAT == "json":
        return RailwayJSONFormatter()
    return JSTFormatter("[%(asctime)s] %(levelname)s: %(message)s", "%Y-%m-%d %H:%M:%S %Z")


def make_stream_handler(level=None):
    """A stdout StreamHandler using the LOG_FORMAT-selected formatter.

    Shared by the app logger and app.py's framework-logger redirect so werkzeug/
    engineio/socketio lines get the same JSON shape (and keep their logger name)
    rather than falling back to unformatted output.
    """
    handler = logging.StreamHandler(sys.stdout)
    if level is not None:
        handler.setLevel(level)
    handler.setFormatter(_make_formatter())
    return handler


class CustomLogger:
    @staticmethod
    def setup_logger():
        level_name = os.environ.get("LOG_LEVEL", "INFO").upper()
        level = getattr(logging, level_name, logging.INFO)

        logger = logging.getLogger("my_logger")
        logger.setLevel(level)

        # Avoid adding multiple handlers
        if not logger.handlers:
            logger.addHandler(make_stream_handler(level))

        return logger


if __name__ == "__main__":
    logger = CustomLogger.setup_logger()
    logger.info("This is an info log.")
    logger.error("This is an error log.")
