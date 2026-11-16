"""genos-api -> sockets: `/internal/broadcast/todo` (MIP-1626).

A to-do written over MCP, by the in-app agent or by any REST client other than the open page left
no trace for the page: genos-api wrote the row and told no one, so the To-do page showed it only
after a reload. After such a write commits genos-api posts here, and this route sends `todo.changed`
to the OWNER's `/v3` user room (to-dos are private to one person); the app answers by re-reading
its own list with its own token.

These pin: only a request signed by the right secret, in time, is accepted; the event goes to that
user's room on `/v3` and nowhere else (every tab of the owner, nobody else); it carries no to-do
content; and a malformed body is refused.
"""

import json
import os
import sys
import time

import pytest
from flask import Flask, request
from flask_socketio import SocketIO, join_room

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from internal_routes import (
    MAX_TODO_BODY_BYTES,
    TODO_PATH,
    build_todo_push,
    register_internal_routes,
)
from utils.internal_auth import SIGNATURE_HEADER, TIMESTAMP_HEADER, sign

SECRET = "sockets-internal-test-secret"
PUSH = {"userId": "u-1", "teamId": "t-1"}


def test_a_well_formed_body_is_accepted():
    assert build_todo_push(PUSH) == ("u-1", "t-1")


def test_the_team_id_is_optional():
    assert build_todo_push({"userId": "u-1"}) == ("u-1", None)


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        "x",
        {},
        {"teamId": "t-1"},
        {"userId": ""},
        {"userId": 1},
        {"userId": "u 1"},
        {"userId": "a/b"},
        {"userId": "u-1", "teamId": 5},
        {"userId": "u-1", "teamId": "t 1"},
    ],
)
def test_a_malformed_body_is_refused(payload):
    assert build_todo_push(payload) is None


@pytest.fixture
def stack():
    """Three connected clients on `/v3`: two for u-1 (two tabs), one for u-2."""
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.config["SECRET_KEY"] = "test"
    sio = SocketIO(app, cors_allowed_origins="*")

    @sio.on("connect", namespace="/v3")
    def _connect():
        join_room(f"user:{request.args.get('user')}")

    register_internal_routes(app, sio, secret=SECRET)

    def client(user):
        c = sio.test_client(app, namespace="/v3", query_string=f"user={user}")
        c.get_received("/v3")
        return c

    return app.test_client(), client("u-1"), client("u-1"), client("u-2")


def _post(http, payload, *, secret=SECRET, ts=None, raw=None):
    body = raw if raw is not None else json.dumps(payload).encode()
    ts = str(int(time.time())) if ts is None else ts
    return http.post(
        TODO_PATH,
        data=body,
        headers={
            TIMESTAMP_HEADER: ts,
            SIGNATURE_HEADER: sign(secret, ts, body),
            "Content-Type": "application/json",
        },
    )


def _events(client):
    return [m for m in client.get_received("/v3") if m["name"] == "todo.changed"]


def test_a_signed_push_reaches_every_tab_of_that_user_only(stack):
    http, tab_a, tab_b, other = stack
    assert _post(http, PUSH).status_code == 200
    for tab in (tab_a, tab_b):
        got = _events(tab)
        assert len(got) == 1
        # Facts only: which team to look at, never a to-do.
        assert got[0]["args"][0] == {"teamId": "t-1"}
    assert _events(other) == []


def test_the_other_users_push_does_not_reach_this_user(stack):
    http, tab_a, _tab_b, other = stack
    assert _post(http, {"userId": "u-2"}).status_code == 200
    assert _events(tab_a) == []
    assert len(_events(other)) == 1


@pytest.mark.parametrize("secret", ["another-secret", ""])
def test_a_wrong_secret_is_refused_and_nothing_is_sent(stack, secret):
    http, tab_a, _b, _c = stack
    assert _post(http, PUSH, secret=secret).status_code == 401
    assert _events(tab_a) == []


def test_a_stale_timestamp_is_refused(stack):
    http, tab_a, _b, _c = stack
    assert _post(http, PUSH, ts=str(int(time.time()) - 3600)).status_code == 401
    assert _events(tab_a) == []


def test_a_tampered_body_is_refused(stack):
    """A body re-addressed to another user after signing does not verify."""
    http, tab_a, _b, other = stack
    body = json.dumps(PUSH).encode()
    ts = str(int(time.time()))
    resp = http.post(
        TODO_PATH,
        data=body.replace(b"u-1", b"u-2"),
        headers={
            TIMESTAMP_HEADER: ts,
            SIGNATURE_HEADER: sign(SECRET, ts, body),
            "Content-Type": "application/json",
        },
    )
    assert resp.status_code == 401
    assert _events(tab_a) == []
    assert _events(other) == []


def test_a_malformed_body_is_a_400_and_sends_nothing(stack):
    http, tab_a, _b, _c = stack
    assert _post(http, {"teamId": "t-1"}).status_code == 400
    assert _post(http, None, raw=b"not json").status_code == 400
    assert _events(tab_a) == []


def test_a_body_over_the_limit_is_refused(stack):
    http, tab_a, _b, _c = stack
    big = {**PUSH, "pad": "x" * (MAX_TODO_BODY_BYTES + 10)}
    assert _post(http, big).status_code == 413
    assert _events(tab_a) == []


def test_an_unconfigured_secret_refuses_everything():
    app = Flask(__name__)
    sio = SocketIO(app)
    register_internal_routes(app, sio, secret="")
    http = app.test_client()
    resp = http.post(TODO_PATH, data=b"{}", headers={"Content-Type": "application/json"})
    assert resp.status_code == 503
