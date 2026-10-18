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

from flask import Flask, session
from flask_cors import CORS
from flask_jwt_extended import JWTManager
from flask_socketio import SocketIO

from config.config import Config
from utils.cors_boot_log import describe_cors_allow_list
from utils.custom_logger import CustomLogger, make_stream_handler

# Redirect framework loggers to stdout so Railway doesn't classify them as
# errors (stderr -> level.error). make_stream_handler applies the same
# LOG_FORMAT-selected formatter as the app logger, so under LOG_FORMAT=json
# these lines are emitted as JSON with their real level + logger name too.
for _lib in ("werkzeug", "engineio", "socketio"):
    _lib_logger = logging.getLogger(_lib)
    _lib_logger.handlers = [make_stream_handler()]
    _lib_logger.propagate = False

from socketio_events.approve_join_gm_request_handlers import (
    register_approve_join_gm_request_events,
)
from socketio_events.approve_join_project_request_handlers import (
    register_approve_join_project_request_events,
)
from socketio_events.approve_join_team_request_handlers import (
    register_approve_join_team_request_events,
)
from socketio_events.comment_activity_handlers import register_comment_activity_events
from socketio_events.comment_mention_handlers import register_comment_mention_events
from socketio_events.connect_handlers import register_connect_events
from socketio_events.cross_team_notice_handlers import (
    register_cross_team_notice_events,
)
from socketio_events.disconnect_handlers import register_disconnect_events
from socketio_events.heartbeat_handlers import register_heartbeat_events
from socketio_events.join_gm_request_handlers import register_join_gm_request_events
from socketio_events.join_project_request_handlers import register_join_project_request_events
from socketio_events.join_team_request_handlers import register_join_team_request_events
from socketio_events.members_added_notice_handlers import (
    register_members_added_notice_events,
)
from socketio_events.note_access_request_handlers import (
    register_approve_note_access_request_events,
    register_note_access_request_events,
)
from socketio_events.note_mention_handlers import register_note_mention_events
from socketio_events.ownership_claim_notice_handlers import (
    register_ownership_claim_notice_events,
)
from socketio_events.reject_request_handlers import register_reject_request_events
from socketio_events.task_body_mention_handlers import register_task_body_mention_events
from socketio_events.task_comment_handlers import register_task_comment_events
from socketio_events.task_comment_reaction_handlers import (
    register_task_comment_reaction_events,
)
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

# One line per boot naming the allow-list the two calls above were actually
# given. Without it a wrong/narrow list is near-invisible: engineio's origin
# guard answers a header-less 400 before any Access-Control-* header is
# attached, which a browser can only report as a missing
# Access-Control-Allow-Origin — byte-shape identical to the service being
# unreachable — and engineio's own rejection log is ERROR only for the first
# refused origin per process, INFO for every one after it. Module level, not in
# __main__: railway.toml runs `python app.py` so both would fire in production,
# but module level is also exercised by CI's `python -c "import app"` smoke and
# by any future WSGI import. Level is WARNING for the shapes that are outages
# (unset -> localhost-only, wildcard, empty list, pattern entries, entries
# engineio cannot match) so they survive LOG_LEVEL=WARNING; see
# utils/cors_boot_log.py.
logger.log(*describe_cors_allow_list(Config.CORS_ORIGINS_RAW, Config.CORS_ORIGINS))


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


# Register socket handlers. Legacy chat handlers (`message`,
# `thread_message`, `message_reaction`, `join`) were deleted in Phase 2
# of the legacy-chat retirement — the v3 namespace below replaces all
# of them.
register_connect_events(socketio)
register_disconnect_events(socketio)
register_join_team_request_events(socketio)
register_join_project_request_events(socketio)
register_task_comment_events(socketio)
register_task_comment_reaction_events(socketio)
register_heartbeat_events(socketio)
register_approve_join_team_request_events(socketio)
register_approve_join_project_request_events(socketio)
register_join_gm_request_events(socketio)
register_approve_join_gm_request_events(socketio)
register_task_body_mention_events(socketio)
register_note_mention_events(socketio)
register_comment_mention_events(socketio)
register_comment_activity_events(socketio)
register_note_access_request_events(socketio)
register_approve_note_access_request_events(socketio)
register_members_added_notice_events(socketio)
register_reject_request_events(socketio)
register_ownership_claim_notice_events(socketio)
register_cross_team_notice_events(socketio)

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
        # Under gevent (the deployed mode) this is ignored. Without gevent
        # Flask-SocketIO falls back to the Werkzeug dev server and refuses to
        # serve on it unless this is set; that refusal is what we want
        # outside local debugging (MIP-719), so only debug sets it.
        allow_unsafe_werkzeug=debug,
    )
