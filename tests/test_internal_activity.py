"""genos-api -> sockets: `/internal/broadcast/activity` (MIP-1432).

genos-api makes some activities with no socket handler to announce them: what a member's AI app
did over MCP is one. After it commits the activity genos-api posts it here, and this route sends
`activity.created` to the recipient's `/v3` user room, the event and room the Activity feed
already listens on, so the row and its toast appear live.

These pin: only a request signed by the right secret, in time, is accepted; the event goes to
that user's room on `/v3` and nowhere else; it is the activity exactly as given; and anything
that is not a well-formed activity for that user is refused.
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
    ACTIVITY_PATH,
    MAX_ACTIVITY_BODY_BYTES,
    build_activity_push,
    register_internal_routes,
)
from utils.internal_auth import SIGNATURE_HEADER, TIMESTAMP_HEADER, sign

SECRET = "sockets-internal-test-secret"
ACTIVITY = {
    "id": "6f1b2c3e-0000-4000-8000-000000000001",
    "activityType": 6,
    "recipientUserId": "u-1",
    "teamId": "t-1",
    "channelId": None,
    "channelKind": None,
    "messageId": None,
    "surfaceType": 10,
    "actor": {"userId": "u-1", "userName": "Ken"},
    "message": None,
    "meta": {"aiApp": True, "app": "Claude Code", "verb": "created", "kind": "task", "count": 1},
    "isRead": False,
    "tsCreated": "2026-11-13T06:00:00Z",
}
PUSH = {"userId": "u-1", "activity": ACTIVITY}


# --- what is accepted --------------------------------------------------------


def test_a_well_formed_activity_for_its_recipient_is_accepted_as_given():
    assert build_activity_push(PUSH) == ("u-1", ACTIVITY)


@pytest.mark.parametrize("atype", [1, 2, 3, 4, 5, 6])
def test_every_known_activity_type_is_accepted(atype):
    assert build_activity_push({**PUSH, "activity": {**ACTIVITY, "activityType": atype}})


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        "x",
        {},
        {"userId": "u-1"},
        {"activity": ACTIVITY},
        {"userId": "", "activity": ACTIVITY},
        {"userId": "u 1", "activity": {**ACTIVITY, "recipientUserId": "u 1"}},
        {"userId": 1, "activity": ACTIVITY},
        {"userId": "u-1", "activity": "x"},
        {"userId": "u-1", "activity": []},
        {"userId": "u-1", "activity": {**ACTIVITY, "id": None}},
        {"userId": "u-1", "activity": {**ACTIVITY, "id": "a/b"}},
        {"userId": "u-1", "activity": {**ACTIVITY, "activityType": 0}},
        {"userId": "u-1", "activity": {**ACTIVITY, "activityType": 7}},
        {"userId": "u-1", "activity": {**ACTIVITY, "activityType": True}},
        {"userId": "u-1", "activity": {**ACTIVITY, "activityType": "6"}},
        # An activity for somebody else must never go to this user's room, nor the reverse.
        {"userId": "u-1", "activity": {**ACTIVITY, "recipientUserId": "u-2"}},
        {"userId": "u-2", "activity": ACTIVITY},
    ],
)
def test_a_malformed_or_misaddressed_body_is_refused(payload):
    assert build_activity_push(payload) is None


# --- the route, with real room delivery --------------------------------------


@pytest.fixture
def stack():
    """An app with three connected clients on `/v3`: two for u-1 (two tabs), one for u-2."""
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


def _post(http, payload, *, secret=SECRET, ts=None, raw=None, headers=None):
    body = raw if raw is not None else json.dumps(payload).encode()
    ts = str(int(time.time())) if ts is None else ts
    sent = {
        TIMESTAMP_HEADER: ts,
        SIGNATURE_HEADER: sign(secret, ts, body),
        "Content-Type": "application/json",
    }
    sent.update(headers or {})
    return http.post(ACTIVITY_PATH, data=body, headers=sent)


def _events(client):
    return [m for m in client.get_received("/v3") if m["name"] == "activity.created"]


def test_a_signed_push_reaches_every_tab_of_that_user_only(stack):
    http, tab_a, tab_b, other = stack
    resp = _post(http, PUSH)

    assert resp.status_code == 200
    for tab in (tab_a, tab_b):
        got = _events(tab)
        assert len(got) == 1
        assert got[0]["args"][0] == ACTIVITY
    assert _events(other) == []


def test_the_other_users_push_does_not_reach_this_user(stack):
    http, tab_a, _tab_b, other = stack
    activity = {**ACTIVITY, "recipientUserId": "u-2"}
    assert _post(http, {"userId": "u-2", "activity": activity}).status_code == 200
    assert _events(tab_a) == []
    assert len(_events(other)) == 1


@pytest.mark.parametrize("secret", ["another-secret", ""])
def test_a_wrong_secret_is_refused_and_nothing_is_sent(stack, secret):
    http, tab_a, _b, _c = stack
    resp = _post(http, PUSH, secret=secret)
    assert resp.status_code == 401
    assert _events(tab_a) == []


def test_a_stale_timestamp_is_refused(stack):
    http, tab_a, _b, _c = stack
    resp = _post(http, PUSH, ts=str(int(time.time()) - 3600))
    assert resp.status_code == 401
    assert _events(tab_a) == []


def test_a_tampered_body_is_refused(stack):
    http, tab_a, _b, _c = stack
    body = json.dumps(PUSH).encode()
    ts = str(int(time.time()))
    resp = http.post(
        ACTIVITY_PATH,
        data=body.replace(b"u-1", b"u-9"),
        headers={
            TIMESTAMP_HEADER: ts,
            SIGNATURE_HEADER: sign(SECRET, ts, body),
            "Content-Type": "application/json",
        },
    )
    assert resp.status_code == 401
    assert _events(tab_a) == []


def test_a_malformed_body_is_a_400_and_sends_nothing(stack):
    http, tab_a, _b, _c = stack
    assert _post(http, {"userId": "u-1", "activity": {"id": "x"}}).status_code == 400
    assert _post(http, None, raw=b"not json").status_code == 400
    assert _events(tab_a) == []


def test_a_body_over_the_limit_is_refused(stack):
    http, tab_a, _b, _c = stack
    big = {**ACTIVITY, "meta": {"pad": "x" * (MAX_ACTIVITY_BODY_BYTES + 10)}}
    assert _post(http, {"userId": "u-1", "activity": big}).status_code == 413
    assert _events(tab_a) == []


def test_an_unconfigured_secret_refuses_everything():
    app = Flask(__name__)
    sio = SocketIO(app)
    register_internal_routes(app, sio, secret="")
    http = app.test_client()
    resp = http.post(ACTIVITY_PATH, data=b"{}", headers={"Content-Type": "application/json"})
    assert resp.status_code == 503
