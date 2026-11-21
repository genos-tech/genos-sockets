"""genos-api -> sockets: `/internal/broadcast/messages-deleted` (MIP-1951).

"Delete all my messages" erases up to 200 messages per request. Posting `message.updated` once
per message (200 posts, each with a timeout) could outlast the api's request, so the api sends ONE
bulk event per batch: the channel and the ids, never any text. The route sends `messages.deleted`
to that channel's `/v3` room only.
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
    MAX_MESSAGES_DELETED,
    MESSAGES_DELETED_PATH,
    build_messages_deleted,
    register_internal_routes,
)
from utils.internal_auth import SIGNATURE_HEADER, TIMESTAMP_HEADER, sign

SECRET = "sockets-internal-test-secret"
CHANNEL_A = "6f1b2c3e-0000-4000-8000-00000000000a"
CHANNEL_B = "6f1b2c3e-0000-4000-8000-00000000000b"
IDS = ["6f1b2c3e-0000-4000-8000-000000000001", "6f1b2c3e-0000-4000-8000-000000000002"]
PUSH = {"channelId": CHANNEL_A, "channelKind": 2, "messageIds": IDS}


def test_a_well_formed_body_gives_the_event_room_and_ids_only():
    event, room, data = build_messages_deleted(PUSH)
    assert event == "messages.deleted"
    assert room == f"channel:2:{CHANNEL_A}"
    assert data == {"channelId": CHANNEL_A, "channelKind": 2, "messageIds": IDS}


def test_duplicate_ids_are_sent_once():
    _e, _r, data = build_messages_deleted({**PUSH, "messageIds": IDS + IDS})
    assert data["messageIds"] == IDS


def test_extra_fields_never_reach_the_room():
    _e, _r, data = build_messages_deleted({**PUSH, "bodyText": "secret", "room": "x"})
    assert set(data) == {"channelId", "channelKind", "messageIds"}


@pytest.mark.parametrize("kind", [1, 2, 3, 4])
def test_every_channel_kind_is_accepted(kind):
    assert build_messages_deleted({**PUSH, "channelKind": kind})[1] == f"channel:{kind}:{CHANNEL_A}"


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        {},
        {**PUSH, "channelId": ""},
        {**PUSH, "channelId": "a b"},
        {**PUSH, "channelKind": 0},
        {**PUSH, "channelKind": 5},
        {**PUSH, "channelKind": True},
        {**PUSH, "channelKind": "2"},
        {**PUSH, "messageIds": []},
        {**PUSH, "messageIds": "abc"},
        {**PUSH, "messageIds": [1]},
        {**PUSH, "messageIds": ["ok", "bad id"]},
        {**PUSH, "messageIds": ["a"] * 0},
        {**PUSH, "messageIds": [f"id{i}" for i in range(MAX_MESSAGES_DELETED + 1)]},
    ],
)
def test_a_malformed_body_is_refused(payload):
    assert build_messages_deleted(payload) is None


@pytest.fixture
def stack():
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.config["SECRET_KEY"] = "test"
    sio = SocketIO(app, cors_allowed_origins="*")

    @sio.on("connect", namespace="/v3")
    def _connect():
        join_room(f"channel:2:{request.args.get('channel')}")

    register_internal_routes(app, sio, secret=SECRET)

    def client(channel):
        c = sio.test_client(app, namespace="/v3", query_string=f"channel={channel}")
        c.get_received("/v3")
        return c

    return app.test_client(), client(CHANNEL_A), client(CHANNEL_A), client(CHANNEL_B)


def _post(http, payload, *, secret=SECRET, ts=None, raw=None):
    body = raw if raw is not None else json.dumps(payload).encode()
    ts = str(int(time.time())) if ts is None else ts
    headers = {
        TIMESTAMP_HEADER: ts,
        SIGNATURE_HEADER: sign(secret, ts, body),
        "Content-Type": "application/json",
    }
    return http.post(MESSAGES_DELETED_PATH, data=body, headers=headers)


def _events(client):
    return [m for m in client.get_received("/v3") if m["name"] == "messages.deleted"]


def test_a_signed_push_reaches_that_channels_members_once_and_no_other_channel(stack):
    http, a1, a2, b = stack
    assert _post(http, PUSH).status_code == 200
    for member in (a1, a2):
        got = _events(member)
        assert len(got) == 1
        assert got[0]["args"][0] == {"channelId": CHANNEL_A, "channelKind": 2, "messageIds": IDS}
    assert _events(b) == []


@pytest.mark.parametrize("secret", ["wrong", ""])
def test_a_wrong_secret_is_refused_and_nothing_is_sent(stack, secret):
    http, a1, _a2, _b = stack
    assert _post(http, PUSH, secret=secret).status_code == 401
    assert _events(a1) == []


def test_a_stale_timestamp_is_refused(stack):
    http, a1, _a2, _b = stack
    assert _post(http, PUSH, ts=str(int(time.time()) - 3600)).status_code == 401
    assert _events(a1) == []


def test_a_tampered_body_is_refused(stack):
    http, a1, _a2, _b = stack
    body = json.dumps(PUSH).encode()
    ts = str(int(time.time()))
    resp = http.post(
        MESSAGES_DELETED_PATH,
        data=body.replace(CHANNEL_A.encode(), CHANNEL_B.encode()),
        headers={
            TIMESTAMP_HEADER: ts,
            SIGNATURE_HEADER: sign(SECRET, ts, body),
            "Content-Type": "application/json",
        },
    )
    assert resp.status_code == 401
    assert _events(a1) == []


def test_a_malformed_body_is_a_400_and_sends_nothing(stack):
    http, a1, _a2, _b = stack
    assert _post(http, {"channelId": CHANNEL_A}).status_code == 400
    assert _post(http, None, raw=b"not json").status_code == 400
    assert _events(a1) == []


def test_a_body_over_the_limit_is_a_413(stack):
    http, a1, _a2, _b = stack
    assert _post(http, {**PUSH, "pad": "x" * 40000}).status_code == 413
    assert _events(a1) == []


def test_an_unconfigured_secret_refuses_everything():
    app = Flask(__name__)
    sio = SocketIO(app)
    register_internal_routes(app, sio, secret="")
    resp = app.test_client().post(
        MESSAGES_DELETED_PATH, data=b"{}", headers={"Content-Type": "application/json"}
    )
    assert resp.status_code == 503
