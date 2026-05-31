"""Shared SocketIO test harness for the Flask backend test suite.

Lifts the reusable builders that were previously copy-pasted into the
individual test modules so new tests can import one canonical copy:

    from tests._v3_harness import create_v3_app, v3_connect, connect_dispatch

Resolved via `pythonpath = .` in backend/pytest.ini (`tests` is a package).

Patch rule (important): every v3 handler does
`from socketio_events_v3._http import django_call`, binding the name into
its OWN module. So patch the *handler module's* name, e.g.
`socketio_events_v3.message_handlers.django_call` — patching
`socketio_events_v3._http.django_call` will NOT take effect.
"""

import os
import sys

from flask import Flask
from flask_socketio import SocketIO

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


def create_v3_app():
    """Minimal Flask + SocketIO app with the whole /v3 namespace registered."""
    app = Flask(__name__)
    app.config["SECRET_KEY"] = "test-secret"
    app.config["TESTING"] = True
    sio = SocketIO(app, cors_allowed_origins="*")
    from socketio_events_v3 import register_v3_events

    register_v3_events(sio)
    return app, sio


def make_legacy_app(*register_fns):
    """Minimal app registering only the given legacy `/`-namespace handler
    registrars (e.g. `register_connect_events`). Keeps a handler test from
    pulling in the entire legacy surface."""
    app = Flask(__name__)
    app.config["SECRET_KEY"] = "test-secret"
    app.config["TESTING"] = True
    sio = SocketIO(app, cors_allowed_origins="*")
    for fn in register_fns:
        fn(sio)
    return app, sio


def v3_connect(sio, app, query="userId=u1&teamId=t1", token="Bearer tok"):
    """Open a /v3 namespace test client. Pass `token=None` to omit the
    Authorization header (auth-rejection tests)."""
    return sio.test_client(
        app,
        namespace="/v3",
        query_string=query,
        headers={"Authorization": token} if token else None,
    )


def connect_dispatch(
    *,
    channels=None,
    user_id="u1",
    team_ids=("t1",),
    messages_by_channel=None,
    threads_by_channel=None,
):
    """Build a `django_call` side_effect for the v3 connect handler that
    dispatches by URL instead of call order (`user/me`, `getMyTeams`, the
    channel-list fetch, and per-channel delta fetches under `?since=`).

    `messages_by_channel` / `threads_by_channel` map a channel id to a delta
    envelope (or a `BackendError` instance) for reconnect-replay tests.
    """
    channels = channels or []
    messages_by_channel = messages_by_channel or {}
    threads_by_channel = threads_by_channel or {}
    _empty_delta = {
        "server_time": "2026-05-29T10:00:00Z",
        "data": {"messages": [], "deletes": []},
    }

    def _call(access_token=None, method=None, url=None, data=None, queries=None):
        u = url or ""
        if "user/me" in u:
            return {"id": user_id}
        if "getMyTeams" in u:
            return [{"teamId": t} for t in team_ids]
        if "/messages/" in u or "/threads/" in u:
            cid = u.split("/channels/")[1].split("/")[0]
            table = messages_by_channel if "/messages/" in u else threads_by_channel
            val = table.get(cid, _empty_delta)
            if isinstance(val, Exception):
                raise val
            return val
        # Channel-list fetch (`api/v3/channels/`).
        return {"channels": channels}

    return _call
