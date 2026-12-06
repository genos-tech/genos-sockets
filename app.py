# Monkey-patch the standard library BEFORE any other import so blocking I/O in
# `requests`, `threading.Lock`, and friends becomes cooperative under gevent.
# Without gevent, Flask-SocketIO falls back to the Werkzeug dev server, which
# isn't a production server. So that fallback is for local debugging only
# (FLASK_DEBUG=true, e.g. a fresh checkout before `pipenv install`); anywhere
# else a missing gevent stops the boot (MIP-621).
try:
    from gevent import monkey  # noqa: E402

    monkey.patch_all()
    _ASYNC_MODE = "gevent"
except ImportError:
    # Print to stderr early — the regular logger isn't configured yet.
    import os as _os
    import sys as _sys

    if _os.environ.get("FLASK_DEBUG", "false").lower() != "true":
        print(
            "[app.py] FATAL: gevent is not installed, and without it this would "
            "serve on the Werkzeug dev server. Run `pipenv sync`, or set "
            "FLASK_DEBUG=true for local debugging.",
            file=_sys.stderr,
        )
        raise SystemExit(1)
    print(
        "[app.py] gevent not installed — falling back to threading async_mode "
        "(FLASK_DEBUG). Run `pipenv install` to enable cooperative concurrency.",
        file=_sys.stderr,
    )
    _ASYNC_MODE = "threading"

import logging

from flask import Flask
from flask_cors import CORS
from flask_socketio import SocketIO

from config.config import DEBUG, Config, validate_cors_origins
from utils.cors_boot_log import describe_cors_allow_list
from utils.custom_logger import CustomLogger, make_stream_handler
from utils.security_headers import add_nosniff

# Redirect framework loggers to stdout so Railway doesn't classify them as
# errors (stderr -> level.error). make_stream_handler applies the same
# LOG_FORMAT-selected formatter as the app logger, so under LOG_FORMAT=json
# these lines are emitted as JSON with their real level + logger name too.
for _lib in ("werkzeug", "engineio", "socketio"):
    _lib_logger = logging.getLogger(_lib)
    _lib_logger.handlers = [make_stream_handler()]
    _lib_logger.propagate = False

from internal_routes import register_internal_routes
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
from socketio_events.project_room_sync_handlers import register_project_room_sync_events
from socketio_events.reject_request_handlers import register_reject_request_events
from socketio_events.task_body_mention_handlers import register_task_body_mention_events
from socketio_events.task_comment_handlers import register_task_comment_events
from socketio_events.task_comment_reaction_handlers import (
    register_task_comment_reaction_events,
)
from socketio_events_v3 import V3_NAMESPACE, register_v3_events
from utils.token_rebind import register_token_rebind

logger = CustomLogger.setup_logger()

# Before SocketIO/CORS are handed the list (MIP-621).
validate_cors_origins(Config.CORS_ORIGINS_RAW, Config.CORS_ORIGINS, debug=DEBUG)

app = Flask(__name__)
app.config.from_object(Config)

socketio = SocketIO(
    app,
    async_mode=_ASYNC_MODE,
    cors_allowed_origins=Config.CORS_ORIGINS,
    # No Flask session cookie on this host (MIP-856). Nothing here reads or
    # writes `flask.session`; True would only make Flask-SocketIO keep a
    # per-socket copy of a session nothing uses. Identity comes from the
    # bearer token every connect/event forwards to Django.
    manage_session=False,
)
add_nosniff(app)  # after SocketIO has wrapped app.wsgi_app, so engineio's own answers carry it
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
# __main__: Railway runs `python app.py` so both would fire in production,
# but module level is also exercised by CI's `python -c "import app"` smoke and
# by any future WSGI import. Level is WARNING for the shapes that are outages
# (unset -> localhost-only, wildcard, empty list, pattern entries, entries
# engineio cannot match) so they survive LOG_LEVEL=WARNING; see
# utils/cors_boot_log.py.
logger.log(*describe_cors_allow_list(Config.CORS_ORIGINS_RAW, Config.CORS_ORIGINS))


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
register_project_room_sync_events(socketio)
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

# genos-api -> this service: `/internal/*`, signed with SOCKETS_INTERNAL_SECRET.
register_internal_routes(app, socketio)

# Unified v3 messaging handlers — registered on the `/v3` namespace so
# they live parallel to the legacy `/` events without conflict.
register_v3_events(socketio)

# A renewed token replaces the handshake's one on either namespace (MIP-2781).
register_token_rebind(socketio, "/")
register_token_rebind(socketio, V3_NAMESPACE)

if __name__ == "__main__":
    import os

    port = int(os.environ.get("PORT", 8889))
    socketio.run(
        app,
        debug=DEBUG,
        port=port,
        # A container must listen on all interfaces for the platform to route to it.
        host="0.0.0.0",  # nosec B104
        # Under gevent (the deployed mode) this is ignored. Without gevent
        # Flask-SocketIO falls back to the Werkzeug dev server and refuses to
        # serve on it unless this is set; that refusal is what we want
        # outside local debugging (MIP-719), so only debug sets it. The
        # gevent check at the top stops a non-debug boot before here anyway.
        allow_unsafe_werkzeug=DEBUG,
    )
