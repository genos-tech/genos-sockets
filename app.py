# Monkey-patch the standard library BEFORE any other import so blocking I/O in
# `requests`, `threading.Lock`, and friends becomes cooperative under gevent.
# Falls back transparently to threading async_mode when gevent is not installed
# (e.g. fresh checkout before `pipenv install`) — the backend still runs, just
# without the concurrency boost.
try:
    from gevent import monkey  # noqa: E402

    monkey.patch_all()
    _ASYNC_MODE = "gevent"
except ImportError:
    # Print to stderr early — the regular logger isn't configured yet, and we
    # need this visible so a missing dep doesn't silently regress concurrency.
    import sys as _sys

    print(
        "[app.py] gevent not installed — falling back to threading async_mode. "
        "Run `pipenv install` to enable cooperative concurrency.",
        file=_sys.stderr,
    )
    _ASYNC_MODE = "threading"

import logging
import sys

from flask import Flask, session
from flask_socketio import SocketIO
from flask_cors import CORS
from flask_jwt_extended import JWTManager

from config.config import Config
from utils.custom_logger import CustomLogger

# Redirect framework loggers to stdout so Railway doesn't classify them as errors
for _lib in ("werkzeug", "engineio", "socketio"):
    _lib_logger = logging.getLogger(_lib)
    _lib_logger.handlers = [logging.StreamHandler(sys.stdout)]
    _lib_logger.propagate = False

from socketio_events.connect_handlers import register_connect_events
from socketio_events.heartbeat_handlers import register_heartbeat_events
from socketio_events.disconnect_handlers import register_disconnect_events
from socketio_events.join_handlers import register_join_events
from socketio_events.join_team_request_handlers import register_join_team_request_events
from socketio_events.join_project_request_handlers import register_join_project_request_events
from socketio_events.message_handlers import register_message_events
from socketio_events.task_comment_handlers import register_task_comment_events
from socketio_events.thread_message_handlers import register_thread_message_events
from socketio_events.message_reaction_handlers import register_message_reaction_events
from socketio_events.task_comment_reaction_handlers import (
    register_task_comment_reaction_events,
)
from socketio_events.approve_join_team_request_handlers import (
    register_approve_join_team_request_events,
)
from socketio_events.approve_join_project_request_handlers import (
    register_approve_join_project_request_events,
)
from socketio_events.join_gm_request_handlers import register_join_gm_request_events
from socketio_events.approve_join_gm_request_handlers import (
    register_approve_join_gm_request_events,
)
from socketio_events.task_body_mention_handlers import register_task_body_mention_events
from socketio_events.note_mention_handlers import register_note_mention_events
from socketio_events.reject_request_handlers import register_reject_request_events
from socketio_events_v3 import register_v3_events

logger = CustomLogger.setup_logger()

app = Flask(__name__)
app.config.from_object(Config)

socketio = SocketIO(
    app,
    async_mode=_ASYNC_MODE,
    cors_allowed_origins=Config.CORS_ORIGINS,
    manage_session=True,
)
jwt = JWTManager(app)
CORS(
    app,
    resources={r"/*": {"origins": Config.CORS_ORIGINS}},
    supports_credentials=True,
)


@app.before_request
def make_session_permanent():
    # REF: https://msiz07-flask-docs-ja.readthedocs.io/ja/latest/config.html#PERMANENT_SESSION_LIFETIME
    session.permanent = True


@app.route("/health")
def health():
    return {"status": "ok"}, 200


@app.route("/")
def index():
    return {"service": "chat-app-flask", "status": "ok"}, 200


@app.route("/admin/legacy-chat-ws-traffic", methods=["GET", "DELETE"])
def legacy_chat_ws_traffic():
    """Read or reset the in-memory counters for legacy chat WS events.

    Pairs with the matching Django endpoint at
    `/api/admin/legacy-chat-traffic`. Phase 1 of the legacy-chat-WS
    retirement; removed when the legacy handlers themselves are
    deleted.
    """

    from flask import request as flask_request
    from utils.legacy_chat_ws_traffic import (
        LEGACY_CHAT_EVENTS,
        get_counters_snapshot,
        reset_counters,
    )

    if flask_request.method == "DELETE":
        reset_counters()
        return {"reset": True}, 200
    snap = get_counters_snapshot()
    return {
        "watched_events": list(LEGACY_CHAT_EVENTS),
        "counters": snap["counters"],
        "first_seen": snap["first_seen"],
        "last_seen": snap["last_seen"],
    }, 200


# Register socket handlers
register_connect_events(socketio)
register_disconnect_events(socketio)
register_join_events(socketio)
register_join_team_request_events(socketio)
register_join_project_request_events(socketio)
register_message_events(socketio)
register_task_comment_events(socketio)
register_thread_message_events(socketio)
register_message_reaction_events(socketio)
register_task_comment_reaction_events(socketio)
register_heartbeat_events(socketio)
register_approve_join_team_request_events(socketio)
register_approve_join_project_request_events(socketio)
register_join_gm_request_events(socketio)
register_approve_join_gm_request_events(socketio)
register_task_body_mention_events(socketio)
register_note_mention_events(socketio)
register_reject_request_events(socketio)

# Unified v3 messaging handlers — registered on the `/v3` namespace so
# they live parallel to the legacy `/` events without conflict.
register_v3_events(socketio)

if __name__ == "__main__":
    import os

    port = int(os.environ.get("PORT", 8889))
    debug = os.environ.get("FLASK_DEBUG", "false").lower() == "true"
    socketio.run(
        app,
        debug=debug,
        port=port,
        host="0.0.0.0",
        allow_unsafe_werkzeug=True,
    )
